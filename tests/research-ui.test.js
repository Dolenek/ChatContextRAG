const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { FakeElement } = require("./renderer-elements");

const read = (file) => fs.readFileSync(path.join(__dirname, "..", "renderer", file), "utf8");

function createController() {
  const elements = new Map([
    ["#question-input", new FakeElement("textarea")],
    ["#chat-form button[type='submit']", new FakeElement("button")],
    ["#chat-stop", new FakeElement("button")],
    ["#chat-readonly-notice", new FakeElement("p")],
  ]);
  const requests = [];
  const events = [];
  const window = {
    chatContext: {
      askDatabaseStreaming: (question, history, scope, selection, sessionId, publish) =>
        new Promise((resolve, reject) => {
          requests.push({ question, history, selection, sessionId, publish, resolve, reject });
        }),
      cancelChat: () => events.push("cancel"),
    },
    chatScopeSelector: { getSelectedScope: () => null },
    modelSelector: { getChatSelection: () => ({}), updateAvailability() {} },
    retrievalModeSelector: { getSelection: () => ({ retrievalMode: "deep" }) },
    shellController: { openContext() {}, showScreen() {}, setDiscordActive() {}, closeDrawer() {} },
    contextPanel: { clear() {}, showSources() {} },
    conversationView: conversationFixture(events),
  };
  const select = (name) => elements.get(name);
  vm.runInNewContext(read("chat-controller.js"), { document: { querySelector: select }, window });
  window.chatController.bind({ showToast: (message) => events.push(message) });
  const input = select("#question-input");
  function ask(question) {
    input.value = question;
    return window.chatController.submitQuestion({ preventDefault() {} });
  }
  return { window, events, ask, requests, stop: select("#chat-stop"), input };
}

function conversationFixture(events) {
  return {
    appendUser: () => new FakeElement(),
    appendThinking: () => new FakeElement(),
    removeThinking() {}, resetComposer() {}, reset() {}, markPersisted() {},
    markFailed: () => events.push("failed"),
    updateThinking: () => events.push("progress"),
    replaceThinking: (_entry, text, _sources, _tools, research) => events.push([text, research]),
    renderMessages: (messages) => events.push(messages[0].content),
  };
}

test("cancel and reset isolate late stream records from the next turn", async () => {
  const { window, events, ask, requests, stop } = createController();
  const first = ask("initial");
  await ask("duplicate");
  assert.equal(requests.length, 1);
  assert.equal(requests[0].selection.retrievalMode, "deep");
  assert.equal(stop.classList.contains("hidden"), false);
  stop.listeners.click();
  const second = ask("second");
  requests[0].publish({ type: "research_progress" });
  requests[0].resolve({ answer: "late", chat_session_id: "stale" });
  await first;
  assert.equal(window.chatController.isSubmitting(), true);
  window.chatController.resetConversation("novým zdrojem");
  requests[1].reject(new Error("late error"));
  await second;
  const third = ask("third");
  assert.equal(requests[2].history.length, 0);
  assert.equal(requests[2].sessionId, null);
  const research = { items: [] };
  requests[2].resolve({ answer: "current", research });
  await third;
  assert.deepEqual(events, ["cancel", "Hledání zastaveno.", "cancel", ["current", research]]);
  assert.equal(stop.classList.contains("hidden"), true);
});

test("failed questions stay out of history and sidebar failures cannot undo a saved answer", async () => {
  const { window, events, ask, requests } = createController();
  window.chatHistoryUi = { responseSaved: async () => { throw new Error("offline"); } };
  const failed = ask("failed message");
  requests[0].reject(new Error("missing provider"));
  await failed;
  const ok = ask("accepted");
  assert.equal(requests[1].history.length, 0);
  requests[1].resolve({ answer: "saved", chat_session_id: "one" });
  await ok;
  const followup = ask("more");
  assert.equal(requests[2].sessionId, "one");
  assert.deepEqual(Array.from(requests[2].history, (message) => message.content), ["accepted", "saved"]);
  requests[2].resolve({ answer: "next" });
  await followup;
  assert.equal(events.filter((event) => event === "failed").length, 1);
});

