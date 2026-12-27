const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function settings(revision = 1) {
  return {
    providers: [], embeddings: { indexes: [], revision },
    chatModels: [{ provider_id: "local", model: "model" }],
    workspace: { timezone_name: "UTC" },
  };
}

function fixture() {
  const calls = { settings: 0, status: 0 };
  const rendered = [];
  const window = {
    settingsOverlay: { isOpen: () => true },
    indexingJobHistoryUi: { render: (jobs) => rendered.push(jobs) },
    chatModelSettingsUi: { render() {} },
    modelSelector: { prepare() {} },
    chatContext: {
      getSettings: () => settings(++calls.settings),
      getDatabaseStatus: () => ({ indexing_jobs: [++calls.status] }),
    },
  };
  const document = { querySelector: () => ({ replaceChildren() {} }) };
  const context = vm.createContext({ window, document });
  const read = (expression) => vm.runInContext(expression, context);
  for (const script of ["workspace-state", "interaction-coordinator", "settings-index-view", "settings-ui"]) {
    const file = path.join(__dirname, "..", "renderer", script + ".js");
    read(fs.readFileSync(file, "utf8"));
  }
  context.commitSettingsState(settings());
  return { context, calls, rendered, window, read, request: window.settingsUi.refreshIndexState };
}

function blockFirstRead(window) {
  const response = Promise.withResolvers();
  const started = Promise.withResolvers();
  const getSettings = window.chatContext.getSettings;
  window.chatContext.getSettings = () => {
    window.chatContext.getSettings = getSettings;
    started.resolve();
    return response.promise;
  };
  return { started: started.promise, finish: response.resolve, fail: response.reject };
}

test("a late indexing response cannot undo a new timezone or restore a deleted chat model", async () => {
  const { window, context, request, read } = fixture();
  const blocked = blockFirstRead(window);
  const pending = request();
  await blocked.started;
  context.updateWorkspaceTimezone("Europe/Prague");
  context.commitDeletedChatModel({ provider_id: "local", model: "model" });
  blocked.finish(settings(2));
  await pending;
  for (const state of [read("settingsState"), window.workspaceCache.peek("settings")]) {
    assert.equal(state.workspace.timezone_name, "Europe/Prague");
    assert.equal(state.chatModels.length, 0);
  }
});

test("index refresh applies only embeddings and job history without replacing newer chat defaults", async () => {
  const { context, window, request, read, rendered } = fixture();
  context.updateWorkspaceTimezone("Europe/Prague");
  const latest = { ...settings(3), chatDefaults: { chatProviderId: "new" } };
  window.workspaceCache.store("settings", latest);
  window.chatContext.getSettings = () => settings(4);
  await request();
  assert.equal(read("settingsState.embeddings.revision"), 4);
  assert.equal(read("settingsState.workspace.timezone_name"), "Europe/Prague");
  assert.equal(window.workspaceCache.peek("settings").chatDefaults.chatProviderId, "new");
  assert.deepEqual(rendered, [[1]]);
});

test("100 simultaneous job completions share one settings and status read", async () => {
  const { request, calls, rendered } = fixture();
  await Promise.all(Array.from({ length: 100 }, () => request()));
  assert.deepEqual(calls, { settings: 1, status: 1 });
  assert.deepEqual(rendered, [[1]]);
});

test("a burst during an active read schedules one follow-up and skips the stale result", async () => {
  const { request, window, calls, rendered } = fixture();
  const blocked = blockFirstRead(window);
  const first = request();
  await blocked.started;
  const more = Array.from({ length: 100 }, () => request());
  blocked.finish(settings(0));
  await Promise.all([first, ...more]);
  assert.deepEqual(calls, { settings: 1, status: 2 });
  assert.deepEqual(rendered, [[2]]);
});

test("closing settings while a refresh is pending discards the result", async () => {
  const { request, window, calls, rendered } = fixture();
  const blocked = blockFirstRead(window);
  const first = request();
  await blocked.started;
  window.settingsOverlay.isOpen = () => false;
  blocked.finish(settings(0));
  await first;
  await request();
  assert.equal(calls.status, 1);
  assert.equal(rendered.length, 0);
});

test("failed refresh releases the shared request so a later notification can recover", async () => {
  const { request, window, rendered } = fixture();
  const blocked = blockFirstRead(window);
  const pending = request();
  await blocked.started;
  blocked.fail(new Error("unavailable"));
  await pending;
  assert.equal(rendered.length, 0);
  await request();
  assert.deepEqual(rendered, [[2]]);
});

test("a full settings commit supersedes an older embedding snapshot", async () => {
  const { request, window, context, read, rendered } = fixture();
  const blocked = blockFirstRead(window);
  const first = request();
  await blocked.started;
  context.commitSettingsState(settings(3));
  blocked.finish(settings(2));
  await first;
  assert.equal(read("settingsState.embeddings.revision"), 3);
  assert.equal(rendered.length, 0);
});
