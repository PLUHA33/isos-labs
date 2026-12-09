// Runs the code of the n8n node "Validate answer" from workflows/incident-response.json on
// fixed answers, without n8n and without a request to Gemini.
//     node scripts/check_validator.mjs
import { readFileSync } from "node:fs";

const workflow = JSON.parse(readFileSync(new URL("../incident/workflows/incident-response.json", import.meta.url)));
const code = workflow.nodes.find((n) => n.name === "Validate answer").parameters.jsCode;
const validate = new Function("$", "$json", code);

const base = {
  metricNames: ["up", "svitlyna_outbox_lag_seconds", "service:svitlyna_outbox_lag_seconds:max"],
  services: ["gallery-service", "rabbitmq", "traefik"],
  request: { contents: [] },
};
// an incident: RabbitMQ is down and the outbox grows
const incident = {
  ...base,
  facts: [
    { id: "E1", kind: "alert", status: "alert", text: "alert OutboxLag (firing), labels service=gallery-service" },
    { id: "E2", kind: "infrastructure", status: "deviation", text: "up of the infrastructure: rabbitmq 0, traefik 1" },
    { id: "E3", kind: "outbox", status: "deviation", text: "oldest unpublished row (service:svitlyna_outbox_lag_seconds:max) gallery-service 62 s" },
    { id: "E4", kind: "restarts", status: "normal", text: "no service instance started since 20:30:00" },
    { id: "E5", kind: "summary", status: "summary", text: "deviations besides the alert E1: 2 (E2, E3)" },
  ],
};
// a test alert on a healthy system: nothing besides E1 is a deviation
const healthy = {
  ...base,
  facts: [
    { id: "E1", kind: "alert", status: "alert", text: "alert ObsSmoke1 (firing), labels service=gallery-service" },
    { id: "E2", kind: "infrastructure", status: "normal", text: "up of the infrastructure: rabbitmq 1, traefik 1" },
    { id: "E3", kind: "startup", status: "normal", text: "instance 0a766f1c8518 of gallery-service started at 20:30:35" },
    { id: "E4", kind: "summary", status: "summary", text: "no deviation besides the alert E1" },
  ],
};
const answer = (obj) => ({ candidates: [{ content: { parts: [{ text: typeof obj === "string" ? obj : JSON.stringify(obj) }] } }] });
const cases = [
  ["cause backed by deviations", incident, answer({
    cause: "RabbitMQ не відповідає (E2), тому relay gallery-service не публікує рядки outbox (E3)",
    confidence: "high", evidence: ["E2", "E3"], checks: ["docker compose ps rabbitmq"], missing: "" }), true],
  ["unknown fact id, metric and service", incident, answer({
    cause: "повільні запити до бази (E7), див. http_request_duration_seconds_bucket", confidence: "medium",
    evidence: ["E7"], checks: ["docker compose logs postgres-service"], missing: "" }), false],
  ["cause without facts besides the alert", incident, answer({
    cause: "ймовірно, збій мережі (E1)", confidence: "medium", evidence: ["E1"], checks: [], missing: "" }), false],
  ["medium cause on normal facts only", incident, answer({
    cause: "алерт спричинив нещодавній перезапуск gallery-service (E4)", confidence: "medium",
    evidence: ["E1", "E4"], checks: ["docker compose logs gallery-service"], missing: "" }), false],
  ["insufficient data with checks", incident, answer({
    cause: "недостатньо даних: факти не пояснюють симптому", confidence: "insufficient", evidence: [],
    checks: ["docker compose logs gallery-service"], missing: "p99 за маршрутами" }), true],
  ["insufficient data without checks", incident, answer({
    cause: "недостатньо даних", confidence: "insufficient", evidence: [], checks: [], missing: "" }), false],
  ["cause not in Ukrainian", incident, answer({
    cause: "RabbitMQ is down (E2), so the outbox relay cannot publish (E3)",
    confidence: "high", evidence: ["E2", "E3"], checks: [], missing: "" }), false],
  ["not JSON", incident, answer("Причина: RabbitMQ"), false],
  ["no deviations, a cause with low confidence", healthy, answer({
    cause: "можливо, перезапуск gallery-service (E3)", confidence: "low", evidence: ["E1", "E3"],
    checks: ["docker compose logs gallery-service"], missing: "" }), false],
  ["no deviations, high confidence on normal facts", healthy, answer({
    cause: "тестовий алерт gallery-service після старту інстансу (E1, E3)", confidence: "high", evidence: ["E1", "E3"],
    checks: [], missing: "" }), false],
  ["no deviations, insufficient data", healthy, answer({
    cause: "недостатньо даних: окрім алерту E1 жоден факт не показує відхилення", confidence: "insufficient",
    evidence: ["E1", "E4"], checks: ["docker compose logs gallery-service"], missing: "симптом, що пояснює алерт" }), true],
];
let failed = 0;
for (const [name, pack, gemini, expected] of cases) {
  const { json } = validate(() => ({ item: { json: pack } }), gemini);
  const good = json.ok === expected;
  failed += good ? 0 : 1;
  console.log(`${good ? "ok  " : "FAIL"} ${name}: ok=${json.ok}${json.errors.length ? " errors: " + json.errors.join("; ") : ""}`);
}
console.log(failed ? `${failed} case(s) failed` : `validator: all ${cases.length} cases as expected`);
process.exit(failed ? 1 : 0);
