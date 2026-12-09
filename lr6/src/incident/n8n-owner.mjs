// Creates the owner account of a fresh n8n instance (the setup screen of the editor),
// with the local test credentials N8N_OWNER_EMAIL / N8N_OWNER_PASSWORD from src/.env.
// On later starts the owner exists and n8n answers 400, which is fine.
import { writeFileSync } from "node:fs";

const base = "http://127.0.0.1:5678";
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function ready() {
  for (;;) {
    try {
      if ((await fetch(`${base}/healthz/readiness`)).ok) return;
    } catch {
      // the server is not listening yet
    }
    await sleep(1000);
  }
}

await ready();
const response = await fetch(`${base}/rest/owner/setup`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    email: process.env.N8N_OWNER_EMAIL,
    firstName: "Svitlyna",
    lastName: "Ops",
    password: process.env.N8N_OWNER_PASSWORD,
  }),
});
const text = await response.text();
const created = response.ok;
const exists = response.status === 400 && /already/i.test(text);
console.log(`n8n-owner: ${created ? "owner created" : exists ? "owner exists" : `setup failed ${response.status}`}`);
if (created || exists) writeFileSync("/home/node/.n8n/owner-ready", new Date().toISOString());
