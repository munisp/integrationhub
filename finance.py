"""Original NewWave local model. One atomic event stream per simulated market."""
import json, re, secrets
from collections import defaultdict
from market import REGISTRY

FAULTS=['success','decline','timeout-credit','timeout-fail','lost-reply','unknown',
        'duplicate-event','missing-statement','amount-mismatch']
class Refusal(Exception):
    def __init__(self,message,status=422):
        super().__init__(message)
        self.status=status

def require(test,reason,code=422):
    if not test: raise Refusal(reason,code)

def positive(n,limit=10**11):
    require(type(n) is int and 0<n<=limit,'Positive integer outside allowed range')
    return n

class Twin:
    def __init__(self,code,data=None):
        self.m=REGISTRY[code]
        if data is not None:
            self.s=data
            require((data['market'],data['currency'],data['digits'])==(code,self.m['currency'],self.m['digits']),'Incompatible saved market',409)
            return
        banks=list(self.m['providers'].get('bank',{}).values()) if code=='ST' else []
        banks=banks or ['Demo Bank A','Demo Bank B','Demo Bank C']
        self.s=dict(market=code,currency=self.m['currency'],digits=self.m['digits'],clock=0,
                    rail='NewWave local switch · '+code,mode='simulation',banks={},accounts={},transfers={},
                    journal=[],settlements=[],grants={},switch={},statement={},events=[],amendments=[])
        unit=self.m['amount']
        for i,name in enumerate(banks):
            b=chr(65+i)
            self.s['banks'][b]=dict(id=b,name=name,online=True)
            self.post('OPEN-'+b,b,'reserves','capital',5*unit,'funding')
            self.account(b,['Demo Buyer','Demo Supplier','Demo Insurer','Demo Retailer','Demo Agent'][i],10*unit)

    def post(self,ref,bank,debit,credit,amount,kind):
        positive(amount,2**53-1)
        require(debit!=credit,'Identical posting sides')
        self.s['journal'].append(dict(ref=ref,bank=bank,debit=debit,credit=credit,amount=amount,kind=kind))

    def books(self):
        totals=defaultdict(int)
        held=defaultdict(int)
        for j in self.s['journal']:
            totals[j['bank'],j['debit']]+=j['amount']
            totals[j['bank'],j['credit']]-=j['amount']
        for t in self.s['transfers'].values():
            if t['status']=='pending': held[t['source']]+=t['amount']
        for b,v in self.s['banks'].items():
            v.update(reserves=totals[b,'reserves'],position=totals[b,'clearing'])
            require(0<=v['reserves']<2**53,'Reserve bounds exceeded',409)
        for k,a in self.s['accounts'].items():
            balance=-totals[a['bank'],k]
            a.update(balance=balance,held=held[k],available=balance-held[k])
            require(0<=a['available']<=balance<2**53,'Account bounds exceeded',409)
        require(sum(v['position'] for v in self.s['banks'].values())==0,'Unbalanced clearing',409)

    def account(self,bank,name,amount):
        require(bank in self.s['banks'] and isinstance(name,str) and re.fullmatch(r'[\w .-]{1,40}',name) and name.strip(),'Use a synthetic label and existing bank')
        key=bank+str(1+sum(a['bank']==bank for a in self.s['accounts'].values()))
        self.s['accounts'][key]=dict(id=key,bank=bank,name=name)
        self.post('OPEN-'+key,bank,'cash',key,positive(amount),'deposit')
        return dict(id=key)

    def record(self,t,outcome):
        ref=t['ref']
        if ref in self.s['switch']:return
        self.s['switch'][ref]=outcome
        if outcome=='credited' and t['fault']!='missing-statement':
            self.s['statement'][ref]=t['amount']+int(t['fault']=='amount-mismatch')

    def apply(self,t):
        ref=t['ref']
        if t['status']!='pending' or ref not in self.s['switch']:return
        t['status']=self.s['switch'][ref]
        if t['status']=='credited':
            self.post(ref,t['source'][0],t['source'],'clearing',t['amount'],'send')
            self.post(ref,t['target'][0],'clearing',t['target'],t['amount'],'receive')
        self.s['events'].append(dict(ref=ref,status=t['status'],deliveries=2 if t['fault']=='duplicate-event' else 1))

    def transfer(self,ref,source,target,amount,fault='success',gross=False):
        require(type(gross) is bool and (not gross or fault=='success'),'Gross settlement requires the success scenario')
        require(isinstance(ref,str) and re.fullmatch('DEMO-[a-zA-Z0-9-]{1,32}',ref),'Use a DEMO- reference')
        positive(amount)
        require(fault in FAULTS,'Unsupported fault')
        orders=self.s['transfers']
        if ref in orders:
            t=orders[ref]
            require(t.get('gross',False)==gross and (source,target,amount,fault)==(t['source'],t['target'],t['amount'],t['fault']),'Reference conflict',409)
            return dict(ref=ref,outcome=t['status'],replayed=True)
        accounts=self.s['accounts']
        require(source in accounts and target in accounts and source[0]!=target[0],'Select accounts at different banks')
        require(all(self.s['banks'][k[0]]['online'] for k in (source,target)),'Bank offline',409)
        require(accounts[source]['available']>=amount,'Insufficient funds',409)
        t=orders[ref]=dict(ref=ref,gross=gross,source=source,target=target,amount=amount,fault=fault,
                           status='pending',settled=False,due=self.s['clock']+2)
        if fault not in ('timeout-credit','timeout-fail','unknown'):
            self.record(t,'failed' if fault=='decline' else 'credited')
            if fault!='lost-reply': self.apply(t)
            if fault=='duplicate-event': self.apply(t)
        if gross:
            self.books()
            self.settle(ref)
        return dict(ref=ref,outcome='unknown' if fault=='lost-reply' else t['status'],replayed=False)

    def recover(self):
        changed=[]
        for t in self.s['transfers'].values():
            if t['status']!='pending' or t['due']>self.s['clock']:continue
            if not all(self.s['banks'][a[0]]['online'] for a in (t['source'],t['target'])):continue
            if t['fault'] in ('timeout-credit','timeout-fail'):
                self.record(t,'credited' if t['fault']=='timeout-credit' else 'failed')
            self.apply(t)
            if t['status']!='pending':changed.append(t['ref'])
        return dict(recovered=changed)

    def tick(self,minutes):
        end=self.s['clock']+positive(minutes,525600)
        window=self.s.get('window')
        if window and self.s['clock']<window<=end:
            self.s['clock']=window
            self.recover()
            self.books()
            self.s['window']=None
            # Only execute after preflight, so a blocked window never posts partially.
            if self.reconcile()['status']!='clean':status='blocked by reconciliation'
            elif any(b['reserves']+b['position']<0 for b in self.s['banks'].values()):status='blocked by liquidity'
            elif not any(t['status']=='credited' and not t['settled'] for t in self.s['transfers'].values()):status='no eligible transfers'
            else:status=self.settle()['id']
            self.s['last_window']=dict(minute=window,status=status)
        self.s['clock']=end
        return self.recover()

    def schedule(self,minutes):
        self.s['window']=self.s['clock']+positive(minutes,1440)
        return dict(minute=self.s['window'])

    def compare(self,rows,currency):
        require(currency==self.s['currency'] and isinstance(rows,list) and len(rows)<=2000,'Invalid statement or currency')
        supplied={}
        for r in rows:
            require(type(r) is dict and set(r)=={'ref','amount'} and type(r['ref']) is str and re.fullmatch('DEMO-[a-zA-Z0-9-]{1,32}',r['ref']),'Use DEMO- references')
            require(r['ref'] not in supplied,'Duplicate statement reference',409)
            supplied[r['ref']]=positive(r['amount'])
        prior=self.s['statement']
        try:
            self.s['statement']=supplied
            return self.reconcile()
        finally:
            self.s['statement']=prior

    def resolve(self,ref,outcome):
        t=self.s['transfers'][ref]
        require(t['fault']=='unknown' and outcome in ('credited','failed') and ref not in self.s['switch'],'No unresolved switch decision',409)
        self.record(t,outcome)
        t['due']=self.s['clock']
        return self.recover()

    def reconcile(self):
        ledger=defaultdict(int)
        received=defaultdict(int)
        issues=[]
        matched=pending=0
        for j in self.s['journal']:
            if j['kind'] in ('send','return'):ledger[j['ref']]+=j['amount']*(1 if j['kind']=='send' else -1)
            if j['kind'] in ('receive','undo'):received[j['ref']]+=j['amount']*(1 if j['kind']=='receive' else -1)
        for ref,t in self.s['transfers'].items():
            if t['status']=='pending':
                pending+=1
                continue
            expected=ledger[ref]
            actual=self.s['statement'].get(ref)
            if received[ref]!=expected:kind='posting_difference'
            elif actual is None and expected:kind='missing_statement'
            elif (actual or 0)!=expected:kind='amount_mismatch' if expected else 'unknown_debit'
            elif expected!= (t['amount'] if t['status']=='credited' else 0):kind='ledger_missing'
            else:
                matched+=int(t['status']=='credited')
                continue
            issues.append(dict(ref=ref,kind=kind,expected=expected,actual=actual))
        for ref in self.s['statement'].keys()-self.s['transfers'].keys():
            issues.append(dict(ref=ref,kind='unknown_debit',expected=0,actual=self.s['statement'][ref]))
        return dict(status='mismatch' if issues else 'pending' if pending else 'clean',issues=issues,matched=matched,pending=pending)

    def repair(self,ref):
        t=self.s['transfers'][ref]
        require(t['fault'] in ('amount-mismatch','missing-statement') and self.s['switch'].get(ref)=='credited'
                and any(i['ref']==ref and i['kind'] in ('amount_mismatch','missing_statement') for i in self.reconcile()['issues']),'No injected discrepancy',409)
        self.s['amendments'].append(dict(ref=ref,prior=self.s['statement'].get(ref),corrected=t['amount'],minute=self.s['clock']))
        self.s['statement'][ref]=t['amount']
        return self.reconcile()

    def reverse(self,ref):
        t=self.s['transfers'][ref]
        require(t['status']=='credited' and not t['settled'],'Only unsettled credits can be reversed',409)
        require(self.s['statement'].get(ref)==t['amount'],'Reconcile before reversal',409)
        require(self.s['accounts'][t['target']]['available']>=t['amount'],'Beneficiary funds unavailable',409)
        self.post(ref,t['source'][0],'clearing',t['source'],t['amount'],'return')
        self.post(ref,t['target'][0],t['target'],'clearing',t['amount'],'undo')
        t['status']='reversed'
        self.s['statement'][ref]=0
        self.s['switch'][ref]='reversed'
        return dict(ref=ref,status='reversed')

    def settle(self,gross_ref=None):
        require(self.reconcile()['status']=='clean','Pending transfers or reconciliation exceptions',409)
        transfers=[t for t in self.s['transfers'].values() if t['status']=='credited' and not t['settled']]
        require(transfers,'No eligible transfers',409)
        net={b:v['position'] for b,v in self.s['banks'].items()}
        if gross_ref is not None:
            transfers=[t for t in transfers if t['ref']==gross_ref]
            require(len(transfers)==1 and transfers[0].get('gross'),'Not a gross transfer',409)
            t=transfers[0]
            net={b:0 for b in net}
            net[t['source'][0]]=-t['amount']
            net[t['target'][0]]=t['amount']
        ref=('RTGS-' if gross_ref else 'NET-')+str(len(self.s['settlements'])+1)
        for b,n in net.items():
            bank=self.s['banks'][b]
            require(bank['reserves']+n>=0,'Insufficient liquidity at '+b,409)
            if n:self.post(ref,b,'reserves' if n>0 else 'clearing','clearing' if n>0 else 'reserves',abs(n),'settlement')
        for t in transfers:t.update(settled=True,batch=ref)
        batch=dict(id=ref,count=len(transfers),net=net,minute=self.s['clock'])
        self.s['settlements'].append(batch)
        return batch

    def liquidity(self,bank,amount):
        require(bank in self.s['banks'],'Unknown bank')
        self.post('FUND-'+str(len(self.s['journal'])),bank,'reserves','capital',positive(amount),'funding')
        return dict(bank=bank,amount=amount)

    def availability(self,bank,online):
        require(bank in self.s['banks'] and type(online) is bool,'Invalid bank state')
        self.s['banks'][bank]['online']=online
        return dict(bank=bank,online=online)

    def consent(self,account,client,scope,minutes):
        require(account in self.s['accounts'] and client in ACTION_CLIENTS and scope in ('balance','history'),'Invalid consent')
        key=secrets.token_hex(8)
        self.s['grants'][key]=dict(id=key,account=account,client=client,scope=scope,expires=self.s['clock']+positive(minutes,1440),status='active')
        return dict(id=key)

    def revoke(self,id):
        self.s['grants'][id]['status']='revoked'
        return dict(id=id,status='revoked')

    def read(self,id,client,scope):
        grant=self.s['grants'].get(id)
        require(grant and grant['status']=='active' and grant['expires']>self.s['clock'] and grant['scope']==scope and grant['client']==client,'Consent required',403)
        k=grant['account']
        if scope=='balance':return dict(account=k,balance=self.s['accounts'][k]['balance'],currency=self.m['currency'])
        return dict(account=k,history=[dict(ref=t['ref'],amount=t['amount'],direction='out' if t['source']==k else 'in',status=t['status']) for t in self.s['transfers'].values() if k in (t['source'],t['target'])])

    def snapshot(self):
        self.books()
        for grant in self.s['grants'].values():
            if grant['status']=='active' and grant['expires']<=self.s['clock']:grant['status']='expired'
        v={k:self.s[k] for k in ('market','currency','digits','clock','rail','mode')}
        for k in ('banks','accounts','transfers','grants'):
            v[k]=list(self.s[k].values())
            if k in ('transfers','grants'):v[k].reverse()
        for k in ('journal','settlements','events','amendments'):v[k]=self.s[k][::-1]
        return dict(v,window=self.s.get('window'),last_window=self.s.get('last_window'),reconciliation=self.reconcile(),faults=FAULTS,statement=self.s['statement'])

ACTION_CLIENTS=('bank','wa','pay','ins')
ACTIONS={'schedule','compare','account','availability','liquidity','transfer','tick','resolve','recover','reverse','reconcile','repair','settle','consent','revoke','read'}
def command(engine,code,action,body):
    if code not in REGISTRY or action not in ACTIONS|{'state'}:return 404,dict(error='Unknown simulation route')
    try:
        with engine.tx() as db:
            row=db.execute('SELECT data FROM twin WHERE id=1').fetchone()
            model=Twin(code,json.loads(row[0]) if row else None)
            model.books()
            if action=='state':return 200,model.snapshot()
            result=getattr(model,action)(**body)
            if action in ('read','compare'):return 200,dict(result=result)
            snapshot=model.snapshot()
            db.execute('INSERT OR REPLACE INTO twin VALUES(1,?)',(json.dumps(model.s,allow_nan=False),))
            return 200,dict(result=result,state=snapshot)
    except Refusal as e:return e.status,dict(error=str(e))
    except (KeyError,TypeError,ValueError):return 400,dict(error='Invalid action or reference')
