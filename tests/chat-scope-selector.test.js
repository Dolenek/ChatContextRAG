const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { FakeElement } = require("./renderer-elements");

const projectRoot = path.resolve(__dirname, "..");

test("chat scope selector is wired from UI through Electron to the API", () => {
  const html = read("renderer/index.html");
  const selector = read("renderer/chat-scope-selector.js");
  const chatController = read("renderer/chat-controller.js");
  const preload = read("electron/preload.js");
  const databaseIpc = read("electron/database-ipc.js");

  assert.match(html, /id="chat-scope-select"/);
  assert.match(html, /Všechny uložené zprávy/);
  assert.match(selector, /source_type/);
  assert.match(selector, /conversation_id/);
  assert.match(selector, /\.scope-picker"\)\.addEventListener\("click"/);
  assert.match(selector, /chatScopeSelect\.showPicker\?\.\(\)/);
  assert.match(chatController, /getSelectedScope\(\)/);
  assert.match(preload, /getChatScopes/);
  assert.match(databaseIpc, /\/chat\/scopes/);
});

test("changing scope starts a fresh conversation history", () => {
  const selector = read("renderer/chat-scope-selector.js");
  const chatController = read("renderer/chat-controller.js");
  const bindings = read("renderer/event-bindings.js");

  assert.match(selector, /addEventListener\("change"/);
  assert.match(bindings, /chatScopeSelector\.bind\(window\.chatController\.resetConversation\)/);
  assert.match(chatController, /conversationHistory\.length = 0/);
});

test("scope refresh preserves rows while the first projection is unavailable", () => {
  const selector = read("renderer/chat-scope-selector.js");

  assert.match(selector, /response\.summary_ready === false && availableChatScopes\.size > 0/);
  assert.match(selector, /Připravuji souhrn…/);
  assert.match(selector, /response\.summary_error/);
});

test("startup loads lightweight status and database navigation paints before waiting", () => {
  const app = read("renderer/app.js");
  const bindings = read("renderer/event-bindings.js");

  assert.match(app, /overviewController\.refreshStatus\(true\)/);
  assert.doesNotMatch(app, /overviewController\.refresh\(\)/);
  assert.ok(
    bindings.indexOf('showScreen("overview")') < bindings.indexOf("overviewController.open()"),
  );
  assert.ok(
    bindings.indexOf("overviewController.open()") < bindings.indexOf("closeDiscordView(false)"),
  );
});

function read(relativePath) {
  return fs.readFileSync(path.join(projectRoot, relativePath), "utf8");
}

function scopeHarness() {
  const elements = new Map();
  const pending = [];
  const availability = [];
  function createElement(tag) {
    return Object.assign(new FakeElement(tag), { dataset: {} });
  }
  function select(id) {
    if (!elements.has(id)) elements.set(id, createElement("div"));
    return elements.get(id);
  }
  const document = { createElement, querySelector: select, querySelectorAll: () => [] };
  const window = {
    workspaceCache: {
      peek: () => null,
      load: () => new Promise((resolve) => pending.push(resolve)),
    },
    chatContext: {},
    chatController: { scopeAvailabilityChanged: (ready) => availability.push(ready) },
    chatSources: { createBrandIcon: () => createElement("svg") },
  };
  function Option(label, value) { this.label = label; this.value = value; }
  vm.runInNewContext(read("renderer/chat-scope-selector.js"), { document, window, Option });
  const control = window.chatScopeSelector;
  async function publish(scopes) {
    const refresh = control.refresh(true);
    pending.shift()({ scopes });
    await refresh;
  }
  return { control, pending, availability, publish };
}

test("a vanished scope stays selected and unavailable until it returns", async () => {
  const { control, availability, publish } = scopeHarness();
  const discord = { source_type: "discord", conversation_id: "20", display_name: "D" };
  const whatsapp = { source_type: "whatsapp", conversation_id: "20", display_name: "W" };
  await publish([discord, whatsapp]);
  assert.equal(control.restoreScope(discord), true);
  await publish([whatsapp]);
  assert.equal(control.isAvailable(), false);
  assert.equal(control.getSelectedScope().source_type, "discord");
  assert.equal(control.getSelectedScope().conversation_id, "20");
  await publish([discord, whatsapp]);
  assert.equal(control.isAvailable(), true);
  assert.deepEqual(availability, [false, true]);
});

test("late scope refreshes do not override the newest session selection", async () => {
  const { control, pending, publish } = scopeHarness();
  const first = { source_type: "discord", conversation_id: "1", display_name: "A" };
  const second = { source_type: "discord", conversation_id: "2", display_name: "B" };
  await publish([first, second]);
  control.restoreScope(first);
  const oldRefresh = control.refresh(true);
  const newRefresh = control.refresh(true);
  control.restoreScope(second);
  pending[1]({ scopes: [first, second] });
  await newRefresh;
  pending[0]({ scopes: [first] });
  await oldRefresh;
  assert.equal(control.getSelectedScope().conversation_id, "2");
  assert.equal(control.isAvailable(), true);
});
