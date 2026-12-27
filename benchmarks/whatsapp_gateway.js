const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const { once } = require("node:events");
const { BackendClient } = require("../runtime/backend-client");
const { ApiRouter } = require("../web/api-router");

const [port, messages, mode] = process.argv.slice(2);
const expected = Number(messages);
const token = process.env.FIXTURE_TOKEN;
const endpoint = "/imports/whatsapp";
const loopback = "http://127.0.0.1:";

function gateway(backend) {
  const router = new ApiRouter({ backend });
  return http.createServer((request, response) => {
    if (request.url !== "/api" + endpoint || request.method !== "POST"
      || request.headers["x-fixture"] !== token) {
      response.writeHead(404).end();
      return;
    }
    router.handleWhatsApp(request, response, request.url).catch(() => response.destroy());
  });
}

async function timedImport(client, payload, inserted) {
  const form = new FormData();
  form.set("export_file", new Blob([payload], { type: "text/plain" }), "fixture.txt");
  form.set("conversation_id", "synthetic");
  form.set("conversation_label", "Synthetic");
  form.set("date_order", "DMY");
  form.set("timezone_name", "Europe/Prague");
  const started = performance.now();
  let firstUpdateMs;
  let previousMs = 0;
  let largestGapMs = 0;
  let updates = 0;
  let processed = 0;
  const onProgress = ({ processed_count, total_count }) => {
    const elapsed = Math.round(performance.now() - started);
    firstUpdateMs ??= elapsed;
    largestGapMs = Math.max(largestGapMs, elapsed - previousMs);
    previousMs = elapsed;
    updates++;
    assert.ok(processed_count >= processed && processed_count <= expected);
    if (total_count != null) assert.equal(total_count, expected);
    processed = processed_count;
  };
  const result = await client.multipart(endpoint, form, { onProgress });
  const elapsedMs = Math.round(performance.now() - started);
  assert.equal(processed, expected);
  assert.equal(result.parsed_count, expected);
  assert.equal(result.imported_count, inserted);
  assert.equal(result.duplicate_count, expected - inserted);
  assert.equal(result.indexing_job_id, null);
  largestGapMs = Math.max(largestGapMs, elapsedMs - previousMs);
  return { elapsedMs, firstUpdateMs, largestGapMs, updates, processed, inserted };
}

async function benchmark() {
  assert.ok(token && /^\d+$/.test(port));
  const payload = fs.readFileSync(0);
  const headers = { "X-Fixture": token };
  const server = gateway(new BackendClient(loopback + port, headers));
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    const client = new BackendClient(loopback + server.address().port + "/api", headers);
    const first = await timedImport(client, payload, expected);
    const retry = mode === "retry" ? await timedImport(client, payload, 0) : undefined;
    console.log(JSON.stringify({ bytes: payload.length, first, retry }));
  } finally {
    server.close();
  }
}

benchmark().catch((error) => { console.error(error.message); process.exitCode = 1; });
