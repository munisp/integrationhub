"""Chromium end-to-end checks for the external release control plane."""
import json
import os
import sys
import threading

from playwright.sync_api import sync_playwright
from server import Hub, serve

hub = Hub()
server = serve(hub, 0)
threading.Thread(target=server.serve_forever, daemon=True).start()
origin = "http://127.0.0.1:" + str(server.server_port)
try:
 with sync_playwright() as playwright:
  browser = playwright.chromium.launch(executable_path=os.getenv("CHROME_BIN") or None, args=["--no-sandbox"])
  page = browser.new_page(viewport=dict(width=1440, height=1000))
  page.set_default_timeout(8000)
  errors = []
  page.on("pageerror", lambda error: errors.append(str(error)))
  page.goto(origin + "/release", wait_until="domcontentloaded")
  page.wait_for_selector("#gateRows .gate-row")
  assert page.locator("#gateRows .gate-row").count() == 18
  assert "18" == page.locator("#sumBlocked").inner_text()
  assert page.locator("#modeBanner").inner_text().startswith("REHEARSAL")

  page.click('[data-gate="capacity_5000"]')
  with page.expect_response(lambda r: r.url.endswith("/release/api/attempts") and r.request.method == "POST") as pending:
   page.click("#attemptForm .primary")
  assert pending.value.status == 201
  page.wait_for_selector("#evidenceForm")
  assert '"users": 5000' in page.locator("#facts").input_value()
  with page.expect_response(lambda r: r.url.endswith("/release/api/evidence") and r.request.method == "POST") as submitted:
   page.click("#evidenceForm .primary")
  assert submitted.value.status == 201
  page.wait_for_selector("#reviewForm")
  with page.expect_response(lambda r: r.url.endswith("/release/api/review") and r.request.method == "POST") as reviewed:
   page.click("#reviewForm .primary")
  assert reviewed.value.status == 200
  page.wait_for_selector('[data-gate="capacity_5000"] .gate-status.accepted_demo')
  assert page.locator("#sumComplete").inner_text() == "1 / 18"
  assert "production" not in page.locator("#releaseState").inner_text().lower()
  assert "Audit chain verified" in page.locator("#auditState").inner_text()

  page.click('[data-filter="complete"]')
  assert page.locator("#gateRows .gate-row").count() == 1
  page.click('[data-filter="all"]')
  page.click('[data-gate="live_ehr"]')
  page.click("#attemptForm .primary")
  page.wait_for_selector("#evidenceForm")
  page.click("#evidenceForm .primary")
  page.wait_for_selector("#reviewForm")
  page.locator("#reviewForm button", has_text="Reject evidence").click()
  page.wait_for_selector('[data-gate="live_ehr"] .gate-status.rejected')
  page.wait_for_selector("#attemptForm")

  with page.expect_download() as download:
   page.click("#exportRelease")
  artifact = json.loads(download.value.path().read_text())
  assert artifact["summary"]["complete"] == 1
  assert artifact["audit_verified"] is True
  assert artifact["summary"]["release_authorized"] is False

  page.click("#newRelease")
  page.wait_for_selector("#releaseDialog[open]")
  page.fill('[name="name"]', "Second immutable rehearsal")
  with page.expect_response(lambda r: r.url.endswith("/release/api/releases") and r.request.method == "POST") as created:
   page.click("#releaseForm .primary")
  assert created.value.status == 201
  page.wait_for_selector("#releaseDialog", state="hidden")
  assert "Second immutable rehearsal" in page.locator("#releaseSelect").inner_text()
  assert page.locator("#sumComplete").inner_text() == "0 / 18"

  page.evaluate("navigator.serviceWorker.ready.then(()=>true)")
  manifest = page.request.get(origin + "/release.webmanifest").json()
  assert manifest["display"] == "standalone"
  assert page.evaluate("caches.keys()")
  assert not page.evaluate("caches.keys().then(keys=>Promise.all(keys.map(k=>caches.open(k).then(c=>c.keys()).then(rs=>rs.some(r=>r.url.includes('/release/api/')))))).then(values=>values.some(Boolean))")

  for width in (1440, 768, 390):
   page.set_viewport_size(dict(width=width, height=900))
   assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), width
  if len(sys.argv) > 1:
   page.set_viewport_size(dict(width=1440, height=1000))
   page.screenshot(path=sys.argv[1], full_page=True)

  page.context.set_offline(True)
  page.reload(wait_until="domcontentloaded")
  page.wait_for_selector("#pageTitle")
  assert "Release control plane" in page.locator("#pageTitle").inner_text()
  page.context.set_offline(False)
  assert not errors, errors
  print("Release execution, evidence, accept/reject, registration, export, PWA and responsive checks passed")
  browser.close()
finally:
 server.shutdown(); server.server_close(); hub.close()
