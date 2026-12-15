import unittest,tempfile,threading,json,http.client
from concurrent.futures import ThreadPoolExecutor
from http.server import HTTPServer,BaseHTTPRequestHandler
from server import Engine,serve,signature,packed
class Lab(unittest.TestCase):
 def setUp(self):
  self.e=Engine()
  self.k='wa/paystack'
  self.d=self.e.catalog[self.k]
 def tearDown(self): self.e.db.close()
 def run_case(self,mode='success',body=None):
  return self.e.request(self.k,'POST',self.d['path'],body or self.d['body'],{'idempotency-key':'unique','x-sim-scenario':mode})
 def test_one_commit(self):
  with ThreadPoolExecutor(8) as pool:
   replies=list(pool.map(lambda _:self.run_case(),range(8)))
  self.assertEqual(1,len({r[2]['X-Simulation-Ref'] for r in replies}))
  self.assertEqual(1,len(self.e.snapshot()['callbacks']))
  self.assertEqual(409,self.run_case(body={'amount':44})[0])
 def test_commit_lost(self):
  self.assertEqual(504,self.run_case('lost-reply')[0])
  self.assertEqual('replayed',self.run_case()[2]['X-Simulation-Result'])
  self.assertEqual(1,len(self.e.snapshot()['callbacks']))
 def test_retry(self):
  for mode,code in [('unavailable',503),('rate-limit',429),('retry-once',503),('retry-once',200)]:
   self.assertEqual(code,self.run_case(mode)[0])
  self.assertNotIn('demo@example.invalid',packed(self.e.snapshot()['events']))
 def test_file(self):
  with tempfile.TemporaryDirectory() as path:
   self.e.db.close()
   self.e=Engine(path+'/db')
   self.run_case()
   self.e.db.close()
   self.e=Engine(path+'/db')
   self.assertEqual('replayed',self.run_case()[2]['X-Simulation-Result'])
   self.e.clear()
   self.assertEqual([],self.e.snapshot()['callbacks'])
   self.assertEqual('success',self.run_case()[2]['X-Simulation-Result'])
 def test_signed_local_delivery(self):
  seen=[]
  class Sink(BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def do_POST(self):
    seen.append((self.headers['X-Simulation-Signature'],self.rfile.read(int(self.headers['Content-Length']))))
    self.send_response(204);self.end_headers()
  with HTTPServer(('127.0.0.1',0),Sink) as sink:
   threading.Thread(target=sink.serve_forever,daemon=True).start()
   self.e.receiver=(sink.server_port,'/events')
   ident=self.run_case('duplicate-event')[2]['X-Simulation-Ref']
   self.assertEqual(503,self.e.deliver(ident,True)[0])
   self.assertEqual(200,self.e.deliver(ident)[0])
   self.assertEqual(2,len(seen))
   self.assertEqual(seen[0],seen[1])
   self.assertEqual(seen[0][0],signature(self.e.key,seen[0][1]))
   self.assertEqual(1,self.e.snapshot()['accepted'])
   sink.shutdown()
 def test_bounds(self):
  with serve(self.e) as s:
   threading.Thread(target=s.serve_forever,daemon=True).start()
   for header,code in [({'Origin':'https://example.invalid'},403),({'Host':'other.invalid'},403),({'Content-Length':'9999999'},413),({},400)]:
    c=http.client.HTTPConnection('127.0.0.1',s.server_port)
    c.request('POST','/api/config','{}',header)
    self.assertEqual(c.getresponse().status,code)
    c.close()
   s.shutdown()
 def test_scenarios(self):
  for scenario in ('pending','decline','slow'):
   self.e.clear()
   code,data,headers=self.run_case(scenario)
   self.assertIn(code,(200,201,202,402))
   if scenario=='slow':self.assertGreaterEqual(self.e.snapshot()['events'][0]['duration'],2200)
if __name__=='__main__':unittest.main()
