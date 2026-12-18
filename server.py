"""NewWave integration lab. Use disposable synthetic data only. Python 3.11+."""
import finance, connect as connected
from market import REGISTRY, Market
import argparse, hashlib, hmac, http.client, json, os, re, secrets, sqlite3, threading, time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl
from importlib import import_module

BASE=Path(__file__).resolve().parent
APPS={'wa':'whatsappCommerce','pay':'Paygate','ins':'NextGen Insurance','bank':'CoreBanking'}
MODES=['success','pending','decline','unavailable','rate-limit','slow','lost-reply','retry-once','duplicate-event']
def packed(x):return json.dumps(x,allow_nan=False,separators=(',',':'),sort_keys=True,ensure_ascii=False)
def sha(x):return hashlib.sha256(x.encode()).hexdigest()
def fault(reason):return {'simulation':True,'error':reason}
def modules():
 return {k:import_module('providers.'+k) for k in APPS if (BASE/'providers'/(k+'.py')).exists()}
def signature(key,raw):return 'sha256='+hmac.new(key,raw,hashlib.sha256).hexdigest()
class Engine:
 def __init__(self,filename=':memory:',adapters=None,receiver=None):
  self.modules=adapters if adapters is not None else modules()
  self.catalog={f'{app}/{slug}':dict(d,app=app,provider=slug) for app,m in self.modules.items() for slug,d in m.CATALOG.items()}
  self.lock=threading.RLock()
  self.epoch=0
  self.db=sqlite3.connect(filename,check_same_thread=False,timeout=8)
  self.db.row_factory=sqlite3.Row
  self.receiver=receiver
  self.key=secrets.token_bytes(32)
  self.db.executescript("""
  CREATE TABLE IF NOT EXISTS twin(id INTEGER PRIMARY KEY, data TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS providers(id TEXT PRIMARY KEY, state TEXT NOT NULL, mode TEXT);
  CREATE TABLE IF NOT EXISTS receipts(provider TEXT, token TEXT, fingerprint TEXT, reply TEXT, PRIMARY KEY(provider,token));
  CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, provider TEXT, verb TEXT, route TEXT, ref TEXT, scenario TEXT, status INTEGER, duration INTEGER, outcome TEXT, sample TEXT);
  CREATE TABLE IF NOT EXISTS callbacks(id TEXT PRIMARY KEY, provider TEXT, payload TEXT, attempts INTEGER, status TEXT, duplicate INTEGER);
  CREATE TABLE IF NOT EXISTS inbox(id TEXT PRIMARY KEY, fingerprint TEXT);
  """)
  with self.db:
   for k in self.catalog:self.db.execute("INSERT OR IGNORE INTO providers VALUES (?, '{}','success')",(k,))
 @contextmanager
 def tx(self):
  with self.lock,self.db:
   self.db.execute('BEGIN IMMEDIATE')
   yield self.db
 def settings(self,k,mode):
  if k not in self.catalog or mode not in MODES:raise ValueError('unknown profile')
  with self.tx() as db:db.execute('UPDATE providers SET mode=? WHERE id=?',(mode,k))
 def clear(self):
  with self.tx() as db:
   self.epoch+=1
   for t in ('twin','receipts','events','callbacks','inbox'):db.execute('DELETE FROM '+t)
   db.execute("UPDATE providers SET state='{}', mode='success'")
 def snapshot(self):
  with self.lock:
   view=lambda q:[dict(x) for x in self.db.execute(q)]
   return dict(apps=APPS,providers=self.catalog,modes=MODES,settings={r['id']:r['mode'] for r in view('SELECT id,mode FROM providers')},events=view('SELECT * FROM events ORDER BY id DESC LIMIT 100'),callbacks=view('SELECT id,provider,attempts,status,duplicate FROM callbacks ORDER BY rowid DESC LIMIT 100'),accepted=self.db.execute('SELECT count(*) FROM inbox').fetchone()[0],external=bool(self.receiver))
 def request(self,k,method,path,body,headers):
  if k not in self.catalog:return 404,fault('unknown provider'),{}
  app,provider=k.split('/',1)
  route=path.split('?',1)[0]
  ref='sim_'+secrets.token_hex(8)
  with self.lock:
   epoch=self.epoch
   mode=headers.get('x-sim-scenario') or self.db.execute('SELECT mode FROM providers WHERE id=?',(k,)).fetchone()[0]
  if mode not in MODES:return 400,fault('unknown scenario'),{}
  start=time.monotonic()
  delay=2.25 if mode=='slow' else (40+int(ref[-2:],16)%125)/1000
  time.sleep(delay)
  key=headers.get('idempotency-key') or headers.get('x-idempotency-key')
  token=sha(packed([method,route,headers.get('authorization',''),headers.get('x-api-key',''),headers.get('x-sim-tenant',''),key])) if key and method not in ('GET','HEAD') else None
  fp=sha(packed([path,body]))
  with self.tx() as db:
   if epoch!=self.epoch:return 409,fault("session cleared"),{}
   def finish(code,payload,outcome,ident=ref):
    # Strictly exclude customer payloads and URL parameters from the activity feed.
    elapsed=round(1000*(time.monotonic()-start))
    db.execute('INSERT INTO events VALUES(NULL,?,?,?,?,?,?,?,?,?,?)',(time.time(),k,method,(route if route==self.catalog[k]['path'].split('?')[0] else '[alternate route]'),ident,mode,code,elapsed,outcome,'synthetic'))
    result_headers={'X-Simulation':'NewWave','X-Simulation-Ref':ident,'X-Simulation-Result':outcome}
    if code in (429,503):result_headers['Retry-After']='2'
    return code,payload,result_headers
   old=db.execute('SELECT * FROM receipts WHERE provider=? AND token=?',(k,token)).fetchone() if token else None
   if old:
    if old['fingerprint']!=fp:return finish(409,fault('idempotency key already bound to a different request'),'conflict')
    status,data,prior=json.loads(old['reply'])
    return finish(status,data,'replayed',prior)
   if mode=='unavailable':return finish(503,fault('provider unavailable'),'outage')
   if mode=='rate-limit':return finish(429,fault('retry after two seconds'),'throttled')
   state=json.loads(db.execute('SELECT state FROM providers WHERE id=?',(k,)).fetchone()[0])
   if mode=='retry-once':
    if not token:return finish(400,fault('retry-once requires a write with Idempotency-Key'),'invalid')
    once='_once'+token
    if once not in state:
     state[once]=True
     db.execute('UPDATE providers SET state=? WHERE id=?',(packed(state),k))
     return finish(503,fault('first attempt unavailable'),'retryable')
   scenario=mode if mode in ('pending','decline') else 'success'
   try:
    response=self.modules[app].handle(provider,method,path,body,headers,scenario,ref,state)
    code,data=response[:2]
    event=response[2] if len(response)>2 else None
    packed([code,data,event,state])
   except (TypeError,ValueError,KeyError,IndexError,OverflowError,AttributeError,ArithmeticError):
    return finish(400,fault('invalid provider request'),'invalid')
   if 200<=code<300:
    db.execute('UPDATE providers SET state=? WHERE id=?',(packed(state),k))
    if token:db.execute('INSERT INTO receipts VALUES (?,?,?,?)',(k,token,fp,packed([code,data,ref])))
    if event is not None:db.execute("INSERT INTO callbacks VALUES (?,?,?,0,'queued',?)",(ref,k,packed(event),int(mode=='duplicate-event')))
    if mode=='lost-reply':return finish(504,fault('reply lost after simulated provider commit'),'committed')
   return finish(code,data,scenario if code<400 else 'rejected')
 def deliver(self,ident,fail=False):
  # Only the explicitly launched local receiver can receive data. Never use a URL from a request.
  with self.lock:
   r=self.db.execute('SELECT * FROM callbacks WHERE id=?',(ident,)).fetchone()
   if not r:return 404,fault('unknown callback')
   raw=r['payload'].encode()
   sig=signature(self.key,raw)
   accepted=False
   for i in range(1+r['duplicate']):
    if fail:break
    if self.receiver:
     port,path=self.receiver
     conn=http.client.HTTPConnection('127.0.0.1',port,timeout=2)
     try:
      conn.request('POST',path,raw,{'Content-Type':'application/json','X-Simulation':'NewWave','X-Simulation-Event':ident,'X-Simulation-Signature':sig})
      reply=conn.getresponse()
      accepted=200<=reply.status<300
     except (OSError,http.client.HTTPException):accepted=False
     finally:conn.close()
    else:accepted=hmac.compare_digest(sig,signature(self.key,raw))
    if not accepted:break
   with self.tx() as db:
    if accepted:db.execute('INSERT OR IGNORE INTO inbox VALUES (?,?)',(ident,sha(raw.decode())))
    status='accepted' if accepted else ('accepted' if r['status']=='accepted' else 'retry')
    db.execute('UPDATE callbacks SET status=?,attempts=attempts+? WHERE id=?',(status,i+1,ident))
   return (200 if accepted else 503),dict(id=ident,status=status,attempts=r['attempts']+i+1,simulation=True)
