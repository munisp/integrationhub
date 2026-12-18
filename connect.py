"""Connected apps: lets real dev applications use the Hub as their payment and bank provider.

SIMULATION ONLY. No real money, cards, bank accounts or identities. Every name, account number,
card and BVN returned here is synthetic.

Two kinds of traffic:
  * App traffic on its own listener (--connect-port), reached only inside the cluster:
      /apps/<app>/paystack/...   Paystack-shaped API (initialize, verify, charge_authorization, bank, bank/resolve)
      /apps/<app>/nibss/...      NIBSS NIP-shaped API (name enquiry, virtual accounts, session status)
    Each app authenticates with its own key from the config file, exactly as it would with the real provider.
  * Public checkout pages /pay/<code>, where the payer presses Pay or Decline.

Results go back to each app as signed webhooks (Paystack: x-paystack-signature HMAC-SHA512;
Paygate NIP: x-nip-signature shared secret), retried with back-off and shown on the console page /connect.
"""
import hashlib, hmac, html, http.client, json, secrets, sqlite3, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

MODES = ['success', 'decline', 'pending', 'unavailable', 'rate-limit', 'slow']
RETRY_SECONDS = [10, 30, 120, 600, 1800]  # after attempts 1..5; attempt 6 failing marks the webhook failed
MAX_ATTEMPTS = len(RETRY_SECONDS) + 1

BANKS = [("044", "Access Bank"), ("023", "Citibank Nigeria"), ("050", "Ecobank Nigeria"), ("070", "Fidelity Bank"),
         ("011", "First Bank of Nigeria"), ("214", "First City Monument Bank"), ("058", "Guaranty Trust Bank"),
         ("030", "Heritage Bank"), ("301", "Jaiz Bank"), ("082", "Keystone Bank"), ("50211", "Kuda Bank"),
         ("076", "Polaris Bank"), ("101", "Providus Bank"), ("221", "Stanbic IBTC Bank"), ("232", "Sterling Bank"),
         ("032", "Union Bank of Nigeria"), ("033", "United Bank For Africa"), ("215", "Unity Bank"),
         ("035", "Wema Bank"), ("057", "Zenith Bank"), ("999992", "OPay"), ("999991", "PalmPay"),
         ("50515", "Moniepoint MFB")]
BANK_NAMES = dict(BANKS)
FIRST = ["ADAEZE", "CHINEDU", "AMAKA", "TUNDE", "ZAINAB", "IBRAHIM", "NGOZI", "FEMI", "AISHA", "EMEKA", "FUNMI", "SEGUN"]
LAST = ["OKAFOR", "ADEYEMI", "BELLO", "EZE", "OGUNDIPE", "MUSA", "NWOSU", "ABUBAKAR", "OKONKWO", "ADEBAYO"]
SIM_BANK = ("999058", "NewWave Sim Bank")


def now():
    return time.time()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def packed(x):
    return json.dumps(x, separators=(',', ':'), ensure_ascii=False)


def naira(kobo):
    return '₦{:,.2f}'.format(int(kobo) / 100)


def synthetic_name(account):
    h = int(hashlib.sha256(account.encode()).hexdigest(), 16)
    return f"{FIRST[h % len(FIRST)]} {LAST[(h // 97) % len(LAST)]}"


