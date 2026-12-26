import { describe, expect, it } from "vitest";
import { buildApp } from "../src/app.js";

const clients = [
  { apiKey: "k-ng", institutionCode: "NAICOM-NG-001", name: "NextGen Insurance" },
  { apiKey: "k-ag", institutionCode: "NAICOM-AG-002", name: "A&G Insurance" },
];
const now = () => new Date("2026-12-25T10:00:00Z");
const H = (key = "k-ng", inst = "NAICOM-NG-001") => ({ "x-api-key": key, "x-institution-code": inst, "x-report-version": "2.0" });
const monthly = (over: Record<string, unknown> = {}) => ({
  reportType: "MONTHLY_ACTIVITY", reportingPeriod: "2026-07", institutionCode: "NAICOM-NG-001", submissionTimestamp: "2026-12-25T09:00:00.000Z",
  sectionA: { grossPremiumWritten: 76500, premiumsEarned: 1000, unearnedPremiumReserve: 5000, reinsurancePremiumsCeded: 200, netPremiumsEarned: 800, transactionCount: 2 },
  sectionB: { grossClaimsPaid: 0, reinsuranceRecoveries: 0, netClaimsPaid: 0, claimsCount: 0, lossRatio: "0.00" },
  byClass: [{ naicomClass: "Motor" }], ...over,
});
const post = (app: ReturnType<typeof buildApp>, url: string, payload: unknown, headers = H()) => app.inject({ method: "POST", url, payload: payload as object, headers });

describe("NAICOM simulator", () => {
  it("accepts a valid monthly return and gives a reference and acknowledgement", async () => {
    const app = buildApp({ clients, now });
    const r = await post(app, "/reports/monthly-activity", monthly());
    expect(r.statusCode).toBe(201);
    const b = r.json();
    expect(b.reference).toMatch(/^NAICOM\/MAR\/202607\/000001$/);
    expect(b.acknowledgement).toContain("NextGen Insurance");
    expect(b.status).toBe("received");
  });

  it("refuses an unknown key, a mismatched institution and a wrong version", async () => {
    const app = buildApp({ clients, now });
    expect((await post(app, "/reports/monthly-activity", monthly(), H("nope"))).statusCode).toBe(401);
    expect((await post(app, "/reports/monthly-activity", monthly(), H("k-ag", "NAICOM-NG-001"))).statusCode).toBe(403);
    expect((await post(app, "/reports/monthly-activity", monthly(), { ...H(), "x-report-version": "1.0" })).statusCode).toBe(400);
    expect((await post(app, "/reports/monthly-activity", monthly({ institutionCode: "NAICOM-AG-002" }))).statusCode).toBe(403);
  });

  it("validates the return and refuses an open period", async () => {
    const app = buildApp({ clients, now });
    expect((await post(app, "/reports/monthly-activity", monthly({ sectionA: { grossPremiumWritten: "x" } }))).statusCode).toBe(400);
    const open = await post(app, "/reports/monthly-activity", monthly({ reportingPeriod: "2026-12" }));
    expect(open.statusCode).toBe(422);
    expect(open.json().error).toBe("period_not_closed");
  });

  it("treats a second filing for the same period as a revision", async () => {
    const app = buildApp({ clients, now });
    await post(app, "/reports/monthly-activity", monthly());
    const r = await post(app, "/reports/monthly-activity", monthly());
    expect(r.json().revision).toBe(2);
    expect(r.json().reference).toMatch(/-R2$/);
    const other = await post(app, "/reports/monthly-activity", monthly({ institutionCode: "NAICOM-AG-002" }), H("k-ag", "NAICOM-AG-002"));
    expect(other.json().revision).toBe(1);
  });

  it("raises queries for figures that do not add up", async () => {
    const app = buildApp({ clients, now });
    const r = await post(app, "/reports/monthly-activity", monthly({
      sectionA: { grossPremiumWritten: 18000, premiumsEarned: 390741.78, unearnedPremiumReserve: 1, reinsurancePremiumsCeded: 710948.47, netPremiumsEarned: -320206.69, transactionCount: 3 } }));
    expect(r.statusCode).toBe(201);
    expect(r.json().status).toBe("received_with_queries");
    expect(r.json().queries.join(" ")).toContain("negative");
  });

  it("checks large-claim notifications", async () => {
    const app = buildApp({ clients, now });
    const base = { reportType: "CLAIMS_NOTIFICATION", institutionCode: "NAICOM-NG-001", submissionTimestamp: "2026-12-25T09:00:00.000Z",
      claimId: 9, policyNumber: "POL-1", claimAmount: 12_000_000, currency: "NGN", incidentDate: "2026-12-01", claimType: "fire",
      description: "Warehouse fire at the Apapa depot", notificationDate: "2026-12-25T09:00:00.000Z" };
    const ok = await post(app, "/reports/claims-notification", base);
    expect(ok.statusCode).toBe(201);
    expect(ok.json().reference).toMatch(/^NAICOM\/LCN\/202612\//);
    expect((await post(app, "/reports/claims-notification", { ...base, claimAmount: 5_000_000 })).statusCode).toBe(400);
  });

  it("injects failure scenarios for a set number of calls, then recovers", async () => {
    const app = buildApp({ clients, now });
    await app.inject({ method: "POST", url: "/__sim/scenario", payload: { scenario: "unavailable", count: 1 } });
    expect((await post(app, "/reports/monthly-activity", monthly())).statusCode).toBe(503);
    expect((await post(app, "/reports/monthly-activity", monthly())).statusCode).toBe(201);
  });

  it("protects the control routes with the admin token when set", async () => {
    const app = buildApp({ clients, now, adminToken: "t" });
    expect((await app.inject({ method: "GET", url: "/__sim/submissions" })).statusCode).toBe(401);
    await post(app, "/reports/monthly-activity", monthly());
    const r = await app.inject({ method: "GET", url: "/__sim/submissions", headers: { "x-sim-admin-token": "t" } });
    expect(r.json()).toHaveLength(1);
    expect(r.json()[0].payload).toBeUndefined();
  });

  it("rejects unknown report types", async () => {
    const app = buildApp({ clients, now });
    expect((await post(app, "/reports/solvency", monthly())).statusCode).toBe(404);
  });
});
