// Copyright (c) 2026 xhdlphzr
// SPDX-License-Identifier: MIT

// Minimal DOM harness that executes the real inline frontend scripts without
// adding a browser or npm dependency. It is intentionally small: tests only
// exercise the DOM surface needed by the behaviors they cover.

import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const html = fs.readFileSync(
  new URL("../../templates/index.html", import.meta.url),
  "utf8",
);
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(
  (match) => match[1],
);
assert.equal(scripts.length, 2, "expected two inline application scripts");

class ClassList {
  constructor(element) {
    this.element = element;
  }

  _names() {
    return (this.element._className || "").split(/\s+/).filter(Boolean);
  }

  _write(names) {
    this.element._className = [...new Set(names)].join(" ");
  }

  add(...names) {
    this._write([...this._names(), ...names]);
  }

  remove(...names) {
    const removeSet = new Set(names);
    this._write(this._names().filter((name) => !removeSet.has(name)));
  }

  toggle(name, force) {
    if (force === undefined) {
      if (this.contains(name)) {
        this.remove(name);
        return false;
      }
      this.add(name);
      return true;
    }
    if (force) this.add(name);
    else this.remove(name);
    return Boolean(force);
  }

  contains(name) {
    return this._names().includes(name);
  }
}

function matchesSimpleSelector(element, selector) {
  const parts = selector.trim().split(/\s+/);
  if (parts.length > 1) {
    if (!matchesSimpleSelector(element, parts[parts.length - 1])) return false;
    let ancestor = element.parentNode;
    for (let index = parts.length - 2; index >= 0; index -= 1) {
      while (ancestor && !matchesSimpleSelector(ancestor, parts[index])) {
        ancestor = ancestor.parentNode;
      }
      if (!ancestor) return false;
      ancestor = ancestor.parentNode;
    }
    return true;
  }
  if (!element || !element.tagName) return false;
  if (selector === "[id]") return Boolean(element.id);
  if (selector.startsWith("#")) {
    return element.id === selector.slice(1);
  }
  if (selector.startsWith(".")) {
    return selector
      .slice(1)
      .split(".")
      .every((name) => element.classList.contains(name));
  }
  return element.tagName.toLowerCase() === selector.toLowerCase();
}

class Element {
  constructor(tagName, ownerDocument) {
    this.tagName = String(tagName).toUpperCase();
    this.ownerDocument = ownerDocument;
    this.children = [];
    this.parentNode = null;
    this.attrs = {};
    this.dataset = {};
    this.style = {};
    this._className = "";
    this._textContent = "";
    this._innerHTML = "";
    this.id = "";
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.selectedOptions = [];
    this.classList = new ClassList(this);
    this.listeners = {};
  }

  get className() {
    return this._className;
  }

  set className(value) {
    this._className = String(value);
  }

  get textContent() {
    return this._textContent;
  }

  set textContent(value) {
    this._textContent = String(value);
    this.children = [];
  }

  get innerHTML() {
    return this._innerHTML;
  }

  set innerHTML(value) {
    this._innerHTML = String(value);
    if (this._innerHTML === "") this.children = [];
  }