class Hub:
 def __init__(self,directory=None):
  self.engines={}
  if directory:
   directory=Path(directory)
   directory.mkdir(mode=0o700,parents=True,exist_ok=True)
  native=modules()
  for code in ['LAB',*REGISTRY]:
   filename=directory/(code+'.sqlite') if directory else ':memory:'
   profiles=native if code=='LAB' else {app:Market(code,app,m) for app,m in native.items()}
   self.engines[code]=Engine(filename,profiles)
 def close(self):
  for e in self.engines.values():e.db.close()

RAIL_MARKET={'paystack':'NG','nibss':'NG','flutterwave':'NG','stripe':'PT','sepa':'PT','mbway':'PT'}
def systems_state(hub,connect):
 # Countries and systems: registry + public facts (systems.json) + console scenarios + which connected apps use which rail.
 facts=json.loads((BASE/'systems.json').read_text())
 apps=[]
 if connect:
  for name,cfg in connect.apps.items():
   # Stripe serves whichever market the app is in (Concierge PT, healthpoint US); the other rails are national.
   apps.append(dict(id=name,label=cfg.get('label',name),rails=[(r,cfg.get('market','PT') if r=='stripe' else RAIL_MARKET[r]) for r in RAIL_MARKET if r in cfg]))
 markets=[]
 for code,m in REGISTRY.items():
  e=hub.engines[code]
  markets.append(dict(code=code,name=m['name'],currency=m['currency'],zone=m['zone'],prefix=m['prefix'],languages=m['languages'],
   scenarios=sorted({d['name'] for d in e.catalog.values()}),systems=facts['markets'].get(code,{}).get('systems',[]),
   global_systems=[g for g in facts['global'] if code in g['markets']],
   apps=[dict(a,rails=[r for r,mk in a['rails'] if mk==code]) for a in apps if any(mk==code for r,mk in a['rails'])]))
 return dict(mode='simulation',note=facts['_note'],markets=markets)
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def send(self,status,data,headers=None,mime='application/json'):
  raw=packed(data).encode() if mime=='application/json' else data
  self.send_response(status)
  self.send_header('Content-Type',mime+'; charset=utf-8')
  self.send_header('Content-Length',str(len(raw)))
  self.send_header('Cache-Control','no-store')
  self.send_header('X-Content-Type-Options','nosniff')
  self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
  for key,value in (headers or {}).items():self.send_header(key,value)
  self.end_headers()
  if status!=204:self.wfile.write(raw)
 def process(self):
  self.connection.settimeout(8)
  host=self.headers.get('Host','')
  if host not in [f'{s}:{self.server.server_port}' for s in ['127.0.0.1','localhost']] or self.headers.get('Origin','http://'+host)!='http://'+host or self.headers.get('Sec-Fetch-Site','none') not in ('none','same-origin'):
   return self.send(403,fault('loopback origin required'))
  try:
   method=self.command
   p=urlsplit(self.path)
   if p.netloc or p.scheme or not p.path.startswith('/'):raise ValueError
   code="LAB"
   engine=self.server.engine
   if isinstance(engine,Hub):
    if method=='GET' and p.path in ('/systems','/systems.js'):
     f,m={'/systems':('systems.html','text/html'),'/systems.js':('systems.js','text/javascript')}[p.path]
     return self.send(200,(BASE/f).read_bytes(),mime=m)
    if method=='GET' and p.path=='/systems/state':
     return self.send(200,systems_state(engine,getattr(self.server,'connect',None)))
    if method=='GET' and p.path=='/api/markets':
     return self.send(200,dict(markets=REGISTRY,mode='simulation',catalogs={code:list(e.catalog) for code,e in engine.engines.items()}))
    code='LAB'
    if p.path.startswith('/m/'):
     parts=p.path.split('/',3)
     if len(parts)!=4 or parts[2] not in engine.engines:return self.send(404,fault('unknown market'))
     code=parts[2]
     p=p._replace(path='/'+parts[3])
    engine=engine.engines[code]
   if method=='GET':
    if p.path=='/api/state':return self.send(200,engine.snapshot())
    if p.path=='/finance/state':return self.send(*finance.command(engine,code,'state',{}))
    if p.path=='/connect/state':
     c=getattr(self.server,'connect',None)
     return self.send(200,c.state()) if c else self.send(404,fault('no connected apps configured'))
    assets={'/connect':('connect.html','text/html'),'/connect.js':('connect.js','text/javascript'),'/finance':('finance.html','text/html'),'/finance.js':('finance.js','text/javascript'),'/finance.css':('finance.css','text/css'),'/language.js':('language.js','text/javascript'),'/':('index.html','text/html'),'/app.js':('app.js','text/javascript'),'/app.css':('app.css','text/css')}
    if p.path in assets:
     filename,mime=assets[p.path]
     return self.send(200,(BASE/filename).read_bytes(),mime=mime)
   if self.headers.get('Transfer-Encoding'):return self.send(400,fault('length required'))
   n=int(self.headers.get('Content-Length','0'))
   if not 0<=n<=524288:return self.send(413,fault('payload too large'))
   raw=self.rfile.read(n).decode()
   mime=self.headers.get_content_type()
   if not raw:body={}
   elif mime=='application/x-www-form-urlencoded':body=dict(parse_qsl(raw,keep_blank_values=True,max_num_fields=400))
   elif mime in ('application/x-ndjson','application/ndjson'):body={'ndjson':raw}
   else:body=json.loads(raw)
   if not isinstance(body,dict):raise ValueError
   if method=='POST' and p.path=='/connect/action':
    c=getattr(self.server,'connect',None)
    if not c or mime!='application/json':raise ValueError
    return self.send(200,c.action(body))
   if method=='POST' and p.path.startswith('/finance/'):
    if mime!='application/json':raise ValueError
    return self.send(*finance.command(engine,code,p.path[9:],body))
   if method=='POST' and p.path.startswith('/api/'):
    if mime!='application/json':raise ValueError
    if p.path=='/api/config':engine.settings(body['id'],body['mode'])
    elif p.path=='/api/clear' and body.get('confirm')=='CLEAR SIMULATION':engine.clear()
    elif p.path=='/api/deliver':return self.send(*engine.deliver(body['id'],body.get('fail',False)))
    else:return self.send(404,fault('unknown action'))
    return self.send(200,{'ok':True})
   parts=p.path.split('/',4)
   if len(parts)<4 or parts[1]!='sim':return self.send(404,fault('unknown route'))
   route='/'+(parts[4] if len(parts)>4 else '')+('?'+p.query if p.query else '')
   return self.send(*engine.request('/'.join(parts[2:4]),method,route,body,{k.lower():v for k,v in self.headers.items()}))
  except (ValueError,KeyError,TypeError,RecursionError,UnicodeError):self.send(400,fault('invalid input'))
  except (BrokenPipeError,ConnectionResetError,TimeoutError):return
  except Exception:self.send(500,fault('simulation failed'))
 do_GET=do_POST=do_PUT=do_PATCH=do_DELETE=process
def serve(engine,port=0):
 httpd=ThreadingHTTPServer(('127.0.0.1',port),Handler)
 httpd.engine=engine
 return httpd
if __name__=='__main__':
 parser=argparse.ArgumentParser()
 parser.add_argument('--port',type=int,default=8765)
 parser.add_argument('--data-dir',help='Optional private directory for per-market SQLite files')
 parser.add_argument('--connect-config',help='Connected-apps JSON (see connect.py). Starts the app listener.')
 parser.add_argument('--connect-port',type=int,default=8090)
 args=parser.parse_args()
 os.umask(0o077)
 hub=Hub(args.data_dir)
 httpd=serve(hub,args.port)
 if args.connect_config:
  httpd.connect=connected.load(args.connect_config,args.data_dir)
  connected.serve(httpd.connect,'0.0.0.0',args.connect_port)
  print(f'Connected apps: {", ".join(httpd.connect.apps)} on port {args.connect_port}',flush=True)
 print(f'NewWave Integration Hub • SIMULATION ONLY • http://127.0.0.1:{httpd.server_port}/m/ST/',flush=True)
 try:httpd.serve_forever()
 except KeyboardInterrupt:pass
 finally:httpd.server_close();hub.close()
