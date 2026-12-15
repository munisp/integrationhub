import os,threading,sys
from server import Hub,serve
from playwright.sync_api import sync_playwright
hub=Hub();engine=hub.engines["LAB"]
s=serve(hub,0)
threading.Thread(target=s.serve_forever,daemon=True).start()
with sync_playwright() as pw:
 b=pw.chromium.launch(executable_path=os.getenv('CHROME_BIN') or None)
 page=b.new_page(viewport=dict(width=1410,height=1080))
 errors=[]
 page.on('pageerror',lambda exc:errors.append(str(exc)))
 page.set_default_timeout(4500)
 page.goto('http://127.0.0.1:'+str(s.server_port))
 page.wait_for_selector('#providers button')
 def click(x):page.locator('#'+x).click()
 def send(k='run',status=2):
  with page.expect_response(lambda r:'/sim/' in r.url) as p:click(k)
  r=p.value
  assert r.status//100==status,(r.url,r.status,r.text())
  page.wait_for_selector("#run:enabled")
 for app,n in page.request.get(page.url+'api/state').json()['apps'].items():
  page.locator('nav button',has_text=n).click()
  for i in range(page.locator('#providers button').count()):
   page.locator('#providers button').nth(i).click()
   send()
   if page.locator("#lookup button").count():
    for j in range(page.locator("#lookup button").count()):
     with page.expect_response(lambda r:"/sim/" in r.url) as q: page.locator("#lookup button").nth(j).click()
     assert q.value.ok,q.value.url
     page.wait_for_selector("#run:enabled")
     print("Lookup passed",q.value.url.split("/sim/")[1].split("/",2)[:2],j)
 assert len(set(e['provider'] for e in engine.snapshot()['events']))==len(engine.catalog)
 print('All',len(engine.catalog),'HTTP profiles passed Chromium send')
 def clear():
  click('reset');click('erase');page.wait_for_selector('#events .empty')
 clear()
 page.locator('nav button').first.click()
 page.select_option('#case','lost-reply');send(status=5);send('retry')
 assert 'replayed' in page.inner_text('#status')
 click('callbacks button:first-of-type');page.wait_for_selector('text=Retry delivery')
 page.get_by_text('Retry delivery').click();page.wait_for_selector('text=Redeliver')
 assert engine.snapshot()['accepted']==1
 clear()
 send()
 if len(sys.argv)>1:page.screenshot(path=sys.argv[1])
 for w in [390,768,1280]:
  page.set_viewport_size(dict(width=w,height=820))
  assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),w
 assert not errors,errors
 print('Replay, callback failure/retry, reset, responsive widths passed')
 b.close()
s.shutdown();s.server_close()
