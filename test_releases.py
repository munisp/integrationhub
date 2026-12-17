import base64
import datetime as dt
import hashlib
import hmac
import http.client
import json
import tempfile
import threading
import time
import unittest
import uuid

import releases
from server import Hub, serve


class ReleaseEvidence(unittest.TestCase):
 def setUp(self):
  self.store = releases.ReleaseStore()
  self.initial = self.store.state()
  self.release = self.initial["release"]

 def tearDown(self):
  self.store.close()

 def attempt(self, gate, reference=None):
  return self.store.start_attempt(dict(release_id=self.release["id"], gate_id=gate,
   operator="external.executor", executor=releases.example_for(releases.BY_ID[gate], self.release) and self.executor(gate),
   run_reference=reference or "RUN-" + gate + "-" + uuid.uuid4().hex[:8]))

 def executor(self, gate):
  definition = releases.BY_ID[gate]
  if definition["group"] == "external": return "external_partner"
  if definition["group"] == "security": return "github_actions"
  if gate == "capacity_5000": return "load_runner"
  if gate == "recovery_multiregion": return "recovery_runner"
  if definition["group"] == "supply": return "supply_chain"
  return "security_reviewer"

 def example(self, gate):
  return releases.example_for(releases.BY_ID[gate], self.release)

 def submit(self, gate, attempt=None, changes=None):
  attempt = attempt or self.attempt(gate)
  example = self.example(gate)
  facts = dict(example["facts"], **(changes or {}))
  return self.store.submit_evidence(dict(release_id=self.release["id"], gate_id=gate,
   attempt_id=attempt["id"], submitter="external.executor", source_uri=example["source_uri"],
   artifact_sha256=example["artifact_sha256"], observed_at=example["observed_at"], facts=facts))

 def review(self, evidence, decision="accept", reviewer="independent.reviewer"):
  return self.store.review(dict(evidence_id=evidence["id"], decision=decision,
   reviewer=reviewer, reason="Independently inspected the source artifact and all gate criteria."))

 def test_all_eighteen_gates_rehearse_end_to_end(self):
  expected = {"live_ehr", "live_clearinghouse", "live_payer", "live_merchant", "live_tigerbeetle",
   "cms_my2026", "clinical_approval", "coding_approval", "actuarial_approval", "hipaa_signoff",
   "privacy_signoff", "security_signoff", "capacity_5000", "recovery_multiregion", "github_codeql",
   "github_trivy", "mobile_advisories", "python_hash_lock"}
  self.assertEqual({g["id"] for g in self.initial["gates"]}, expected)
  for gate in expected:
   with self.subTest(gate=gate):
    evidence = self.submit(gate)
    accepted = self.review(evidence)
    self.assertEqual(accepted["status"], "accepted_demo")
    self.assertEqual(accepted["reviews"][0]["verification"], "demo-unauthenticated")
  state = self.store.state(self.release["id"])
  self.assertEqual(state["summary"]["complete"], 18)
  self.assertTrue(state["summary"]["evidence_complete"])
  self.assertFalse(state["summary"]["production_ready"])
  self.assertFalse(state["summary"]["release_authorized"])
  self.assertTrue(state["audit_verified"])

 def test_rejection_requires_new_attempt(self):
  evidence = self.submit("live_ehr")
  rejected = self.review(evidence, "reject")
  self.assertEqual(rejected["status"], "rejected")
  self.assertEqual(self.store.state(self.release["id"])["gates"][0]["status"], "rejected")
  with self.assertRaises(ValueError): self.review(evidence)
  replacement = self.submit("live_ehr")
  self.assertEqual(self.review(replacement)["status"], "accepted_demo")
  self.assertEqual(self.store.state(self.release["id"])["summary"]["complete"], 1)

 def test_attempt_replay_and_one_evidence_per_attempt(self):
  attempt = self.attempt("capacity_5000", "CAPACITY-REPLAY-1")
  replay = self.store.start_attempt(dict(release_id=self.release["id"], gate_id="capacity_5000",
   operator="external.executor", executor="load_runner", run_reference="CAPACITY-REPLAY-1"))
  self.assertEqual(attempt["id"], replay["id"])
  self.submit("capacity_5000", attempt)
  with self.assertRaises(ValueError): self.submit("capacity_5000", attempt)

 def test_capacity_and_recovery_thresholds(self):
  for changes in ({"users": 4999}, {"tenants": 2}, {"duration_seconds": 299}, {"errors": 1}, {"p95_ms": 2001}):
   with self.subTest(changes=changes):
    with self.assertRaises(ValueError): self.submit("capacity_5000", changes=changes)
  for changes in ({"rpo_seconds": 301}, {"rto_seconds": 1801}, {"regions": 1}, {"duplicate_postings": 1}, {"financial_reconciliation": False}):
   with self.subTest(changes=changes):
    with self.assertRaises(ValueError): self.submit("recovery_multiregion", changes=changes)

 def test_binding_official_package_and_remote_workflow(self):
  for changes in ({"commit": "f" * 40}, {"image": "other@sha256:" + "a" * 64}, {"target": "https://other.invalid"}):
   with self.assertRaises(ValueError): self.submit("live_ehr", changes=changes)
  with self.assertRaises(ValueError): self.submit("cms_my2026", changes={"official_package": False})
  with self.assertRaises(ValueError): self.submit("cms_my2026", changes={"failures": 1})
  with self.assertRaises(ValueError): self.submit("github_codeql", changes={"head_sha": "f" * 40})
  with self.assertRaises(ValueError): self.submit("github_trivy", changes={"scanned_image": "wrong@sha256:" + "a" * 64})

 def test_mobile_and_python_supply_chain_require_full_remediation(self):
  with self.assertRaises(ValueError): self.submit("mobile_advisories", changes={"moderate_advisories": 18})
  with self.assertRaises(ValueError): self.submit("mobile_advisories", changes={"framework_compatible": False})
  with self.assertRaises(ValueError): self.submit("python_hash_lock", changes={"full_transitive": False})
  with self.assertRaises(ValueError): self.submit("python_hash_lock", changes={"clean_install_verified": False})

 def test_expired_evidence_cannot_be_accepted(self):
  gate = "capacity_5000"
  attempt = self.attempt(gate)
  example = self.example(gate)
  observed = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=32)
  evidence = self.store.submit_evidence(dict(release_id=self.release["id"], gate_id=gate,
   attempt_id=attempt["id"], submitter="external.executor", source_uri=example["source_uri"],
   artifact_sha256=example["artifact_sha256"], observed_at=observed.isoformat(), facts=example["facts"]))
  self.assertEqual(self.store.state(self.release["id"])["gates"][12]["status"], "expired")
  with self.assertRaises(ValueError): self.review(evidence)

 def test_secret_fields_are_rejected_and_audit_detects_tamper(self):
  with self.assertRaises(ValueError): self.submit("live_ehr", changes={"api_token": "do-not-store"})
  evidence = self.submit("live_ehr")
  self.review(evidence)
  self.assertTrue(self.store.verify())
  self.store.db.execute("UPDATE release_audit SET body='{}' WHERE seq=1")
  self.assertFalse(self.store.verify())

 def test_persistence(self):
  with tempfile.TemporaryDirectory() as path:
   store = releases.ReleaseStore(path + "/evidence.sqlite")
   release = store.state()["release"]
   attempt = store.start_attempt(dict(release_id=release["id"], gate_id="python_hash_lock",
    operator="external.executor", executor="supply_chain", run_reference="LOCK-PERSIST-1"))
   example = releases.example_for(releases.BY_ID["python_hash_lock"], release)
   evidence = store.submit_evidence(dict(release_id=release["id"], gate_id="python_hash_lock",
    attempt_id=attempt["id"], submitter="external.executor", **example))
   store.review(dict(evidence_id=evidence["id"], decision="accept", reviewer="independent.reviewer",
    reason="Verified the complete rehearsal hash lock and clean installation."))
   store.close()
   reopened = releases.ReleaseStore(path + "/evidence.sqlite")
   try:
    state = reopened.state(release["id"])
    self.assertEqual(state["summary"]["complete"], 1)
    self.assertTrue(state["audit_verified"])
   finally: reopened.close()


