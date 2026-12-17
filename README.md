# NewWave Integration Hub 2.0 | Financial infrastructure digital twin

Local simulation build • 15 December 2026 • 11 markets

Extract the archive and run `python3 -B start.py` or on Windows `py -3 -B start.py`. Select **Financial twin** in the provider console. On the Portuguese default screen the button is **Gémeo financeiro**. To go straight to it, run `python3 -B server.py --port 8765` and open http://127.0.0.1:8765/m/ST/finance . The market dropdown is shared with the Hub registry. The financial workspace is in English. The original provider console retains its localized controls. No pip install is needed for the runtime.

## Five-minute rehearsal

1. Use São Tomé and Príncipe. The five simulated banks open with 3,000 STN per customer and 1,500 STN of synthetic reserves per bank. In Transfers choose buyer A1 and supplier B1, amount 300, deferred net, lost reply and reference DEMO-001. Submit twice with the same reference. One hold remains. The first attempt reached the simulated switch but its reply was lost.
2. Advance two virtual minutes. The recovery process checks the existing payment and posts it once. The buyer has 2,700 STN and the supplier 3,300 STN. Inspect both sides of the journal. To simulate an unresolved enquiry choose a new reference and unknown. Only a definitive simulated result can release that hold.
3. Under Reconciliation enter DEMO-001,29999 as a separate synthetic statement. Compare, then repeat with DEMO-001,30000. The one-cêntimo difference is detected. This independent comparison is read-only. To create an exception that blocks settlement, submit a new payment with amount mismatch. Review the exception, repair the injected statement and inspect the correction history.
4. Run net settlement in Ledger & settlement or schedule a window and advance the clock. Observe both reserve balances. An insufficient reserve blocks the whole batch. Add synthetic reserves under Banks & accounts and retry. For immediate gross settlement use a new reference with the success scenario. Settled transfers are final within the model. Unsettled confirmed credits can be reversed if the beneficiary has enough available funds.
5. Under Open banking grant Paygate balance access to A1 for two minutes. Read, advance two minutes and retry. Access expires. Repeat with history and revoke the grant. Switch to Senegal to see whole XOF amounts and a fresh workspace. Switching back restores the previous market. Reset clears both financial and provider simulations in that market.

## External release control plane

Open **Release gates** in the provider console, or visit `/release` directly. This separate workspace externalizes project dependencies into immutable release targets, execution attempts, typed evidence, and independent decisions. It does not mix release evidence into financial or provider simulations.

The built-in **External release rehearsal** starts with 18 blocked gates:

- Live EHR, clearinghouse, payer, merchant, and production TigerBeetle acceptance.
- Official CMS/MY2026 package tests plus independent clinical, coding, and actuarial approvals.
- Independent HIPAA, privacy, and security sign-offs.
- Production-like capacity: at least 5,000 users, three tenants, 300 seconds, zero errors, and p95 at most 2,000 ms.
- Independently reviewed multi-region restoration: RPO at most 300 seconds, RTO at most 1,800 seconds, financial reconciliation, and zero duplicate postings.
- Successful remote GitHub CodeQL and Trivy runs bound to the release commit and exact image.
- Framework-compatible mobile remediation with zero remaining high, critical, or moderate advisories and passing tests/native bundles.
- Full transitive Python hash locking, clean installation, dependency auditing, and immutable-reference gates.

### Rehearse the complete workflow

1. Select a gate and register an execution attempt with its responsible operator, executor, and external run reference.
2. Inspect the prefilled evidence structure. These values are examples, never execution proof. Submit them only for rehearsal, or replace them with actual observed results.
3. The validator checks the gate schema, release commit/image/target, HTTPS artifact location, SHA-256 digest, observation time, and gate-specific thresholds. Secret-bearing fields are rejected.
4. Accept or reject as `independent.reviewer`. Rehearsal approval is deliberately stored as `accepted_demo` and `demo-unauthenticated`; it has no production credit.
5. Rejected or expired evidence requires a new attempt and artifact. A changed commit, image, or target requires a newly registered release; evidence never carries forward.
6. Export the complete evidence package. The append-only coordination history is hash-chained and checked on every snapshot. Preserve its exported head externally for stronger tamper evidence.

### Real-target review boundary

A non-rehearsal release requires a full commit SHA, immutable container digest, real HTTPS target, and real external evidence location. Its reviews cannot be accepted with the browser's demo reviewer. Configure reviewer keys outside the database with `INTEGRATIONHUB_REVIEWER_KEYS`, keyed by reviewer ID and containing a base64 32-byte key plus authorized scopes. Real review requests require `X-Reviewer-Id`, `X-Reviewer-Timestamp`, `X-Reviewer-Nonce`, and `X-Reviewer-Signature`. The service verifies HMAC-SHA256 over the exact raw request, enforces a five-minute timestamp window and one-time nonce, and requires independence from both release owner and evidence submitter. See **API.md** for the canonical signature contract.

`production_ready=true` means all current evidence has authenticated, scoped acceptance; it does not authorize deployment. `release_authorized` deliberately remains false. The current server still binds to loopback and is not an Internet-facing identity or approval service. Put real review traffic behind an approved authenticated gateway only after a separate production security review.

