"""External dependency and release-evidence control plane.

The local rehearsal workflow is deliberately explicit about its limits. Real
releases require HMAC-authenticated independent reviewers; no review deploys or
authorizes a release. Runtime remains Python standard library only.
"""

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from urllib.parse import urlsplit

ZERO = "0" * 64
SCHEMA = """
CREATE TABLE IF NOT EXISTS releases(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, name TEXT NOT NULL,
 "commit" TEXT NOT NULL, image TEXT NOT NULL, target TEXT NOT NULL,
 owner TEXT NOT NULL, synthetic INTEGER NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts(
 id TEXT PRIMARY KEY, release_id TEXT NOT NULL, gate_id TEXT NOT NULL,
 operator TEXT NOT NULL, executor TEXT NOT NULL, run_reference TEXT NOT NULL,
 mode TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL,
 UNIQUE(release_id,gate_id,run_reference)
);
CREATE TABLE IF NOT EXISTS evidence(
 id TEXT PRIMARY KEY, release_id TEXT NOT NULL, gate_id TEXT NOT NULL,
 attempt_id TEXT NOT NULL, submitter TEXT NOT NULL, source_uri TEXT NOT NULL,
 artifact_sha256 TEXT NOT NULL, observed_at TEXT NOT NULL, expires_at TEXT NOT NULL,
 created REAL NOT NULL, facts TEXT NOT NULL, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews(
 id TEXT PRIMARY KEY, evidence_id TEXT NOT NULL, reviewer TEXT NOT NULL,
 decision TEXT NOT NULL, reason TEXT NOT NULL, verification TEXT NOT NULL,
 signature_sha256 TEXT NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS review_nonces(
 reviewer TEXT NOT NULL, nonce TEXT NOT NULL, created REAL NOT NULL,
 PRIMARY KEY(reviewer,nonce)
);
CREATE TABLE IF NOT EXISTS release_audit(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, release_id TEXT NOT NULL,
 actor TEXT NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL,
 created REAL NOT NULL, previous TEXT NOT NULL, event_hash TEXT NOT NULL,
 body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_release ON evidence(release_id,gate_id,created);
CREATE INDEX IF NOT EXISTS attempts_release ON attempts(release_id,gate_id,created);
CREATE INDEX IF NOT EXISTS audit_release ON release_audit(release_id,seq);
"""

GROUPS = {
 "external": "Live external acceptance",
 "clinical": "Clinical and regulatory acceptance",
 "governance": "Independent governance sign-offs",
 "operations": "Capacity and recovery",
 "security": "Remote security execution",
 "supply": "Framework and supply chain",
}


def gate(ident, name, group, scope, validator, age, requirements):
 return dict(id=ident, name=name, group=group, group_name=GROUPS[group], scope=scope,
             validator=validator, max_age_days=age, requirements=requirements)


