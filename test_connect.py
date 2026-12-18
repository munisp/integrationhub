"""Connected apps: real HTTP round trips against the app listener, the checkout page and a receiving app."""
import hashlib, hmac, json, threading, time, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode

import connect

PS_KEY = 'sk_test_hub_nextgen'
FW_KEY, FW_HASH = 'FLWSECK_TEST-hub-oak', 'fw-hash'
ST_KEY, ST_WHSEC = 'sk_test_hub_concierge', 'whsec_hub_concierge'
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
        if self.path in ('/webhooks/paystack', '/webhooks/paystack-ce'):
            key = PS_KEY + ('-ce' if self.path.endswith('-ce') else '')
            ok = hmac.compare_digest(self.headers.get('x-paystack-signature', ''), hmac.new(key.encode(), raw, hashlib.sha512).hexdigest())
        elif self.path == '/v1/payments/stripe/webhook':
            # Verified the way Concierge does: t=..,v1=HMAC-SHA256(secret, "{t}.{body}"), timestamp fresh.
            parts = dict(x.split('=', 1) for x in self.headers.get('Stripe-Signature', '').split(','))
            ok = abs(time.time() - int(parts.get('t', 0))) < 300 and hmac.compare_digest(
                parts.get('v1', ''), hmac.new(ST_WHSEC.encode(), parts.get('t', '').encode() + b'.' + raw, hashlib.sha256).hexdigest())
        elif self.path == '/api/webhooks/flutterwave':
            ok = self.headers.get('verif-hash') == FW_HASH
        else:
            ok = self.headers.get('x-nip-signature') == NIP_WEBHOOK
        Receiver.got.append((self.path, ok, json.loads(raw)))
        self.send_response(200 if ok else 401); self.send_header('Content-Length', '2'); self.end_headers(); self.wfile.write(b'{}')


def pt_iban(account, bank='0002', branch='0123'):
    """Realistic Portuguese IBAN: NIB = bank + branch + 11-digit account + NIB check digits, so it starts PT50."""
    base = bank + branch + account
    bban = base + f'{98 - int(base) * 100 % 97:02d}'
    n = int(''.join(str(int(c, 36)) for c in bban + 'PT00'))
    return f'PT{98 - n % 97:02d}{bban}'


class ConnectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rx = ThreadingHTTPServer(('127.0.0.1', 0), Receiver)
        threading.Thread(target=cls.rx.serve_forever, daemon=True).start()
        rx = f'http://127.0.0.1:{cls.rx.server_port}'
        config = dict(public_url='https://hub.example', apps=dict(
            nextgen=dict(label='NextGen Insurance', paystack=dict(secret_key=PS_KEY, webhook_url=rx + '/webhooks/paystack')),
            oak=dict(label='OAK', flutterwave=dict(secret_key=FW_KEY, webhook_url=rx + '/api/webhooks/flutterwave', webhook_hash=FW_HASH)),
            concierge=dict(label='Concierge', stripe=dict(secret_key=ST_KEY, webhook_secret=ST_WHSEC, webhook_url=rx + '/v1/payments/stripe/webhook'),
                           paystack=dict(secret_key=PS_KEY + '-ce', webhook_url=rx + '/webhooks/paystack-ce')),
            livery=dict(label='LiveryOS', sepa=dict(secret_key='sepa-key'), mbway=dict(secret_key='mbway-key'),
                        nibss=dict(secret_key='lv-nip', institution_code='999058', nip_api_key='lv-api')),
            kf=dict(label='KampusForce', flutterwave=dict(secret_key=FW_KEY + '-kf')),
            paygate=dict(label='Paygate', nibss=dict(secret_key=NIP_SECRET, institution_code=INST, nip_api_key=NIP_KEY,
                                                    webhook_url=rx + '/api/trpc/hostedCheckout.nipWebhook', webhook_secret=NIP_WEBHOOK))))
        connect.RETRY_SECONDS[:] = [0.2, 0.2, 0.2, 0.2, 0.2]
        connect.TRANSFER_SECONDS = 0.3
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


    def fw(self, method, path, body=None, app='oak', key=FW_KEY):
        return self.call(method, f'/apps/{app}/flutterwave' + path, body, {'Authorization': 'Bearer ' + key})

    def test_flutterwave_checkout_and_payout(self):
        Receiver.got.clear()
        s, j = self.fw('POST', '/payments', dict(tx_ref='INV-1', amount=2500.5, currency='NGN', redirect_url='https://oak.example/done',
                                                customer=dict(email='shop@example.com', phonenumber='08030000000'), meta=dict(shop='1')))
        self.assertEqual((s, j['status']), (200, 'success'))
        code = j['data']['link'].rsplit('/', 1)[1]
        s, j = self.fw('GET', '/transactions/verify_by_reference?tx_ref=INV-1')
        self.assertEqual(j['data']['status'], 'pending')
        s, page = self.call('POST', '/pay/' + code, form=dict(action='pay'))
        self.assertIn('status=successful', page); self.assertIn('tx_ref=INV-1', page)
        s, j = self.fw('GET', '/transactions/verify_by_reference?tx_ref=INV-1')
        self.assertEqual((j['data']['status'], j['data']['amount'], j['data']['tx_ref']), ('successful', 2500.5, 'INV-1'))
        s, j2 = self.fw('GET', f"/transactions/{j['data']['id']}/verify")
        self.assertEqual(j2['data']['tx_ref'], 'INV-1')
        s, j3 = self.fw('GET', f"/v3/transactions/{j['data']['id']}/verify")  # version in the path (VolumeOS)
        self.assertEqual(j3['data']['tx_ref'], 'INV-1')
        s, rf = self.fw('POST', f"/transactions/{j['data']['id']}/refund", dict(amount='500.50'))
        self.assertEqual((s, rf['status'], rf['data']['amount_refunded']), (200, 'success', 500.5))
        self.assertEqual(self.fw('POST', f"/transactions/{j['data']['id']}/refund", {})[0], 400)  # once only
        self.assertTrue(self.wait_for(lambda: any(g[0] == '/api/webhooks/flutterwave' for g in Receiver.got)))
        path, ok, ev = [g for g in Receiver.got if g[0] == '/api/webhooks/flutterwave'][0]
        self.assertTrue(ok); self.assertEqual((ev['event'], ev['data']['status'], ev['data']['amount']), ('charge.completed', 'successful', 2500.5))
        # banks + resolve use Flutterwave's codes
        s, j = self.fw('GET', '/banks/NG'); self.assertIn('100004', [b['code'] for b in j['data']])
        s, j = self.fw('POST', '/accounts/resolve', dict(account_number='0123456789', account_bank='100004'))
        self.assertEqual(j['status'], 'success'); self.assertTrue(j['data']['account_name'])
        self.assertEqual(self.fw('POST', '/accounts/resolve', dict(account_number='0001112223', account_bank='058'))[0], 400)
        # payout: queued NEW, settles SUCCESSFUL, webhook transfer.completed; lookup by reference agrees
        s, j = self.fw('POST', '/transfers', dict(account_bank='058', account_number='0123456789', amount=1000, narration='Withdrawal', currency='NGN', reference='WD-1'))
        self.assertEqual((j['status'], j['data']['status']), ('success', 'NEW'))
        self.assertTrue(self.wait_for(lambda: self.fw('GET', '/transfers?reference=WD-1')[1]['data'][0]['status'] == 'SUCCESSFUL'))
        self.assertTrue(self.wait_for(lambda: any(g[2].get('event') == 'transfer.completed' and g[2]['data']['reference'] == 'WD-1' for g in Receiver.got)))
        # decline mode fails the payout; pending mode waits for the console
        self.c.action(dict(action='mode', app='oak', mode='decline'))
        self.fw('POST', '/transfers', dict(account_bank='058', account_number='0123456789', amount=10, reference='WD-2'))
        self.assertTrue(self.wait_for(lambda: self.fw('GET', '/transfers?reference=WD-2')[1]['data'][0]['status'] == 'FAILED'))
        self.c.action(dict(action='mode', app='oak', mode='pending'))
        self.fw('POST', '/transfers', dict(account_bank='058', account_number='0123456789', amount=10, reference='WD-3'))
        time.sleep(0.5)
        self.assertEqual(self.fw('GET', '/transfers?reference=WD-3')[1]['data'][0]['status'], 'NEW')
        self.c.action(dict(action='complete-transfer', ref='WD-3'))
        self.assertEqual(self.fw('GET', '/transfers?reference=WD-3')[1]['data'][0]['status'], 'SUCCESSFUL')
        self.c.action(dict(action='mode', app='oak', mode='success'))
        self.assertEqual(self.fw('GET', '/transfers?reference=WD-9')[1]['data'], [])
        self.assertEqual(self.fw('GET', '/banks/NG', key='wrong')[0], 401)

    def test_app_without_webhook_polls(self):
        s, j = self.fw('POST', '/payments', dict(tx_ref='KF-ESCROW-1', amount=100, customer=dict(email='v@example.com')), app='kf', key=FW_KEY + '-kf')
        self.call('POST', '/pay/' + j['data']['link'].rsplit('/', 1)[1], form=dict(action='pay'))
        s, j = self.fw('GET', '/transactions/verify_by_reference?tx_ref=KF-ESCROW-1', app='kf', key=FW_KEY + '-kf')
        self.assertEqual(j['data']['status'], 'successful')
        self.assertFalse([w for w in self.c.state()['webhooks'] if w['ref'] == 'KF-ESCROW-1'])
        # one app cannot read another app's payments
        self.assertEqual(self.fw('GET', '/transactions/verify_by_reference?tx_ref=KF-ESCROW-1')[0], 400)


    def st(self, method, path, form=None, idem=None, key=ST_KEY):
        h = {'Authorization': 'Bearer ' + key, **({'Idempotency-Key': idem} if idem else {})}
        return self.call(method, '/apps/concierge/stripe' + path, form=form, headers=h) if form else self.call(method, '/apps/concierge/stripe' + path, headers=h)

    def test_stripe_checkout_webhook_refund(self):
        Receiver.got.clear()
        form = {'mode': 'payment', 'success_url': 'https://ce.example/site/tejo/?payment=received&session_id={CHECKOUT_SESSION_ID}',
                'cancel_url': 'https://ce.example/site/tejo/?payment=cancelled', 'line_items[0][quantity]': '1',
                'line_items[0][price_data][currency]': 'eur', 'line_items[0][price_data][unit_amount]': '9000',
                'metadata[tenant_id]': 't-1', 'metadata[intent_id]': 'pi-1', 'customer_email': 'ana@example.com'}
        s, a = self.st('POST', '/v1/checkout/sessions', form, idem='idem-1')
        self.assertEqual((s, a['object'], a['payment_status'], a['amount_total'], a['currency']), (200, 'checkout.session', 'unpaid', 9000, 'eur'))
        s, again = self.st('POST', '/v1/checkout/sessions', form, idem='idem-1')
        self.assertEqual(again['id'], a['id'])  # same Idempotency-Key, same session
        self.assertEqual(self.st('POST', '/v1/checkout/sessions', form, key='sk_wrong')[0], 401)
        page = self.call('GET', '/pay/' + a['url'].rsplit('/', 1)[1])[1]
        self.assertIn('€90.00', page)
        s, page = self.call('POST', '/pay/' + a['url'].rsplit('/', 1)[1], form=dict(action='pay'))
        self.assertIn('payment=received&amp;session_id=' + a['id'], page)
        self.assertTrue(self.wait_for(lambda: any(g[0] == '/v1/payments/stripe/webhook' for g in Receiver.got)))
        path, ok, ev = [g for g in Receiver.got if g[0] == '/v1/payments/stripe/webhook'][0]
        self.assertTrue(ok)
        self.assertEqual((ev['type'], ev['data']['object']['id'], ev['data']['object']['metadata']['tenant_id']), ('checkout.session.completed', a['id'], 't-1'))
        s, got = self.st('GET', '/v1/checkout/sessions/' + a['id'])
        self.assertEqual((got['payment_status'], got['status']), ('paid', 'complete'))
        s, r = self.st('POST', '/v1/refunds', {'payment_intent': got['payment_intent']})
        self.assertEqual((s, r['status'], r['amount']), (200, 'succeeded', 9000))
        self.assertEqual(self.st('POST', '/v1/refunds', {'payment_intent': got['payment_intent']})[0], 400)
        self.assertEqual(self.st('POST', '/v1/tax/calculations', {'currency': 'eur'})[0], 400)  # never invents tax
        s, acct = self.st('GET', '/v1/account')
        self.assertTrue(acct['id'].startswith('acct_sim_') and acct['livemode'] is False)
        form2 = dict(form, **{'payment_intent_data[metadata][sale_reference]': 'S-1', 'line_items[0][price_data][unit_amount]': '1500'})
        s, b2 = self.st('POST', '/v1/checkout/sessions', form2, idem='idem-2')
        self.call('POST', '/pay/' + b2['url'].rsplit('/', 1)[1], form=dict(action='pay'))
        s, pis = self.st('GET', '/v1/payment_intents?limit=1')
        self.assertEqual((pis['object'], len(pis['data']), pis['has_more']), ('list', 1, True))
        newest = pis['data'][0]
        self.assertEqual((newest['metadata'], newest['amount_received'], newest['livemode'], newest['simulation']), ({'sale_reference': 'S-1'}, 1500, False, True))
        s, older = self.st('GET', '/v1/payment_intents?limit=10&starting_after=' + newest['id'])
        self.assertEqual([x['id'] for x in older['data']], [got['payment_intent']])
        s, newer = self.st('GET', '/v1/payment_intents?limit=10&ending_before=' + got['payment_intent'])
        self.assertEqual(([x['id'] for x in newer['data']], newer['has_more']), ([newest['id']], False))
        s, ch = self.st('GET', '/v1/charges?limit=100')
        s, bt = self.st('GET', '/v1/balance_transactions?limit=100')
        c = [x for x in ch['data'] if x['payment_intent'] == newest['id']][0]
        b = [x for x in bt['data'] if x['source'] == c['id']][0]
        self.assertEqual((c['paid'], c['amount_captured'], b['type'], b['fee'], b['net'], b['status']), (True, 1500, 'charge', 0, 1500, 'available'))

    def test_paystack_refund_and_currency(self):
        h = {'Authorization': 'Bearer ' + PS_KEY + '-ce'}
        s, j = self.call('POST', '/apps/concierge/paystack/transaction/initialize', dict(email='a@b.co', amount=500000, currency='NGN', reference='CE-1'), h)
        self.call('POST', '/pay/' + j['data']['access_code'], form=dict(action='pay'))
        s, j = self.call('POST', '/apps/concierge/paystack/refund', dict(transaction='CE-1'), h)
        self.assertEqual((s, j['data']['status'], j['data']['amount']), (200, 'processed', 500000))
        self.assertEqual(self.call('POST', '/apps/concierge/paystack/refund', dict(transaction='CE-1'), h)[0], 400)


    def sepa(self, method, path, body=None):
        return self.call(method, '/apps/livery/sepa' + path, body, {'Authorization': 'Bearer sepa-key'})

    def test_verification_of_payee_and_sepa_instant(self):
        good, closed, close = pt_iban('12345678923'), pt_iban('12345670000'), pt_iban('12345671111')
        self.assertTrue(good.startswith('PT50') and len(good) == 25)
        self.assertEqual(self.sepa('POST', '/verification-of-payee', dict(iban=good, name='João Ferreira'))[1]['result'], 'MTCH')
        self.assertEqual(self.sepa('POST', '/verification-of-payee', dict(iban=closed, name='João Ferreira'))[1]['result'], 'NMTC')
        j = self.sepa('POST', '/verification-of-payee', dict(iban=close, name='João Ferreira'))[1]
        self.assertEqual((j['result'], j['matched_name']), ('CMTC', 'J. Ferreira'))
        self.assertEqual(self.sepa('POST', '/verification-of-payee', dict(iban=good[:-1] + '9', name='x'))[0], 400)  # bad checksum
        t = dict(end_to_end_id='LV-PAYOUT-1', amount=4550, currency='EUR', creditor=dict(name='João Ferreira', iban=good), remittance_information='Driver pay')
        s, j = self.sepa('POST', '/instant-credit-transfers', t)
        self.assertEqual((s, j['status'], j['amount']), (201, 'ACSC', 4550)); self.assertTrue(j['settled_at'])
        s, j2 = self.sepa('POST', '/instant-credit-transfers', t)
        self.assertEqual((j2['status'], j2['transaction_id']), ('ACSC', j['transaction_id']))  # repeat: same transfer
        self.assertEqual(self.sepa('POST', '/instant-credit-transfers', dict(t, amount=1))[0], 409)
        s, j = self.sepa('POST', '/instant-credit-transfers', dict(t, end_to_end_id='LV-PAYOUT-2', creditor=dict(name='X', iban=closed)))
        self.assertEqual((j['status'], j['reason_code']), ('RJCT', 'AC04'))
        self.c.action(dict(action='mode', app='livery', mode='pending'))
        s, j = self.sepa('POST', '/instant-credit-transfers', dict(t, end_to_end_id='LV-PAYOUT-3'))
        self.assertEqual(j['status'], 'ACSP')
        self.assertTrue(self.wait_for(lambda: self.sepa('GET', '/instant-credit-transfers/LV-PAYOUT-3')[1]['status'] == 'ACSC'))
        self.c.action(dict(action='mode', app='livery', mode='decline'))
        self.assertEqual(self.sepa('POST', '/instant-credit-transfers', dict(t, end_to_end_id='LV-PAYOUT-4'))[1]['reason_code'], 'AM04')
        self.c.action(dict(action='mode', app='livery', mode='success'))
        self.assertEqual(self.sepa('POST', '/instant-credit-transfers', dict(t, end_to_end_id='LV-5', currency='USD'))[0], 422)

    def test_mbway_transfer(self):
        h = {'Authorization': 'Bearer mbway-key'}
        s, j = self.call('POST', '/apps/livery/mbway/transfers', dict(reference='MB-1', phone='+351 912 400 101', amount=2000), h)
        self.assertEqual((s, j['status']), (201, 'SUCCESS'))
        self.assertEqual(self.call('POST', '/apps/livery/mbway/transfers', dict(reference='MB-2', phone='+351 912 400 000', amount=1), h)[1]['status'], 'REJECTED')
        self.assertEqual(self.call('POST', '/apps/livery/mbway/transfers', dict(reference='MB-3', phone='+44 7700 900123', amount=1), h)[0], 400)
        self.assertEqual(self.call('GET', '/apps/livery/mbway/transfers/MB-1', None, h)[1]['status'], 'SUCCESS')

    def test_nip_funds_transfer_and_tsq(self):
        def nip(path, body):
            raw = json.dumps(body).encode()
            return self.call('POST', '/apps/livery/nibss' + path, raw=raw, headers={'X-NIP-SIGNATURE': hmac.new(b'lv-nip', raw, hashlib.sha256).hexdigest(), 'INSTITUTION_CODE': '999058'})
        s, j = nip('/fundstransfer', dict(paymentReference='LV-NG-1', destinationBankCode='058', destinationAccountNum='0123456789', amountKobo=3150000, beneficiaryAccountName='TUNDE BAKARE'))
        self.assertEqual(j['responseCode'], '00')
        self.assertEqual(nip('/tsq', dict(sessionID=j['sessionID']))[1]['responseCode'], '00')
        self.assertEqual(nip('/fundstransfer', dict(paymentReference='LV-NG-1', destinationBankCode='058', destinationAccountNum='0123456789', amountKobo=3150000))[1]['duplicate'], True)
        self.assertEqual(nip('/fundstransfer', dict(paymentReference='LV-NG-2', destinationBankCode='058', destinationAccountNum='0001234567', amountKobo=1))[1]['responseCode'], '07')
        self.assertEqual(self.call('POST', '/apps/livery/nibss/fundstransfer', dict(paymentReference='x'), {'X-NIP-SIGNATURE': 'bad', 'INSTITUTION_CODE': '999058'})[0], 401)


if __name__ == '__main__':
    unittest.main()
