# Simulation API
Use relative URLs on /m/ST/finance (replace ST with any market except LAB). GET finance/state returns snapshot. POST finance/{action} with JSON returns {"result":object,"state":snapshot} or {"error":"message"} (400,403,409,422). No real credentials. All amounts in integer minor units. Each reset via POST api/clear {"confirm":"CLEAR SIMULATION"} clears the whole market including existing profile fixtures.

Snapshot keys
- market, currency, digits (0 or 2), rail (string), clock (virtual minutes starting 0), mode ("simulation")
- banks list of {id,name,reserves,position,online}. id A, B, ... . Positive position is due to bank.
- accounts list of {id,name,bank,balance,held,available}. IDs A1 B1 etc.
- transfers most recent first list of {ref,source,target,amount,status,fault,settled,due} status pending, credited, failed, reversed. ref DEMO- followed by 1-32 alphanumeric or hyphen. due is virtual minute. 
- journal most recent first list of {ref,bank,debit,credit,amount,kind}. Each row a balanced pair.
- reconciliation {status,issues:[{ref,kind,expected,actual}],matched,pending}. status clean, pending or mismatch
- settlements most recent first list of {id,count,net} where net maps bank ID to signed amount.
- grants list of {id,account,client,scope,expires,status}. client wa, pay, ins, bank. scope balance or history. status active, revoked, expired.
- faults list of supported strings.
Actions
- transfer {ref,source,target,amount,fault} between different banks only. faults success, decline, timeout-credit, timeout-fail, lost-reply, unknown, duplicate-event, missing-statement, amount-mismatch. HTTP 200 for accepted lab command incl lost-reply returns result.outcome='unknown' and pending until inquiry.
- tick {minutes:2} advances virtual time and runs recovery automatically. recover {} polls due items. unknown stays pending. resolve {ref,outcome:'credited'|'failed'} injects definitive simulated switch status for unknown, followed by recovery.
- settle {} deferred net settlement of confirmed transfers. reverse {ref} before settlement only.
- availability {bank,online:boolean} ; liquidity {bank,amount} positive reserve top-up.
- account {bank,name,amount} synthetic customer label e.g. Demo 4, positive opening amount
- reconcile {} compares switch statement to journal. repair {ref} corrects injected statement faults from switch truth.
- consent {account,client,scope,minutes} 1..1440 ; revoke {id} ; read {id,client,scope} returns scoped data under result. Grant IDs are simulated references only.

Additional options
- transfer optionally takes gross (boolean). True is supported with success only and posts immediately. Inadequate reserves roll back the transfer. Reuse the same intent and reference for retry. A different intent conflicts.
- schedule {minutes:2} schedules or replaces one netting window. Tick advances virtual time. A blocked window records its reason and retains pending obligations.
- compare {currency:"STN",rows:[{ref:"DEMO-001",amount:30000}]} compares an independent synthetic statement and returns only result. No data is saved. Repeated references are refused. Enter the full list of credits still effective across all batches.
- read also returns result only, never the operator state. Grant IDs are synthetic. This local process assumes one trusted operator and is not a network service.
- Reset using the relative api/clear action while on the finance page clears all market state. Never reuse a live credential or customer identifier. New funding and account operations create new entries each time. Only transfer has replay semantics.


# External release evidence API

These global routes are available only when the server runs a `Hub`, not an isolated market `Engine`. They retain the server's loopback Host, Origin, Sec-Fetch-Site, JSON, and 512 KiB request limits. Responses use `Cache-Control: no-store`. Validation failures return HTTP 422 with `{"error":"...","accepted":false}`. No route deploys a release or calls an arbitrary evidence URL.

## Snapshot and export

- `GET /release/api/state` selects the newest release. Add `?release_id=<32-character id>` for a specific target.
- `GET /release/api/export?release_id=<id>` returns the same machine-readable package with an attachment header.

A snapshot includes the immutable release, release summaries, all 18 gate definitions and examples, attempts, evidence and reviews, up to 100 audit events, summary counts, reviewer public metadata, and `audit_verified`. Gate states are `blocked`, `running`, `review`, `accepted_demo`, `accepted`, `rejected`, or `expired`. `accepted_demo` never counts toward production acceptance.

## Register an immutable target

`POST /release/api/releases`

```json
{
  "project": "medopsglobal",
  "name": "Production evidence candidate",
  "commit": "40 lowercase hexadecimal characters",
  "image": "registry/repository@sha256:64-lowercase-hex-characters",
  "target": "https://real-target.example.com",
  "owner": "release.owner",
  "synthetic": false
}
```

Project is a lowercase slug. Real targets reject all-zero rehearsal identifiers, `.invalid` and `.example` target hosts. A release cannot be edited; register another when any binding changes.

## Register an external execution attempt

`POST /release/api/attempts`

```json
{
  "release_id": "release id",
  "gate_id": "capacity_5000",
  "operator": "external.executor",
  "executor": "load_runner",
  "run_reference": "CAPACITY-RUN-2026-001"
}
```