BINDING = "Exact release commit, image and target"
GATES = [
 gate("live_ehr", "Live EHR acceptance", "external", "external_acceptance", "live", 90,
      [BINDING, "Production transaction and external receipt", "Reconciled result and independent acceptance"]),
 gate("live_clearinghouse", "Live clearinghouse acceptance", "external", "external_acceptance", "live", 90,
      [BINDING, "Production exchange and external receipt", "Reconciled result and independent acceptance"]),
 gate("live_payer", "Live payer acceptance", "external", "external_acceptance", "live", 90,
      [BINDING, "Production payer exchange and receipt", "Reconciled result and independent acceptance"]),
 gate("live_merchant", "Live merchant acceptance", "external", "external_acceptance", "live", 90,
      [BINDING, "Merchant transaction and processor receipt", "Reconciled result and independent acceptance"]),
 gate("live_tigerbeetle", "Production TigerBeetle acceptance", "external", "external_acceptance", "live", 90,
      [BINDING, "Production replica transfer and readback", "Independent balance reconciliation"]),
 gate("cms_my2026", "Official CMS / MY2026 package tests", "clinical", "cms", "cms", 90,
      [BINDING, "Official MY2026 package digest", "Zero test failures"]),
 gate("clinical_approval", "Independent clinical approval", "clinical", "clinical", "approval", 180,
      [BINDING, "Independent clinical scope and signed report", "No open findings"]),
 gate("coding_approval", "Independent coding approval", "clinical", "coding", "approval", 180,
      [BINDING, "Independent coding scope and signed report", "No open findings"]),
 gate("actuarial_approval", "Independent actuarial approval", "clinical", "actuarial", "approval", 180,
      [BINDING, "Independent actuarial scope and signed report", "No open findings"]),
 gate("hipaa_signoff", "Independent HIPAA sign-off", "governance", "hipaa", "approval", 180,
      [BINDING, "Independent HIPAA assessment", "No open findings"]),
 gate("privacy_signoff", "Independent privacy sign-off", "governance", "privacy", "approval", 180,
      [BINDING, "Independent privacy assessment", "No open findings"]),
 gate("security_signoff", "Independent security sign-off", "governance", "security", "approval", 180,
      [BINDING, "Independent security assessment", "No open findings"]),
 gate("capacity_5000", "5,000-user production-like capacity", "operations", "capacity", "capacity", 31,
      [BINDING, "≥5,000 users, ≥3 tenants, ≥300 seconds", "Zero errors and p95 ≤2,000 ms"]),
 gate("recovery_multiregion", "Independently reviewed multi-region restore", "operations", "recovery", "recovery", 31,
      [BINDING, "RPO ≤300 seconds and RTO ≤1,800 seconds", "Independent restore, financial reconciliation, zero duplicates"]),
 gate("github_codeql", "Remote GitHub CodeQL execution", "security", "security", "codeql", 31,
      [BINDING, "Successful remote GitHub Actions run at release commit", "Verifiable run and artifact digest"]),
 gate("github_trivy", "Remote GitHub Trivy execution", "security", "security", "trivy", 31,
      [BINDING, "Successful remote scan of the exact release image", "Verifiable run and artifact digest"]),
 gate("mobile_advisories", "Framework-compatible mobile advisory remediation", "supply", "mobile", "mobile", 31,
      [BINDING, "Zero high/critical and remaining moderate advisories", "Framework-compatible tests and iOS/Android bundles"]),
 gate("python_hash_lock", "Full transitive Python hash lock", "supply", "supply_chain", "python", 31,
      [BINDING, "Complete hash lock and clean installation", "Dependency and immutable-reference gates"]),
]
BY_ID = {g["id"]: g for g in GATES}
EXECUTORS = {"external_partner", "github_actions", "load_runner", "recovery_runner", "security_reviewer", "supply_chain", "manual"}
DEMO_REVIEWERS = {"independent.reviewer": {"display_name": "Independent rehearsal reviewer", "scopes": ["*"]}}
SECRET_WORDS = ("token", "secret", "password", "authorization", "private_key", "credential")


def packed(value):
 return json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def sha(value):
 return hashlib.sha256(value.encode()).hexdigest()


def require(ok, message="Invalid release evidence"):
 if not ok:
  raise ValueError(message)


def text(value, name, low=1, high=180):
 require(isinstance(value, str) and low <= len(value.strip()) <= high, "Invalid " + name)
 return value.strip()


def boolean(facts, name):
 require(facts.get(name) is True, name + " must be true")


def integer(facts, name, low=0, high=10**9):
 value = facts.get(name)
 require(isinstance(value, int) and not isinstance(value, bool) and low <= value <= high, "Invalid " + name)
 return value


def digest64(value, name="artifact digest"):
 require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value), "Invalid " + name)
 return value


def timestamp(value, name="observed_at"):
 require(isinstance(value, str) and len(value) <= 60, "Invalid " + name)
 try:
  parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
 except ValueError:
  raise ValueError("Invalid " + name)
 require(parsed.tzinfo is not None, name + " requires a timezone")
 return parsed.astimezone(dt.timezone.utc)


def iso(value):
 return value.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def clean(value, depth=0):
 if depth > 8:
  return "<depth-limited>"
 if isinstance(value, dict):
  return {str(k): "<redacted>" if any(word in str(k).lower() for word in SECRET_WORDS) else clean(v, depth + 1) for k, v in value.items()}
 if isinstance(value, list):
  return [clean(v, depth + 1) for v in value[:500]]
 return value


