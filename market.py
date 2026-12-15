"""Market-scoped, synthetic business scenarios. Never infer provider API behavior."""
import json,re
from datetime import datetime,timezone
from pathlib import Path

REGISTRY=json.loads(Path(__file__).with_name('registry.json').read_text())
ACTIONS={'wa':'supplier-credit','pay':'settlement','ins':'premium','bank':'transfer'}
EXTRA={'wa':['notification'],'pay':['tax-receipt','wallet'],'bank':['identity']}
RESULT={'supplier-credit':'approved','settlement':'settled','premium':'premium-received','transfer':'transferred','identity':'verified','tax-receipt':'recorded','notification':'delivered','wallet':'credited'}
PT={'wa':'credito-fornecedor','pay':'liquidacao','ins':'premio','bank':'transferencia'}
def validate():
 for code,m in REGISTRY.items():
  if not re.fullmatch('[A-Z]{2}',code) or not re.fullmatch('[A-Z]{3}',m['currency']) or not set(m['languages'])<=set(('en','pt','sw','fr')) or not m['languages']:
   raise ValueError('Invalid market entry')
  if type(m['digits'])!=int or m['digits'] not in (0,2):raise ValueError('Invalid currency scale')
  if set(m['providers'])-ACTIONS.keys() or type(m['amount'])!=int or m['amount']<=0:raise ValueError('Invalid settings')
  for group in m['providers'].values():
   if any(not re.fullmatch('[a-z0-9-]+',x) for x in group):raise ValueError('Invalid provider')
validate()

class Market:
 def __init__(self,code,app,native):
  self.native=native
  self.code=code
  self.m=m=REGISTRY[code]
  self.amount_field='amount_units' if m['digits']==0 else 'valor_centimos'
  self.CATALOG={}
  op=ACTIONS[app]
  for slug,name in m['providers'].get(app,{op:op.replace('-',' ').title()}).items():
   self.add(slug,name,op,PT[app] if code=='ST' else op)
  for special in EXTRA.get(app,[]):self.add(special,special.replace('-',' ').title(),special,special)
  for key in m.get('contracts',[]):
   a,slug=key.split('/')
   if app!=a:continue
   if slug in self.CATALOG:raise ValueError('Duplicate profile')
   self.CATALOG[slug]=dict(native.CATALOG[slug],kind='contract')
 def add(self,slug,name,op,path):
  if slug in self.CATALOG:raise ValueError('Duplicate provider')
  m=self.m
  b=dict(reference='DEMO-'+op,pais=self.code,moeda=m['currency'])
  if op=='identity':b.update(subject='TEST-'+self.code,consent=True)
  elif op=='notification':b.update(recipient='+'+m['prefix']+'-TEST',template='receipt')
  else:
   b[self.amount_field]=({'supplier-credit':100000,'premium':12500}.get(op,m['amount']) if self.code=='ST' else m['amount'])
   if op=='tax-receipt':b.update(invoice='TEST-'+self.code)
  self.CATALOG[slug]=dict(name=name,method='POST',path='/demo/'+path,body=b,kind='scenario',operation=op,
   source='NewWave synthetic scenario. No vendor API, partnership, tax rule or eligibility decision is implied.')
 def handle(self,provider,method,path,body,headers,scenario,ref,state):
  d=self.CATALOG[provider]
  if d['kind']=='contract':
   if any(str(body[k]).upper()!=self.m['currency'] for k in ('currency','currencyCode','moeda') if k in body):
    return 422,{'error':'market currency mismatch'}
   return self.native.handle(provider,method,path,body,headers,scenario,ref,state)
  op=d['operation']
  orders=state.setdefault('orders',{})
  if method=='GET' and path.startswith('/demo/estado/'):
   key=path[len('/demo/estado/'):]
   if key not in orders:return 404,{'error':'unknown reference'}
   item=orders[key]
   if item['status']!='pending' or scenario=='pending':return 200,item
  elif method=='POST' and path==d['path']:
   key=body.get('reference')
   amount=body.get(self.amount_field,1)
   if set(body)!=set(d['body']) or any(body[k]!=v or type(body[k])!=type(v) for k,v in d['body'].items() if k not in ('reference',self.amount_field)) or type(amount)!=int or not 0<amount<10**12 or not isinstance(key,str) or not re.fullmatch(r'DEMO-[A-Za-z0-9-]{1,60}',key):
    return 422,{'error':'Use the selected market template, synthetic identifiers and integer minor units.'}
   if key in orders:
    if any(orders[key][k]!=v for k,v in body.items()):return 409,{'error':'reference conflict'}
    return 200,orders[key]
   item=orders[key]=dict(**body,simulation=True,provider=d['name'],operation=op,id=ref)
   if self.amount_field in body:
    money=f'{amount//100:,}.{amount%100:02d}' if self.m['digits']==2 else f'{amount:,}'
    if self.m['languages'][0] in ('pt','fr'):money=money.replace(',',' ').replace('.',',')
    item['valor']=money+' '+self.m['currency']
  else:return 404,{'error':'unknown scenario operation'}
  item['updated']=datetime.now(timezone.utc).isoformat(timespec='seconds')
  item['status']={'pending':'pending','decline':'declined','success':RESULT[op]}[scenario]
  if self.code=='ST':
   item['estado']={'pending':'pendente','declined':'recusado','approved':'crédito aprovado','settled':'liquidado','premium-received':'prémio recebido','transferred':'transferido'}.get(item['status'],item['status'])
  return (202,item) if scenario=='pending' else (200,item,dict(event=op+'.result',result=item.copy(),simulation=True))