Executors are `external_partner`, `github_actions`, `load_runner`, `recovery_runner`, `security_reviewer`, `supply_chain`, and `manual`. Repeating the same release, gate, reference, operator, and executor replays the attempt. A different owner for that reference conflicts. Attempt mode is `synthetic` or `external` according to the release.

## Submit gate-specific evidence

`POST /release/api/evidence`

```json
{
  "release_id": "release id",
  "gate_id": "capacity_5000",
  "attempt_id": "running attempt id",
  "submitter": "external.executor",
  "source_uri": "https://evidence.example.com/capacity.json",
  "artifact_sha256": "64 lowercase hexadecimal characters",
  "observed_at": "2026-12-18T12:00:00Z",
  "facts": {
    "commit": "exact release commit",
    "image": "exact immutable release image",
    "target": "exact release target",
    "users": 5000,
    "tenants": 3,
    "duration_seconds": 300,
    "errors": 0,
    "p95_ms": 1500,
    "production_like": true
  }
}
```

Use the selected gate's `example` in the snapshot as a schema template, not as proof. Every validator requires exact commit/image/target binding. Source URLs must be HTTPS without credentials, query, or fragment. The service does not fetch them; the independent reviewer must retrieve and authenticate the source artifact. Observation cannot be more than five minutes in the future or more than 365 days old. Acceptance after the gate's freshness window is prohibited.

Additional fact contracts:

- **Live gates:** `production`, `accepted`, and `reconciled` true; `partner`, `receipt`, `ticket`, and at least one `transactions`.
- **CMS:** `official_package` and `tests_passed` true, an MY2026 `package`, `package_sha256`, and zero `failures`.
- **Approvals:** `approved` and `independent` true, `scope`, `report_sha256`, and zero `open_findings`.
- **Recovery:** `rpo_seconds <= 300`, `rto_seconds <= 1800`, at least two `regions`, zero `duplicate_postings`, and `multi_region`, `independent_restore`, and `financial_reconciliation` true.
- **GitHub:** `remote` true, positive `run_id`, canonical GitHub Actions `run_url`, `head_sha` equal to the release commit, expected `workflow`, successful `conclusion`, and `result_sha256`. Trivy additionally requires `scanned_image` equal to the release image.
- **Mobile:** zero `critical_advisories`, `high_advisories`, and `moderate_advisories`; `framework_compatible`, `npm_tests_passed`, `ios_bundle`, and `android_bundle` true; `lockfile_sha256`.
- **Python lock:** `full_transitive`, `direct_pins_exact`, `dependency_audit_clean`, `clean_install_verified`, `immutable_actions`, `immutable_images`, and `supply_chain_gate_passed` true; `lockfile_sha256`.

One attempt accepts one evidence artifact. Secret-like field names are rejected rather than stored. No raw reviewer key belongs in evidence.

## Independent review

`POST /release/api/review`

```json
{
  "evidence_id": "pending evidence id",
  "decision": "accept",
  "reviewer": "independent.reviewer",
  "reason": "Detailed independent source-artifact verification rationale"
}
```

Decision is `accept` or `reject`. Rehearsal requires reviewer `independent.reviewer`; the result is explicitly unauthenticated demo evidence. For real targets, the reviewer field in JSON is not an identity credential and the request must carry four headers:

- `X-Reviewer-Id`: key present in `INTEGRATIONHUB_REVIEWER_KEYS`.
- `X-Reviewer-Timestamp`: current ten-digit Unix seconds, within five minutes.
- `X-Reviewer-Nonce`: 16–100 characters from `[A-Za-z0-9._:-]`, never previously used by this reviewer.
- `X-Reviewer-Signature`: 64 lowercase hexadecimal HMAC-SHA256 characters.

Canonical signature input, joined with newline characters:

```
<timestamp>
<nonce>
POST
/release/api/review
<lowercase SHA-256 hex of the exact raw JSON request bytes>
```

Configure keys as an environment JSON object; never place them in the repository, browser, evidence, or database:

```json
{
  "capacity.reviewer": {
    "display_name": "Independent capacity reviewer",
    "key": "base64-encoded-at-least-32-byte-secret",
    "scopes": ["capacity"]
  }
}
```

A scope must match the gate or be `*`. The reviewer must differ from both release owner and evidence submitter. The signed parsed object must equal the actual request body. Signatures, timestamps, nonces, scope, independence, and evidence freshness are checked transactionally. Only a digest of the signature enters stored review history.

## Evidence completion semantics

- `complete`: current demo or authenticated acceptance.
- `production_accepted`: current HMAC-authenticated acceptance only.
- `evidence_complete`: all gates accepted in the applicable rehearsal/real mode.
- `production_ready`: all 18 gates currently authenticated and accepted on a non-rehearsal target.
- `release_authorized`: always false; deployment authorization is intentionally outside this control plane.
