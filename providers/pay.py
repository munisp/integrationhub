"""PayGate consumer-facing wire fixtures. Never dispatch messages or callbacks."""
import hashlib
import json
from urllib.parse import urlsplit

BASIC = 'Basic c2ltOnNpbQ=='
BEARER = 'Bearer sim'
STK = '/mpesa/stkpush/v1/processrequest'
B2C = '/mpesa/b2c/v3/paymentrequest'
PI = '/v1/payment_intents'
ID = '/v2/api/identity/ng/'
OAUTH = '/oauth/v1/generate?grant_type=client_credentials'


def example(name, path, body, source, auth=None):
    return dict(name=name, path=path, method='POST' if body else 'GET', body=body,
                source=source, headers={'authorization': auth} if auth else {})


CATALOG = {
    'mpesa': example('Safaricom M-Pesa', STK, dict(
        BusinessShortCode='174379', Password='sim', Timestamp='20261215000000',
        TransactionType='CustomerPayBillOnline', Amount=10, PartyA='254000000000',
        PartyB='174379', PhoneNumber='254000000000', CallBackURL='https://sim.invalid/result',
        AccountReference='SIM-X', TransactionDesc='Synthetic'),
        'python-services/mpesa-connector/main.py', BEARER),
    'stripe': example('Stripe PaymentIntents', PI, {
        'amount': '25000', 'currency': 'ngn', 'payment_method_types[]': 'card',
        'metadata[reference]': 'SIM-X', 'metadata[merchantId]': '17'},
        'server/routers/hostedCheckout.ts', BEARER),
    'vtpass': example('VTpass', '/api/pay', dict(request_id='202612150000SIM',
        serviceID='mtn', billersCode='00000000000', amount=100, phone='00000000000',
        variation_code='mtn'), 'server/vtpass.ts', BASIC),
    'termii': example('Termii', '/api/sms/send', {'to':'00000000000', 'from':'PayGate',
        'sms':'Synthetic', 'type':'plain', 'api_key':'sim', 'channel':'generic'},
        'server/routers/wave122.ts'),
    'youverify': dict(example('Youverify', ID+'bvn', dict(id='00000000000',
        isSubjectConsent=True), 'server/wave68Router.ts'), headers={'token':'sim'}),
    'fx': example('Open ExchangeRate-API', '/v6/latest/USD', {}, 'server/marketDataRouter.ts')
}
BAD = (400, {'error':'missing or invalid synthetic fields'})
AUTH = (401, {'error':'use simulator credentials'})
MISS = (404, {'error':'unknown simulator resource'})


def positive(x):
    return type(x) in (int, str) and x != 0 and str(x).isascii() and str(x).isdigit() and 0 < len(str(x)) < 14 and int(x)>0


