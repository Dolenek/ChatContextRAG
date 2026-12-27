const assert = require("node:assert/strict");
const test = require("node:test");
const { EventEmitter } = require("node:events");
const { Readable } = require("node:stream");
const { BackendClient } = require("../runtime/backend-client");
const { ApiRouter } = require("../web/api-router");
const { importWithProgress } = require("../electron/whatsapp-upload");

const endpoint = "/imports/whatsapp";
const mediaType = "application/x-ndjson";
const headers = { "Content-Type": mediaType };
const result = {
  conversation_id: "room", parsed_count: 801, imported_count: 400, skipped_count: 0,
  duplicate_count: 401, indexing_job_id: null,
};
const progress = (processed_count, total_count = 801) => ({
  type: "progress", processed_count, total_count,
});
const final = { type: "final", response: result };
const records = [progress(0, null), progress(400), progress(801), final];

function fragmentedResponse(lines) {
  const encoded = Buffer.from(lines.join("\r\n"));
  const body = new ReadableStream({
    start(controller) {
      for (let i = 0; i < encoded.length; i += 7) controller.enqueue(encoded.subarray(i, i + 7));
      controller.close();
    },
  });
  return new Response(body, { headers });
}

function upload(onProgress = () => {}) {
  const client = new BackendClient("http://server/api", { Authorization: "Bearer mock" });
  return client.multipart(endpoint, new FormData(), { onProgress });
}

test("desktop and gateway clients read fragmented progress and support older JSON servers", async (t) => {
  const calls = [];
  t.mock.method(global, "fetch", async (url, options) => {
    calls.push(options);
    if (calls.length > 1) return Response.json(result);
    return fragmentedResponse(records.map((row) => JSON.stringify(row)));
  });
  const updates = [];
  assert.deepEqual(await upload((update) => updates.push(update)), result);
  assert.deepEqual(updates, records.slice(0, -1));
  assert.equal(calls[0].headers.Authorization, "Bearer mock");
  assert.equal(calls[0].headers.Accept, mediaType);
  assert.deepEqual(await upload(), result);
});

test("incomplete, inconsistent or failed streams cannot report a successful import", async (t) => {
  const failures = [
    [progress(1)], [progress(0, 1000), final], [progress(1000), final], [progress(12), progress(11), final],
    [progress(1), progress(2, 4), final], [final, final], [{ type: "final", response: {} }],
    [{ type: "error", code: "invalid_export", detail: "private" }],
  ];
  t.mock.method(global, "fetch", async () =>
    fragmentedResponse(failures.shift().map((row) => JSON.stringify(row))));
  while (failures.length) await assert.rejects(upload(), (error) => !error.message.includes("private"));
  global.fetch.mock.mockImplementation(async () => fragmentedResponse(["{"]));
  await assert.rejects(upload(), { code: "MALFORMED_NDJSON" });
});

test("the 295s watchdog restarts on committed progress, never on a repeated heartbeat", async (t) => {
  let refreshes = 0;
  let timeout;
  const nativeTimeout = global.setTimeout;
  const clear = t.mock.method(global, "clearTimeout");
  t.mock.method(global, "setTimeout", (callback, ms) => {
    if (ms !== 295_000) return nativeTimeout(callback, ms);
    timeout = nativeTimeout(callback, ms);
    const refresh = timeout.refresh.bind(timeout);
    timeout.refresh = () => { refreshes++; return refresh(); };
    return timeout;
  });
  const lines = [progress(0, null), progress(0, null), progress(0), progress(400),
    progress(400), progress(801), final];
  t.mock.method(global, "fetch", async () => fragmentedResponse(lines.map((row) => JSON.stringify(row))));
  assert.deepEqual(await upload(), result);
  assert.equal(refreshes, 4);
  assert.ok(clear.mock.calls.some((call) => call.arguments[0] === timeout));
});

function responseRecorder() {
  const response = new EventEmitter();
  response.writes = [];
  response.writeHead = (status, sentHeaders) => Object.assign(response, { status, sentHeaders });
  response.write = (line) => response.writes.push(JSON.parse(line));
  response.end = (body) => { response.body = body; response.writableEnded = true; };
  return response;
}

async function route(raw, response, accept = mediaType, path = endpoint) {
  const router = new ApiRouter({ backend: { raw } });
  const request = Readable.from([Buffer.from("multipart")]);
  request.method = "POST";
  request.headers = { accept, "content-type": "multipart/form-data; boundary=test" };
  return router.handleWhatsApp(request, response, "/api" + path);
}

test("web gateway relays import records, keeps JSON clients compatible and leaves preview unchanged", async () => {
  const raw = async (method, path, body, requestHeaders, options) => {
    assert.equal(method, "POST");
    assert.equal(body.toString(), "multipart");
    assert.equal(requestHeaders["Content-Type"], "multipart/form-data; boundary=test");
    if (path.endsWith("preview")) {
      assert.equal(options, undefined);
      return { message_count: 801 };
    }
    for (const record of records.slice(0, -1)) options.onProgress(record);
    return result;
  };
  const stream = responseRecorder();
  assert.equal(await route(raw, stream), true);
  assert.deepEqual(stream.writes, records);
  assert.equal(stream.sentHeaders["X-Accel-Buffering"], "no");
  assert.equal(stream.listenerCount("close"), 0);
  assert.equal(stream.writableEnded, true);
  const json = responseRecorder();
  await route(raw, json, "*/*");
  assert.deepEqual(JSON.parse(json.body), result);
  const preview = responseRecorder();
  await route(raw, preview, mediaType, endpoint + "/preview");
  assert.deepEqual(JSON.parse(preview.body), { message_count: 801 });
});

test("web disconnect aborts upstream and sends no more progress or errors", async () => {
  const response = responseRecorder();
  let signal;
  await route(async (_method, _path, _body, _headers, options) => {
    signal = options.signal;
    response.emit("close");
    options.onProgress(progress(400));
    throw new Error("private");
  }, response);
  assert.equal(signal.aborted, true);
  assert.deepEqual(response.writes, []);
  const failed = responseRecorder();
  await route(async () => { throw new Error("private"); }, failed);
  assert.equal(failed.writes[0].type, "error");
  assert.doesNotMatch(JSON.stringify(failed.writes), /private/);
});

test("Electron routes progress to its initiating sender and cancels on destruction", async () => {
  const sender = new EventEmitter();
  const updates = [];
  sender.send = (...args) => updates.push(args);
  sender.isDestroyed = () => false;
  await importWithProgress(sender, "request", async ({ onProgress, signal }) => {
    onProgress(progress(0));
    sender.emit("destroyed");
    assert.equal(signal.aborted, true);
    onProgress(progress(1));
  });
  assert.deepEqual(updates, [["whatsapp:progress", { requestId: "request", record: progress(0) }]]);
  await assert.rejects(importWithProgress(sender, "other", async () => { throw new Error("fail"); }));
  assert.equal(sender.listenerCount("destroyed"), 0);
});
