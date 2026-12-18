"""Connected apps: real HTTP round trips against the app listener, the checkout page and a receiving app."""
import hashlib, hmac, json, threading, time, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode

import connect

PS_KEY = 'sk_test_hub_nextgen'
NIP_SECRET, NIP_WEBHOOK, NIP_KEY, INST = 'nip-secret', 'nip-webhook-secret', 'nip-api-key', '999058'


class Receiver(BaseHTTPRequestHandler):
    """Stands in for a connected app: verifies signatures exactly as the apps do, records what it accepted."""
    got = []
    fail_next = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers['Content-Length']))
        if Receiver.fail_next:
            Receiver.fail_next -= 1
            self.send_response(503); self.end_headers(); return
        if self.path == '/webhooks/paystack':
            ok = hmac.compare_digest(self.headers.get('x-paystack-signature', ''), hmac.new(PS_KEY.encode(), raw, hashlib.sha512).hexdigest())
        else:
            ok = self.headers.get('x-nip-signature') == NIP_WEBHOOK
        Receiver.got.append((self.path, ok, json.loads(raw)))
        self.send_response(200 if ok else 401); self.send_header('Content-Length', '2'); self.end_headers(); self.wfile.write(b'{}')


class ConnectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rx = ThreadingHTTPServer(('127.0.0.1', 0), Receiver)
        threading.Thread(target=cls.rx.serve_forever, daemon=True).start()
        rx = f'http://127.0.0.1:{cls.rx.server_port}'
        config = dict(public_url='https://hub.example', apps=dict(
            nextgen=dict(label='NextGen Insurance', paystack=dict(secret_key=PS_KEY, webhook_url=rx + '/webhooks/paystack')),
            paygate=dict(label='Paygate', nibss=dict(secret_key=NIP_SECRET, institution_code=INST, nip_api_key=NIP_KEY,
                                                    webhook_url=rx + '/api/trpc/hostedCheckout.nipWebhook', webhook_secret=NIP_WEBHOOK))))
        connect.RETRY_SECONDS[:] = [0.2, 0.2, 0.2, 0.2, 0.2]
        cls.c = connect.Connect(config)
        cls.httpd = connect.serve(cls.c, '127.0.0.1', 0)
        cls.base = f'http://127.0.0.1:{cls.httpd.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.c.stop.set(); cls.httpd.shutdown(); cls.rx.shutdown()

    def call(self, method, path, body=None, headers=None, raw=None, form=None):
        data = raw if raw is not None else urlencode(form).encode() if form else json.dumps(body).encode() if body is not None else None
        h = {'Content-Type': 'application/x-www-form-urlencoded' if form else 'application/json', **(headers or {})}
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                b = r.read()
                return r.status, (json.loads(b) if r.headers.get_content_type() == 'application/json' else b.decode())
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, (json.loads(b) if e.headers.get_content_type() == 'application/json' else b.decode())

    def ps(self, method, path, body=None):
        return self.call(method, '/apps/nextgen/paystack' + path, body, {'Authorization': 'Bearer ' + PS_KEY})

    def wait_for(self, pred, seconds=5):
        end = time.time() + seconds
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.05)
        return False

    def test_card_checkout_round_trip(self):
        Receiver.got.clear()
        s, j = self.ps('POST', '/transaction/initialize', dict(email='amaka@example.com', amount=1_000_000, reference='PP-T1', callback_url='https://app.example/back'))
        self.assertEqual(s, 200); self.assertTrue(j['status'])
        url = j['data']['authorization_url']
        self.assertTrue(url.startswith('https://hub.example/pay/'))
        s, j = self.ps('GET', '/transaction/verify/PP-T1')
        self.assertEqual(j['data']['status'], 'abandoned')
        s, page = self.call('POST', '/pay/' + url.rsplit('/', 1)[1], form=dict(action='pay'))
        self.assertEqual(s, 200); self.assertIn('Payment approved', page); self.assertIn('trxref=PP-T1', page)
        s, j = self.ps('GET', '/transaction/verify/PP-T1')
        self.assertEqual(j['data']['status'], 'success'); self.assertEqual(j['data']['amount'], 1_000_000)
        auth = j['data']['authorization']['authorization_code']
        self.assertTrue(self.wait_for(lambda: any(g[2].get('data', {}).get('reference') == 'PP-T1' for g in Receiver.got)))
        path, ok, ev = [g for g in Receiver.got if g[2].get('data', {}).get('reference') == 'PP-T1'][0]
        self.assertTrue(ok); self.assertEqual(ev['event'], 'charge.success')
        # paying twice changes nothing and sends no second webhook
        self.call('POST', '/pay/' + url.rsplit('/', 1)[1], form=dict(action='pay'))
        time.sleep(0.3)
        self.assertEqual(sum(1 for g in Receiver.got if g[2].get('data', {}).get('reference') == 'PP-T1'), 1)
        # the saved card can be charged again, and declines follow the console setting
        s, j = self.ps('POST', '/transaction/charge_authorization', dict(authorization_code=auth, email='amaka@example.com', amount=500_000, reference='PP-T2'))
        self.assertEqual(j['data']['status'], 'success')
        self.c.action(dict(action='mode', app='nextgen', mode='decline'))
        s, j = self.ps('POST', '/transaction/charge_authorization', dict(authorization_code=auth, email='amaka@example.com', amount=500_000, reference='PP-T3'))
        self.assertEqual(j['data']['status'], 'failed')
        s, j = self.ps('POST', '/transaction/charge_authorization', dict(authorization_code=auth, email='someone@else.com', amount=1, reference='PP-T4'))
        self.assertEqual(s, 400)
        self.c.action(dict(action='mode', app='nextgen', mode='success'))

    def test_refusals(self):
        s, j = self.call('POST', '/apps/nextgen/paystack/transaction/initialize', dict(email='a@b.c', amount=500), {'Authorization': 'Bearer wrong'})
        self.assertEqual(s, 401)
        self.ps('POST', '/transaction/initialize', dict(email='a@b.c', amount=500, reference='DUP-1'))
        s, j = self.ps('POST', '/transaction/initialize', dict(email='a@b.c', amount=500, reference='DUP-1'))
        self.assertEqual((s, j['message']), (400, 'Duplicate Transaction Reference'))
        self.c.action(dict(action='mode', app='nextgen', mode='unavailable'))
        self.assertEqual(self.ps('GET', '/bank')[0], 503)
        self.c.action(dict(action='mode', app='nextgen', mode='success'))
        s, j = self.ps('GET', '/bank/resolve?account_number=0123456789&bank_code=058')
        self.assertEqual(s, 200); self.assertTrue(j['data']['account_name'])
        self.assertEqual(self.ps('GET', '/bank/resolve?account_number=0001112223&bank_code=058')[0], 422)

    def test_paygate_bank_transfer(self):
        Receiver.got.clear()
        raw = json.dumps(dict(destinationBankCode='058', destinationAccountNum='0123456789', channelCode=2)).encode()
        sig = hmac.new(NIP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        s, j = self.call('POST', '/apps/paygate/nibss/nameenquiry', raw=raw, headers={'X-NIP-SIGNATURE': sig, 'INSTITUTION_CODE': INST})
        self.assertEqual((s, j['responseCode']), (200, '00'))
        s, j = self.call('POST', '/apps/paygate/nibss/nameenquiry', raw=raw, headers={'X-NIP-SIGNATURE': 'bad', 'INSTITUTION_CODE': INST})
        self.assertEqual(s, 401)
        h = {'X-NIP-Key': NIP_KEY}
        s, va = self.call('POST', '/apps/paygate/nibss/nip/virtual-account', dict(amountKobo=250_000, reference='HC-1', merchantId='m1', expiresInMinutes=30), h)
        self.assertEqual(s, 200); self.assertEqual(len(va['accountNumber']), 10)
        self.assertEqual(self.call('GET', '/apps/paygate/nibss/nip/session-status/' + va['sessionId'], headers=h)[1]['status'], 'pending')
        Receiver.fail_next = 1   # first delivery fails, the retry must land
        self.c.action(dict(action='pay', ref='HC-1'))
        self.assertTrue(self.wait_for(lambda: any(g[0].endswith('nipWebhook') for g in Receiver.got)))
        path, ok, ev = [g for g in Receiver.got if g[0].endswith('nipWebhook')][0]
        self.assertTrue(ok)
        self.assertEqual(ev['json'], dict(nipSessionId=va['sessionId'], status='paid', paidAt=ev['json']['paidAt'], amount=250_000))
        self.assertEqual(self.call('GET', '/apps/paygate/nibss/nip/session-status/' + va['sessionId'], headers=h)[1]['status'], 'paid')
        w = [x for x in self.c.state()['webhooks'] if x['ref'] == 'HC-1'][0]
        self.assertEqual((w['status'], w['attempts']), ('delivered', 2))
        with self.assertRaises(ValueError):
            self.c.action(dict(action='pay', ref='HC-1'))

    def test_hold_then_send(self):
        self.c.action(dict(action='hold', app='paygate', hold=True))
        s, va = self.call('POST', '/apps/paygate/nibss/nip/virtual-account', dict(amountKobo=100, reference='HC-2'), {'X-NIP-Key': NIP_KEY})
        self.c.action(dict(action='pay', ref='HC-2'))
        time.sleep(0.5)
        w = [x for x in self.c.state()['webhooks'] if x['ref'] == 'HC-2'][0]
        self.assertEqual(w['status'], 'queued')
        self.assertEqual(self.c.action(dict(action='send', id=w['id']))['status'], 'delivered')
        self.c.action(dict(action='hold', app='paygate', hold=False))


if __name__ == '__main__':
    unittest.main()
