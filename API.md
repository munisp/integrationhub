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
