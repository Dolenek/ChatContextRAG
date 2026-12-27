const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function element() {
  return {
    value: "", textContent: "", disabled: false,
    classList: { add() {}, remove() {} },
    replaceChildren(...items) { this.children = items; this.value = items[0]?.value || ""; },
    addEventListener(type, handler) { this[type] = handler; },
  };
}

function fixture() {
  const elements = new Map();
  const get = (selector) => {
    if (!elements.has(selector)) elements.set(selector, element());
    return elements.get(selector);
  };
  const chatContext = {
    selectWhatsAppExport: async () => ({ fileName: "family.txt" }),
    previewWhatsAppExport: async () => ({ message_count: 1, samples: [] }),
    getWhatsAppConversations: async () => [],
  };
  const window = { chatContext };
  let id = 0;
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../renderer/whatsapp-import-ui.js"), "utf8"), {
    window, document: { querySelector: get, createElement: element },
    Option: class { constructor(label, value) { this.textContent = label; this.value = value; } },
    crypto: { randomUUID: () => String(++id) },
  });
  const errors = [];
  window.whatsappImportUi.bind({
    openDrawerPanel() {}, showImportResult() {}, refreshWorkspaceData() {},
    showToast(message, error) { if (error) errors.push(message); },
  });
  return { get, chatContext, errors };
}

test("late or failed previews cannot enable import for a different file", async () => {
  const { get, chatContext, errors } = fixture();
  const pending = Promise.withResolvers();
  chatContext.previewWhatsAppExport = () => pending.promise;
  const first = get("#select-whatsapp-file-button").click();
  await Promise.resolve();
  chatContext.previewWhatsAppExport = async () => { throw new Error("invalid"); };
  await get("#select-whatsapp-file-button").click();
  pending.resolve({ message_count: 4, detected_date_order: "MDY", samples: [] });
  await first;
  get("#whatsapp-conversation-name").input();
  assert.equal(get("#whatsapp-date-order").value, "");
  assert.equal(get("#import-whatsapp-button").disabled, true);
  assert.deepEqual(errors, ["invalid"]);
});

test("in-flight import locks controls and retry reuses its new conversation ID", async () => {
  const { get, chatContext, errors } = fixture();
  const pending = Promise.withResolvers();
  const uploads = [];
  let progress;
  chatContext.importWhatsAppExport = (options, callback) => {
    uploads.push(options);
    progress = callback;
    return pending.promise;
  };
  await get("#select-whatsapp-file-button").click();
  const button = get("#import-whatsapp-button");
  const inFlight = button.click();
  await button.click();
  assert.equal(button.disabled, true);
  assert.equal(get("#whatsapp-date-order").disabled, true);
  assert.equal(get("#select-whatsapp-file-button").disabled, true);
  const status = get("#whatsapp-import-progress");
  assert.match(status.textContent, /Odesílám/);
  progress({ processed_count: 0, total_count: null });
  assert.match(status.textContent, /Ověřuji/);
  progress({ processed_count: 400, total_count: 801 });
  assert.match(status.textContent, /400 z 801/);
  pending.reject(new Error("timeout"));
  await inFlight;
  progress({ processed_count: 800, total_count: 801 });
  assert.equal(status.textContent, "");
  assert.equal(button.disabled, false);
  chatContext.importWhatsAppExport = async (options) => { uploads.push(options); return {}; };
  await button.click();
  assert.equal(uploads.length, 2);
  assert.equal(uploads[0].conversation_id, uploads[1].conversation_id);
  assert.deepEqual(errors, ["timeout"]);
});

test("an existing label containing a separator survives re-import unchanged", async () => {
  const { get, chatContext } = fixture();
  chatContext.getWhatsAppConversations = async () => [
    { conversation_id: "family", display_name: "Dům · zahrada", message_count: 1 },
  ];
  let upload;
  chatContext.importWhatsAppExport = async (options) => { upload = options; return {}; };
  await get("#open-whatsapp-button").click();
  const destination = get("#whatsapp-conversation-select");
  destination.value = "family";
  destination.change();
  await get("#select-whatsapp-file-button").click();
  await get("#import-whatsapp-button").click();
  assert.equal(upload.conversation_id, "family");
  assert.equal(upload.conversation_label, "Dům · zahrada");
});