def valid_url(value, name, allow_invalid=False):
 require(isinstance(value, str) and len(value) <= 1000, "Invalid " + name)
 parts = urlsplit(value)
 require(parts.scheme == "https" and parts.hostname and not parts.username and not parts.password and not parts.query and not parts.fragment, "Invalid " + name)
 if not allow_invalid:
  require(not parts.hostname.endswith(".invalid") and not parts.hostname.endswith(".example"), name + " must be a real external HTTPS location")
 return value


def binding(facts, release):
 require(facts.get("commit") == release["commit"], "Evidence commit does not match release")
 require(facts.get("image") == release["image"], "Evidence image does not match release")
 require(facts.get("target") == release["target"], "Evidence target does not match release")


def validate_facts(kind, facts, release):
 require(isinstance(facts, dict) and len(facts) <= 64, "Invalid evidence facts")
 def reject_secrets(value, depth=0):
  require(depth <= 8, "Evidence nesting is too deep")
  if isinstance(value, dict):
   for key, item in value.items():
    require(not any(word in str(key).lower() for word in SECRET_WORDS), "Secret-bearing fields are not accepted as evidence")
    reject_secrets(item, depth + 1)
  elif isinstance(value, list):
   require(len(value) <= 200, "Evidence list is too large")
   for item in value: reject_secrets(item, depth + 1)
 reject_secrets(facts)
 common = {"commit", "image", "target"}
 fields = {
  "live": {"production", "accepted", "reconciled", "partner", "receipt", "ticket", "transactions"},
  "cms": {"official_package", "tests_passed", "package", "package_sha256", "failures"},
  "approval": {"approved", "independent", "scope", "report_sha256", "open_findings"},
  "capacity": {"users", "tenants", "duration_seconds", "errors", "p95_ms", "production_like"},
  "recovery": {"rpo_seconds", "rto_seconds", "regions", "duplicate_postings", "multi_region", "independent_restore", "financial_reconciliation"},
  "codeql": {"remote", "run_id", "run_url", "head_sha", "workflow", "conclusion", "result_sha256"},
  "trivy": {"remote", "run_id", "run_url", "head_sha", "workflow", "conclusion", "result_sha256", "scanned_image"},
  "mobile": {"critical_advisories", "high_advisories", "moderate_advisories", "framework_compatible", "npm_tests_passed", "ios_bundle", "android_bundle", "lockfile_sha256"},
  "python": {"full_transitive", "direct_pins_exact", "dependency_audit_clean", "clean_install_verified", "immutable_actions", "immutable_images", "supply_chain_gate_passed", "lockfile_sha256"},
 }
 require(kind in fields and set(facts) == common | fields[kind], "Evidence fields do not match the gate schema")
 binding(facts, release)
 if kind == "live":
  boolean(facts, "production"); boolean(facts, "accepted"); boolean(facts, "reconciled")
  text(facts.get("partner"), "partner"); text(facts.get("receipt"), "receipt")
  text(facts.get("ticket"), "external ticket"); integer(facts, "transactions", 1, 1000000)
 elif kind == "cms":
  boolean(facts, "official_package"); boolean(facts, "tests_passed")
  require("MY2026" in text(facts.get("package"), "official package").upper().replace(" ", ""), "Official MY2026 package required")
  digest64(facts.get("package_sha256"), "package digest"); integer(facts, "failures", 0, 0)
 elif kind == "approval":
  boolean(facts, "approved"); boolean(facts, "independent")
  text(facts.get("scope"), "approval scope"); digest64(facts.get("report_sha256"), "report digest")
  integer(facts, "open_findings", 0, 0)
 elif kind == "capacity":
  integer(facts, "users", 5000, 10000000); integer(facts, "tenants", 3, 100000)
  integer(facts, "duration_seconds", 300, 86400); integer(facts, "errors", 0, 0)
  integer(facts, "p95_ms", 0, 2000); boolean(facts, "production_like")
 elif kind == "recovery":
  integer(facts, "rpo_seconds", 0, 300); integer(facts, "rto_seconds", 0, 1800)
  integer(facts, "regions", 2, 100); integer(facts, "duplicate_postings", 0, 0)
  boolean(facts, "multi_region"); boolean(facts, "independent_restore"); boolean(facts, "financial_reconciliation")
 elif kind in ("codeql", "trivy"):
  boolean(facts, "remote")
  integer(facts, "run_id", 1, 10**15)
  run_url = valid_url(facts.get("run_url"), "GitHub run URL", release["synthetic"])
  require(re.search(r"^https://github\.com/[^/]+/[^/]+/actions/runs/[0-9]+$", run_url), "Invalid GitHub Actions run URL")
  require(facts.get("head_sha") == release["commit"], "Workflow commit does not match release")
  expected = "CodeQL" if kind == "codeql" else "Trivy"
  require(facts.get("workflow") == expected and facts.get("conclusion") == "success", expected + " run must complete successfully")
  digest64(facts.get("result_sha256"), "workflow result digest")
  if kind == "trivy":
   require(facts.get("scanned_image") == release["image"], "Trivy scanned image does not match release")
 elif kind == "mobile":
  for name in ("critical_advisories", "high_advisories", "moderate_advisories"):
   integer(facts, name, 0, 0)
  boolean(facts, "framework_compatible"); boolean(facts, "npm_tests_passed")
  boolean(facts, "ios_bundle"); boolean(facts, "android_bundle")
  digest64(facts.get("lockfile_sha256"), "mobile lockfile digest")
 elif kind == "python":
  boolean(facts, "full_transitive"); boolean(facts, "direct_pins_exact")
  boolean(facts, "dependency_audit_clean"); boolean(facts, "clean_install_verified")
  boolean(facts, "immutable_actions"); boolean(facts, "immutable_images"); boolean(facts, "supply_chain_gate_passed")
  digest64(facts.get("lockfile_sha256"), "Python hash-lock digest")
 else:
  raise ValueError("Unknown evidence validator")