class Connect:
    """State for connected apps. One SQLite file, one lock, one webhook worker thread."""

    def __init__(self, config, filename=':memory:'):
        self.config = config
        self.apps = config.get('apps', {})
        self.public_url = config.get('public_url', '').rstrip('/')
        self.lock = threading.RLock()
        self.db = sqlite3.connect(filename, check_same_thread=False, timeout=8)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS app_settings(app TEXT PRIMARY KEY, mode TEXT NOT NULL, hold INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS payments(ref TEXT PRIMARY KEY, app TEXT, rail TEXT, kind TEXT, code TEXT UNIQUE,
          id INTEGER, amount INTEGER, currency TEXT, email TEXT, status TEXT, created REAL, paid REAL, data TEXT);
        CREATE TABLE IF NOT EXISTS auths(code TEXT PRIMARY KEY, app TEXT, email TEXT, data TEXT);
        CREATE TABLE IF NOT EXISTS webhooks(id TEXT PRIMARY KEY, app TEXT, ref TEXT, event TEXT, payload TEXT,
          attempts INTEGER, status TEXT, due REAL, last_code INTEGER, last_error TEXT, created REAL, delivered REAL);
        CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, app TEXT, rail TEXT,
          call TEXT, status INTEGER, ms INTEGER, outcome TEXT);
        """)
        with self.db:
            for app in self.apps:
                self.db.execute("INSERT OR IGNORE INTO app_settings VALUES (?, 'success', 0)", (app,))
        self.stop = threading.Event()
        self.wake = threading.Event()

    # ── settings ─────────────────────────────────────────────────────────────
    def setting(self, app):
        r = self.db.execute('SELECT mode, hold FROM app_settings WHERE app=?', (app,)).fetchone()
        return (r['mode'], bool(r['hold'])) if r else ('success', False)

    def log(self, app, rail, call, status, started, outcome):
        with self.lock, self.db:
            self.db.execute('INSERT INTO activity VALUES (NULL,?,?,?,?,?,?,?)',
                            (now(), app, rail, call, status, round(1000 * (time.monotonic() - started)), outcome))
            self.db.execute('DELETE FROM activity WHERE id <= (SELECT max(id) FROM activity) - 500')

    # ── webhooks ─────────────────────────────────────────────────────────────
    def queue_webhook(self, app, ref, event, payload):
        ident = 'wh_' + secrets.token_hex(8)
        self.db.execute("INSERT INTO webhooks VALUES (?,?,?,?,?,0,'queued',?,NULL,NULL,?,NULL)",
                        (ident, app, ref, event, packed(payload), now(), now()))
        self.wake.set()
        return ident

    def _target(self, app, event):
        cfg = self.apps.get(app, {})
        if event.startswith('nip.'):
            nib = cfg.get('nibss', {})
            return nib.get('webhook_url'), {'x-nip-signature': nib.get('webhook_secret', '')}, None
        ps = cfg.get('paystack', {})
        return ps.get('webhook_url'), {}, ps.get('secret_key', '')

    def deliver(self, ident, force=False):
        with self.lock:
            w = self.db.execute('SELECT * FROM webhooks WHERE id=?', (ident,)).fetchone()
            if not w or w['status'] == 'delivered':
                return w and dict(w)
            if self.setting(w['app'])[1] and not force:
                return dict(w)
        url, headers, paystack_key = self._target(w['app'], w['event'])
        raw = w['payload'].encode()
        headers = dict(headers, **{'Content-Type': 'application/json', 'User-Agent': 'NewWave-IntegrationHub-Simulation'})
        if paystack_key is not None:
            headers['x-paystack-signature'] = hmac.new(paystack_key.encode(), raw, hashlib.sha512).hexdigest()
        code, error = None, None
        if not url:
            error = 'no webhook address configured for this app'
        else:
            u = urlsplit(url)
            conn = (http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection)(u.netloc, timeout=10)
            try:
                conn.request('POST', (u.path or '/') + ('?' + u.query if u.query else ''), raw, headers)
                reply = conn.getresponse()
                code = reply.status
                body = reply.read(400).decode('utf-8', 'replace')
                if not 200 <= code < 300:
                    error = body[:200]
            except (OSError, http.client.HTTPException) as e:
                error = type(e).__name__ + ': ' + str(e)[:150]
            finally:
                conn.close()
        with self.lock, self.db:
            attempts = w['attempts'] + 1
            if code and 200 <= code < 300:
                self.db.execute("UPDATE webhooks SET attempts=?, status='delivered', last_code=?, last_error=NULL, delivered=? WHERE id=?",
                                (attempts, code, now(), ident))
            elif attempts >= MAX_ATTEMPTS:
                self.db.execute("UPDATE webhooks SET attempts=?, status='failed', last_code=?, last_error=? WHERE id=?",
                                (attempts, code, error, ident))
            else:
                self.db.execute("UPDATE webhooks SET attempts=?, status='retrying', last_code=?, last_error=?, due=? WHERE id=?",
                                (attempts, code, error, now() + RETRY_SECONDS[attempts - 1], ident))
            return dict(self.db.execute('SELECT * FROM webhooks WHERE id=?', (ident,)).fetchone())

    def worker(self):
        while not self.stop.is_set():
            self.wake.wait(1.0)
            self.wake.clear()
            with self.lock:
                due = [r['id'] for r in self.db.execute(
                    "SELECT w.id FROM webhooks w JOIN app_settings s ON s.app=w.app "
                    "WHERE w.status IN ('queued','retrying') AND w.due<=? AND s.hold=0 ORDER BY w.created LIMIT 20", (now(),))]
            for ident in due:
                try:
                    self.deliver(ident)
                except Exception:  # never let one bad delivery stop the worker
                    pass

    # ── payments ─────────────────────────────────────────────────────────────
    def _new_payment(self, app, rail, kind, ref, amount, email, status, data, code=None):
        pid = int(time.time() * 1000) % 10_000_000_000
        self.db.execute('INSERT INTO payments VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?)',
                        (ref, app, rail, kind, code, pid, amount, 'NGN', email, status, now(), packed(data)))
        return self.db.execute('SELECT * FROM payments WHERE ref=?', (ref,)).fetchone()

    def _paystack_tx(self, p, auth=None):
        data = json.loads(p['data'] or '{}')
        status = {'success': 'success', 'failed': 'failed', 'pending': 'abandoned', 'processing': 'ongoing'}.get(p['status'], p['status'])
        out = dict(id=p['id'], domain='test', status=status, reference=p['ref'], amount=p['amount'], currency=p['currency'],
                   gateway_response={'success': 'Successful', 'failed': data.get('reason', 'Declined')}.get(p['status'], 'The transaction was not completed'),
                   paid_at=iso(p['paid']) if p['paid'] else None, created_at=iso(p['created']), channel='card',
                   metadata=data.get('metadata') or {}, customer=dict(email=p['email']), simulation=True)
        code = auth or data.get('authorization_code')
        if code:
            a = self.db.execute('SELECT data FROM auths WHERE code=?', (code,)).fetchone()
            if a:
                out['authorization'] = json.loads(a['data'])
        return out

    def _succeed_card(self, p):
        """Mark a Paystack-rail payment paid, issue a reusable synthetic card authorization, queue charge.success."""
        data = json.loads(p['data'] or '{}')
        code = data.get('authorization_code')
        if not code:
            code = 'AUTH_' + secrets.token_hex(5)
            auth = dict(authorization_code=code, bin='408408', last4='4081', exp_month='12', exp_year='2030',
                        channel='card', card_type='visa', bank='NewWave Sim Bank', country_code='NG', brand='visa',
                        reusable=True, signature='SIG_' + secrets.token_hex(6), account_name=None)
            self.db.execute('INSERT INTO auths VALUES (?,?,?,?)', (code, p['app'], p['email'], packed(auth)))
            data['authorization_code'] = code
        self.db.execute("UPDATE payments SET status='success', paid=?, data=? WHERE ref=?", (now(), packed(data), p['ref']))
        p = self.db.execute('SELECT * FROM payments WHERE ref=?', (p['ref'],)).fetchone()
        self.queue_webhook(p['app'], p['ref'], 'charge.success', dict(event='charge.success', data=self._paystack_tx(p)))

    def checkout(self, code, action):
        with self.lock, self.db:
            p = self.db.execute('SELECT * FROM payments WHERE code=?', (code,)).fetchone()
            if not p:
                return None
            if p['status'] == 'pending':
                if action == 'pay':
                    self._succeed_card(p)
                elif action == 'decline':
                    data = dict(json.loads(p['data'] or '{}'), reason='Declined by the payer on the simulated checkout')
                    self.db.execute("UPDATE payments SET status='failed', data=? WHERE ref=?", (packed(data), p['ref']))
            return self.db.execute('SELECT * FROM payments WHERE code=?', (code,)).fetchone()

    def pay_virtual_account(self, ref, amount=None):
        """Console action: the synthetic customer transfers money into a NIP virtual account."""
        with self.lock, self.db:
            p = self.db.execute("SELECT * FROM payments WHERE ref=? AND rail='nibss' AND kind='virtual-account'", (ref,)).fetchone()
            if not p or p['status'] != 'pending':
                raise ValueError('only an open virtual account can be paid')
            paid = int(amount) if amount not in (None, '') else p['amount']
            self.db.execute("UPDATE payments SET status='success', paid=? WHERE ref=?", (now(), ref))
            data = json.loads(p['data'])
            self.queue_webhook(p['app'], ref, 'nip.paid', dict(json=dict(nipSessionId=data['sessionId'], status='paid', paidAt=iso(now()), amount=paid)))

    def expire_virtual_account(self, ref):
        with self.lock, self.db:
            p = self.db.execute("SELECT * FROM payments WHERE ref=? AND rail='nibss' AND kind='virtual-account'", (ref,)).fetchone()
            if not p or p['status'] != 'pending':
                raise ValueError('only an open virtual account can be expired')
            self.db.execute("UPDATE payments SET status='expired' WHERE ref=?", (ref,))
            data = json.loads(p['data'])
            self.queue_webhook(p['app'], ref, 'nip.expired', dict(json=dict(nipSessionId=data['sessionId'], status='expired')))

    # ── app API ──────────────────────────────────────────────────────────────
    def handle(self, app, rail, method, route, query, body, raw, headers):
        """Returns (status, json). Raises nothing for bad input: answers like the provider would."""
        cfg = self.apps.get(app)
        if not cfg or rail not in cfg:
            return 404, dict(status=False, message='Unknown connected app')
        mode, _ = self.setting(app)
        if rail == 'paystack':
            if headers.get('authorization', '') != 'Bearer ' + cfg['paystack'].get('secret_key', '\0'):
                return 401, dict(status=False, message='Invalid key')
        else:
            nib = cfg['nibss']
            if route in ('/nameenquiry', '/virtualaccounts'):
                expected = hmac.new(nib.get('secret_key', '').encode(), raw, hashlib.sha256).hexdigest()
                if not nib.get('secret_key') or not hmac.compare_digest(headers.get('x-nip-signature', ''), expected) \
                        or headers.get('institution_code', '') != nib.get('institution_code', ''):
                    return 401, dict(responseCode='96', message='Invalid signature or institution code')
            elif not (nib.get('nip_api_key') and hmac.compare_digest(headers.get('x-nip-key', ''), nib['nip_api_key'])):
                return 401, dict(error='Invalid NIP key')
        if mode == 'unavailable':
            return 503, dict(status=False, message='Provider unavailable (simulated outage)')
        if mode == 'rate-limit':
            return 429, dict(status=False, message='Too many requests (simulated)')
        if mode == 'slow':
            time.sleep(2.5)
        with self.lock, self.db:
            return getattr(self, '_' + rail)(app, cfg, mode, method, route, query, body)

    def _paystack(self, app, cfg, mode, method, route, query, body):
        if method == 'POST' and route == '/transaction/initialize':
            amount, email = body.get('amount'), str(body.get('email', '')).strip()
            try:
                amount = int(amount)
            except (TypeError, ValueError):
                return 400, dict(status=False, message='Invalid Amount Sent')
            if amount < 100 or '@' not in email:
                return 400, dict(status=False, message='Invalid Amount Sent' if amount < 100 else 'Invalid Email Address Passed')
            ref = str(body.get('reference') or 'T' + secrets.token_hex(7))
            if self.db.execute('SELECT 1 FROM payments WHERE ref=?', (ref,)).fetchone():
                return 400, dict(status=False, message='Duplicate Transaction Reference')
            code = secrets.token_hex(8)
            self._new_payment(app, 'paystack', 'checkout', ref, amount, email, 'pending',
                              dict(callback_url=body.get('callback_url') or cfg['paystack'].get('callback_url'),
                                   metadata=body.get('metadata') if isinstance(body.get('metadata'), dict) else {}), code)
            return 200, dict(status=True, message='Authorization URL created',
                             data=dict(authorization_url=f'{self.public_url}/pay/{code}', access_code=code, reference=ref))
        if method == 'GET' and route.startswith('/transaction/verify/'):
            ref = route[len('/transaction/verify/'):]
            p = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=? AND rail='paystack'", (ref, app)).fetchone()
            if not p:
                return 400, dict(status=False, message='Transaction reference not found')
            return 200, dict(status=True, message='Verification successful', data=self._paystack_tx(p))
        if method == 'POST' and route == '/transaction/charge_authorization':
            code, email = str(body.get('authorization_code', '')), str(body.get('email', '')).strip()
            a = self.db.execute('SELECT * FROM auths WHERE code=? AND app=?', (code, app)).fetchone()
            if not a:
                return 400, dict(status=False, message='Invalid authorization code')
            if a['email'].lower() != email.lower():
                return 400, dict(status=False, message='Authorization code does not belong to this customer')
            try:
                amount = int(body.get('amount'))
            except (TypeError, ValueError):
                return 400, dict(status=False, message='Invalid Amount Sent')
            ref = str(body.get('reference') or 'T' + secrets.token_hex(7))
            if self.db.execute('SELECT 1 FROM payments WHERE ref=?', (ref,)).fetchone():
                return 400, dict(status=False, message='Duplicate Transaction Reference')
            p = self._new_payment(app, 'paystack', 'recurring', ref, amount, email, 'pending', dict(authorization_code=code))
            if mode == 'decline':
                self.db.execute("UPDATE payments SET status='failed', data=? WHERE ref=?",
                                (packed(dict(authorization_code=code, reason='Insufficient Funds')), ref))
            elif mode == 'success':
                self._succeed_card(p)
            p = self.db.execute('SELECT * FROM payments WHERE ref=?', (ref,)).fetchone()
            return 200, dict(status=True, message='Charge attempted', data=self._paystack_tx(p, code))
        if method == 'GET' and route == '/bank':
            return 200, dict(status=True, message='Banks retrieved',
                             data=[dict(id=i + 1, name=n, slug=n.lower().replace(' ', '-'), code=c, longcode='', currency='NGN',
                                        country='Nigeria', type='nuban', active=True) for i, (c, n) in enumerate(BANKS)],
                             meta=dict(next=None, previous=None, perPage=len(BANKS)))
        if method == 'GET' and route == '/bank/resolve':
            acct, bank = query.get('account_number', ''), query.get('bank_code', '')
            if not (acct.isdigit() and len(acct) == 10) or bank not in BANK_NAMES or acct.startswith('000') or mode == 'decline':
                return 422, dict(status=False, message='Could not resolve account name. Check parameters or try again.')
            return 200, dict(status=True, message='Account number resolved',
                             data=dict(account_number=acct, account_name=synthetic_name(acct), bank_id=1))
        return 404, dict(status=False, message='Endpoint not available in the simulation')

    def _nibss(self, app, cfg, mode, method, route, query, body):
        if method == 'POST' and route == '/nameenquiry':
            acct = str(body.get('destinationAccountNum', ''))
            if not (acct.isdigit() and len(acct) == 10) or acct.startswith('000') or mode == 'decline':
                return 200, dict(responseCode='07', message='Invalid account')
            return 200, dict(responseCode='00', accountName=synthetic_name(acct),
                             bankVerificationNumber='222' + str(int(hashlib.sha256(acct.encode()).hexdigest(), 16))[:8],
                             kycLevel='3', sessionID='NE' + secrets.token_hex(10))
        if method == 'POST' and route in ('/virtualaccounts', '/nip/virtual-account'):
            if mode == 'decline':
                return 200 if route == '/virtualaccounts' else 422, dict(responseCode='57', error='Virtual account issuance refused (simulated)')
            amount = int(body.get('amountKobo', body.get('amountExpected', 0)) or 0)
            ref = str(body.get('reference') or 'VA' + secrets.token_hex(6))
            if self.db.execute('SELECT 1 FROM payments WHERE ref=?', (ref,)).fetchone():
                return 409, dict(responseCode='26', error='Duplicate reference')
            minutes = int(body.get('expiresInMinutes', body.get('expiryMinutes', 30)) or 30)
            account = '99' + str(secrets.randbelow(10 ** 8)).zfill(8)
            session = 'NIP' + secrets.token_hex(10)
            expires = now() + minutes * 60
            self._new_payment(app, 'nibss', 'virtual-account', ref, amount, None, 'pending',
                              dict(accountNumber=account, sessionId=session, expiresAt=iso(expires),
                                   accountName=body.get('customerName') or body.get('accountName') or 'Customer'))
            if route == '/virtualaccounts':
                return 200, dict(responseCode='00', accountNumber=account, reference=ref)
            return 200, dict(accountNumber=account, bankCode=SIM_BANK[0], bankName=SIM_BANK[1], sessionId=session, expiresAt=iso(expires))
        if method == 'GET' and route.startswith('/nip/session-status/'):
            sid = route.rsplit('/', 1)[1]
            for p in self.db.execute("SELECT * FROM payments WHERE app=? AND kind='virtual-account'", (app,)):
                if json.loads(p['data']).get('sessionId') == sid:
                    return 200, dict(status={'success': 'paid', 'pending': 'pending'}.get(p['status'], p['status']),
                                     paidAt=iso(p['paid']) if p['paid'] else None)
            return 404, dict(error='Unknown session')
        return 404, dict(error='Endpoint not available in the simulation')

    # ── console ──────────────────────────────────────────────────────────────
    def state(self):
        with self.lock:
            rows = lambda q, *a: [dict(r) for r in self.db.execute(q, a)]
            apps = []
            for name, cfg in self.apps.items():
                mode, hold = self.setting(name)
                apps.append(dict(id=name, label=cfg.get('label', name), market=cfg.get('market', 'NG'),
                                 rails=[r for r in ('paystack', 'nibss') if r in cfg], mode=mode, hold=hold,
                                 webhook=bool((cfg.get('paystack') or cfg.get('nibss') or {}).get('webhook_url'))))
            payments = rows('SELECT ref, app, rail, kind, amount, currency, status, created, paid, data FROM payments ORDER BY created DESC LIMIT 100')
            for p in payments:
                d = json.loads(p.pop('data') or '{}')
                p['account'] = d.get('accountNumber')
                p['reason'] = d.get('reason')
            return dict(mode='simulation', modes=MODES, apps=apps, payments=payments,
                        webhooks=rows('SELECT id, app, ref, event, attempts, status, due, last_code, last_error, created, delivered FROM webhooks ORDER BY created DESC LIMIT 100'),
                        activity=rows('SELECT at, app, rail, call, status, ms, outcome FROM activity ORDER BY id DESC LIMIT 100'))

    def action(self, body):
        a = body.get('action')
        if a == 'mode':
            if body.get('app') not in self.apps or body.get('mode') not in MODES:
                raise ValueError('unknown app or mode')
            with self.lock, self.db:
                self.db.execute('UPDATE app_settings SET mode=? WHERE app=?', (body['mode'], body['app']))
        elif a == 'hold':
            if body.get('app') not in self.apps:
                raise ValueError('unknown app')
            with self.lock, self.db:
                self.db.execute('UPDATE app_settings SET hold=? WHERE app=?', (int(bool(body.get('hold'))), body['app']))
            self.wake.set()
        elif a == 'send':
            return self.deliver(str(body.get('id')), force=True)
        elif a == 'pay':
            self.pay_virtual_account(str(body.get('ref')), body.get('amount'))
        elif a == 'expire':
            self.expire_virtual_account(str(body.get('ref')))
        else:
            raise ValueError('unknown action')
        return dict(ok=True)


# ── HTTP ─────────────────────────────────────────────────────────────────────
PAGE_CSS = """*{box-sizing:border-box}body{margin:0;font:16px/1.45 system-ui,sans-serif;background:#0f2a2e;color:#10272b;display:grid;place-items:center;min-height:100vh}
.card{background:#fff;border-radius:14px;padding:28px;width:min(420px,92vw);box-shadow:0 10px 40px #0005}
.sim{display:inline-block;background:#ffd84d;color:#10272b;font-weight:700;font-size:12px;padding:3px 8px;border-radius:6px;letter-spacing:.04em}
h1{font-size:30px;margin:14px 0 2px}.muted{color:#55686b;font-size:14px}.row{display:flex;gap:10px;margin-top:22px}
button,a.btn{flex:1;font:inherit;font-weight:600;padding:12px;border-radius:9px;border:0;cursor:pointer;text-align:center;text-decoration:none}
.pay{background:#0e8f7e;color:#fff}.no{background:#eef2f2;color:#10272b}.card dl{display:grid;grid-template-columns:auto 1fr;gap:4px 14px;margin:18px 0 0;font-size:14px}
dt{color:#55686b}dd{margin:0;text-align:right}"""


def checkout_page(connect, p, done=False):
    cfg = connect.apps.get(p['app'], {})
    label = html.escape(cfg.get('label', p['app']))
    email = p['email'] or ''
    local, _, domain = email.partition('@')
    masked = html.escape(local[:2] + '•••@' + domain if domain else email)
    data = json.loads(p['data'] or '{}')
    back = data.get('callback_url') or ''
    if back.startswith(('https://', 'http://')):
        back = back + ('&' if '?' in back else '?') + 'trxref=' + p['ref'] + '&reference=' + p['ref']
    else:
        back = ''
    head = f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Pay {label} | Simulation</title><style>{PAGE_CSS}</style>"
    if done and back and p['status'] in ('success', 'failed'):
        head += f"<meta http-equiv=refresh content='2;url={html.escape(back)}'>"
    body = f"<div class=card><span class=sim>SIMULATION · NO REAL MONEY</span><p class=muted style='margin:16px 0 0'>Paying {label}</p><h1>{naira(p['amount'])}</h1>"
    body += f"<dl><dt>Customer</dt><dd>{masked}</dd><dt>Reference</dt><dd>{html.escape(p['ref'])}</dd><dt>Card</dt><dd>Test Visa •••• 4081</dd></dl>"
    if p['status'] == 'pending':
        body += ("<form method=post class=row><button class=pay name=action value=pay>Pay now</button>"
                 "<button class=no name=action value=decline>Decline</button></form>"
                 "<p class=muted style='margin-top:16px'>This page is the NewWave Integration Hub standing in for a card checkout. Choose what the customer does.</p>")
    else:
        word = {'success': 'Payment approved', 'failed': 'Payment declined'}.get(p['status'], 'Payment ' + p['status'])
        body += f"<h2 style='margin:22px 0 4px'>{word}</h2>"
        if back:
            body += f"<p class=muted>Returning you to {label}…</p><div class=row><a class='btn pay' href='{html.escape(back)}'>Return to {label}</a></div>"
    return (head + '</head><body>' + body + '</div></body></html>').encode()


class ConnectHandler(BaseHTTPRequestHandler):
    server_version = 'NewWaveHub'
    sys_version = ''

    def log_message(self, *args):
        pass

    def send(self, status, data, mime='application/json'):
        raw = packed(data).encode() if mime == 'application/json' else data
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Simulation', 'NewWave')
        if mime == 'text/html':
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def process(self):
        self.connection.settimeout(15)
        connect = self.server.connect
        try:
            u = urlsplit(self.path)
            n = int(self.headers.get('Content-Length', '0'))
            if not 0 <= n <= 262144:
                return self.send(413, dict(status=False, message='payload too large'))
            raw = self.rfile.read(n)
            parts = u.path.split('/')
            if u.path == '/healthz':
                return self.send(200, dict(ok=True, simulation=True))
            if len(parts) == 3 and parts[1] == 'pay' and parts[2]:
                if self.command == 'POST':
                    form = dict(parse_qsl(raw.decode()))
                    p = connect.checkout(parts[2], form.get('action'))
                else:
                    with connect.lock:
                        p = connect.db.execute('SELECT * FROM payments WHERE code=?', (parts[2],)).fetchone()
                if not p:
                    return self.send(404, b'<!doctype html><p>Unknown or expired simulated checkout.', 'text/html')
                return self.send(200, checkout_page(connect, p, self.command == 'POST'), 'text/html')
            if len(parts) >= 5 and parts[1] == 'apps':
                app, rail = parts[2], parts[3]
                route = '/' + '/'.join(parts[4:])
                headers = {k.lower(): v for k, v in self.headers.items()}
                try:
                    body = json.loads(raw) if raw else {}
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self.send(400, dict(status=False, message='Invalid JSON body'))
                started = time.monotonic()
                status, data = connect.handle(app, rail, self.command, route, dict(parse_qsl(u.query)), body, raw, headers)
                call = self.command + ' ' + ('/transaction/verify/…' if route.startswith('/transaction/verify/') else
                                             '/nip/session-status/…' if route.startswith('/nip/session-status/') else route)
                ok = 200 <= status < 300 and data.get('status') is not False and data.get('responseCode', '00') == '00'
                connect.log(app, rail, call, status, started, 'ok' if ok else 'refused')
                return self.send(status, data)
            return self.send(404, dict(status=False, message='Unknown route'))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception:
            return self.send(500, dict(status=False, message='Simulation failed'))

    do_GET = do_POST = process


def load(path, data_dir=None):
    config = json.loads(Path(path).read_text())
    filename = str(Path(data_dir) / 'connect.sqlite') if data_dir else ':memory:'
    return Connect(config, filename)


def serve(connect, host='0.0.0.0', port=8090):
    httpd = ThreadingHTTPServer((host, port), ConnectHandler)
    httpd.connect = connect
    threading.Thread(target=httpd.serve_forever, daemon=True, name='connect-http').start()
    threading.Thread(target=connect.worker, daemon=True, name='connect-webhooks').start()
    return httpd
