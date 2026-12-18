"""Connected apps: lets real dev applications use the Hub as their payment and bank provider.

SIMULATION ONLY. No real money, cards, bank accounts or identities. Every name, account number,
card and BVN returned here is synthetic.

Two kinds of traffic:
  * App traffic on its own listener (--connect-port), reached only inside the cluster:
      /apps/<app>/paystack/...   Paystack-shaped API (initialize, verify, charge_authorization, bank, bank/resolve)
      /apps/<app>/nibss/...      NIBSS NIP-shaped API (name enquiry, virtual accounts, session status)
      /apps/<app>/flutterwave/...  Flutterwave v3-shaped API (hosted payments, verify, banks, account resolve, transfers)
      /apps/<app>/stripe/...     Stripe-shaped API (checkout sessions, session lookup, refunds); form-encoded like Stripe
      /apps/<app>/sepa/...       Portuguese bank (SIBS) SEPA API: Verification of Payee, SEPA Instant credit transfers
      /apps/<app>/mbway/...      MB WAY transfers to a Portuguese mobile number
    NIBSS additionally offers /fundstransfer and /tsq (NIP funds transfer and transaction status query).
    Test patterns (documented on /systems): an account or phone ending 0000 does not exist / does not match;
    an IBAN ending 1111 is a close match in Verification of Payee.
    Each app authenticates with its own key from the config file, exactly as it would with the real provider.
  * Public checkout pages /pay/<code>, where the payer presses Pay or Decline.

Results go back to each app as signed webhooks (Paystack: x-paystack-signature HMAC-SHA512;
Paygate NIP: x-nip-signature shared secret; Flutterwave: verif-hash shared secret), retried with back-off and shown on the console page /connect.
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
# Flutterwave's NG codes differ from Paystack's for the fintechs.
FLW_BANKS = [(c, n) for c, n in BANKS if c not in ("50211", "999992", "999991", "50515")] + \
    [("090267", "Kuda Microfinance Bank"), ("100004", "OPay"), ("100033", "PalmPay"), ("090405", "Moniepoint Microfinance Bank")]
FLW_BANK_NAMES = dict(FLW_BANKS)
TRANSFER_SECONDS = 5  # a payout in "Approve" mode settles this long after it is queued


IBAN_LENGTHS = {'PT': 25, 'ES': 24, 'FR': 27, 'DE': 22, 'IT': 27, 'NL': 18, 'BE': 16, 'IE': 22, 'LU': 20, 'AT': 20}


def iban_ok(iban):
    """ISO 13616 check: country length where known, then mod-97 == 1."""
    s = (iban or '').replace(' ', '').upper()
    if not (15 <= len(s) <= 34 and s[:2].isalpha() and s[2:4].isdigit() and s[4:].isalnum()):
        return None
    if IBAN_LENGTHS.get(s[:2], len(s)) != len(s):
        return None
    digits = ''.join(str(int(ch, 36)) for ch in s[4:] + s[:4])
    return s if int(digits) % 97 == 1 else None


def test_tail(iban):
    """Digits a Hub test pattern looks at: for Portugal the end of the 11-digit account number, just before the two
    NIB check digits (real PT IBANs always start PT50, so their last two digits are never free); elsewhere the IBAN's end."""
    return iban[-6:-2] if iban.startswith('PT') else iban[-4:]


def mask(account):
    return account[:4] + '…' + account[-4:] if account and len(account) > 8 else account


def rail_of(event):
    if event.startswith('nip.'):
        return 'nibss'
    if event in ('charge.completed', 'transfer.completed'):
        return 'flutterwave'
    return 'stripe' if event.startswith('checkout.session.') else 'paystack'


SYMBOLS = {'NGN': '₦', 'EUR': '€', 'USD': '$', 'GBP': '£', 'GHS': 'GH₵', 'KES': 'KSh '}


def money(minor, currency='NGN'):
    return '{}{:,.2f}'.format(SYMBOLS.get((currency or 'NGN').upper(), (currency or '').upper() + ' '), int(minor) / 100)


def major(kobo):
    return round(int(kobo) / 100, 2)


