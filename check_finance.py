"""Local browser regression for the operator workspace. No native apps or providers."""
from server import Hub,serve,REGISTRY
import threading,sys,os
from playwright.sync_api import sync_playwright
hub=Hub();server=serve(hub,0)
threading.Thread(target=server.serve_forever,daemon=True).start()
root='http://127.0.0.1:'+str(server.server_port)
try:
 with sync_playwright() as pw:
  b=pw.chromium.launch(executable_path=os.getenv('CHROME_BIN') or None)
  p=b.new_page(viewport={'width':1430,'height':1180})
  p.set_default_timeout(3500);errors=[]
  p.on('pageerror',lambda e:errors.append(str(e)))
  p.on('request',lambda r:errors.append(r.url) if not r.url.startswith(root+'/') else None)
  p.goto(root+'/m/ST/finance')
  def ready():p.wait_for_selector('#balances tbody tr')
  def tab(t):p.click(f'button[data-tab="{t}"]')
  def post(selector,status=200):
   with p.expect_response(lambda r:r.request.method=='POST') as a:p.click(selector)
   response=a.value
   assert response.status==status,(response.url,response.status,response.text())
   p.wait_for_selector('main:not([inert])')
   return response.json()
  ready()
  p.fill('#amount','150.75')
  p.select_option('#fault','lost-reply')
  assert post('#send')['result']['outcome']=='unknown'
  assert 'pending' in p.inner_text('#events')
  assert post('#send')['result']['replayed']
  assert p.locator('#events tbody tr').count()==1
  post('#tick');assert 'credited' in p.inner_text('#events')
  p.click('#newRef');p.select_option('#fault','amount-mismatch');post('#send')
  tab('books');post('#settle',409)
  tab('review');assert 'amount_mismatch' in p.inner_text('#issues')
  post('#issues button');post('#reconcile')
  assert '0 exceptions' in p.inner_text('#summary')
  tab('books');post('#settle');assert 'NET-1' in p.inner_text('#batches')
  tab('payments');p.click('#newRef');p.select_option('#fault','timeout-credit');post('#send')
  if len(sys.argv)>1:p.screenshot(path=sys.argv[1])
  p.reload();ready();assert 'pending' in p.inner_text('#events')
  post('#tick');post('#events button:has-text("Reverse")');assert 'reversed' in p.inner_text('#events')
  print('PASS lost reply, duplicate submit, recovery, discrepancy blocks settlement, repair, net settlement, reload and reversal')
  tab('banks');post('#institutions button:first-child');assert 'offline' in p.inner_text('#institutions')
  tab('payments');p.click('#newRef');post('#send',409);assert 'offline' in p.inner_text('#message')
  tab('banks');post('#institutions button:first-child');post('#openAccount button');post('#reserve button')
  tab('access');post('#consent button');post('#grants button:has-text("Read")')
  assert 'balance' in p.inner_text('#result')
  post('#grants button:has-text("Revoke")');post('#grants button:has-text("Read")',403)
  assert p.locator('#result').is_hidden()
  print('PASS outage rejection, bank restoration, account, liquidity, consent, read and revoked access denial')
  for code,m in REGISTRY.items():
   if code=='ST':continue
   p.select_option('#market',code);p.wait_for_url(root+'/m/'+code+'/finance');ready()
   assert m['currency'] in p.inner_text('#metrics')
   assert p.locator('#events tbody tr').count()==0
   assert post('#send')['state']['transfers'][0]['amount']==100*10**m['digits']
  p.select_option('#market','ST');p.wait_for_url(root+'/m/ST/finance');ready()
  assert p.locator('#events tbody tr').count()==3
  for w in (390,768,1280):
   p.set_viewport_size({'width':w,'height':820})
   for t in ('payments','banks','books','review','access'):
    tab(t)
    assert p.evaluate('document.documentElement.scrollWidth<=innerWidth'),(t,w)
  p.click('#reset');post('#erase');tab('payments')
  assert p.locator('#events tbody tr').count()==0
  p.select_option('#fault','success');p.select_option('#gross','gross');p.fill('#ref','DEMO-RTGS');p.fill('#amount','250')
  assert post('#send')['state']['settlements'][0]['id']=='RTGS-1'
  tab('review');p.fill('#lines','DEMO-RTGS,24999')
  assert post('#compareForm button')['result']['status']=='mismatch'
  p.fill('#lines','DEMO-RTGS,25000');assert post('#compareForm button')['result']['status']=='clean'
  tab('payments');p.select_option('#gross','net');p.click('#newRef');post('#send')
  tab('books');post('#window');post('#tick');assert 'NET-2' in p.inner_text('#batches')
  print('PASS immediate gross, independent statement and scheduled netting')
  assert not errors,errors
  print('PASS',len(REGISTRY),'isolated market journeys, amount scales, reset, all five tabs at three widths, local requests only')
  b.close()
finally:
 server.shutdown();server.server_close();hub.close()