class SignedRealRelease(unittest.TestCase):
 def setUp(self):
  key = base64.b64encode(b"r" * 32).decode()
  self.store = releases.ReleaseStore(reviewer_keys={
   "external.reviewer": {"key": key, "scopes": ["external_acceptance", "capacity"]},
   "security.reviewer": {"key": key, "scopes": ["security"]},
  })
  state = self.store.create_release(dict(project="medopsglobal", name="Production evidence candidate",
   commit="a" * 40, image="registry.example.com/medopsglobal@sha256:" + "b" * 64,
   target="https://api.medops-test.com", owner="release.owner", synthetic=False))
  self.release = state["release"]

 def tearDown(self): self.store.close()

 def prepare(self, gate="live_ehr"):
  executor = "external_partner" if gate.startswith("live_") else "load_runner"
  attempt = self.store.start_attempt(dict(release_id=self.release["id"], gate_id=gate,
   operator="partner.operator", executor=executor, run_reference="REAL-" + gate + "-1"))
  example = releases.example_for(releases.BY_ID[gate], self.release)
  example["source_uri"] = "https://evidence.partner.test/" + gate + ".json"
  evidence = self.store.submit_evidence(dict(release_id=self.release["id"], gate_id=gate,
   attempt_id=attempt["id"], submitter="partner.operator", **example))
  return evidence

 def signed(self, body, reviewer="external.reviewer", nonce=None):
  raw = json.dumps(body, separators=(",", ":")).encode()
  stamp = str(int(time.time()))
  nonce = nonce or uuid.uuid4().hex
  key = base64.b64decode(self.store.reviewer_keys[reviewer]["key"])
  canonical = "\n".join((stamp, nonce, "POST", "/release/api/review", hashlib.sha256(raw).hexdigest()))
  signature = hmac.new(key, canonical.encode(), hashlib.sha256).hexdigest()
  headers = {"X-Reviewer-Id": reviewer, "X-Reviewer-Timestamp": stamp,
             "X-Reviewer-Nonce": nonce, "X-Reviewer-Signature": signature}
  return raw, headers

 def test_real_review_requires_valid_scoped_signature(self):
  evidence = self.prepare()
  body = dict(evidence_id=evidence["id"], decision="accept", reason="Verified the production receipt and reconciliation.")
  with self.assertRaises(ValueError): self.store.review(body)
  raw, headers = self.signed(body)
  reviewed = self.store.review(body, headers, raw)
  self.assertEqual(reviewed["status"], "accepted")
  self.assertEqual(reviewed["reviews"][0]["verification"], "hmac-sha256")
  state = self.store.state(self.release["id"])
  self.assertEqual(state["summary"]["production_accepted"], 1)
  self.assertFalse(state["summary"]["production_ready"])
  with self.assertRaises(ValueError): self.store.review(body, headers, raw)

 def test_tampered_body_stale_timestamp_and_scope_fail(self):
  evidence = self.prepare("capacity_5000")
  body = dict(evidence_id=evidence["id"], decision="accept", reason="Verified the capacity runner output and raw latency distribution.")
  raw, headers = self.signed(body)
  with self.assertRaises(ValueError): self.store.review(dict(body, decision="reject"), headers, raw)
  headers["X-Reviewer-Timestamp"] = str(int(time.time()) - 1000)
  with self.assertRaises(ValueError): self.store.review(body, headers, raw)
  evidence = self.prepare("live_ehr")
  body = dict(evidence_id=evidence["id"], decision="accept", reason="Reviewed by a reviewer without the required scope.")
  raw, headers = self.signed(body, "security.reviewer")
  with self.assertRaises(ValueError): self.store.review(body, headers, raw)

 def test_real_target_rejects_demo_source_and_identity(self):
  with self.assertRaises(ValueError): self.store.create_release(dict(project="medopsglobal", name="Fake production",
   commit="0" * 40, image="medops@sha256:" + "0" * 64, target="https://staging.example.invalid",
   owner="release.owner", synthetic=False))
  attempt = self.store.start_attempt(dict(release_id=self.release["id"], gate_id="live_ehr",
   operator="partner.operator", executor="external_partner", run_reference="REAL-BAD-SOURCE-1"))
  example = releases.example_for(releases.BY_ID["live_ehr"], self.release)
  with self.assertRaises(ValueError): self.store.submit_evidence(dict(release_id=self.release["id"],
   gate_id="live_ehr", attempt_id=attempt["id"], submitter="partner.operator", **example))