def handle(provider, method, path, body, headers, scenario, ref, state):
    if scenario not in ('success','decline','pending') or not isinstance(body,dict):
        return BAD
    route = urlsplit(path).path
    ok, wait = scenario == 'success', scenario == 'pending'
    auth = headers.get('authorization')
    if provider == 'mpesa' and method == 'GET' and path == OAUTH:
        return (200, dict(access_token='sim', expires_in='3599')) if auth == BASIC else AUTH
    if provider in ('stripe','mpesa') and auth != BEARER:
        return AUTH
    if provider == 'vtpass' and auth != BASIC:
        return AUTH
    if provider == 'youverify' and headers.get('token') != 'sim':
        return AUTH
    if provider == 'stripe' and method == 'GET' and route.startswith(PI+'/pi_'):
        item = state.get(route[len(PI)+1:])
        return (200,item) if item else MISS
    if provider == 'fx' and method == 'GET' and route in ('/v6/latest/USD','/v6/latest/NGN'):
        if not ok:
            return (429 if wait else 503), dict(result='error')
        cur = route[-3:]
        raw = dict(USD=1,NGN=1500,EUR=.9,GBP=.8,KES=130,GHS=15,STN=22.05)
        return 200, dict(result='success',base_code=cur,rates={k:v/raw[cur] for k,v in raw.items()})
    if method != 'POST':
        return MISS
    if provider == 'stripe' and route == PI:
        currency = body.get('currency')
        if not positive(body.get('amount')) or not isinstance(currency,str) or len(currency)!=3 or not currency.isalpha():
            return BAD
        key = headers.get('idempotency-key')
        digest = lambda obj: hashlib.sha256(json.dumps(obj,sort_keys=True).encode()).hexdigest()
        index = 'key_'+digest(key)
        if key and index in state:
            fingerprint, uid = state[index]
            return (200,state[uid]) if fingerprint == digest(body) else (409,dict(error='idempotency conflict'))
        uid = 'pi_'+ref
        status = 'succeeded' if ok else 'processing' if wait else 'requires_payment_method'
        item = dict(id=uid, object='payment_intent', livemode=False, amount=int(body['amount']),
                    currency=currency.lower(), client_secret=uid+'_secret_sim', status=status)
        if not ok and not wait:
            item['last_payment_error'] = {'code':'card_declined'}
        state[uid] = item
        if key:
            state[index] = digest(body), uid
        if wait:
            return 200,item
        return 200,item,dict(id='evt_'+ref, type='payment_intent.'+('succeeded' if ok else 'payment_failed'),
                             livemode=False, data={'object':item})
    if provider == 'mpesa' and route in (STK,B2C):
        fields = CATALOG['mpesa']['body'] if route == STK else ('InitiatorName','SecurityCredential','CommandID',
                    'PartyA','PartyB','Remarks','QueueTimeOutURL','ResultURL')
        if not positive(body.get('Amount')) or not all(body.get(k) for k in fields):
            return BAD
        ack = dict(ResponseCode='0', ResponseDescription='Accepted for processing')
        if route == STK:
            if body['PartyA'] != body['PhoneNumber'] or body['PartyB'] != body['BusinessShortCode']:
                return BAD
            ids = dict(CheckoutRequestID='ws_CO_'+ref,MerchantRequestID='mr_'+ref)
            ack.update(ids,CustomerMessage='Synthetic request accepted')
            result = dict(ids,ResultCode=0 if ok else 1032,ResultDesc='Success' if ok else 'Cancelled')
            if ok:
                result['CallbackMetadata'] = {'Item':[dict(Name=k,Value=v) for k,v in
                    [('Amount',body['Amount']),('MpesaReceiptNumber',ref),('TransactionDate',20261215000000),
                     ('PhoneNumber',254000000000)]]}
            callback = {'Body':{'stkCallback':result}}
        else:
            ids = dict(ConversationID='conv_'+ref,OriginatorConversationID='orig_'+ref)
            ack.update(ids)
            callback = {'Result':dict(ids,ResultType=0, ResultCode=0 if ok else 1,
                 ResultDesc='Success' if ok else 'Declined',TransactionID=ref)}
        return (200,ack) if wait else (200,ack,callback)
    if provider == 'vtpass' and route in ('/api/pay','/api/merchant-verify'):
        if not body.get('billersCode') or not body.get('serviceID'):
            return BAD
        if route == '/api/merchant-verify':
            return 200,dict(code='000' if ok else '014', content={'Customer_Name':'SIM USER'} if ok else {})
        if not positive(body.get('amount')) or not body.get('request_id'):
            return BAD
        status = 'delivered' if ok else 'pending' if wait else 'failed'
        return 200,dict(code='000' if ok else '099' if wait else '016',response_description=status,
                        content={'transactions': dict(status=status,transactionId=ref)})
    if provider == 'termii' and route == '/api/sms/send':
        if body.get('api_key') != 'sim':
            return AUTH
        if not all(body.get(k) for k in CATALOG['termii']['body']):
            return BAD
        return (200,dict(message_id=ref, code='ok')) if ok else (429 if wait else 422,dict(code=scenario))
    if provider == 'youverify' and route in (ID+'bvn',ID+'nin'):
        if not body.get('id') or body.get('isSubjectConsent') is not True:
            return 400,dict(success=False,message='Identity and consent required')
        return (202 if wait else 200),dict(success=ok,data=dict(requestId=ref,status=scenario))
    return MISS