def example_for(definition, release):
 facts = dict(commit=release["commit"], image=release["image"], target=release["target"])
 kind = definition["validator"]
 if kind == "live":
  facts.update(production=True, accepted=True, reconciled=True, partner=definition["name"].replace(" acceptance", ""),
               receipt="EXT-RECEIPT-001", ticket="EXT-TICKET-001", transactions=2)
 elif kind == "cms":
  facts.update(official_package=True, tests_passed=True, package="CMS MY2026 official encounter package",
               package_sha256="1" * 64, failures=0)
 elif kind == "approval":
  facts.update(approved=True, independent=True, scope=definition["name"], report_sha256="2" * 64, open_findings=0)
 elif kind == "capacity":
  facts.update(users=5000, tenants=3, duration_seconds=300, errors=0, p95_ms=1500, production_like=True)
 elif kind == "recovery":
  facts.update(rpo_seconds=300, rto_seconds=1800, regions=2, duplicate_postings=0,
               multi_region=True, independent_restore=True, financial_reconciliation=True)
 elif kind in ("codeql", "trivy"):
  facts.update(remote=True, run_id=10001, run_url="https://github.com/munisp/medopsglobal/actions/runs/10001",
               head_sha=release["commit"], workflow="CodeQL" if kind == "codeql" else "Trivy",
               conclusion="success", result_sha256="3" * 64)
  if kind == "trivy": facts["scanned_image"] = release["image"]
 elif kind == "mobile":
  facts.update(critical_advisories=0, high_advisories=0, moderate_advisories=0,
               framework_compatible=True, npm_tests_passed=True, ios_bundle=True, android_bundle=True,
               lockfile_sha256="4" * 64)
 elif kind == "python":
  facts.update(full_transitive=True, direct_pins_exact=True, dependency_audit_clean=True,
               clean_install_verified=True, immutable_actions=True, immutable_images=True,
               supply_chain_gate_passed=True, lockfile_sha256="5" * 64)
 return dict(source_uri="https://evidence.example.invalid/" + definition["id"] + ".json",
             artifact_sha256="6" * 64, observed_at=iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)),
             facts=facts)