  appendChild(child) {
    if (child.parentNode) child.remove();
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  insertBefore(child, reference) {
    if (child.parentNode) child.remove();
    child.parentNode = this;
    if (reference === null || reference === undefined) {
      this.children.push(child);
      return child;
    }
    const index = this.children.indexOf(reference);
    if (index === -1) throw new Error("reference node is not a child");
    this.children.splice(index, 0, child);
    return child;
  }

  get nextSibling() {
    if (!this.parentNode) return null;
    const index = this.parentNode.children.indexOf(this);
    return this.parentNode.children[index + 1] || null;
  }

  remove() {
    if (!this.parentNode) return;
    this.parentNode.children = this.parentNode.children.filter(
      (child) => child !== this,
    );
    this.parentNode = null;
  }

  removeAttribute(name) {
    if (name === "id") this.id = "";
    delete this.attrs[name];
  }

  setAttribute(name, value) {
    this.attrs[name] = String(value);
    if (name === "id") this.id = String(value);
  }

  getAttribute(name) {
    if (name === "id") return this.id || null;
    return Object.prototype.hasOwnProperty.call(this.attrs, name)
      ? this.attrs[name]
      : null;
  }

  addEventListener(type, handler) {
    (this.listeners[type] ||= []).push(handler);
  }

  closest(selector) {
    let current = this;
    while (current) {
      if (matchesSimpleSelector(current, selector)) return current;
      current = current.parentNode;
    }
    return null;
  }

  click() {
    for (const handler of this.listeners.click || []) {
      handler({ target: this, stopPropagation() {}, preventDefault() {} });
    }
    this.ownerDocument._clicks.push(this);
  }

  focus() {}

  cloneNode(deep = true) {
    const clone = new Element(this.tagName, this.ownerDocument);
    clone.id = this.id;
    clone._className = this._className;
    clone._textContent = this._textContent;
    clone._innerHTML = this._innerHTML;
    clone.style = { ...this.style };
    clone.dataset = { ...this.dataset };
    clone.attrs = { ...this.attrs };
    clone.value = this.value;
    clone.checked = this.checked;
    clone.disabled = this.disabled;
    clone.selectedOptions = this.selectedOptions.map((item) => ({
      ...item,
    }));
    if (deep) {
      for (const child of this.children) {
        clone.appendChild(child.cloneNode(true));
      }
    }
    return clone;
  }

  querySelectorAll(selector) {
    const selectors = selector
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean);
    const found = [];
    const walk = (element) => {
      for (const child of element.children) {
        if (selectors.some((part) => matchesSimpleSelector(child, part))) {
          found.push(child);
        }
        walk(child);
      }
    };
    walk(this);
    return found;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  getBoundingClientRect() {
    return { width: 520, height: 320, left: 0, top: 0, right: 520, bottom: 320 };
  }
}

class Document {
  constructor() {
    this.elements = new Map();
    this.body = new Element("body", this);
    this.head = new Element("head", this);
    this.documentElement = new Element("html", this);
    this.fonts = { ready: Promise.resolve() };
    this.listeners = {};
    this._clicks = [];
  }

  createElement(tagName) {
    return new Element(tagName, this);
  }

  _findById(element, id) {
    if (element.id === id) return element;
    for (const child of element.children) {
      const found = this._findById(child, id);
      if (found) return found;
    }
    return null;
  }

  getElementById(id) {
    if (!this.elements.has(id)) {
      const found =
        this._findById(this.body, id) || this._findById(this.head, id);
      if (found) {
        this.elements.set(id, found);
      } else {
        const element = this.createElement("div");
        element.id = id;
        this.elements.set(id, element);
      }
    }
    return this.elements.get(id);
  }

