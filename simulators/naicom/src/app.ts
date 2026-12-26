// NAICOM statutory-returns e-filing simulator.
// NAICOM publishes no public filing API, so this contract is consumer-derived from
// nextgen-insr server/routers/naicomReporting.ts (submitToNaicom):
//   POST {base}/reports/<kind>   headers X-API-Key, X-Institution-Code, X-Report-Version: 2.0
//   body = the return + institutionCode + submissionTimestamp
//   2xx -> { reference, acknowledgement }   anything else -> the consumer records "NAICOM API <status>: <text>"
// Each insurer is a client: { apiKey, institutionCode, name }. A second filing for the same
// institution, kind and period is accepted as a revision (reference suffix -R<n>), as regulators do.
import Fastify, { type FastifyInstance, type FastifyReply, type FastifyRequest } from "fastify";
import { Counter, Registry, collectDefaultMetrics } from "prom-client";
import { z } from "zod";

export type Client = { apiKey: string; institutionCode: string; name: string };
export type Submission = {
  reference: string; kind: string; institutionCode: string; institutionName: string; period: string;
  revision: number; receivedAt: string; queries: string[]; payload: Record<string, unknown>;
};
type Scenario = "normal" | "unavailable" | "reject" | "slow";

const KINDS = ["monthly-activity", "quarterly-returns", "annual-statistical", "claims-notification", "general"] as const;
const CODE: Record<(typeof KINDS)[number], string> = {
  "monthly-activity": "MAR", "quarterly-returns": "QTR", "annual-statistical": "ASR", "claims-notification": "LCN", general: "GEN",
};

const num = z.number().finite();
const monthly = z.object({
  reportingPeriod: z.string().regex(/^\d{4}-(0[1-9]|1[0-2])$/),
  sectionA: z.object({ grossPremiumWritten: num, premiumsEarned: num, unearnedPremiumReserve: num,
    reinsurancePremiumsCeded: num, netPremiumsEarned: num, transactionCount: z.number().int().min(0) }),
  sectionB: z.object({ grossClaimsPaid: num, reinsuranceRecoveries: num, netClaimsPaid: num,
    claimsCount: z.number().int().min(0), lossRatio: z.union([z.string(), num]) }),
  byClass: z.array(z.object({ naicomClass: z.string().min(1) }).passthrough()).optional(),
}).passthrough();
const periodic = z.object({ reportingPeriod: z.string().regex(/^\d{4}(-(0[1-9]|1[0-2])|-Q[1-4])?$/) }).passthrough();
const claim = z.object({
  claimId: z.number().int().positive(), policyNumber: z.string().min(1),
  claimAmount: num.min(10_000_000, "large-claim notifications are for claims of NGN 10m and above"),
  currency: z.literal("NGN"), incidentDate: z.string().min(8), claimType: z.string().min(1), description: z.string().min(20),
}).passthrough();
const envelope = z.object({ institutionCode: z.string().min(1), submissionTimestamp: z.string().datetime() }).passthrough();

function queriesFor(kind: string, b: Record<string, any>): string[] {
  if (kind !== "monthly-activity") return [];
  const q: string[] = [];
  const a = b.sectionA, s = b.sectionB;
  if (a.netPremiumsEarned < 0) q.push("Net premiums earned is negative: reinsurance ceded exceeds premiums earned.");
  if (Math.abs(a.premiumsEarned - a.reinsurancePremiumsCeded - a.netPremiumsEarned) > 1) q.push("Net premiums earned does not equal earned less ceded.");
  if (Math.abs(s.grossClaimsPaid - s.reinsuranceRecoveries - s.netClaimsPaid) > 1) q.push("Net claims paid does not equal gross less recoveries.");
  for (const k of ["grossPremiumWritten", "premiumsEarned", "unearnedPremiumReserve", "reinsurancePremiumsCeded"])
    if (a[k] < 0) q.push(`${k} is negative.`);
  return q;
}

function closedPeriod(period: string, now: Date): boolean {
  const m = /^(\d{4})-(\d{2})$/.exec(period);
  if (!m) return true;
  return Number(m[1]) * 12 + Number(m[2]) < now.getUTCFullYear() * 12 + now.getUTCMonth() + 1;
}