class ReleaseStore:
 def __init__(self, filename=":memory:", reviewer_keys=None):
  self.lock = threading.RLock()
  self.db = sqlite3.connect(filename, check_same_thread=False, timeout=8)
  self.db.row_factory = sqlite3.Row
  self.db.executescript(SCHEMA)
  if reviewer_keys is None:
   raw = os.getenv("INTEGRATIONHUB_REVIEWER_KEYS", "{}")
   try: reviewer_keys = json.loads(raw)
   except json.JSONDecodeError: raise RuntimeError("INTEGRATIONHUB_REVIEWER_KEYS must be valid JSON")
  require(isinstance(reviewer_keys, dict), "Reviewer configuration must be an object")
  self.reviewer_keys = reviewer_keys
  with self.lock:
   if not self.db.execute("SELECT 1 FROM releases LIMIT 1").fetchone():
    self.create_release(dict(project="medopsglobal", name="External release rehearsal",
      commit="0" * 40, image="medopsglobal@sha256:" + "0" * 64,
      target="https://staging.example.invalid", owner="local.operator", synthetic=True))

 def close(self):
  self.db.close()

 def _audit(self, db, release_id, actor, action, subject, body):
  previous_row = db.execute("SELECT event_hash FROM release_audit ORDER BY seq DESC LIMIT 1").fetchone()
  previous = previous_row[0] if previous_row else ZERO
  created = time.time()
  cleaned = packed(clean(body))
  event = dict(release_id=release_id, actor=actor, action=action, subject=subject,
               created=created, previous=previous, body=cleaned)
  event_hash = sha(previous + packed(event))
  db.execute("INSERT INTO release_audit(release_id,actor,action,subject,created,previous,event_hash,body) VALUES(?,?,?,?,?,?,?,?)",
             (release_id, actor, action, subject, created, previous, event_hash, cleaned))

 def _release(self, db, ident):
  row = db.execute("SELECT * FROM releases WHERE id=?", (ident,)).fetchone()
  require(row, "Unknown release")
  result = dict(row); result["synthetic"] = bool(result["synthetic"])
  return result

 def create_release(self, body):
  project = text(body.get("project"), "project", 2, 64).lower()
  require(re.fullmatch(r"[a-z0-9][a-z0-9-]{1,63}", project), "Invalid project slug")
  name = text(body.get("name"), "release name", 3, 120)
  commit = text(body.get("commit"), "commit", 40, 40).lower()
  require(re.fullmatch(r"[0-9a-f]{40}", commit), "Commit must be a full 40-character SHA")
  image = text(body.get("image"), "image", 20, 500)
  require(re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image), "Image must use an immutable sha256 digest")
  synthetic = body.get("synthetic")
  require(isinstance(synthetic, bool), "Synthetic flag must be explicit")
  target = valid_url(body.get("target"), "release target", synthetic)
  owner = text(body.get("owner"), "release owner", 3, 120)
  if not synthetic:
   require(commit != "0" * 40 and not image.endswith(ZERO), "Real release cannot use rehearsal identifiers")
  ident = uuid.uuid4().hex
  with self.lock, self.db:
   self.db.execute("BEGIN IMMEDIATE")
   self.db.execute("INSERT INTO releases VALUES(?,?,?,?,?,?,?,?,?)",
                   (ident, project, name, commit, image, target, owner, int(synthetic), time.time()))
   self._audit(self.db, ident, owner, "release.created", ident,
               dict(project=project, name=name, commit=commit, image=image, target=target, synthetic=synthetic))
  return self.state(ident)

 def start_attempt(self, body):
  release_id = text(body.get("release_id"), "release", 32, 32)
  gate_id = text(body.get("gate_id"), "gate", 3, 80)
  require(gate_id in BY_ID, "Unknown release gate")
  operator = text(body.get("operator"), "operator", 3, 120)
  executor = text(body.get("executor"), "executor", 3, 40)
  require(executor in EXECUTORS, "Unknown executor")
  reference = text(body.get("run_reference"), "run reference", 3, 160)
  with self.lock, self.db:
   self.db.execute("BEGIN IMMEDIATE")
   release = self._release(self.db, release_id)
   old = self.db.execute("SELECT * FROM attempts WHERE release_id=? AND gate_id=? AND run_reference=?", (release_id, gate_id, reference)).fetchone()
   if old:
    require(old["operator"] == operator and old["executor"] == executor, "Run reference already belongs to another attempt")
    return dict(old)
   mode = "synthetic" if release["synthetic"] else "external"
   ident = uuid.uuid4().hex
   self.db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?)",
                   (ident, release_id, gate_id, operator, executor, reference, mode, "running", time.time()))
   self._audit(self.db, release_id, operator, "attempt.started", ident,
               dict(gate_id=gate_id, executor=executor, run_reference=reference, mode=mode))
   return dict(self.db.execute("SELECT * FROM attempts WHERE id=?", (ident,)).fetchone())

 def submit_evidence(self, body):
  release_id = text(body.get("release_id"), "release", 32, 32)
  gate_id = text(body.get("gate_id"), "gate", 3, 80)
  attempt_id = text(body.get("attempt_id"), "attempt", 32, 32)
  require(gate_id in BY_ID, "Unknown release gate")
  submitter = text(body.get("submitter"), "submitter", 3, 120)
  with self.lock, self.db:
   self.db.execute("BEGIN IMMEDIATE")
   release = self._release(self.db, release_id)
   attempt = self.db.execute("SELECT * FROM attempts WHERE id=? AND release_id=? AND gate_id=?", (attempt_id, release_id, gate_id)).fetchone()
   require(attempt and attempt["status"] == "running", "Attempt is not awaiting evidence")
   require(not self.db.execute("SELECT 1 FROM evidence WHERE attempt_id=?", (attempt_id,)).fetchone(), "Attempt already has evidence")
   source = valid_url(body.get("source_uri"), "evidence source", release["synthetic"])
   artifact = digest64(body.get("artifact_sha256"))
   if not release["synthetic"]: require(artifact != ZERO, "Real evidence digest cannot be zero")
   observed = timestamp(body.get("observed_at"))
   now = dt.datetime.now(dt.timezone.utc)
   require(observed <= now + dt.timedelta(minutes=5), "Evidence observation cannot be in the future")
   require(observed >= now - dt.timedelta(days=365), "Evidence is too old to enter this workflow")
   facts = body.get("facts")
   validate_facts(BY_ID[gate_id]["validator"], facts, release)
   packed(facts)
   ident = uuid.uuid4().hex
   expires = observed + dt.timedelta(days=BY_ID[gate_id]["max_age_days"])
   self.db.execute("INSERT INTO evidence(id,release_id,gate_id,attempt_id,submitter,source_uri,artifact_sha256,observed_at,expires_at,created,facts,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending')",
                   (ident, release_id, gate_id, attempt_id, submitter, source, artifact, iso(observed), iso(expires), time.time(), packed(facts)))
   self.db.execute("UPDATE attempts SET status='evidence_submitted' WHERE id=?", (attempt_id,))
   self._audit(self.db, release_id, submitter, "evidence.submitted", ident,
               dict(gate_id=gate_id, attempt_id=attempt_id, source_uri=source, artifact_sha256=artifact,
                    observed_at=iso(observed), expires_at=iso(expires), facts=facts))
   return self._evidence(self.db, ident)

 def _reviewer_config(self, reviewer):
  config = self.reviewer_keys.get(reviewer)
  require(isinstance(config, dict), "Unknown reviewer")
  scopes = config.get("scopes")
  require(isinstance(scopes, list) and scopes and all(isinstance(s, str) for s in scopes), "Reviewer scopes must be configured")
  return config

 def _authenticate_review(self, headers, raw):
  lower = {str(k).lower(): str(v) for k, v in headers.items()}
  reviewer = lower.get("x-reviewer-id", "")
  stamp, nonce, signature = lower.get("x-reviewer-timestamp", ""), lower.get("x-reviewer-nonce", ""), lower.get("x-reviewer-signature", "")
  require(re.fullmatch(r"[0-9]{10}", stamp) and abs(time.time() - int(stamp)) <= 300, "Reviewer timestamp is stale")
  require(re.fullmatch(r"[A-Za-z0-9._:-]{16,100}", nonce), "Invalid reviewer nonce")
  require(re.fullmatch(r"[0-9a-f]{64}", signature), "Invalid reviewer signature")
  config = self._reviewer_config(reviewer)
  try: secret = base64.b64decode(config.get("key", ""), validate=True)
  except Exception: secret = str(config.get("key", "")).encode()
  require(len(secret) >= 32, "Reviewer key must contain at least 32 bytes")
  canonical = "\n".join((stamp, nonce, "POST", "/release/api/review", hashlib.sha256(raw).hexdigest()))
  expected = hmac.new(secret, canonical.encode(), hashlib.sha256).hexdigest()
  require(hmac.compare_digest(expected, signature), "Reviewer signature verification failed")
  return reviewer, config, nonce, sha(signature)

 def review(self, body, headers=None, raw=b""):
  evidence_id = text(body.get("evidence_id"), "evidence", 32, 32)
  decision = text(body.get("decision"), "decision", 4, 10)
  require(decision in ("accept", "reject"), "Decision must be accept or reject")
  reason = text(body.get("reason"), "review rationale", 5, 2000)
  with self.lock, self.db:
   self.db.execute("BEGIN IMMEDIATE")
   row = self.db.execute("SELECT * FROM evidence WHERE id=?", (evidence_id,)).fetchone()
   require(row and row["status"] == "pending", "Evidence is not awaiting review")
   release = self._release(self.db, row["release_id"])
   if release["synthetic"]:
    reviewer = text(body.get("reviewer"), "reviewer", 3, 120)
    require(reviewer in DEMO_REVIEWERS, "Unknown rehearsal reviewer")
    config = DEMO_REVIEWERS[reviewer]
    verification, nonce, signature_hash = "demo-unauthenticated", "", ""
   else:
    try: signed_body = json.loads(raw.decode())
    except (UnicodeError, json.JSONDecodeError): raise ValueError("Signed review body is invalid")
    require(signed_body == body, "Signed bytes do not match the review request")
    reviewer, config, nonce, signature_hash = self._authenticate_review(headers or {}, raw)
    verification = "hmac-sha256"
   require(reviewer != row["submitter"] and reviewer != release["owner"], "Reviewer must be independent of submitter and release owner")
   require("*" in config["scopes"] or BY_ID[row["gate_id"]]["scope"] in config["scopes"], "Reviewer lacks this approval scope")
   if decision == "accept":
    require(timestamp(row["expires_at"], "expires_at") > dt.datetime.now(dt.timezone.utc), "Expired evidence cannot be accepted")
   if nonce:
    try: self.db.execute("INSERT INTO review_nonces VALUES(?,?,?)", (reviewer, nonce, time.time()))
    except sqlite3.IntegrityError: raise ValueError("Reviewer nonce was already used")
   status = "rejected" if decision == "reject" else ("accepted_demo" if release["synthetic"] else "accepted")
   review_id = uuid.uuid4().hex
   self.db.execute("INSERT INTO reviews VALUES(?,?,?,?,?,?,?,?)",
                   (review_id, evidence_id, reviewer, decision, reason, verification, signature_hash, time.time()))
   self.db.execute("UPDATE evidence SET status=? WHERE id=?", (status, evidence_id))
   self.db.execute("UPDATE attempts SET status=? WHERE id=?", (status, row["attempt_id"]))
   self._audit(self.db, row["release_id"], reviewer, "evidence." + decision + "ed", evidence_id,
               dict(gate_id=row["gate_id"], decision=decision, reason=reason, verification=verification,
                    signature_sha256=signature_hash))
   return self._evidence(self.db, evidence_id)

 def _evidence(self, db, ident):
  row = db.execute("SELECT * FROM evidence WHERE id=?", (ident,)).fetchone()
  require(row, "Unknown evidence")
  result = dict(row); result["facts"] = json.loads(result["facts"])
  result["reviews"] = [dict(r) for r in db.execute("SELECT * FROM reviews WHERE evidence_id=? ORDER BY created", (ident,))]
  return result

 def verify(self):
  with self.lock:
   rows = list(self.db.execute("SELECT * FROM release_audit ORDER BY seq"))
  previous, expected = ZERO, 1
  for row in rows:
   if row["seq"] != expected or row["previous"] != previous: return False
   event = dict(release_id=row["release_id"], actor=row["actor"], action=row["action"], subject=row["subject"],
                created=row["created"], previous=row["previous"], body=row["body"])
   if not hmac.compare_digest(row["event_hash"], sha(previous + packed(event))): return False
   previous, expected = row["event_hash"], expected + 1
  return True

 def _release_summary(self, db, row):
  release = dict(row); release["synthetic"] = bool(release["synthetic"])
  now = iso(dt.datetime.now(dt.timezone.utc))
  accepted = db.execute("SELECT COUNT(DISTINCT gate_id) FROM evidence WHERE release_id=? AND status IN ('accepted','accepted_demo') AND expires_at>?", (release["id"], now)).fetchone()[0]
  pending = db.execute("SELECT COUNT(DISTINCT gate_id) FROM evidence WHERE release_id=? AND status='pending' AND expires_at>?", (release["id"], now)).fetchone()[0]
  release.update(complete=accepted, review=pending, total=len(GATES))
  return release

 def state(self, release_id=None):
  with self.lock:
   releases = [self._release_summary(self.db, r) for r in self.db.execute("SELECT * FROM releases ORDER BY created DESC")]
   if release_id is None: release_id = releases[0]["id"]
   release = self._release(self.db, release_id)
   attempts = [dict(r) for r in self.db.execute("SELECT * FROM attempts WHERE release_id=? ORDER BY created DESC", (release_id,))]
   evidence = [self._evidence(self.db, r["id"]) for r in self.db.execute("SELECT id FROM evidence WHERE release_id=? ORDER BY created DESC", (release_id,))]
   audit = [dict(r, body=json.loads(r["body"])) for r in self.db.execute("SELECT * FROM release_audit WHERE release_id=? ORDER BY seq DESC LIMIT 100", (release_id,))]
  now = dt.datetime.now(dt.timezone.utc)
  gate_rows = []
  for definition in GATES:
   items = [e for e in evidence if e["gate_id"] == definition["id"]]
   current_accepted = next((e for e in items if e["status"] in ("accepted", "accepted_demo") and timestamp(e["expires_at"]) > now), None)
   expired_accepted = next((e for e in items if e["status"] in ("accepted", "accepted_demo")), None)
   pending = next((e for e in items if e["status"] == "pending" and timestamp(e["expires_at"]) > now), None)
   expired_pending = next((e for e in items if e["status"] == "pending"), None)
   attempt = next((a for a in attempts if a["gate_id"] == definition["id"]), None)
   if current_accepted: status = current_accepted["status"]
   elif pending: status = "review"
   elif expired_accepted or expired_pending: status = "expired"
   elif items and items[0]["status"] == "rejected": status = "rejected"
   elif attempt and attempt["status"] == "running": status = "running"
   else: status = "blocked"
   public = {k: v for k, v in definition.items() if k != "validator"}
   public.update(status=status, latest_attempt=attempt or None, latest_evidence=items[0] if items else None,
                 example=example_for(definition, release))
   gate_rows.append(public)
  complete = sum(g["status"] in ("accepted", "accepted_demo") for g in gate_rows)
  production = sum(g["status"] == "accepted" for g in gate_rows)
  summary = dict(total=len(GATES), complete=complete, production_accepted=production,
                 review=sum(g["status"] == "review" for g in gate_rows),
                 running=sum(g["status"] == "running" for g in gate_rows),
                 blocked=len(GATES) - complete - sum(g["status"] == "review" for g in gate_rows) - sum(g["status"] == "running" for g in gate_rows),
                 evidence_complete=complete == len(GATES), production_ready=production == len(GATES) and not release["synthetic"],
                 release_authorized=False)
  reviewers = DEMO_REVIEWERS if release["synthetic"] else {k: dict(display_name=v.get("display_name", k), scopes=v.get("scopes", [])) for k, v in self.reviewer_keys.items()}
  return dict(mode="release-evidence-coordination", release=release, releases=releases, gates=gate_rows,
              attempts=attempts, evidence=evidence, audit=audit, audit_verified=self.verify(), summary=summary,
              reviewers=[dict(id=k, display_name=v.get("display_name", k), scopes=v["scopes"]) for k, v in reviewers.items()],
              authenticated_review_required=not release["synthetic"], server_time=iso(now),
              guardrail="Evidence coordination only. No deployment or release authorization is performed. Demo approvals have no production credit.")