  querySelectorAll(selector) {
    return this.body.querySelectorAll(selector);
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  addEventListener(type, handler) {
    (this.listeners[type] ||= []).push(handler);
  }
}

function createEnvironment() {
  const document = new Document();
  const socketEvents = [];
  const fetchCalls = [];
  const timers = [];
  const socket = {
    on() {},
    emit(event, payload) {
      socketEvents.push({ event, payload });
    },
  };
  let fetchHandler = () => ({ json: async () => ({}) });
  const context = {
    document,
    window: null,
    console,
    devicePixelRatio: 1,
    io: () => socket,
    socket,
    CodeMirror: () => ({
      setValue() {},
      setOption() {},
      getValue() {
        return "";
      },
      refresh() {},
    }),
    html2canvas: null,
    fetch(url, options) {
      fetchCalls.push({ url: String(url), options: options || {} });
      return Promise.resolve(fetchHandler(String(url), options || {}));
    },
    URL: {
      createObjectURL() {
        return "blob:frontend-harness";
      },
      revokeObjectURL() {},
    },
    setTimeout(handler, delay) {
      timers.push({ handler, delay });
      return timers.length;
    },
    clearTimeout() {},
    requestAnimationFrame() {
      return 0;
    },
  };
  context.window = context;
  context.globalThis = context;
  vm.createContext(context);
  for (const script of scripts) {
    vm.runInContext(script, context, { filename: "inline-app.js" });
  }
  return {
    context,
    document,
    socket,
    socketEvents,
    fetchCalls,
    timers,
    setFetch(handler) {
      fetchHandler = handler;
    },
    eval(code) {
      return vm.runInContext(code, context);
    },
  };
}

async function flush() {
  for (let i = 0; i < 8; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

function toastMessages(document) {
  return document.getElementById("toast-container").children.map((toast) => ({
    text: toast.textContent,
    className: toast.className,
  }));
}

async function caseExportDoesNotLeakControls(document, env) {
  const poemSection = document.getElementById("poem-section");
  const checker = document.createElement("div");
  checker.id = "checker-inline";
  checker.className = "checker-inline";
  poemSection.appendChild(checker);
  const tool = document.createElement("div");
  tool.id = "tool-status";
  tool.className = "tool-status";
  poemSection.appendChild(tool);
  const display = document.createElement("div");
  display.id = "poem-display";
  display.appendChild(document.createElement("span"));
  poemSection.appendChild(display);
  const header = document.createElement("div");
  header.className = "section-header-row";
  poemSection.appendChild(header);
  document.body.appendChild(poemSection);
  let captured = null;
  env.context.html2canvas = (element, options) => {
    captured = {
      element,
      options,
      parentAtCall: element.parentNode === document.body,
      classes: element.className,
      leakedIds: element
        .querySelectorAll("[id]")
        .map((child) => child.id)
        .filter((id) => id === "checker-inline" || id === "tool-status"),
      allIds: element.querySelectorAll("[id]").map((child) => child.id),
      exportedDisplay: element.querySelector("#poem-export-display"),
    };
    return Promise.resolve({
      toBlob(callback) {
        callback({ size: 12 });
      },
    });
  };
  env.eval(`
    exportHistoryImage({
      id: 7,
      topic: "夜思",
      poem: "夜思\\n床前明月光",
      centered: true,
    });
  `);
  await flush();
  assert.ok(captured, "html2canvas should be invoked");
  assert.equal(captured.options.backgroundColor, "#f5ecde");
  assert.equal(captured.parentAtCall, true);
  assert.equal(captured.classes.includes("poem-export-capture"), true);
  assert.equal(captured.element.id, "");
  assert.deepEqual(captured.leakedIds, []);
  assert.deepEqual(captured.allIds, ["poem-export-display"]);
  assert.ok(captured.exportedDisplay);
  const exportedText = captured.exportedDisplay.children
    .map((child) => child.textContent)
    .join("|");
  assert.ok(exportedText.includes("夜思"));
  assert.ok(exportedText.includes("床前明月光"));
  assert.equal(captured.element.parentNode, null, "export clone is removed");
  assert.ok(
    poemSection.children.some((child) => child.id === "checker-inline"),
    "original source section is not mutated",
  );
  assert.ok(
    poemSection.children.some((child) => child.id === "tool-status"),
    "original tool status is not mutated",
  );
}

async function caseEditButtonFollowsLastPoem(document, env) {
  env.eval("lastPoem = []; applyButtonStates();");
  const edit = document.getElementById("btn-edit-poem");
  assert.equal(edit.classList.contains("hidden"), true);
  env.eval(`
    handleDone({
      title: "静夜思",
      final_poem: ["床前明月光", "疑是地上霜"],
      formatted_poem: "静夜思\\n床前明月光\\n疑是地上霜",
      checker_pass: false,
      centered: true,
    });
  `);
  assert.equal(edit.classList.contains("hidden"), false);
  assert.deepEqual(
    Array.from(env.eval("lastPoem")),
    ["床前明月光", "疑是地上霜"],
  );
}

async function caseSelectedTemplateValidation(document, env) {
  env.eval(`
    TEMPLATES = [
      { key: "zh_left", centered: false },
      { key: "zh_right", centered: true },
    ];
    ACTIVE_TEMPLATE_KEY = "";
    isGenerating = false;
    isPaused = true;
  `);
  const topic = document.getElementById("topic");
  topic.value = "秋思";
  document.getElementById("mode-select").value = "single";
  const select = document.getElementById("template-select");
  select.value = "";
  env.eval("startGenerate();");
  assert.equal(
    env.socketEvents.filter((item) => item.event === "generate").length,
    0,
  );
  assert.ok(
    toastMessages(document).some((toast) =>
      toast.text.includes("select_template"),
    ),
  );
  select.value = "zh_left";
  select.selectedOptions = [{ textContent: "左对齐模板" }];
  env.eval("startGenerate();");
  const generated = env.socketEvents.filter((item) => item.event === "generate");
  assert.equal(generated.length, 1);
  assert.equal(generated[0].payload.template_key, "zh_left");
  assert.equal(env.eval("ACTIVE_TEMPLATE_KEY"), "zh_left");
  assert.equal(env.eval("isGenerating"), true);
  select.value = "zh_right";
  env.eval(`
    isGenerating = false;
    applyRoundSnapshot({ title: "秋思", poem: ["洛阳城里见秋风"] });
  `);
  const display = document.getElementById("poem-display");
  assert.ok(
    display.children.some((child) => child.classList.contains("poem-left")),
    "apply snapshot uses the generation template, not the changed selector",
  );
  env.eval(`
    ACTIVE_TEMPLATE_KEY = "";
    applyRoundSnapshot({ title: "秋思", poem: ["洛阳城里见秋风"] });
  `);
  assert.equal(
    display.children.some((child) => child.classList.contains("poem-left")),
    false,
    "without an active key the current selector is the fallback",
  );
  const editorLines = document.getElementById("poem-editor-lines");
  editorLines.value = "洛阳城里见秋风";
  env.setFetch(() => ({ json: async () => ({ status: "error" }) }));
  env.eval(`
    ACTIVE_TEMPLATE_KEY = "zh_left";
  `);
  document.getElementById("template-select").value = "zh_right";
  env.eval("validatePoemDraft();");
  await flush();
  const validation = env.fetchCalls.filter(
    (call) => call.url === "/api/validate-poem",
  );
  assert.equal(validation.length, 1);
  assert.equal(JSON.parse(validation[0].options.body).template_key, "zh_left");
}

async function casePackagedFlagStillChecksLexicon(document, env) {
  env.setFetch((url) => {
    if (url === "/api/version") {
      return {
        json: async () => ({
          status: "ok",
          version: "6.7.0",
          update_supported: false,
        }),
      };
    }
    if (url === "/api/update/result") {
      return { json: async () => ({ status: "none" }) };
    }
    if (url === "/api/update/install/status") {
      return { json: async () => ({ status: "idle" }) };
    }
    if (url.startsWith("/api/lexicon/update/status")) {
      return {
        json: async () => ({
          updating: false,
          checking: false,
          checked: false,
          update_available: false,
          languages: [],
          last_error: "",
        }),
      };
    }
    return { json: async () => ({}) };
  });
  env.eval("initUpdateUI();");
  await flush();
  assert.ok(
    env.fetchCalls.some(
      (call) => call.url === "/api/lexicon/update/status",
    ),
    "source-mode startup still checks lexicon updates",
  );
  assert.equal(
    env.fetchCalls.some((call) => call.url.startsWith("/api/update/check")),
    false,
  );
}

async function caseSourceUpdateControlsStillAllowLexiconUpdates(document, env) {
  const updateButton = document.getElementById("btn-update");
  const checkButton = document.getElementById("btn-update-check");
  const openButton = document.getElementById("btn-update-open");
  updateButton.classList.add("hidden");
  openButton.classList.add("hidden");
  env.setFetch((url, options = {}) => {
    const method = String(options.method || "GET").toUpperCase();
    if (url === "/api/version") {
      return {
        json: async () => ({
          status: "ok",
          version: "6.7.0",
          frozen: false,
          update_supported: false,
        }),
      };
    }
    if (url === "/api/update/result") {
      return { json: async () => ({ status: "none" }) };
    }
    if (url === "/api/update/install/status") {
      return { json: async () => ({ status: "idle" }) };
    }
    if (url.startsWith("/api/lexicon/update/status")) {
      return {
        json: async () => ({
          updating: false,
          checking: false,
          checked: true,
          update_available: true,
          languages: [{ code: "zh", name: "CC-CEDICT" }],
          last_error: "",
        }),
      };
    }
    if (url === "/api/lexicon/update" && method === "POST") {
      return {
        ok: true,
        json: async () => ({
          updating: true,
          checking: false,
          checked: true,
          update_available: true,
          languages: [{ code: "zh", name: "CC-CEDICT" }],
          last_error: "",
        }),
      };
    }
    return { ok: false, json: async () => ({ status: "error" }) };
  });
  env.eval("VOCAB_BUSY = false;");
  env.eval("initUpdateUI();");
  await flush();

  assert.equal(
    updateButton.classList.contains("hidden"),
    false,
    "source mode still shows the header update button",
  );
  assert.equal(
    checkButton.disabled,
    true,
    "source mode disables software update checks",
  );
  assert.equal(
    openButton.classList.contains("hidden"),
    false,
    "source mode shows the install button as disabled",
  );
  assert.equal(openButton.disabled, true);
  assert.equal(
    env.fetchCalls.some((call) => call.url.startsWith("/api/update/check")),
    false,
  );

  env.eval("openUpdateModal();");
  assert.equal(
    document.getElementById("update-modal").classList.contains("hidden"),
    false,
  );
  assert.equal(
    document.getElementById("update-status").textContent,
    "update.disabled",
  );
  env.eval("checkUpdates(false); startUpdate();");
  await flush();
  assert.equal(checkButton.disabled, true);
  assert.equal(openButton.disabled, true);
  assert.equal(
    env.fetchCalls.some((call) => call.url.startsWith("/api/update/check")),
    false,
  );
  const installMutation = env.fetchCalls.find(
    (call) =>
      call.options.method === "POST" &&
      call.url.startsWith("/api/update/install"),
  );
  assert.equal(installMutation, undefined);

  const badge = document.getElementById("lexicon-update-badge");
  const panel = document.getElementById("update-lexicon-panel");
  const lexiconButton = document.getElementById("btn-update-lexicon");
  assert.equal(badge.classList.contains("hidden"), false);
  assert.equal(panel.classList.contains("hidden"), false);
  assert.equal(lexiconButton.classList.contains("hidden"), false);
  assert.equal(lexiconButton.disabled, false);
  env.eval("startLexiconUpdate();");
  await flush();
  const lexiconCall = env.fetchCalls.find(
    (call) => call.url === "/api/lexicon/update",
  );
  assert.ok(lexiconCall, "source mode can still update bundled lexicons");
  assert.equal(lexiconCall.options.method, "POST");
  assert.ok(lexiconCall.options.headers["X-CSRF-Token"]);
  assert.equal(env.eval("LEXICON_UPDATING"), true);
}

async function caseLexiconUpdateWaitsForBackgroundCheck(document, env) {
  const badge = document.getElementById("lexicon-update-badge");
  const lexiconButton = document.getElementById("btn-update-lexicon");
  let checking = true;
  let updatesStarted = 0;
  const lexiconState = () => ({
    updating: false,
    checking,
    checked: !checking,
    update_available: true,
    languages: [{ code: "zh", name: "CC-CEDICT" }],
    last_error: "",
  });
  env.setFetch((url, options = {}) => {
    const method = String(options.method || "GET").toUpperCase();
    if (url === "/api/version") {
      return {
        json: async () => ({
          status: "ok",
          version: "6.7.0",
          frozen: false,
          update_supported: false,
        }),
      };
    }
    if (url === "/api/update/result") {
      return { json: async () => ({ status: "none" }) };
    }
    if (url === "/api/update/install/status") {
      return { json: async () => ({ status: "idle" }) };
    }
    if (url.startsWith("/api/lexicon/update/status")) {
      return { json: async () => lexiconState() };
    }
    if (url === "/api/lexicon/update" && method === "POST") {
      updatesStarted += 1;
      return {
        ok: true,
        json: async () => ({
          ...lexiconState(),
          updating: true,
          languages: [{ code: "zh", name: "CC-CEDICT" }],
        }),
      };
    }
    return { ok: false, json: async () => ({ status: "error" }) };
  });
  env.eval("VOCAB_BUSY = false; initUpdateUI();");
  await flush();

  assert.equal(badge.classList.contains("hidden"), false);
  assert.equal(lexiconButton.classList.contains("hidden"), false);
  assert.equal(
    lexiconButton.disabled,
    false,
    "an available lexicon update remains clickable during the background check",
  );
  env.eval("startLexiconUpdate();");
  await flush();
  assert.equal(updatesStarted, 0, "clicking waits instead of hitting a 409");
  assert.equal(env.eval("LEXICON_PENDING_UPDATE"), true);
  assert.equal(lexiconButton.disabled, true);

  checking = false;
  env.eval("pollLexiconStatus();");
  await flush();
  assert.equal(updatesStarted, 1);
  assert.equal(env.eval("LEXICON_PENDING_UPDATE"), false);
  assert.equal(env.eval("LEXICON_UPDATING"), true);
  const updateCall = env.fetchCalls.find(
    (call) => call.url === "/api/lexicon/update",
  );
  assert.ok(updateCall);
  assert.equal(updateCall.options.method, "POST");
  assert.ok(updateCall.options.headers["X-CSRF-Token"]);
}

async function caseHistoryManagementReordersDeletesAndClears(document, env) {
  let history = [
    { id: 1, topic: "春夜", template_name: "五绝", created_at: "2026-01-01" },
    { id: 2, topic: "秋思", template_name: "七绝", created_at: "2026-01-02" },
    { id: 3, topic: "夏意", template_name: "五律", created_at: "2026-01-03" },
  ];
  env.setFetch((url, options = {}) => {
    const method = String(options.method || "GET").toUpperCase();
    if (url === "/api/history?all=1" && method === "GET") {
      return {
        json: async () => history.map((item) => ({ ...item })),
      };
    }
    if (url === "/api/history/order" && method === "POST") {
      const body = JSON.parse(options.body);
      const byId = new Map(history.map((item) => [String(item.id), item]));
      history = body.order.map((id) => byId.get(String(id))).filter(Boolean);
      return { json: async () => ({ status: "ok", order: body.order }) };
    }
    if (url === "/api/history/delete" && method === "POST") {
      const body = JSON.parse(options.body);
      history = history.filter((item) => item.id !== body.id);
      return { json: async () => ({ status: "ok", id: body.id }) };
    }
    if (url === "/api/history/clear" && method === "POST") {
      const deleted = history.length;
      history = [];
      return { json: async () => ({ status: "ok", deleted }) };
    }
    return { json: async () => ({ status: "error" }) };
  });

  const historyModal = document.getElementById("history-modal");
  historyModal.classList.remove("hidden");
  env.eval("openHistoryManage();");
  assert.equal(historyModal.classList.contains("hidden"), true);
  assert.equal(
    document
      .getElementById("history-manage-modal")
      .classList.contains("hidden"),
    false,
  );
  assert.equal(
    env.fetchCalls.some((call) => call.url === "/api/history?all=1"),
    true,
  );
  await flush();

  const list = document.getElementById("history-manage-list");
  document.body.appendChild(list);
  let rows = Array.from(list.children);
  assert.deepEqual(
    rows.map((row) => row.dataset.id),
    ["1", "2", "3"],
  );
  assert.equal(rows[0].draggable, true);
  env.eval(`
    var historyRows = document.querySelectorAll(
      "#history-manage-list .template-manage-item",
    );
    moveManageItem(
      document.getElementById("history-manage-list"),
      historyRows[0],
      historyRows[2],
      false,
    );
  `);
  assert.deepEqual(
    list.children.map((row) => row.dataset.id),
    ["2", "3", "1"],
    "moving a row below the last row puts it at the bottom",
  );
  env.eval("persistHistoryOrder();");
  await flush();
  const orderCall = env.fetchCalls.find(
    (call) => call.url === "/api/history/order",
  );
  assert.ok(orderCall);
  assert.equal(orderCall.options.method, "POST");
  assert.ok(orderCall.options.headers["X-CSRF-Token"]);
  assert.deepEqual(JSON.parse(orderCall.options.body), { order: [2, 3, 1] });
  assert.deepEqual(
    history.map((item) => item.id),
    [2, 3, 1],
  );

  rows = Array.from(list.children);
  rows[0].querySelector(".template-manage-delete").click();
  assert.equal(env.eval("Boolean(confirmState)"), true);
  assert.equal(confirmMessage(document), "history_manage.delete_confirm");
  env.eval("runConfirm();");
  await flush();
  const deleteCall = env.fetchCalls.find(
    (call) => call.url === "/api/history/delete",
  );
  assert.ok(deleteCall);
  assert.equal(deleteCall.options.method, "POST");
  assert.deepEqual(JSON.parse(deleteCall.options.body), { id: 2 });
  assert.deepEqual(
    list.children.map((row) => row.dataset.id),
    ["3", "1"],
  );

  env.eval("clearHistory();");
  assert.equal(env.eval("Boolean(confirmState)"), true);
  assert.equal(confirmMessage(document), "history_manage.clear_confirm");
  env.eval("runConfirm();");
  await flush();
  const clearCall = env.fetchCalls.find(
    (call) => call.url === "/api/history/clear",
  );
  assert.ok(clearCall);
  assert.equal(clearCall.options.method, "POST");
  assert.ok(clearCall.options.headers["X-CSRF-Token"]);
  assert.equal(history.length, 0);
  assert.equal(list.children.length, 1);
  assert.equal(list.children[0].classList.contains("history-empty"), true);
}

function confirmMessage(document) {
  return document.getElementById("confirm-message").textContent;
}

const cases = {
  export: caseExportDoesNotLeakControls,
  edit_button: caseEditButtonFollowsLastPoem,
  template_selection: caseSelectedTemplateValidation,
  lexicon_init: casePackagedFlagStillChecksLexicon,
  source_update_controls: caseSourceUpdateControlsStillAllowLexiconUpdates,
  lexicon_update_waits: caseLexiconUpdateWaitsForBackgroundCheck,
  history_management: caseHistoryManagementReordersDeletesAndClears,
};

async function main() {
  const requested = process.argv[2] || "all";
  const selected =
    requested === "all" ? Object.keys(cases) : [requested];
  for (const name of selected) {
    const test = cases[name];
    assert.ok(test, `unknown frontend behavior case: ${name}`);
    const env = createEnvironment();
    await test(env.document, env);
    process.stdout.write(`ok ${name}\n`);
  }
}

await main();
