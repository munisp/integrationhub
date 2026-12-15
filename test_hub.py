import json,threading,unittest,tempfile,http.client
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from server import Hub,serve,REGISTRY

def submit(e,k='pay/wallet',body=None,mode='success'):
 d=e.catalog[k]
 return e.request(k,'POST',d['path'],d['body'] if body is None else body,{'idempotency-key':'same','x-sim-scenario':mode})
class MarketTests(unittest.TestCase):
 def setUp(self):
  self.h=Hub()
  self.e=self.h.engines
 def tearDown(self): self.h.close()
 def test_parallel(self):
  with ThreadPoolExecutor(len(REGISTRY)) as pool:
   replies=list(pool.map(lambda c:submit(self.e[c]),REGISTRY))
  self.assertEqual(len({r[1]['id'] for r in replies}),len(REGISTRY))
  for c,r in zip(REGISTRY,replies):
   self.assertEqual(r[1]['pais'],c)
   self.assertEqual(r[1]['moeda'],REGISTRY[c]['currency'])
   self.assertEqual(len(self.e[c].snapshot()['callbacks']),1)
  self.assertEqual(self.e['AO'].deliver(replies[0][1]['id'])[0],404)
  self.e['ST'].clear()
  self.assertEqual(self.e['ST'].snapshot()['events'],[])
  self.assertEqual(submit(self.e['AO'])[2]['X-Simulation-Result'],'replayed')
 def test_restart(self):
  with tempfile.TemporaryDirectory() as path:
   h=Hub(path)
   submit(h.engines['TZ'])
   h.engines['TZ'].settings('pay/wallet','decline')
   h.close()
   h=Hub(path)
   try:
    self.assertEqual(submit(h.engines['TZ'])[2]['X-Simulation-Result'],'replayed')
    self.assertEqual(h.engines['TZ'].snapshot()['settings']['pay/wallet'],'decline')
    self.assertEqual(h.engines['KE'].snapshot()['settings']['pay/wallet'],'success')
    self.assertEqual(h.engines['KE'].snapshot()['callbacks'],[])
   finally:h.close()
 def test_market_validation(self):
  for c in REGISTRY:
   e=self.e[c]
   for key,change in [('pay/wallet',{'moeda':'XXX'}),('bank/identity',{'consent':False}),('wa/notification',{'recipient':'not-test'}),('ins/saar' if c=='ST' else 'ins/premium',{('amount_units' if c=='SN' else 'valor_centimos'):True}),('pay/tax-receipt',{'pais':'XX'})]:
    self.assertEqual(submit(e,key,{**e.catalog[key]['body'],**change})[0],422)
   self.assertEqual(e.snapshot()['callbacks'],[])
 def test_pending(self):
  e=self.e['ST']
  first=submit(e,mode='pending')
  self.assertEqual(first[0],202)
  self.assertFalse(e.snapshot()['callbacks'])
  for mode in ('decline','success'):
   self.assertEqual(e.request('pay/wallet','GET','/demo/estado/'+first[1]['reference'],{}, {'x-sim-scenario':mode})[1]['status'],'declined')
  self.assertEqual(len(e.snapshot()['callbacks']),1)
 def test_reset_during_delay(self):
  event=threading.Event();resume=threading.Event()
  with patch('server.time.sleep',lambda _: (event.set(),resume.wait(3))),ThreadPoolExecutor(1) as pool:
   future=pool.submit(submit,self.e['ST'])
   self.assertTrue(event.wait(2))
   self.e['ST'].clear()
   resume.set()
   self.assertEqual(future.result()[0],409)
   self.assertFalse(self.e['ST'].snapshot()['events'])
 def test_http_routing(self):
  with serve(self.h) as s:
   threading.Thread(target=s.serve_forever,daemon=True).start()
   try:
    for path,code in [('/m/ZZ/api/state',404),('/m/KE/sim/bank/nip/v1/nip/settlements',404),('/api/markets',200),('/m/ST/api/state',200)]:
     conn=http.client.HTTPConnection('127.0.0.1',s.server_port)
     conn.request('GET',path);r=conn.getresponse();self.assertEqual(code,r.status)
     if path=='/api/markets':self.assertEqual(json.load(r)['mode'],'simulation')
     conn.close()
   finally:s.shutdown()
 def test_west_africa_amounts(self):
  for code,display in [('SL','350.00 SLE'),('LR','1,500.00 LRD'),('CV','2 500,00 CVE'),('SN','25 000 XOF')]:
   with self.subTest(code=code):
    engine=self.e[code]
    key='pay/wallet'
    field='amount_units' if code=='SN' else 'valor_centimos'
    template=engine.catalog[key]['body']
    self.assertEqual(submit(engine,key,{**template,field:1.5})[0],422)
    self.assertEqual(submit(engine,key)[1]['valor'],display)
 def test_same_provider_different_markets(self):
  key='pay/orange-money'
  e1,e2=self.e['SL'],self.e['SN']
  self.assertEqual(submit(e2,key,e1.catalog[key]['body'])[0],422)
  self.assertEqual(submit(e1,key,{**e1.catalog[key]['body'],'moeda':'SLL'})[0],422)
  for e in (e1,e2):self.assertEqual(submit(e,key)[0],200)
  self.assertEqual(e2.deliver(e1.snapshot()['callbacks'][0]['id'])[0],404)
  e1.clear()
  self.assertEqual(len(e2.snapshot()['callbacks']),1)