The release workspace is an installable PWA. Its service worker caches only the static release shell, never evidence APIs or review responses. Offline mode restores the interface shell but cannot execute or review evidence.

## What the eight features actually model

- Virtual banks and customer accounts use synthetic deposits, reserves and holds. ST uses the five institution labels in the country pack. Other markets start with three fictional banks.
- Each journal row posts an equal debit and credit within a single institution. Opening deposits and capital are distinct. Balances and net clearing positions are derived from the journal.
- One local switch per market routes interbank transfers, checks availability and deduplicates a stable payment reference. No national protocol implementation or live clearing membership is implied.
- A central reserve book models immediate gross transfers and atomic multilateral net batches. Scheduling uses one-shot virtual settlement windows. Policy and timing are illustrative.
- Faults include refusal, unavailability, timeouts with two possible results, lost acknowledgement, unresolved result, duplicated delivery, missing statement and amount mismatch. Duplicate events invoke the same posting logic twice and the second delivery is ignored.
- Internal reconciliation compares separately recorded switch amounts and both bank postings. Repair is restricted to injected missing/incorrect amounts. A second comparison accepts an independently entered synthetic statement. It never changes the internal book or overrides a gate.
- Recovery runs on virtual clock advancement or a manual check. No wall-clock worker runs. Submission of an uncertain outcome is not a refund. No interest, fees, FX, automatic credit, actual dispute settlement or regulatory certification is included.
- Simulated open banking supports expiring and revocable single-account balance/history permission for each app label. This is an operator console with full synthetic visibility, not identity authentication, OAuth or an access boundary between users. Read operations check scope and return only scoped data. App names do not connect to live products.

All eight use original local Python, JavaScript and SQLite code. Each command is an atomic transaction per simulated market. State is saved as a local snapshot with an append-only posting history in the model. It is neither tamper-proof nor intended for large production volumes. The financial model and original provider fixtures share the market, server and storage lifecycle but keep separate transaction histories. The 103 existing country profiles do not automatically create financial postings. No provider APIs, customer records, production money, external credentials or live notifications are involved.

See API.md for the command schema. Browser checks in check_finance.py cover five tabs, three viewport widths and all 11 markets. The optional tests require Playwright and Chromium for browser checks only. Run `python3 -B check_finance.py` for the financial workspace. Application-level readiness stays separate from these results.


## Run

Extract the entire archive into its own folder. From that folder run `python3 -B start.py` (Windows `py -3 -B start.py`). The Hub opens in a browser on a free local port. Start.command and Start.cmd are optional launchers for macOS and Windows with Python installed. Use Python 3.11 or newer. The runtime requires only the standard library. Keep the terminal open. Ctrl+C ends the session.

For a fixed local URL run `python3 -B server.py --port 8765`, then visit http://127.0.0.1:8765/m/ST/ . Select another market from the header. The root URL retains the original Integration Lab for client compatibility. One process serves every market. No remote services, production modes, real identity checks, money or messages. Never bind to a shared interface, public gateway or live application. Use synthetic inputs only.

## Rehearsal

1. Open São Tomé e Príncipe. Select English if preferred. In CoreBanking choose BISTP. Choose Pending and send the transfer. The initial response is HTTP 202. The request amount is 30,000 minor units or 300,00 STN.
2. Change the simulated outcome to Success. Use Check status. Confirm the same reference and final result. Choose Simulate 503 in the callback queue and then Retry delivery. Observe one accepted event.
3. Switch to Kenya. Select Paygate and Safaricom M-Pesa to try the original request fixture, or Lipa na M-PESA for a simplified local scenario. The previous transfer is absent. Switch back to ST to recover it. Two tabs may use different markets simultaneously.
4. For any country, try Supplier Credit or a named microfinance example, a payment, an insurance premium and a bank transfer. A new request creates a new reference. Repeating a key replays the original reply. Use the status lookup to read later changes. These are separate operations. The Hub does not automatically post a payment to another product.
5. Reset clears only the selected market. Export trace saves up to 100 recent activity entries and 100 callback metadata entries. A market switch reloads the form, discarding unsent edits. Data already submitted survives switching.

## Scope and provenance

One registry, one HTTP server and one engine implementation. There are 95 configurable country scenarios across 11 markets (15 ST and 8 each elsewhere). Eight existing test fixtures bring the country total to 103 request profiles. These eight are exposed in Nigeria and Kenya. The separate Lab view contains all 24 original fixtures, including those eight. Counts refer to request profiles, not distinct provider APIs.