class ReleaseHTTP(unittest.TestCase):
 def setUp(self):
  self.hub = Hub()
  self.server = serve(self.hub, 0)
  threading.Thread(target=self.server.serve_forever, daemon=True).start()
  self.state = self.hub.release_store.state()

 def tearDown(self):
  self.server.shutdown(); self.server.server_close(); self.hub.close()

 def request(self, method, path, body=None, headers=None):
  connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
  headers = dict(headers or {})
  if body is not None: headers.setdefault("Content-Type", "application/json")
  connection.request(method, path, json.dumps(body) if body is not None else None, headers)
  response = connection.getresponse()
  raw = response.read()
  content_type = response.getheader("Content-Type")
  result = json.loads(raw) if raw and content_type.startswith("application/json") else raw
  status = response.status
  connection.close()
  return status, result, response

 def test_assets_state_and_complete_http_lifecycle(self):
  for path in ("/release", "/release.js", "/release.css", "/release.webmanifest", "/release-sw.js", "/release-icon.svg", "/release-icon-192.png", "/release-icon-512.png"):
   status, body, response = self.request("GET", path)
   self.assertEqual(status, 200, path)
  status, state, _ = self.request("GET", "/release/api/state")
  self.assertEqual(status, 200); self.assertEqual(len(state["gates"]), 18)
  gate = next(g for g in state["gates"] if g["id"] == "capacity_5000")
  status, attempt, _ = self.request("POST", "/release/api/attempts", dict(release_id=state["release"]["id"],
   gate_id="capacity_5000", operator="external.executor", executor="load_runner", run_reference="HTTP-CAP-1"))
  self.assertEqual(status, 201)
  status, evidence, _ = self.request("POST", "/release/api/evidence", dict(release_id=state["release"]["id"],
   gate_id="capacity_5000", attempt_id=attempt["id"], submitter="external.executor", **gate["example"]))
  self.assertEqual(status, 201, evidence)
  status, reviewed, _ = self.request("POST", "/release/api/review", dict(evidence_id=evidence["id"],
   decision="accept", reviewer="independent.reviewer", reason="Verified the HTTP rehearsal artifact and thresholds."))
  self.assertEqual(status, 200); self.assertEqual(reviewed["status"], "accepted_demo")
  status, exported, response = self.request("GET", "/release/api/export?release_id=" + state["release"]["id"])
  self.assertEqual(status, 200); self.assertTrue(exported["audit_verified"])
  self.assertIn("attachment", response.getheader("Content-Disposition"))

 def test_real_signed_http_review(self):
  key = base64.b64encode(b"h" * 32).decode()
  self.hub.release_store.reviewer_keys = {"http.reviewer": {"key": key, "scopes": ["external_acceptance"]}}
  status, created, _ = self.request("POST", "/release/api/releases", dict(project="medopsglobal",
   name="Signed HTTP candidate", commit="c" * 40, image="registry.test/medopsglobal@sha256:" + "d" * 64,
   target="https://api.medops-test.com", owner="release.owner", synthetic=False))
  self.assertEqual(status, 201)
  release = created["release"]
  status, attempt, _ = self.request("POST", "/release/api/attempts", dict(release_id=release["id"],
   gate_id="live_ehr", operator="partner.operator", executor="external_partner", run_reference="SIGNED-HTTP-EHR-1"))
  self.assertEqual(status, 201)
  example = next(g["example"] for g in created["gates"] if g["id"] == "live_ehr")
  example["source_uri"] = "https://evidence.partner.test/ehr.json"
  status, evidence, _ = self.request("POST", "/release/api/evidence", dict(release_id=release["id"],
   gate_id="live_ehr", attempt_id=attempt["id"], submitter="partner.operator", **example))
  self.assertEqual(status, 201, evidence)
  body = dict(evidence_id=evidence["id"], decision="accept", reviewer="http.reviewer",
   reason="Independently verified the signed HTTP evidence artifact and receipt.")
  raw = json.dumps(body).encode(); stamp = str(int(time.time())); nonce = uuid.uuid4().hex
  canonical = "\n".join((stamp, nonce, "POST", "/release/api/review", hashlib.sha256(raw).hexdigest()))
  signature = hmac.new(b"h" * 32, canonical.encode(), hashlib.sha256).hexdigest()
  headers = {"X-Reviewer-Id": "http.reviewer", "X-Reviewer-Timestamp": stamp,
             "X-Reviewer-Nonce": nonce, "X-Reviewer-Signature": signature}
  status, reviewed, _ = self.request("POST", "/release/api/review", body, headers)
  self.assertEqual(status, 200, reviewed); self.assertEqual(reviewed["status"], "accepted")
  status, state, _ = self.request("GET", "/release/api/state?release_id=" + release["id"])
  self.assertEqual(state["summary"]["production_accepted"], 1)

 def test_invalid_gate_and_bad_evidence_return_422(self):
  status, result, _ = self.request("POST", "/release/api/attempts", dict(release_id=self.state["release"]["id"],
   gate_id="not-a-gate", operator="external.executor", executor="manual", run_reference="BAD-1"))
  self.assertEqual(status, 422); self.assertIn("Unknown", result["error"])
  status, result, _ = self.request("POST", "/release/api/nope", {})
  self.assertEqual(status, 404)


if __name__ == "__main__": unittest.main()