test("the newest restored conversation wins when responses arrive in reverse order", async () => {
  const { window, events } = createController();
  const pending = new Map();
  window.chatContext.hideDiscord = async () => {};
  window.chatContext.getChatSession = (id) => new Promise((resolve) => pending.set(id, resolve));
  window.chatScopeSelector.refresh = async () => {};
  window.chatScopeSelector.restoreScope = () => true;
  window.modelSelector.prepare = async () => {};
  window.modelSelector.restoreSelection = () => true;
  window.retrievalModeSelector.restore = () => false;
  window.chatHistoryUi = { setActiveSession() {} };
  const first = window.chatController.restoreSession("first");
  await new Promise(setImmediate);
  const second = window.chatController.restoreSession("second");
  await new Promise(setImmediate);
  pending.get("second")({ session_id: "two", messages: [{ content: "B" }] });
  await second;
  pending.get("first")({ session_id: "one", messages: [{ content: "A" }] });
  await first;
  assert.deepEqual(events, ["B"]);
  assert.equal(window.chatController.isReadOnly(), true);
  window.chatController.scopeAvailabilityChanged(false);
  window.chatController.scopeAvailabilityChanged(true);
  assert.equal(window.chatController.isReadOnly(), true);
});

test("inline and timeline citations resolve against their own source list without HTML", () => {
  const opened = [];
  const window = {
    contextPanel: { showSources: (sources) => opened.push(sources[0].content) },
    contextDetailModal: { open: (id) => opened.push(id) },
  };
  const document = {
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (text) => ({ textContent: text }),
  };
  vm.runInNewContext(read("research-view.js"), { document, window });
  const answer = window.researchView.createAnswer;
  const first = answer("<p> [E1] [E2]", [{ content: "A", evidence_id: "E1" }]);
  const next = answer("ignored", [{ content: "B", evidence_id: "E1" }], {
    incomplete: true,
    items: [{ text: "<img>", kind: "inference", evidence_ids: ["E1"] }],
  });
  assert.equal(first.children[0].textContent, "<p> ");
  assert.equal(first.children[3].tagName, undefined);
  assert.match(next.children[0].textContent, /neúplná/);
  const claim = next.children[1].children[1].children[0].children[0];
  assert.equal(claim.textContent, "<img>");
  claim.children[1].listeners.click();
  first.children[1].listeners.click();
  assert.deepEqual(opened, ["B", "E1", "A", "E1"]);
});

test("cancelling while CSRF loads prevents any chat submission", async () => {
  let complete;
  const calls = [];
  const window = { setTimeout, clearTimeout };
  const fetch = (path) => {
    calls.push(path);
    return new Promise((resolve) => { complete = resolve; });
  };
  const document = { body: new FakeElement(), querySelector: () => null };
  vm.runInNewContext(read("runtime-bridge.js"), { document, window, fetch, AbortController });
  const pending = window.chatContext.askDatabaseStreaming("ask", [], null, { retrievalMode: "deep" });
  window.chatContext.cancelChat();
  complete({ ok: true, text: async () => '{"csrf_token":"test"}' });
  await assert.rejects(pending, /zastavena/);
  assert.deepEqual(calls, ["/api/auth/session"]);
});

test("explicit research mode survives a settings refresh and restored limits stay session-local", () => {
  const selector = new FakeElement("select");
  const notice = new FakeElement();
  const options = { adaptive: {}, deep: {} };
  selector.querySelector = (query) => query.includes("adaptive") ? options.adaptive : options.deep;
  const document = { querySelector: (id) => id === "#research-notice" ? notice : selector };
  const window = {};
  vm.runInNewContext(read("retrieval-mode-selector.js"), { document, window });
  const retrieval = window.retrievalModeSelector;
  const model = { providerId: "local", model: "test", supportsArchiveTools: true };
  retrieval.bind({ resetConversation() {} });
  retrieval.applyModel(model);
  selector.value = "deep";
  selector.listeners.change();
  retrieval.applyModel({ ...model });
  assert.equal(selector.value, "deep");
  assert.equal(notice.classList.contains("hidden"), false);
  assert.equal(retrieval.restore("deep", 4100), true);
  assert.equal(retrieval.getSelection().evidenceCharacterLimit, 4100);
  retrieval.release();
  assert.equal(retrieval.getSelection().evidenceCharacterLimit, 24000);
  assert.equal(selector.value, "adaptive");
  retrieval.applyModel({ ...model, supportsArchiveTools: false });
  assert.equal(options.deep.disabled, true);
  assert.equal(retrieval.restore("deep", 8000), false);
});
