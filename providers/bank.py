"""Synthetic CoreBanking adapter contracts only. No provider connections."""
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

NIP = 'services/nibss-nip-engine-go/main.go'
RAILS = 'services/payment-rails-connectors/main.go'
MOJA = 'infra-optimization/mojaloop/mojaloop-adapter/main.go'
TRANSFER = dict(sourceAccount='0000000001', destinationAccount='0000000002',
                destinationBankCode='999', amountKobo=125000,
                narration='Synthetic settlement', channelCode='03')
CATALOG = {
    'nip': dict(name='NIBSS NIP · funds transfer', path='/v1/nip/funds-transfer',
                method='POST', body=TRANSFER, source=NIP),
    'rails': dict(name='Payment rails · NIP submission', path='/v1/rails/nip/submit',
                  method='POST', body=TRANSFER.copy(), source=RAILS),
    'mojaloop': dict(name='Mojaloop · transfer adapter', path='/v1/mojaloop/transfer',
                    method='POST', source=MOJA,
                    body=dict(transferId='sim-001',payerFsp='sim-a',payeeFsp='sim-b',
                              amountKobo=125000,currency='NGN',idempotencyKey='sim-key-001'))
}
CODES = {'success': ('00','Approved','successful'),
         'decline': ('05','Do not honor','failed'),
         'pending': ('09','Request processing in progress','processing')}
RAIL_LIST = [('NIP','NIBSS',2800,99.98),('NEFT','CBN',18000,99.95),
             ('RTGS','CBN',5000,99.99),('SWIFT','SWIFT-GPI',14400000,99.9),
             ('SEPA','EBA-CLEARING',3600000,99.92)]


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def handle(provider, method, path, body, headers, scenario, ref, state):
    url = urlsplit(path)
    route = url.path
    scope = fingerprint(headers.get('x-sim-tenant',''))
    records = state.setdefault(scope,{})
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    code, msg, status = CODES[scenario]
    if provider=='rails' and method=='GET' and route=='/v1/rails/status':
        availability = {'success':'operational','decline':'down','pending':'degraded'}[scenario]
        return 200, dict(rails=[dict(name=n,provider=p,status=availability,latencyMs=t,uptimePct=u)
                                for n,p,t,u in RAIL_LIST])
    if provider=='nip' and method=='GET':
        if route=='/v1/nip/tsq':
            sid = parse_qs(url.query).get('sessionId',[''])[0]
            txn = records.get(sid)
            if not txn:
                return 404, dict(error='Transaction not found',responseCode='25')
            if txn['status']=='processing' and scenario!='pending':
                txn.update(status=status,responseCode=code,responseMessage=msg,completedAt=now)
            return 200, dict(originalTransaction=txn.copy(), tsqStatus='found')
        if route=='/v1/nip/settlements':
            done = [t for t in records.values() if t['type']=='fundsTransfer' and t['status']=='successful']
            total = sum(t['amountKobo'] for t in done)
            batch = dict(id='sim-batch',settlementDate=now[:10],totalCreditsKobo=0,totalDebitsKobo=total,
                         netPositionKobo=-total,transactionCount=len(done),status='pending',
                         reconciledMatches=len(done),exceptions=0)
            return 200, dict(settlements=[batch] if done else [],total=int(bool(done)))
    enquiry = provider=='nip' and route=='/v1/nip/name-enquiry'
    if provider not in CATALOG or (not enquiry and route!=CATALOG[provider]['path']):
        return 404, dict(error='Unknown banking adapter route')
    if method!='POST':
        return 405, dict(error='POST required')
    if not isinstance(body,dict):
        return 400, dict(error='JSON object required')
    amount = body.get('amountKobo')
    if not enquiry and (type(amount) is not int or not 0<amount<2**63):
        return 400, dict(error='Invalid Amount',responseCode='13')
    if provider=='mojaloop':
        required = ('payerFsp','payeeFsp','transferId','idempotencyKey')
        if (body.get('currency')!='NGN' or body.get('payerFsp')==body.get('payeeFsp')
            or not all(isinstance(body.get(k),str) and re.fullmatch('[A-Za-z0-9._-]{1,100}',body[k]) for k in required)):
            return 400, dict(error='Expected distinct synthetic FSPs, NGN, transfer ID and idempotency key')
        keys = [fingerprint([k,body[k]]) for k in required[2:]]
        digest = fingerprint(body)
        ack = dict(status='accepted',transferId=body['transferId'])
        for key in keys:
            if key in records:
                if records[key]!=digest:
                    return 409, dict(error='Conflicting transfer')
                return 202, ack
        records.update(dict.fromkeys(keys,digest))
        if scenario=='pending':
            return 202, ack
        return 202, ack, dict(transferId=body['transferId'],transferState='COMMITTED' if scenario=='success' else 'ABORTED')
    sid = '000000'+str(int(fingerprint(ref)[:16],16)).zfill(20)
    if provider=='rails':
        return 202, dict(rail='NIP',sessionCode='999999'+sid[-14:],status='processing'), dict(sessionCode='999999'+sid[-14:],status=status,responseCode=code)
    fields = ['accountNumber'] if enquiry else ['sourceAccount','destinationAccount']
    if not all(isinstance(body.get(k),str) and re.fullmatch('[0-9]{10}',body[k]) for k in fields):
        return 400, dict(error='Invalid Account',responseCode='07')
    if not all(isinstance(body.get(k),str) and body[k].isdigit() and len(body[k])<=8 for k in ('destinationBankCode','channelCode')):
        return 400, dict(error='Format error',responseCode='30')
    txn = dict(id=ref,sessionId=sid,type='nameEnquiry' if enquiry else 'fundsTransfer',
               destinationAccount=body[fields[-1]],destinationBankCode=body['destinationBankCode'],
               sourceAccount='' if enquiry else body['sourceAccount'],sourceBank='SIM',sourceBankCode='000',
               beneficiaryName='SYNTHETIC' if enquiry and scenario=='success' else '',
               amountKobo=0 if enquiry else amount,channelCode=body['channelCode'],mti='0200',
               responseCode=code,responseMessage=msg,status=status,createdAt=now)
    if scenario!='pending':
        txn['completedAt']=now
    records[sid]=txn
    return 200, txn.copy()
