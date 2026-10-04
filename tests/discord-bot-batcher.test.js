const test = require("node:test");
const assert = require("node:assert/strict");
const { DiscordBotBatcher } = require("../electron/discord-bot-batcher");

const context = { conversation_id: "channel-1" };
const original = { external_id: "1", content: "old" };

function createBatcher(overrides = {}) {
  return new DiscordBotBatcher({
    idleMs: 60_000, maximumMs: 60_000,
    createSession: async () => ({ session_id: "session-1" }),
    importMessages: async () => {}, finishSession: async () => ({}),
    ...overrides,
  });
}

test("failed live import retains the batch for a later flush", async (t) => {
  let offline = true;
  const stored = [];
  const batcher = createBatcher({ importMessages: async (_session, messages) => {
    if (offline) throw new Error("backend offline");
    stored.push(...messages);
  } });
  t.after(() => batcher.stop?.());
  batcher.add(original, context);
  await assert.rejects(batcher.flush(context.conversation_id), /offline/);
  offline = false;
  await batcher.flushAll();
  assert.deepEqual(stored, [original]);
});

test("overlapping flushes serialize edits and drain waits for the active import", async (t) => {
  let releaseImport;
  let importStarted;
  const started = new Promise((resolve) => { importStarted = resolve; });
  const blocked = new Promise((resolve) => { releaseImport = resolve; });
  const stored = [];
  const batcher = createBatcher({ importMessages: async (_session, messages) => {
    if (!stored.length) { importStarted(); await blocked; }
    stored.push(...messages);
  } });
  t.after(() => batcher.stop?.());
  batcher.add(original, context);
  const first = batcher.flush(context.conversation_id);
  await started;
  const edited = { ...original, content: "edited" };
  batcher.add(edited, context);
  const second = batcher.flush(context.conversation_id);
  let drained = false;
  const drain = batcher.flushAll().then(() => { drained = true; });
  await Promise.resolve();
  assert.equal(drained, false);
  releaseImport();
  await Promise.all([first, second, drain]);
  assert.deepEqual(stored, [original, edited]);
});

test("timer failures retry three times, then keep the latest edit pending", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let attempts = 0;
  const batcher = createBatcher({ idleMs: 5, importMessages: async () => {
    attempts += 1;
    throw new Error("backend offline");
  } });
  t.after(() => batcher.stop?.());
  batcher.add(original, context);
  t.mock.timers.tick(5);
  await settlePromises();
  assert.equal(attempts, 1);
  t.mock.timers.tick(1000);
  await settlePromises();
  t.mock.timers.tick(2000);
  await settlePromises();
  assert.equal(attempts, 3);
  t.mock.timers.tick(60_000);
  await settlePromises();
  assert.equal(attempts, 3);
  const stored = [];
  batcher.importMessages = async (_session, messages) => stored.push(...messages);
  batcher.add({ ...original, content: "edited" }, context);
  await batcher.flushAll();
  assert.equal(stored[0].content, "edited");
});

test("permanent HTTP errors are retained without automatic retry", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let attempts = 0;
  const batcher = createBatcher({ idleMs: 5, importMessages: async () => {
    attempts += 1;
    throw Object.assign(new Error("invalid payload"), { statusCode: 422 });
  } });
  t.after(() => batcher.stop?.());
  batcher.add(original, context);
  t.mock.timers.tick(5);
  await settlePromises();
  t.mock.timers.tick(60_000);
  await settlePromises();
  assert.equal(attempts, 1);
  assert.equal(batcher.buffers.get(context.conversation_id).messages.size, 1);
});

test("stopping cancels timers and refuses arrivals while draining pending messages", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const stored = [];
  const batcher = createBatcher({ importMessages: async (_session, messages) => stored.push(...messages) });
  batcher.add(original, context);
  batcher.stop();
  batcher.add({ external_id: "2", content: "too late" }, context);
  await batcher.flushAll();
  t.mock.timers.tick(120_000);
  await settlePromises();
  assert.deepEqual(stored, [original]);
});

async function settlePromises() {
  for (let iteration = 0; iteration < 20; iteration += 1) await Promise.resolve();
}

test("acknowledged batches are removed and other channels can flush during a failure", async (t) => {
  const stored = [];
  let offline = true;
  const batcher = createBatcher({ maximumMessages: 2, importMessages: async (_session, messages) => {
    if (offline && messages[0].external_id === "3") throw new Error("backend offline");
    stored.push(messages.map((message) => message.external_id));
  } });
  t.after(() => batcher.stop());
  for (const external_id of ["1", "2", "3"]) batcher.add({ external_id, content: "valid" }, context);
  await assert.rejects(batcher.flush(context.conversation_id), /offline/);
  batcher.add({ external_id: "other", content: "valid" }, { conversation_id: "channel-2" });
  await batcher.flush("channel-2");
  offline = false;
  await batcher.flushAll();
  assert.deepEqual(stored, [["1", "2"], ["other"], ["3"]]);
});

for (const failureStage of ["createSession", "finishSession", "onStored"]) {
  test(`${failureStage} failure retains the batch until cursor acknowledgement`, async (t) => {
    let failing = true;
    const acknowledged = [];
    const batcher = createBatcher({
      createSession: async () => {
        if (failing && failureStage === "createSession") throw new Error("backend offline");
        return { session_id: "session-1" };
      },
      finishSession: async (_session, reason) => {
        if (failing && failureStage === "finishSession" && reason === "completed") {
          throw new Error("backend offline");
        }
        return {};
      },
      onStored: async (_context, messages) => {
        if (failing && failureStage === "onStored") throw new Error("backend offline");
        acknowledged.push(...messages);
      },
    });
    t.after(() => batcher.stop());
    batcher.add(original, context);
    await assert.rejects(batcher.flush(context.conversation_id), /offline/);
    failing = false;
    await batcher.flushAll();
    assert.deepEqual(acknowledged, [original]);
  });
}
