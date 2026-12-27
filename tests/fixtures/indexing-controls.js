const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class FakeElement {
  constructor() {
    this.children = [];
    this.dataset = {};
    this.disabled = false;
    this.style = {};
    this.attributes = {};
    this.textContent = "";
    this.listeners = {};
    this.classList = { contains: () => false, add: () => {}, remove: () => {} };
  }

  append(...children) {
    this.children.push(...children);
  }

  replaceChildren(...children) {
    this.children = children;
  }

  addEventListener(name, callback) {
    this.listeners[name] = callback;
  }

  setAttribute(name, value) {
    this.attributes[name] = value;
  }

  getAttribute(name) {
    return this.attributes[name] ?? null;
  }

  removeAttribute(name) {
    delete this.attributes[name];
  }
}

function loadControls(jobResponse = null, settings = null) {
  const elements = new Map([
    ["#indexing-jobs", new FakeElement()],
    ["#index-pending-button", new FakeElement()],
    ["#overview-screen", new FakeElement()],
  ]);
  const scheduledCallbacks = [];
  const documentListeners = {};
  const document = {
    hidden: false,
    createElement: () => new FakeElement(),
    querySelector: (selector) => elements.get(selector),
    addEventListener: (name, callback) => { documentListeners[name] = callback; },
  };
  const context = {
    window: {
      workspaceCache: { peek: () => settings },
      chatContext: {
        getActiveIndexingJobs: async () => typeof jobResponse === "function"
          ? jobResponse() : jobResponse,
      },
      clearTimeout: () => {},
      setTimeout: (callback) => {
        scheduledCallbacks.push(callback);
        return scheduledCallbacks.length;
      },
    },
    document,
  };
  const source = fs.readFileSync(
    path.join(__dirname, "..", "..", "renderer", "indexing-controls.js"), "utf8",
  );
  vm.runInNewContext(source, context);
  return {
    controls: context.window.indexingControls, document, documentListeners,
    elements, scheduledCallbacks,
  };
}

module.exports = { FakeElement, loadControls };
