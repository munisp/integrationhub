import { readFileSync } from "node:fs";
import { buildApp, type Client } from "./app.js";

// NAICOM_SIM_CLIENTS_FILE: JSON array of {apiKey, institutionCode, name} (mounted from a Secret).
const file = process.env.NAICOM_SIM_CLIENTS_FILE ?? "/etc/naicom-sim/clients.json";
const clients = JSON.parse(readFileSync(file, "utf8")) as Client[];
if (!Array.isArray(clients) || clients.some(c => !c.apiKey || !c.institutionCode)) throw new Error(`bad clients file ${file}`);

const app = buildApp({ clients, adminToken: process.env.NAICOM_SIM_ADMIN_TOKEN || undefined });
await app.listen({ host: "0.0.0.0", port: Number(process.env.PORT ?? 8080) });
console.log(`naicom-simulator listening, ${clients.length} client(s)`);
