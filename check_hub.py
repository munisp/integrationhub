from playwright.sync_api import sync_playwright
from server import Hub,serve,REGISTRY
import os,threading,sys
hub=Hub();s=serve(hub)
threading.Thread(target=s.serve_forever,daemon=True).start()
root='http://127.0.0.1:'+str(s.server_port)
with sync_playwright() as pw:
 browser=pw.chromium.launch(executable_path=os.getenv('CHROME_BIN') or None)
 p=browser.new_page(viewport={'width':1440,'height':1100})
 p.set_default_timeout(5000)
 errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
 p.on('request',lambda r:errors.append(r.url) if not r.url.startswith(root+'/') else None)
 p.goto(root+'/m/ST/')
 def ready():p.wait_for_selector('#providers button.on')
 def send(sel):
  with p.expect_response(lambda r:'/sim/' in r.url) as req:p.locator(sel).click()
  r=req.value
  assert r.ok,(r.url,r.status,r.text())
  p.wait_for_selector('#run:enabled')
  return r.json()
 def switch(code):
  p.select_option('#market',code);p.wait_for_url(root+'/m/'+code+'/**');ready()
  assert p.input_value('#market')==code
 ready()
 for i,(code,m) in enumerate(REGISTRY.items()):
  if i:switch(code)
  assert p.inner_text('h1')==m['name']
  assert p.locator('html').get_attribute('lang')==m['languages'][0]
  assert p.locator('#events .item').count()==0
  n=0;lookups=0
  for a in range(4):
   p.locator('nav button').nth(a).click()
   for j in range(p.locator('#providers button').count()):
    p.locator('#providers button').nth(j).click()
    v=send('#run');n+=1
    if 'reference' in v and 'pais' in v:
     assert v['pais']==code and v['moeda']==m['currency'] and v['simulation']
     assert send('#lookup button:first-child')==v
     lookups+=1
    if code=='SN' and 'Orange Money' in p.inner_text('#service'):
     assert p.inner_text('#run')=='Simuler →' and v['valor']=='25 000 XOF'
     if len(sys.argv)>1:p.screenshot(path=sys.argv[1])
  assert n==len(hub.engines[code].catalog)
  for width in (390,768,1440):
   p.set_viewport_size({'width':width,'height':1050})
   assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),(code,width)
  print(code,n,'requests',lookups,'scenario lookups',flush=True)
 switch('ST')
 assert p.locator('#events .item').count()>0
 p.select_option('#language','en');p.wait_for_url('**lang=en');ready()
 assert p.inner_text('#run')=='Send simulation →'
 p.click('#reset');p.click('#erase');p.wait_for_selector('#events .empty')
 switch('KE')
 assert p.locator('#events .item').count()>0
 switch('LAB')
 assert p.locator('#events .item').count()==0
 assert not errors,errors
 print('PASS market switching, reset isolation, language change, three widths and browser network restricted to loopback')
 browser.close()
s.shutdown();s.server_close();hub.close()