def now():
    return time.time()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def packed(x):
    return json.dumps(x, separators=(',', ':'), ensure_ascii=False)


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
        if not (self.apps.get(app, {}).get(rail_of(event)) or {}).get('webhook_url'):
            return None  # this app confirms by polling (verify) instead of webhooks
        ident = 'wh_' + secrets.token_hex(8)
        self.db.execute("INSERT INTO webhooks VALUES (?,?,?,?,?,0,'queued',?,NULL,NULL,?,NULL)",
                        (ident, app, ref, event, packed(payload), now(), now()))
        self.wake.set()
        return ident

    def _target(self, app, event):
        cfg = self.apps.get(app, {})
        if rail_of(event) == 'nibss':
            nib = cfg.get('nibss', {})
            return nib.get('webhook_url'), {'x-nip-signature': nib.get('webhook_secret', '')}, None
        if rail_of(event) == 'flutterwave':
            fw = cfg.get('flutterwave', {})
            return fw.get('webhook_url'), {'verif-hash': fw.get('webhook_hash', '')}, None
        if rail_of(event) == 'stripe':
            return (cfg.get('stripe') or {}).get('webhook_url'), {}, None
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
        if rail_of(w['event']) == 'stripe':
            # Stripe signs "{t}.{body}" and receivers reject stale timestamps, so every attempt is signed afresh.
            t = str(int(now()))
            secret = (self.apps.get(w['app'], {}).get('stripe') or {}).get('webhook_secret', '')
            headers['Stripe-Signature'] = f"t={t},v1=" + hmac.new(secret.encode(), f'{t}.'.encode() + raw, hashlib.sha256).hexdigest()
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
            try:
                self.settle_due_transfers()
            except Exception:
                pass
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
    def _new_payment(self, app, rail, kind, ref, amount, email, status, data, code=None, currency='NGN'):
        pid = int(time.time() * 1000) % 10_000_000_000
        self.db.execute('INSERT INTO payments VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?)',
                        (ref, app, rail, kind, code, pid, amount, currency, email, status, now(), packed(data)))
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
                if p['rail'] == 'stripe':
                    data = json.loads(p['data'] or '{}')
                    if action == 'pay':
                        data['payment_intent'] = 'pi_sim_' + secrets.token_hex(10)
                        self.db.execute("UPDATE payments SET status='success', paid=?, data=? WHERE ref=?", (now(), packed(data), p['ref']))
                        p = self.db.execute('SELECT * FROM payments WHERE ref=?', (p['ref'],)).fetchone()
                        self.queue_webhook(p['app'], p['ref'], 'checkout.session.completed',
                                           dict(id='evt_sim_' + secrets.token_hex(10), object='event', api_version='2024-06-20',
                                                created=int(now()), livemode=False, type='checkout.session.completed',
                                                data=dict(object=self._stripe_session(p))))
                    elif action == 'decline':
                        data['reason'] = 'Card declined by the payer on the simulated checkout'
                        self.db.execute("UPDATE payments SET status='failed', data=? WHERE ref=?", (packed(data), p['ref']))
                elif action == 'pay' and p['rail'] == 'flutterwave':
                    self.db.execute("UPDATE payments SET status='success', paid=? WHERE ref=?", (now(), p['ref']))
                    p = self.db.execute('SELECT * FROM payments WHERE ref=?', (p['ref'],)).fetchone()
                    self.queue_webhook(p['app'], p['ref'], 'charge.completed',
                                       {'event': 'charge.completed', 'event.type': 'CARD_TRANSACTION', 'data': self._flw_tx(p)})
                elif action == 'pay':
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
        elif rail == 'flutterwave':
            if headers.get('authorization', '') != 'Bearer ' + cfg['flutterwave'].get('secret_key', '\0'):
                return 401, dict(status='error', message='Invalid authorization key', data=None)
        elif rail in ('sepa', 'mbway'):
            if headers.get('authorization', '') != 'Bearer ' + cfg[rail].get('secret_key', '\0'):
                return 401, dict(error='unauthorized', message='Invalid API key')
        elif rail == 'stripe':
            if headers.get('authorization', '') != 'Bearer ' + cfg['stripe'].get('secret_key', '\0'):
                return 401, dict(error=dict(type='invalid_request_error', message='Invalid API Key provided.'))
            body = dict(body, _idem=headers.get('idempotency-key', ''))
        else:
            nib = cfg['nibss']
            if route in ('/nameenquiry', '/virtualaccounts', '/fundstransfer', '/tsq'):
                expected = hmac.new(nib.get('secret_key', '').encode(), raw, hashlib.sha256).hexdigest()
                if not nib.get('secret_key') or not hmac.compare_digest(headers.get('x-nip-signature', ''), expected) \
                        or headers.get('institution_code', '') != nib.get('institution_code', ''):
                    return 401, dict(responseCode='96', message='Invalid signature or institution code')
            elif not (nib.get('nip_api_key') and hmac.compare_digest(headers.get('x-nip-key', ''), nib['nip_api_key'])):
                return 401, dict(error='Invalid NIP key')
        if mode == 'unavailable':
            if rail in ('sepa', 'mbway'):
                return 503, dict(error='service_unavailable', message='Provider unavailable (simulated outage)')
            if rail == 'stripe':
                return 503, dict(error=dict(type='api_error', message='Provider unavailable (simulated outage)'))
            return 503, dict(status='error' if rail == 'flutterwave' else False, message='Provider unavailable (simulated outage)')
        if mode == 'rate-limit':
            return 429, dict(status=False, message='Too many requests (simulated)')
        if mode == 'slow':
            time.sleep(2.5)
        if rail == 'flutterwave' and route.startswith('/v3/'):
            route = route[3:]  # clients that put Flutterwave's version in the path, not the base URL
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
                                   metadata=body.get('metadata') if isinstance(body.get('metadata'), dict) else {}), code,
                              currency=str(body.get('currency') or 'NGN').upper())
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
        if method == 'POST' and route == '/refund':
            p = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=? AND rail='paystack'", (str(body.get('transaction', '')), app)).fetchone()
            if not p or p['status'] != 'success':
                return 400, dict(status=False, message='Transaction has not been completed, so it cannot be refunded' if p else 'Transaction not found')
            amount = int(body.get('amount') or p['amount'])
            if not 0 < amount <= p['amount']:
                return 400, dict(status=False, message='Refund amount cannot be greater than transaction amount')
            self.db.execute("UPDATE payments SET status='refunded' WHERE ref=?", (p['ref'],))
            return 200, dict(status=True, message='Refund has been queued for processing',
                             data=dict(transaction=dict(reference=p['ref'], amount=p['amount']), amount=amount, currency=p['currency'],
                                       status='processed', refunded_at=iso(now())))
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
        if method == 'POST' and route == '/fundstransfer':
            ref = str(body.get('paymentReference') or '')
            acct, bank = str(body.get('destinationAccountNum', '')), str(body.get('destinationBankCode', ''))
            try:
                amount = int(body.get('amountKobo'))
            except (TypeError, ValueError):
                return 200, dict(responseCode='13', message='Invalid amount')
            if not ref or amount <= 0:
                return 200, dict(responseCode='12', message='Invalid transaction: paymentReference and amountKobo are required')
            old = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=?", (ref, app)).fetchone()
            if old:  # NIP payment references are unique; a repeat returns the first outcome
                d = json.loads(old['data'])
                return 200, dict(responseCode={'success': '00', 'processing': '09'}.get(old['status'], d.get('code', '96')), sessionID=d['sessionID'],
                                 paymentReference=ref, duplicate=True)
            session = '999058' + time.strftime('%y%m%d%H%M%S') + str(secrets.randbelow(10 ** 12)).zfill(12)
            if not (acct.isdigit() and len(acct) == 10) or acct.startswith('000'):
                code, status = '07', 'failed'
            elif mode == 'decline':
                code, status = '51', 'failed'
            elif mode == 'pending':
                code, status = '09', 'processing'
            else:
                code, status = '00', 'success'
            self._new_payment(app, 'nibss', 'nip-transfer', ref, amount, None, status,
                              dict(sessionID=session, account_number=acct, bank_code=bank, code=code, settle_at=now() + TRANSFER_SECONDS,
                                   full_name=body.get('beneficiaryAccountName'), narration=body.get('narration', ''),
                                   reason={'07': 'Invalid account', '51': 'Insufficient funds (simulated)'}.get(code)))
            if status == 'success':
                self.db.execute('UPDATE payments SET paid=? WHERE ref=?', (now(), ref))
            return 200, dict(responseCode=code, sessionID=session, paymentReference=ref,
                             message={'00': 'Approved or completed successfully', '09': 'Request processing in progress',
                                      '07': 'Invalid account', '51': 'Insufficient funds'}[code])
        if method == 'POST' and route == '/tsq':
            sid = str(body.get('sessionID', ''))
            for p in self.db.execute("SELECT * FROM payments WHERE app=? AND kind='nip-transfer'", (app,)):
                d = json.loads(p['data'])
                if d.get('sessionID') == sid:
                    return 200, dict(responseCode={'success': '00', 'processing': '09'}.get(p['status'], d.get('code', '96')), sessionID=sid,
                                     paymentReference=p['ref'])
            return 200, dict(responseCode='25', message='Unable to locate record')
        if method == 'GET' and route.startswith('/nip/session-status/'):
            sid = route.rsplit('/', 1)[1]
            for p in self.db.execute("SELECT * FROM payments WHERE app=? AND kind='virtual-account'", (app,)):
                if json.loads(p['data']).get('sessionId') == sid:
                    return 200, dict(status={'success': 'paid', 'pending': 'pending'}.get(p['status'], p['status']),
                                     paidAt=iso(p['paid']) if p['paid'] else None)
            return 404, dict(error='Unknown session')
        return 404, dict(error='Endpoint not available in the simulation')

    def _flw_tx(self, p):
        data = json.loads(p['data'] or '{}')
        status = {'success': 'successful', 'failed': 'failed'}.get(p['status'], 'pending')
        return dict(id=p['id'], tx_ref=p['ref'], flw_ref='NWSIM-' + p['ref'][-12:], device_fingerprint='N/A',
                    amount=major(p['amount']), currency=p['currency'], charged_amount=major(p['amount']), app_fee=0,
                    merchant_fee=0, processor_response={'successful': 'Approved', 'failed': data.get('reason', 'Declined')}.get(status, 'Pending'),
                    auth_model='NOAUTH', ip='0.0.0.0', narration='NewWave Integration Hub (simulation)', status=status,
                    payment_type='card', created_at=iso(p['created']), account_id=0,
                    card=dict(first_6digits='553188', last_4digits='2950', issuer='NEWWAVE SIM BANK', country='NG', type='MASTERCARD', expiry='09/32'),
                    meta=data.get('meta') or None, customer=dict(id=p['id'] % 100000, name=data.get('name') or 'Customer',
                                                                 phone_number=data.get('phone') or None, email=p['email']),
                    simulation=True)

    def _flw_transfer(self, p):
        data = json.loads(p['data'] or '{}')
        status = {'success': 'SUCCESSFUL', 'failed': 'FAILED', 'processing': 'PENDING'}.get(p['status'], 'NEW')
        return dict(id=p['id'], account_number=data.get('account_number'), bank_code=data.get('bank_code'),
                    full_name=data.get('full_name'), created_at=iso(p['created']), currency=p['currency'], debit_currency=p['currency'],
                    amount=major(p['amount']), fee=10.75, status=status, reference=p['ref'], meta=None,
                    narration=data.get('narration', ''), complete_message=data.get('complete_message', ''),
                    requires_approval=0, is_approved=1, bank_name=FLW_BANK_NAMES.get(data.get('bank_code'), 'Bank'), simulation=True)

    def _finish_transfer(self, p, ok, message=None):
        data = dict(json.loads(p['data'] or '{}'))
        data['complete_message'] = message or ('Transaction was successful' if ok else 'DISBURSE FAILED: Beneficiary account is invalid (simulated)')
        self.db.execute('UPDATE payments SET status=?, paid=?, data=? WHERE ref=?',
                        ('success' if ok else 'failed', now() if ok else None, packed(data), p['ref']))
        p = self.db.execute('SELECT * FROM payments WHERE ref=?', (p['ref'],)).fetchone()
        self.queue_webhook(p['app'], p['ref'], 'transfer.completed',
                           {'event': 'transfer.completed', 'event.type': 'Transfer', 'data': self._flw_transfer(p)})

    def settle_due_transfers(self):
        with self.lock, self.db:
            for p in self.db.execute("SELECT * FROM payments WHERE kind IN ('transfer','sct-inst','nip-transfer') AND status='processing'").fetchall():
                d = json.loads(p['data'] or '{}')
                if d.get('settle_at', 0) > now():
                    continue
                if p['kind'] == 'transfer':
                    self._finish_transfer(p, d.get('outcome') != 'fail')
                else:  # SEPA Instant and NIP are final within seconds: the in-process one completes
                    self.db.execute("UPDATE payments SET status='success', paid=? WHERE ref=?", (now(), p['ref']))

    def finish_transfer(self, ref, ok):
        """Console action: settle a payout that the provider left pending."""
        with self.lock, self.db:
            p = self.db.execute("SELECT * FROM payments WHERE ref=? AND kind='transfer'", (ref,)).fetchone()
            if not p or p['status'] not in ('pending', 'processing'):
                raise ValueError('only an unfinished payout can be completed or failed')
            self._finish_transfer(p, ok)

    def _flutterwave(self, app, cfg, mode, method, route, query, body):
        err = lambda code, message: (code, dict(status='error', message=message, data=None))
        if method == 'POST' and route == '/payments':
            ref = str(body.get('tx_ref') or '')
            try:
                amount = round(float(body.get('amount')) * 100)
            except (TypeError, ValueError):
                return err(400, 'amount is required')
            customer = body.get('customer') if isinstance(body.get('customer'), dict) else {}
            if not ref or amount <= 0:
                return err(400, 'tx_ref is required' if not ref else 'Invalid amount')
            if self.db.execute('SELECT 1 FROM payments WHERE ref=?', (ref,)).fetchone():
                return err(400, 'Duplicate tx_ref, please use a unique tx_ref')
            code = secrets.token_hex(8)
            self._new_payment(app, 'flutterwave', 'checkout', ref, amount, customer.get('email'), 'pending',
                              dict(callback_url=body.get('redirect_url'), meta=body.get('meta') if isinstance(body.get('meta'), dict) else None,
                                   name=customer.get('name'), phone=customer.get('phonenumber')), code)
            return 200, dict(status='success', message='Hosted Link', data=dict(link=f'{self.public_url}/pay/{code}'))
        if method == 'GET' and (route == '/transactions/verify_by_reference' or (route.startswith('/transactions/') and route.endswith('/verify'))):
            if route == '/transactions/verify_by_reference':
                p = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=? AND rail='flutterwave' AND kind='checkout'", (query.get('tx_ref', ''), app)).fetchone()
            else:
                tid = route.split('/')[2]
                p = self.db.execute("SELECT * FROM payments WHERE id=? AND app=? AND rail='flutterwave' AND kind='checkout'",
                                    (int(tid) if tid.isdigit() else -1, app)).fetchone()
            if not p:
                return err(400, 'No transaction was found for this id')
            return 200, dict(status='success', message='Transaction fetched successfully', data=self._flw_tx(p))
        if method == 'POST' and route.startswith('/transactions/') and route.endswith('/refund'):
            tid = route.split('/')[2]
            p = self.db.execute("SELECT * FROM payments WHERE id=? AND app=? AND rail='flutterwave' AND kind='checkout'",
                                (int(tid) if tid.isdigit() else -1, app)).fetchone()
            if not p:
                return err(404, 'No transaction was found for this id')
            if p['status'] != 'success':
                return err(400, 'Transaction already refunded' if p['status'] == 'refunded' else 'Only a successful transaction can be refunded')
            try:
                amount = round(float(body['amount']) * 100) if body.get('amount') not in (None, '') else p['amount']
            except (TypeError, ValueError):
                return err(400, 'Invalid amount')
            if not 0 < amount <= p['amount']:
                return err(400, 'Refund amount cannot be more than the transaction amount')
            self.db.execute("UPDATE payments SET status='refunded' WHERE ref=?", (p['ref'],))
            return 200, dict(status='success', message='Transaction refund initiated',
                             data=dict(id=p['id'] + 1, account_id=0, tx_id=p['id'], tx_ref=p['ref'], flw_ref='NWSIM-' + p['ref'][-12:], wallet_id=0,
                                       amount_refunded=major(amount), status='completed', destination='payment_source',
                                       meta=None, created_at=iso(now()), simulation=True))
        if method == 'GET' and route.startswith('/banks/'):
            return 200, dict(status='success', message='Banks fetched successfully',
                             data=[dict(id=i + 1, code=c, name=n) for i, (c, n) in enumerate(FLW_BANKS)])
        if method == 'POST' and route == '/accounts/resolve':
            acct, bank = str(body.get('account_number', '')), str(body.get('account_bank', ''))
            if not (acct.isdigit() and len(acct) == 10) or bank not in FLW_BANK_NAMES or acct.startswith('000') or mode == 'decline':
                return err(400, 'Sorry, that account number is invalid, please check and try again')
            return 200, dict(status='success', message='Account details fetched', data=dict(account_number=acct, account_name=synthetic_name(acct)))
        if method == 'POST' and route == '/transfers':
            ref = str(body.get('reference') or 'NWT' + secrets.token_hex(6))
            acct, bank = str(body.get('account_number', '')), str(body.get('account_bank', ''))
            try:
                amount = round(float(body.get('amount')) * 100)
            except (TypeError, ValueError):
                return err(400, 'amount is required')
            if amount <= 0 or not acct or not bank:
                return err(400, 'account_bank, account_number and amount are required')
            if self.db.execute('SELECT 1 FROM payments WHERE ref=?', (ref,)).fetchone():
                return err(400, 'Duplicate reference')
            status = 'pending' if mode == 'pending' else 'processing'
            self._new_payment(app, 'flutterwave', 'transfer', ref, amount, None, status,
                              dict(account_number=acct, bank_code=bank, narration=body.get('narration', ''),
                                   full_name=body.get('beneficiary_name') or synthetic_name(acct) if acct.isdigit() else 'Beneficiary',
                                   settle_at=now() + TRANSFER_SECONDS, outcome='fail' if mode == 'decline' else 'ok'))
            p = self.db.execute('SELECT * FROM payments WHERE ref=?', (ref,)).fetchone()
            out = self._flw_transfer(p)
            out['status'] = 'NEW'
            self.wake.set()
            return 200, dict(status='success', message='Transfer Queued Successfully', data=out)
        if method == 'GET' and route == '/transfers':
            rows = self.db.execute("SELECT * FROM payments WHERE app=? AND kind='transfer' AND ref=?", (app, query.get('reference', ''))).fetchall()
            return 200, dict(status='success', message='Transfers fetched', data=[self._flw_transfer(p) for p in rows],
                             meta=dict(page_info=dict(total=len(rows), current_page=1, total_pages=1)))
        return err(404, 'Endpoint not available in the simulation')

    def _stripe_session(self, p):
        d = json.loads(p['data'] or '{}')
        paid = p['status'] in ('success', 'refunded')
        return dict(id=p['ref'], object='checkout.session', mode='payment', livemode=False, amount_total=p['amount'],
                    amount_subtotal=p['amount'], currency=(p['currency'] or 'eur').lower(), customer_email=p['email'],
                    metadata=d.get('metadata') or {}, payment_intent=d.get('payment_intent'),
                    payment_status='paid' if paid else 'unpaid', status='complete' if paid else ('expired' if p['status'] == 'expired' else 'open'),
                    success_url=d.get('success_url'), cancel_url=d.get('cancel_url'), created=int(p['created']),
                    url=None if paid else f"{self.public_url}/pay/{p['code']}", simulation=True)

    def _stripe_objects(self, app):
        """PaymentIntent, Charge and BalanceTransaction for every paid Stripe-format checkout, newest first. Every object
        says livemode False and simulation True: these are never real money. Fees are 0 (the Hub does not invent fees)."""
        out = {'payment_intents': [], 'charges': [], 'balance_transactions': []}
        rows = self.db.execute("SELECT * FROM payments WHERE app=? AND rail='stripe' AND kind='checkout' AND status IN ('success','refunded') "
                               "ORDER BY paid DESC, created DESC", (app,)).fetchall()
        for p in rows:
            d = json.loads(p['data'] or '{}')
            pi = d.get('payment_intent') or ''
            suffix = pi[len('pi_sim_'):] if pi.startswith('pi_sim_') else secrets.token_hex(10)
            ch, txn, cur, t = 'ch_sim_' + suffix, 'txn_sim_' + suffix, (p['currency'] or 'usd').lower(), int(p['paid'] or p['created'])
            meta = d.get('pi_metadata') or {}
            common = dict(livemode=False, simulation=True, created=t, currency=cur)
            out['payment_intents'].append(dict(common, id=pi, object='payment_intent', amount=p['amount'], amount_received=p['amount'],
                                               status='succeeded', latest_charge=ch, metadata=meta))
            out['charges'].append(dict(common, id=ch, object='charge', amount=p['amount'], amount_captured=p['amount'],
                                       amount_refunded=p['amount'] if p['status'] == 'refunded' else 0, refunded=p['status'] == 'refunded',
                                       paid=True, status='succeeded', payment_intent=pi, balance_transaction=txn, metadata=meta))
            out['balance_transactions'].append(dict(common, id=txn, object='balance_transaction', amount=p['amount'], fee=0, net=p['amount'],
                                                    status='available', type='charge', source=ch, reporting_category='charge'))
        return out

    def _stripe(self, app, cfg, mode, method, route, query, body):
        err = lambda code, message, kind='invalid_request_error': (code, dict(error=dict(type=kind, message=message)))
        if method == 'POST' and route == '/v1/checkout/sessions':
            idem = body.pop('_idem', '')
            if idem:
                for p in self.db.execute("SELECT * FROM payments WHERE app=? AND rail='stripe' AND kind='checkout'", (app,)):
                    if json.loads(p['data'] or '{}').get('idem') == idem:
                        return 200, self._stripe_session(p)  # replay, as Stripe does for a repeated Idempotency-Key
            try:
                amount = int(body.get('line_items[0][price_data][unit_amount]')) * int(body.get('line_items[0][quantity]', 1))
            except (TypeError, ValueError):
                return err(400, 'Missing required param: line_items[0][price_data][unit_amount].')
            currency = str(body.get('line_items[0][price_data][currency]', '')).upper()
            if amount <= 0 or not currency:
                return err(400, 'Invalid amount or currency.')
            if not body.get('success_url'):
                return err(400, 'Missing required param: success_url.')
            metadata = {k[len('metadata['):-1]: v for k, v in body.items() if k.startswith('metadata[') and k.endswith(']')}
            pi_meta = {k[len('payment_intent_data[metadata]['):-1]: v for k, v in body.items()
                       if k.startswith('payment_intent_data[metadata][') and k.endswith(']')}
            ref, code = 'cs_test_sim_' + secrets.token_hex(12), secrets.token_hex(8)
            self._new_payment(app, 'stripe', 'checkout', ref, amount, body.get('customer_email'), 'pending',
                              dict(success_url=body.get('success_url'), cancel_url=body.get('cancel_url'), metadata=metadata,
                                   idem=idem, name=body.get('line_items[0][price_data][product_data][name]'), pi_metadata=pi_meta,
                                   client_reference_id=body.get('client_reference_id')), code)
            self.db.execute('UPDATE payments SET currency=? WHERE ref=?', (currency, ref))
            return 200, self._stripe_session(self.db.execute('SELECT * FROM payments WHERE ref=?', (ref,)).fetchone())
        if method == 'GET' and route.startswith('/v1/checkout/sessions/'):
            p = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=? AND rail='stripe'", (route.rsplit('/', 1)[1], app)).fetchone()
            return (200, self._stripe_session(p)) if p else err(404, 'No such checkout.session', 'invalid_request_error')
        if method == 'POST' and route == '/v1/refunds':
            pi = str(body.get('payment_intent', ''))
            p = next((p for p in self.db.execute("SELECT * FROM payments WHERE app=? AND rail='stripe'", (app,))
                      if pi and json.loads(p['data'] or '{}').get('payment_intent') == pi), None)
            if not p:
                return err(404, f"No such payment_intent: '{pi}'")
            if p['status'] != 'success':
                return err(400, 'Charge has already been refunded.' if p['status'] == 'refunded' else 'This PaymentIntent has not succeeded.')
            amount = int(body.get('amount') or p['amount'])
            self.db.execute("UPDATE payments SET status='refunded' WHERE ref=?", (p['ref'],))
            return 200, dict(id='re_sim_' + secrets.token_hex(10), object='refund', amount=amount, currency=p['currency'].lower(),
                             payment_intent=pi, status='succeeded', created=int(now()), simulation=True)
        if method == 'GET' and route == '/v1/account':
            return 200, dict(id='acct_sim_' + hashlib.sha256(app.encode()).hexdigest()[:16], object='account', livemode=False, simulation=True,
                             business_profile=dict(name=cfg.get('label', app)), charges_enabled=True, payouts_enabled=True,
                             country={'PT': 'PT', 'US': 'US', 'NG': 'NG'}.get(cfg.get('market', 'US'), 'US'),
                             default_currency={'PT': 'eur', 'NG': 'ngn'}.get(cfg.get('market'), 'usd'))
        if method == 'GET' and route in ('/v1/payment_intents', '/v1/charges', '/v1/balance_transactions'):
            items = self._stripe_objects(app)[route[4:]]  # newest first, as Stripe lists
            ids = [x['id'] for x in items]
            try:
                limit = max(1, min(100, int(query.get('limit', 10))))
            except ValueError:
                limit = 10
            before, after = query.get('ending_before'), query.get('starting_after')
            if before:  # the page immediately NEWER than `before`, still newest first
                newer = items[:ids.index(before)] if before in ids else []
                return 200, dict(object='list', url=route, has_more=len(newer) > limit, data=newer[-limit:])
            if after:
                items = items[ids.index(after) + 1:] if after in ids else []
            return 200, dict(object='list', url=route, has_more=len(items) > limit, data=items[:limit])
        if method == 'POST' and route == '/v1/tax/calculations':
            # Tax is the app's own business: never invent a rate. Concierge falls back to the tenant's VAT setting.
            return err(400, 'Stripe Tax is not simulated by the NewWave Integration Hub.')
        return err(404, 'Unrecognized request URL. This endpoint is not available in the simulation.')

    def _sct(self, p):
        d = json.loads(p['data'] or '{}')
        status = {'success': 'ACSC', 'processing': 'ACSP', 'failed': 'RJCT'}.get(p['status'], 'ACSP')
        return dict(end_to_end_id=p['ref'], transaction_id=d.get('tx_id'), scheme='SCT_INST', status=status,
                    reason_code=d.get('reason_code') if status == 'RJCT' else None, reason=d.get('reason') if status == 'RJCT' else None,
                    amount=p['amount'], currency=p['currency'], creditor=dict(name=d.get('full_name'), iban=d.get('iban')),
                    remittance_information=d.get('narration'), accepted_at=iso(p['created']),
                    settled_at=iso(p['paid']) if p['paid'] else None, simulation=True)

    def _sepa(self, app, cfg, mode, method, route, query, body):
        err = lambda code, kind, message: (code, dict(error=kind, message=message))
        if method == 'POST' and route == '/verification-of-payee':
            iban, name = iban_ok(body.get('iban')), ' '.join(str(body.get('name', '')).split())
            if not iban:
                return err(400, 'invalid_iban', 'IBAN failed the ISO 13616 check')
            if not name:
                return err(400, 'invalid_request', 'name is required')
            if test_tail(iban) == '0000':
                return 200, dict(result='NMTC', message='The name does not match the account holder.', simulation=True)
            if test_tail(iban) == '1111':
                parts = name.split()
                close = (parts[0][0] + '. ' + ' '.join(parts[1:])) if len(parts) > 1 else name.upper()
                return 200, dict(result='CMTC', matched_name=close, message=f'Close match: the account holder is {close}.', simulation=True)
            return 200, dict(result='MTCH', message='The name matches the account holder.', simulation=True)
        if method == 'POST' and route == '/instant-credit-transfers':
            e2e = str(body.get('end_to_end_id') or '')
            creditor = body.get('creditor') if isinstance(body.get('creditor'), dict) else {}
            iban = iban_ok(creditor.get('iban'))
            try:
                amount = int(body.get('amount'))
            except (TypeError, ValueError):
                return err(400, 'invalid_request', 'amount must be an integer number of cents')
            if not e2e or len(e2e) > 35:
                return err(400, 'invalid_request', 'end_to_end_id is required (max 35 characters)')
            if str(body.get('currency', 'EUR')).upper() != 'EUR':
                return err(422, 'invalid_currency', 'SEPA Instant settles in euro only')
            if not iban:
                return err(400, 'invalid_iban', 'creditor.iban failed the ISO 13616 check')
            if amount <= 0:
                return err(400, 'invalid_request', 'amount must be positive')
            old = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=?", (e2e, app)).fetchone()
            if old:
                d = json.loads(old['data'])
                if d.get('iban') != iban or old['amount'] != amount:
                    return err(409, 'duplicate_end_to_end_id', 'end_to_end_id already used for a different transfer')
                return 200, self._sct(old)  # repeat: same answer, no second transfer
            status, code, reason = 'success', None, None
            if test_tail(iban) == '0000':
                status, code, reason = 'failed', 'AC04', 'Closed account number'
            elif mode == 'decline':
                status, code, reason = 'failed', 'AM04', 'Insufficient funds'
            elif mode == 'pending':
                status = 'processing'
            self._new_payment(app, 'sepa', 'sct-inst', e2e, amount, None, status,
                              dict(iban=iban, full_name=creditor.get('name'), narration=body.get('remittance_information', ''),
                                   tx_id='SIM' + secrets.token_hex(8).upper(), reason_code=code, reason=reason,
                                   settle_at=now() + TRANSFER_SECONDS, account_number=mask(iban)), currency='EUR')
            if status == 'success':
                self.db.execute('UPDATE payments SET paid=? WHERE ref=?', (now(), e2e))
            self.wake.set()
            return 201, self._sct(self.db.execute('SELECT * FROM payments WHERE ref=?', (e2e,)).fetchone())
        if method == 'GET' and route.startswith('/instant-credit-transfers/'):
            p = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=? AND kind='sct-inst'", (route.rsplit('/', 1)[1], app)).fetchone()
            return (200, self._sct(p)) if p else err(404, 'not_found', 'No such transfer')
        return err(404, 'not_found', 'Endpoint not available in the simulation')

    def _mbway_out(self, p):
        d = json.loads(p['data'] or '{}')
        return dict(reference=p['ref'], transaction_id=d.get('tx_id'), status={'success': 'SUCCESS', 'failed': 'REJECTED'}.get(p['status'], 'PENDING'),
                    reason=d.get('reason') if p['status'] == 'failed' else None, phone=d.get('phone'), amount=p['amount'], currency='EUR',
                    created_at=iso(p['created']), completed_at=iso(p['paid']) if p['paid'] else None, simulation=True)

    def _mbway(self, app, cfg, mode, method, route, query, body):
        err = lambda code, kind, message: (code, dict(error=kind, message=message))
        if method == 'POST' and route == '/transfers':
            ref = str(body.get('reference') or '')
            phone = ''.join(ch for ch in str(body.get('phone', '')) if ch.isdigit() or ch == '+')
            if phone.startswith('00351'):
                phone = '+' + phone[2:]
            if not phone.startswith('+'):
                phone = '+351' + phone
            try:
                amount = int(body.get('amount'))
            except (TypeError, ValueError):
                return err(400, 'invalid_request', 'amount must be an integer number of cents')
            if not ref or amount <= 0:
                return err(400, 'invalid_request', 'reference and a positive amount are required')
            if not (phone.startswith('+3519') and len(phone) == 13 and phone[5] in '1236'):
                return err(400, 'invalid_phone', 'MB WAY needs a Portuguese mobile number (+351 9x xxx xxxx)')
            old = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=?", (ref, app)).fetchone()
            if old:
                return 200, self._mbway_out(old)
            status, reason = 'success', None
            if phone.endswith('0000'):
                status, reason = 'failed', 'This phone number is not registered with MB WAY'
            elif mode == 'decline':
                status, reason = 'failed', "Refused by the payer's bank (simulated)"
            self._new_payment(app, 'mbway', 'mbway-transfer', ref, amount, None, status,
                              dict(phone=phone[:7] + '…' + phone[-3:], tx_id='MBW' + secrets.token_hex(6).upper(), reason=reason,
                                   full_name=body.get('name'), account_number=phone[:7] + '…' + phone[-3:]), currency='EUR')
            if status == 'success':
                self.db.execute('UPDATE payments SET paid=? WHERE ref=?', (now(), ref))
            return 201, self._mbway_out(self.db.execute('SELECT * FROM payments WHERE ref=?', (ref,)).fetchone())
        if method == 'GET' and route.startswith('/transfers/'):
            p = self.db.execute("SELECT * FROM payments WHERE ref=? AND app=? AND kind='mbway-transfer'", (route.rsplit('/', 1)[1], app)).fetchone()
            return (200, self._mbway_out(p)) if p else err(404, 'not_found', 'No such transfer')
        return err(404, 'not_found', 'Endpoint not available in the simulation')

    # ── console ──────────────────────────────────────────────────────────────
    def state(self):
        with self.lock:
            rows = lambda q, *a: [dict(r) for r in self.db.execute(q, a)]
            apps = []
            for name, cfg in self.apps.items():
                mode, hold = self.setting(name)
                apps.append(dict(id=name, label=cfg.get('label', name), market=cfg.get('market', 'NG'),
                                 rails=[r for r in ('paystack', 'nibss', 'flutterwave', 'stripe', 'sepa', 'mbway') if r in cfg], mode=mode, hold=hold,
                                 webhook=any((cfg.get(r) or {}).get('webhook_url') for r in ('paystack', 'nibss', 'flutterwave', 'stripe'))))
            payments = rows('SELECT ref, app, rail, kind, amount, currency, status, created, paid, data FROM payments ORDER BY created DESC LIMIT 100')
            for p in payments:
                d = json.loads(p.pop('data') or '{}')
                p['account'] = d.get('accountNumber') or d.get('account_number')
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
        elif a in ('complete-transfer', 'fail-transfer'):
            self.finish_transfer(str(body.get('ref')), a == 'complete-transfer')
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
    card = {'flutterwave': 'Test Mastercard •••• 2950', 'stripe': 'Test Visa •••• 4242'}.get(p['rail'], 'Test Visa •••• 4081')
    local, _, domain = email.partition('@')
    masked = html.escape(local[:2] + '•••@' + domain if domain else email)
    data = json.loads(p['data'] or '{}')
    back = data.get('callback_url') or ''
    if p['rail'] == 'stripe':
        target = data.get('success_url') if p['status'] == 'success' else data.get('cancel_url')
        back = (target or '').replace('{CHECKOUT_SESSION_ID}', p['ref']) if (target or '').startswith(('https://', 'http://')) else ''
    elif back.startswith(('https://', 'http://')) and p['rail'] == 'flutterwave':
        back = back + ('&' if '?' in back else '?') + 'status=' + ('successful' if p['status'] == 'success' else 'cancelled') \
            + '&tx_ref=' + p['ref'] + '&transaction_id=' + str(p['id'])
    elif back.startswith(('https://', 'http://')):
        back = back + ('&' if '?' in back else '?') + 'trxref=' + p['ref'] + '&reference=' + p['ref']
    else:
        back = ''
    head = f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Pay {label} | Simulation</title><style>{PAGE_CSS}</style>"
    if done and back and p['status'] in ('success', 'failed'):
        head += f"<meta http-equiv=refresh content='2;url={html.escape(back)}'>"
    body = f"<div class=card><span class=sim>SIMULATION · NO REAL MONEY</span><p class=muted style='margin:16px 0 0'>Paying {label}</p><h1>{money(p['amount'], p['currency'])}</h1>"
    body += f"<dl><dt>Customer</dt><dd>{masked}</dd><dt>Reference</dt><dd>{html.escape(p['ref'])}</dd><dt>Card</dt><dd>{card}</dd></dl>"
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
                    if self.headers.get_content_type() == 'application/x-www-form-urlencoded':
                        body = dict(parse_qsl(raw.decode(), keep_blank_values=True, max_num_fields=400))  # Stripe style
                    else:
                        body = json.loads(raw) if raw else {}
                    if not isinstance(body, dict):
                        raise ValueError
                except (ValueError, UnicodeError):
                    return self.send(400, dict(status=False, message='Invalid request body'))
                started = time.monotonic()
                status, data = connect.handle(app, rail, self.command, route, dict(parse_qsl(u.query)), body, raw, headers)
                call = self.command + ' ' + ('/transaction/verify/…' if route.startswith('/transaction/verify/') else
                                             '/transactions/…/verify' if route.startswith('/transactions/') and route.endswith('/verify') else
                                             '/v1/checkout/sessions/…' if route.startswith('/v1/checkout/sessions/') else
                                             '/instant-credit-transfers/…' if route.startswith('/instant-credit-transfers/') else
                                             '/transfers/…' if route.startswith('/transfers/') and rail == 'mbway' else
                                             '/nip/session-status/…' if route.startswith('/nip/session-status/') else route)
                ok = 200 <= status < 300 and data.get('status') not in (False, 'error', 'RJCT', 'REJECTED') and data.get('responseCode', '00') == '00' \
                    and 'error' not in data and data.get('result', 'MTCH') == 'MTCH'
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