export function buildApp(opts: { clients: Client[]; now?: () => Date; slowMs?: number; adminToken?: string }): FastifyInstance {
  const now = opts.now ?? (() => new Date());
  const app = Fastify({ logger: false, bodyLimit: 5 * 1024 * 1024 });
  const byKey = new Map(opts.clients.map(c => [c.apiKey, c]));
  const subs: Submission[] = [];
  let seq = 0;
  let scenario: { name: Scenario; remaining: number | null } = { name: "normal", remaining: null };

  const reg = new Registry();
  collectDefaultMetrics({ register: reg });
  const calls = new Counter({ name: "simulator_provider_calls_total", help: "Provider calls", registers: [reg],
    labelNames: ["provider", "operation", "http_status", "scenario"] });
  const fail = (rep: FastifyReply, kind: string, status: number, error: string, message: string, scen = "normal") => {
    calls.inc({ provider: "naicom", operation: kind, http_status: String(status), scenario: scen });
    return rep.code(status).send({ error, message });
  };
  const takeScenario = (): Scenario => {
    const s = scenario.name;
    if (s !== "normal" && scenario.remaining != null && --scenario.remaining <= 0) scenario = { name: "normal", remaining: null };
    return s;
  };

  app.get("/health", async () => ({ status: "ok", provider: "naicom", clients: opts.clients.length }));
  app.get("/metrics", async (_q, rep) => rep.type(reg.contentType).send(await reg.metrics()));

  app.post<{ Params: { kind: string } }>("/reports/:kind", async (req, rep) => {
    const kind = req.params.kind;
    if (!(KINDS as readonly string[]).includes(kind)) return fail(rep, kind, 404, "unknown_report_type", `No filing endpoint for ${kind}.`);
    const client = byKey.get(String(req.headers["x-api-key"] ?? ""));
    if (!client) return fail(rep, kind, 401, "invalid_api_key", "The API key is missing or not recognised.");
    const inst = String(req.headers["x-institution-code"] ?? "");
    if (inst !== client.institutionCode) return fail(rep, kind, 403, "institution_mismatch", `This key is registered to ${client.institutionCode}, not ${inst || "(none)"}.`);
    if (req.headers["x-report-version"] !== "2.0") return fail(rep, kind, 400, "unsupported_version", "X-Report-Version must be 2.0.");

    const scen = takeScenario();
    if (scen === "unavailable") return fail(rep, kind, 503, "service_unavailable", "The e-filing service is temporarily unavailable.", scen);
    if (scen === "reject") return fail(rep, kind, 422, "rejected", "The return was rejected by the regulator's validation.", scen);
    if (scen === "slow") await new Promise(r => setTimeout(r, opts.slowMs ?? 20_000));

    const body = (req.body ?? {}) as Record<string, any>;
    const env = envelope.safeParse(body);
    if (!env.success) return fail(rep, kind, 400, "invalid_envelope", z.prettifyError(env.error));
    if (body.institutionCode !== client.institutionCode) return fail(rep, kind, 403, "institution_mismatch", "Body institutionCode differs from the key's institution.");
    const schema = kind === "monthly-activity" ? monthly : kind === "claims-notification" ? claim : periodic;
    const parsed = schema.safeParse(body);
    if (!parsed.success) return fail(rep, kind, 400, "validation_failed", z.prettifyError(parsed.error), scen);
    const period = kind === "claims-notification" ? String(body.notificationDate ?? body.submissionTimestamp).slice(0, 7) : String(body.reportingPeriod);
    if (kind !== "claims-notification" && !closedPeriod(period, now()))
      return fail(rep, kind, 422, "period_not_closed", `The ${period} period has not ended yet.`, scen);

    const key = kind === "claims-notification" ? `${client.institutionCode}|${kind}|${body.claimId}` : `${client.institutionCode}|${kind}|${period}`;
    const prior = subs.filter(s => `${s.institutionCode}|${s.kind}|${kind === "claims-notification" ? s.payload.claimId : s.period}` === key);
    const revision = prior.length + 1;
    const reference = `NAICOM/${CODE[kind as keyof typeof CODE]}/${period.replace("-", "")}/${String(++seq).padStart(6, "0")}${revision > 1 ? `-R${revision}` : ""}`;
    const queries = queriesFor(kind, body);
    const s: Submission = { reference, kind, institutionCode: client.institutionCode, institutionName: client.name, period, revision,
      receivedAt: now().toISOString(), queries, payload: body };
    subs.push(s);
    calls.inc({ provider: "naicom", operation: kind, http_status: "201", scenario: scen });
    const ack = `Received ${reference} from ${client.name} (${client.institutionCode}) for ${period}` +
      (revision > 1 ? `, revision ${revision}` : "") + (queries.length ? `. ${queries.length} query(ies) raised: ${queries.join(" ")}` : ". No queries.");
    return rep.code(201).send({ reference, acknowledgement: ack, status: queries.length ? "received_with_queries" : "received", revision, queries });
  });

  // ── simulator control (not part of the provider contract) ──
  const admin = async (req: FastifyRequest, rep: FastifyReply) => {
    if (opts.adminToken && req.headers["x-sim-admin-token"] !== opts.adminToken) return rep.code(401).send({ error: "admin token required" });
  };
  app.get("/__sim/submissions", { preHandler: admin }, async req => {
    const inst = (req.query as { institutionCode?: string }).institutionCode;
    return subs.filter(s => !inst || s.institutionCode === inst).map(({ payload, ...s }) => s);
  });
  app.get<{ Params: { ref: string } }>("/__sim/submissions/*", { preHandler: admin }, async (req, rep) => {
    const ref = (req.params as Record<string, string>)["*"];
    return subs.find(s => s.reference === ref) ?? rep.code(404).send({ error: "not found" });
  });
  app.post("/__sim/scenario", { preHandler: admin }, async (req, rep) => {
    const p = z.object({ scenario: z.enum(["normal", "unavailable", "reject", "slow"]), count: z.number().int().positive().optional() }).safeParse(req.body);
    if (!p.success) return rep.code(400).send({ error: z.prettifyError(p.error) });
    scenario = { name: p.data.scenario, remaining: p.data.count ?? null };
    return scenario;
  });
  app.delete("/__sim/submissions", { preHandler: admin }, async () => { const n = subs.length; subs.length = 0; return { cleared: n }; });
  return app;
}