| Market | Currency | Console | Example |
|---|---|---|---|
| ST • São Tomé e Príncipe | STN | Portuguese, English | Fast-Credit, Credial, SPAUT, GTI Switch, SAAR STP, Nicon Seguros STP and five banks |
| AO • Angola | AOA | Portuguese, English | EMIS MULTICAIXA |
| TZ • Tanzania including Zanzibar | TZS | Swahili, English | Vodacom Lipa Kwa Simu |
| NG • Nigeria | NGN | English | NIBSS NIP |
| KE • Kenya | KES | English, Swahili | Lipa na M-PESA |
| MZ • Mozambique | MZN | Portuguese, English | M-Pesa Paga Fácil |
| GH • Ghana | GHS | English | GhIPSS Mobile Money Interoperability |
| CV • Cabo Verde (Cape Verde) | CVE | Portuguese, English | SISP vinti4 |
| SL • Sierra Leone | SLE | English | Orange Money Sierra Leone |
| LR • Liberia | LRD | English | MTN MoMo Pay |
| SN • Senegal | XOF | French, English | Orange Money Sénégal |

Choose Paygate in any of the four new markets to find the named payment example. The remaining profiles model generic local operations. Direct routes are /m/CV/, /m/SL/, /m/LR/ and /m/SN/. Liberia uses LRD in this demo. No USD conversions are performed.

Illustrative scenarios share invented NewWave schemas. Each market supports supplier credit, settlement, premium, transfer, identity consent, notification, tax receipt and wallet examples. The country determines available names, sample amounts, currency, local display time, dialling prefix and languages. Senegal uses the amount_units field for whole XOF, so 25000 represents 25 000 XOF. Other markets retain valor_centimos for integer hundredths. Sierra Leone uses SLE and rejects the old SLL code. Example amounts are arbitrary. Government and identity examples only model receiving a synthetic receipt or validating an explicit test consent flag. No real tax computation, local eligibility rules, regulatory rulebook, KYC verification or carrier integration. Zanzibar shares the Tanzania simulation. Technical messages, payloads and some trace labels retain English or original field names.

Client fixtures are local approximations based on selected application code paths. Some are transport-only. Provider names do not establish API compatibility, participation, partnerships or official approval. Product tabs are a developer console, separate from the actual frontend applications. Sandbox connectivity, sign-in, persistence in each product, signed third-party callbacks, settlement, independent acceptance and release remain unverified. This package does not change any application or deployment.

## Local interfaces

- GET /api/markets returns market metadata and available profile IDs. GET /m/ST/api/state lists templates and controls for ST. Replace ST with AO, TZ, NG, KE, MZ, GH or LAB. Unscoped legacy requests always use LAB.
- Example POST /m/ST/sim/bank/bistp/demo/transferencia with Content-Type application/json, Idempotency-Key rehearsal-01 and body {"reference":"DEMO-01","pais":"ST","moeda":"STN","valor_centimos":30000}. Read GET /m/ST/sim/bank/bistp/demo/estado/DEMO-01. This is the Hub's synthetic interface. Use the request template for each selected operation.
- POST /m/ST/api/config with {"id":"bank/bistp","mode":"pending"}. X-Sim-Scenario overrides a single request. POST /m/ST/api/deliver with {"id":"EVENT_ID","fail":false} attempts local delivery. Normal launch has no external receiver. The inbox de-duplicates event IDs. No live signing keys.
- The nine fault and outcome settings include retry-once (requires keyed writes), reply loss and duplicate events. Profile support follows the operation. A business rejection can return HTTP 200. Inspect the response body. A replay does not create a new event.
- Default state is in memory. Optional `--data-dir ./private-demo` stores synthetic payloads in separate unencrypted SQLite files. Use a dedicated private folder for each build and one process per folder. Isolation separates market data, not authenticated users. Do not store sensitive information. Reset is logical deletion, not secure erasure.
- Add a market in registry.json only after reviewing the labels, language, currency scale, time zone, samples, safe client mapping and source material. Add specialized operations and validation in market.py. Restart and retest. Do not repurpose a provider from another region based on its name.

## Tests

Run `python3 -B -m unittest discover -v`. For browser tests use Python Playwright with Chromium and run `python3 -B check_hub.py`, `python3 -B check_ui.py`, `python3 -B check_finance.py`, and `python3 -B check_release.py`. CHROME_BIN optionally selects a local Chromium executable. Browser tests exercise the local consoles and release PWA. No native application checks or real external calls are included in these counts. Release unit suites additionally exercise all 18 evidence validators, real-target HMAC signatures and scopes, replay prevention, expiry, persistence, and audit tamper detection.

## Public references for names and categories only

- ST https://bcstp.st/Upload/New_DOC/Lista%20de%20Institui%C3%A7%C3%B5es%20Autorizadas.pdf
- AO https://www.emis.co.ao/
- TZ https://vodacom.co.tz/lipa-kwa-simu
- NG https://contactcentre.nibss-plc.com.ng/support/solutions/articles/47001265113-what-is-nip-service-
- KE https://www.safaricom.co.ke/images/Downloads/Lipa-na-M-PESA-Requirements-2024.pdf
- MZ https://www.vm.co.mz/m-pesa/artigo/paga-facil
- GH https://ghipss.net/our-services/real-time-payments/mobile-money-interoperability/

- CV https://www.sisp.cv/news.aspx?id=29
- SL https://www.orange.sl/en/b2c_orange_money_faq.html
- LR https://lonestarcell.com/merchant/
- SN https://www.orange.sn/assistance/tutoriels/lancement-du-nouveau-modele-orange-money
