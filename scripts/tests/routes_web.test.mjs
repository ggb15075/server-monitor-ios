// Run with: node --test scripts/tests/routes_web.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

const source = await readFile(new URL("../../assets/routes.js", import.meta.url), "utf8");
function qualityNode(extra = {}) {
  const now = new Date().toISOString(), source = (data) => ({ status: "ok", checked_at: now, last_success_at: now, stale: false, data });
  return { uuid: "node-1", status: "completed", checked_at: now, last_success_at: now, history: [], addresses: [{ ip: "8.8.8.8", version: 4, status: "completed", checked_at: now,
    sources: { geo: source({ country: "美国", city: "纽约", asn: 15169, isp: "Google", organization: "<img src=x onerror=alert(1)>" }),
      network: source({ prefix: "8.8.8.0/24", asns: [15169] }), risk: { status: "not_configured", checked_at: now, data: {} },
      blacklist: { status: "not_configured", message: "黑名单数据源未配置，结果未知。" }, native: { status: "not_supported", message: "IPPure 本机评分需升级节点采集服务。" } } }], ...extra };
}
// The harness models DOM ownership and mutations, not pixel layout. Browser QA
// still checks table width, row height, modal scrolling and keyboard focus traps.
class Node {
  constructor(tag, ownerDocument = null) {
    this.tagName = tag.toUpperCase(); this.localName = tag.toLowerCase(); this.nodeType = 1;
    this.ownerDocument = ownerDocument; this.children = []; this.attributes = {}; this.events = new Map();
    this.localText = ""; this.parentElement = null; this.open = false; this._className = ""; this._hidden = false;
    this.style = { setProperty(name, value) { this[name] = value; }, removeProperty(name) { delete this[name]; } };
    this.dataset = new Proxy({}, { set: (values, name, value) => {
      values[name] = String(value); this.setAttribute("data-" + String(name).replace(/[A-Z]/g, (letter) => "-" + letter.toLowerCase()), value); return true;
    } });
  }
  mutation(type, extra = {}) { this.ownerDocument?.enqueue({ type, target: this, addedNodes: [], removedNodes: [], ...extra }); }
  get className() { return this._className; }
  set className(value) { this._className = String(value); this.attributes.class = String(value); this.mutation("attributes", { attributeName: "class" }); }
  get classList() {
    const values = () => this.className.split(/\s+/).filter(Boolean);
    return { contains: (value) => values().includes(value), add: (...items) => { this.className = [...new Set([...values(), ...items])].join(" "); },
      remove: (...items) => { this.className = values().filter((value) => !items.includes(value)).join(" "); },
      toggle: (value, force) => { const enabled = force ?? !values().includes(value); this.classList[enabled ? "add" : "remove"](value); return enabled; } };
  }
  get hidden() { return this._hidden; }
  set hidden(value) { this._hidden = Boolean(value); if (value) this.attributes.hidden = ""; else delete this.attributes.hidden; this.mutation("attributes", { attributeName: "hidden" }); }
  get textContent() { return this.localText + this.children.map((child) => child.textContent).join(" "); }
  set textContent(value) { const removedNodes = this.children; this.localText = String(value); this.children = []; removedNodes.forEach((node) => { node.parentElement = null; }); this.mutation("childList", { removedNodes }); }
  get innerText() { return this.textContent; }
  get isConnected() { return this === this.ownerDocument?.body || Boolean(this.parentElement?.isConnected); }
  get parentNode() { return this.parentElement; }
  get childNodes() { return this.children; }
  get firstElementChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children.at(-1) || null; }
  get nextSibling() { const siblings = this.parentElement?.children || []; return siblings[siblings.indexOf(this) + 1] || null; }
  get nextElementSibling() { return this.nextSibling; }
  get previousElementSibling() { const siblings = this.parentElement?.children || []; return siblings[siblings.indexOf(this) - 1] || null; }
  get offsetParent() { return this.getClientRects().length ? this.parentElement : null; }
  getClientRects() { for (let node = this; node; node = node.parentElement) if (node.hidden || node.style.display === "none" || node.style.visibility === "hidden") return []; return this.isConnected ? [{}] : []; }
  getBoundingClientRect() { return { x: 0, y: 0, left: 0, top: 0, right: 800, bottom: 80, width: this.getClientRects().length ? 800 : 0, height: 80 }; }
  contains(node) { return this === node || this.children.some((child) => child.contains(node)); }
  adopt(ownerDocument) { this.ownerDocument = ownerDocument; this.children.forEach((child) => child.adopt(ownerDocument)); }
  appendChild(node) { return this.insertBefore(node, null); }
  append(...nodes) { nodes.forEach((node) => this.appendChild(node)); }
  prepend(...nodes) { [...nodes].reverse().forEach((node) => this.insertBefore(node, this.firstElementChild)); }
  insertBefore(node, reference) {
    if (reference === node) return node;
    node.remove(); node.parentElement = this; node.adopt(this.ownerDocument);
    const index = reference ? this.children.indexOf(reference) : -1;
    if (reference && index < 0) throw new Error("insertBefore reference is not a child");
    this.children.splice(index < 0 ? this.children.length : index, 0, node);
    this.mutation("childList", { addedNodes: [node] }); return node;
  }
  insertAdjacentElement(position, node) {
    if (position === "beforeend") return this.appendChild(node);
    if (position === "afterbegin") return this.insertBefore(node, this.firstElementChild);
    return this.parentElement.insertBefore(node, position === "afterend" ? this.nextSibling : this);
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "class") this._className = String(value);
    if (name === "hidden") this._hidden = true;
    if (name === "id" || name === "href") this[name] = String(value);
    this.mutation("attributes", { attributeName: name });
  }
  getAttribute(name) {
    if (name === "open") return this.open ? "" : null;
    if (Object.hasOwn(this.attributes, name)) return this.attributes[name];
    if (name === "id" || name === "href") return this[name] ?? null;
    return null;
  }
  hasAttribute(name) { return this.getAttribute(name) !== null; }
  removeAttribute(name) { delete this.attributes[name]; if (name === "hidden") this._hidden = false; if (name === "open") this.open = false; this.mutation("attributes", { attributeName: name }); }
  addEventListener(name, callback, options = {}) { const listeners = this.events.get(name) || []; listeners.push({ callback, once: options.once }); this.events.set(name, listeners); }
  removeEventListener(name, callback) { this.events.set(name, (this.events.get(name) || []).filter((entry) => entry.callback !== callback)); }
  dispatchEvent(value) {
    const event = { bubbles: false, cancelable: true, defaultPrevented: false, propagationStopped: false, target: this,
      preventDefault() { if (this.cancelable) this.defaultPrevented = true; }, stopPropagation() { this.propagationStopped = true; }, ...value };
    for (let current = this; current; current = event.bubbles && !event.propagationStopped ? current.parentElement : null) {
      event.currentTarget = current;
      for (const entry of [...(current.events.get(event.type) || [])]) { entry.callback(event); if (entry.once) current.removeEventListener(event.type, entry.callback); }
      current["on" + event.type]?.(event);
    }
    this.lastEvent = event; return !event.defaultPrevented;
  }
  matches(selector) {
    const simple = (node, value) => {
      let accepted = true;
      value = value.replace(/:not\(([^)]+)\)/g, (_, inner) => { if (node.matches(inner)) accepted = false; return ""; });
      value = value.replace(/:scope/g, "");
      value = value.replace(/\[([^\]\s~|^$*!=]+)(?:(\*=|\^=|\$=|=)["']?([^"'\]]*)["']?)?\]/g, (_, name, operator, expected) => {
        const actual = node.getAttribute(name), target = expected?.trim();
        if (actual === null || (operator === "=" && actual !== target) || (operator === "*=" && !actual.includes(target)) ||
            (operator === "^=" && !actual.startsWith(target)) || (operator === "$=" && !actual.endsWith(target))) accepted = false;
        return "";
      });
      const tag = /^[a-z][\w-]*/i.exec(value); if (tag && node.localName !== tag[0].toLowerCase()) return false;
      for (const match of value.matchAll(/\.([\w-]+)/g)) if (!node.classList.contains(match[1])) return false;
      const id = /#([\w-]+)/.exec(value); if (id && node.id !== id[1]) return false;
      return accepted;
    };
    return selector.split(",").some((item) => {
      const parts = item.trim().replace(/\s*>\s*/g, " > ").split(/\s+(?![^\[]*\])/).filter(Boolean);
      let node = this, position = parts.length - 1;
      if (!parts.length || !simple(node, parts[position--])) return false;
      while (position >= 0) {
        if (parts[position] === ">") { node = node.parentElement; position--; if (!node || !simple(node, parts[position--])) return false; }
        else { node = node.parentElement; while (node && !simple(node, parts[position])) node = node.parentElement; if (!node) return false; position--; }
      }
      return true;
    });
  }
  closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) || null; }
  querySelectorAll(selector) { return this.children.flatMap((child) => [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)]); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  replaceWith(node) { if (!this.parentElement) return; const parent = this.parentElement, reference = this.nextSibling; this.remove(); parent.insertBefore(node, reference); }
  replaceChildren(...nodes) { const removedNodes = [...this.children]; this.children = []; this.localText = ""; removedNodes.forEach((node) => { node.parentElement = null; }); this.mutation("childList", { removedNodes }); this.append(...nodes); }
  remove() { if (this.parentElement) { const parent = this.parentElement; parent.children.splice(parent.children.indexOf(this), 1); this.parentElement = null; parent.mutation("childList", { removedNodes: [this] }); } }
  focus() { this.ownerDocument.activeElement = this; }
  click() { if (!this.disabled) this.dispatchEvent({ type: "click", bubbles: true }); }
  showModal() { if (!this.isConnected) throw new Error("Cannot open a disconnected dialog"); this.previousFocus = this.ownerDocument.activeElement; this.open = true; this.showModalCalls = (this.showModalCalls || 0) + 1; (this.querySelector("[autofocus]") || this.querySelector("button") || this).focus(); }
  close() { if (!this.open) return; this.open = false; this.dispatchEvent({ type: "close" }); if (this.previousFocus?.isConnected) this.previousFocus.focus(); }
  escape() { if (this.dispatchEvent({ type: "cancel", key: "Escape" })) this.close(); }
}
async function page(options = {}) {
  const timers = new Map(), calls = [], observers = [], events = new Map();
  let sequence = 0, jobs = options.jobs || [], statusCode = 200, timerRuns = 0, observerDeliveries = 0, quality = options.quality || qualityNode(), qualityConfigured = Boolean(options.qualityConfigured);
  const document = {
    readyState: "complete", hidden: false, activeElement: null,
    createElement: (tag) => new Node(tag, document), addEventListener() {},
    querySelectorAll(selector) { return [...(this.body.matches(selector) ? [this.body] : []), ...this.body.querySelectorAll(selector)]; },
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
    getElementById(id) { return this.querySelectorAll("*").find((node) => node.id === id) || null; },
    enqueue(record) {
      for (const observer of observers) if (observer.target && (record.target === observer.target || (observer.options.subtree && observer.target.contains(record.target))) &&
          ((record.type === "childList" && observer.options.childList) || (record.type === "attributes" && observer.options.attributes && (!observer.options.attributeFilter || observer.options.attributeFilter.includes(record.attributeName))))) observer.pending.push(record);
    }
  };
  const body = document.createElement("body"), main = document.createElement("main"); document.body = body; document.activeElement = body; body.appendChild(main);
  let card = null, grid = null, table = null, tableWrapper = null, nameCell = null, row = null;
  const cardLayout = () => {
    grid = document.createElement("div"); grid.className = "km-node-list gap-km-block";
    card = document.createElement("article"); card.id = "node-1"; card.className = "km-node-card";
    const inside = document.createElement("div"), cardHeader = document.createElement("header"), anchor = document.createElement("a");
    anchor.href = "https://panel.test/instance/node-1"; anchor.textContent = "测试节点"; cardHeader.appendChild(anchor); inside.appendChild(cardHeader);
    inside.appendChild(document.createElement("div")); card.appendChild(inside);
    if (options.animation) { const motion = document.createElement("div"), animated = document.createElement("div"); motion.className = "km-node-card-motion"; animated.appendChild(card); motion.appendChild(animated); grid.appendChild(motion); }
    else grid.appendChild(card);
    main.appendChild(grid);
  };
  const tableLayout = () => {
    tableWrapper = document.createElement("div"); tableWrapper.className = "km-node-table node-table-container";
    const scroll = document.createElement("div"); scroll.className = "relative w-full overflow-x-auto";
    table = document.createElement("table"); table.className = "km-ui-table";
    const head = document.createElement("thead"), heading = document.createElement("tr");
    for (const title of ["名称", "CPU"]) { const cell = document.createElement("th"); cell.textContent = title; heading.appendChild(cell); }
    head.appendChild(heading); table.appendChild(head);
    const tbody = document.createElement("tbody"); row = document.createElement("tr"); row.className = "km-node-table-row"; if (options.rowId) row.id = "node-1";
    nameCell = document.createElement("td"); nameCell.className = "node-name-cell";
    const nameFlex = document.createElement("div"); nameFlex.className = "rt-Flex"; nameFlex.appendChild(document.createElement("span"));
    const anchor = document.createElement("a"); anchor.className = "hover:underline"; anchor.href = "https://panel.test/instance/node-1"; anchor.textContent = "测试节点";
    nameFlex.appendChild(anchor); nameCell.appendChild(nameFlex); row.appendChild(nameCell);
    const metric = document.createElement("td"); metric.textContent = "12%"; row.appendChild(metric); tbody.appendChild(row); table.appendChild(tbody); scroll.appendChild(table); tableWrapper.appendChild(scroll); main.appendChild(tableWrapper);
  };
  let layout = options.table ? "table" : "card";
  if (options.home) {
    if (options.hiddenLayouts) { cardLayout(); tableLayout(); grid.hidden = layout !== "card"; tableWrapper.hidden = layout !== "table"; }
    else if (layout === "table") tableLayout(); else cardLayout();
  } else { const header = document.createElement("div"); header.className = "km-instance-header"; main.appendChild(header); }
  const payload = "用户备注\\n[yunshao-route-v1]{legacy-data}[/yunshao-route-v1] <img src=x onerror=alert(1)>";
  class MutationObserver {
    constructor(callback) { this.callback = callback; this.pending = []; observers.push(this); }
    observe(target, settings) { this.target = target; this.options = settings; }
    disconnect() { this.target = null; this.pending = []; }
    takeRecords() { return this.pending.splice(0); }
  }
  const getComputedStyle = (node) => ({ display: node.hidden ? "none" : node.style.display || "block", visibility: node.style.visibility || "visible" });
  const context = {
    window: { setTimeout: (fn, delay) => { timers.set(++sequence, { fn, delay }); return sequence; }, clearTimeout: (id) => timers.delete(id), setInterval() {},
      addEventListener: (name, callback) => { const listeners = events.get(name) || []; listeners.push(callback); events.set(name, listeners); }, getComputedStyle },
    document, location: { pathname: options.home ? "/" : "/instance/node-1", href: "https://panel.test/" + (options.home ? "" : "instance/node-1"), origin: "https://panel.test" },
    Intl, URL, AbortController, Element: Node, HTMLElement: Node, HTMLDialogElement: Node, MutationObserver, getComputedStyle, CSS: { escape: (value) => value },
    fetch: async (url, settings) => {
      calls.push({ url, settings });
      let result, code = 200;
      if (url === "/api/rpc2") result = { result: { "node-1": { name: "测试节点", public_remark: payload, token: "must-not-retain" } } };
      else if (url.startsWith("/api/yunshao/routes/status")) {
        code = options.routeStatus || 200;
        result = { can_run: options.canRun !== false, nodequality_available: options.nodequalityAvailable === true, nodequality_available_ids: options.nodequalityIDs, nodequality_jobs: options.nodequalityJobs,
          jobs, full_reports: options.fullReports || [], schedule: { next_run_at: "2026-12-08T00:00:00Z" }, ...options.tcp };
      }
      else if (url === "/api/yunshao/routes/run" && JSON.parse(settings.body).direction === "tcpquality") {
        code = options.reject ? 403 : 202;
        const job = { id: "tcp-1", uuid: "node-1", direction: "tcpquality", status: "queued", stage: "queued" };
        if (!options.reject) options.tcp.tcpquality_jobs = { "node-1": job };
        result = { status: "success", jobs: [job] };
      }
      else if (url === "/api/yunshao/routes/ip-quality") { code = options.qualityStatus || 200; result = { status: "success", can_run: options.canRun !== false, configured: { proxycheck: qualityConfigured }, schedule: { next_run_at: "2026-12-07T15:00:00Z" }, nodes: { "node-1": quality } }; }
      else if (url === "/api/yunshao/routes/ip-quality/run") {
        code = options.reject ? 403 : 202; const queued = options.centralQueued ?? 1, nativeQueued = options.nativeQueued ?? 0;
        if (!options.reject) {
          quality = { ...quality, status: queued > 0 ? "queued" : quality.status };
          if (nativeQueued > 0) quality = { ...quality, addresses: quality.addresses.map(address => ({ ...address,
            sources: { ...address.sources, native: { ...address.sources.native, status: "queued", message: "" } } })) };
        }
        result = { status: "success", queued, native_queued: nativeQueued };
      }
      else if (url === "/api/yunshao/routes/ip-quality/config") { code = options.reject ? 403 : 200; const body = JSON.parse(settings.body); if (!options.reject) { if (body.clear) qualityConfigured = false; else if (body.proxycheck_api_key) qualityConfigured = true; } result = { status: "success", configured: { proxycheck: qualityConfigured } }; }
      else if (url === "/api/yunshao/routes/run" && JSON.parse(settings.body).direction === "nodequality") {
        code = options.reject ? 403 : 202;
        jobs = [{ id: "job-1", uuid: "node-1", direction: "nodequality", stage: "queued", status: "queued", created_at: "2026-12-11T12:00:00Z" }];
        result = { status: "success", jobs };
      } else throw new Error("Unexpected request: " + url);
      statusCode = code; return { ok: code >= 200 && code < 300, status: code, json: async () => result };
    }
  };
  vm.runInNewContext(source, context);
  async function flush() {
    const before = timerRuns;
    for (let round = 0; round < 30; round++) {
      for (let n = 0; n < 15; n++) await Promise.resolve();
      for (const observer of observers) if (observer.pending.length) { observerDeliveries++; observer.callback(observer.takeRecords(), observer); }
      const ready = [...timers].filter(([, entry]) => entry.delay <= 100);
      if (!ready.length && !observers.some((observer) => observer.pending.length)) return;
      for (const [id, entry] of ready) if (timers.delete(id)) { timerRuns++; assert.ok(timerRuns - before <= 60, "mutation observer caused a render loop"); entry.fn(); }
    }
    assert.fail("DOM did not settle after 30 observer/timer batches");
  }
  await flush();
  return { body, main, calls, context, flush, get card() { return card; }, get grid() { return grid; }, get table() { return table; }, get tableWrapper() { return tableWrapper; },
    get nameCell() { return nameCell; }, get row() { return row; }, get statusCode() { return statusCode; }, get timerRuns() { return timerRuns; }, get observerDeliveries() { return observerDeliveries; }, get pollDelays() { return [...timers.values()].map(entry => entry.delay); },
    complete() { jobs = jobs.map((job) => fullJob({ ...job, status: "succeeded", stage: "completed", finished_at: new Date().toISOString(), official_report_url: "https://nodequality.com/r/" + "P".repeat(32) })); }, setQuality(value) { quality = value; }, setQualityStatus(value) { options.qualityStatus = value; },
    switchLayout(next) { layout = next; if (options.hiddenLayouts) { grid.hidden = next !== "card"; tableWrapper.hidden = next !== "table"; }
      else { grid?.remove(); tableWrapper?.remove(); if (next === "table") tableLayout(); else cardLayout(); } },
    navigate(pathname) { context.location.pathname = pathname; context.location.href = context.location.origin + pathname; main.replaceChildren(); const header = document.createElement("div"); header.className = "km-instance-header"; main.appendChild(header); for (const listener of events.get("popstate") || []) listener({ type: "popstate" }); }
  };
}
function tcpFixture() {
  const rows = ["湖南", "天津", "上海", "海南"].flatMap((province, i) =>
    ["电信", "联通", "移动"].map((carrier, k) => ({
      province, carrier, status: "ok", route: ["CN2GIA", "4837", "CMIN2"][k], rtt_ms: 160 + i * 10 + k,
      loss_pct: k === 2 ? [4, 90, 0, 20][i] : 0, sent: 100, received: k === 2 ? [96, 10, 100, 80][i] : 100
    })));
  return { tcpquality_available: ["node-1"], tcpquality_reports: { "node-1": { checked_at: "2026-12-11T09:05:30Z", rows } },
    tcpquality_jobs: {}, tcpquality_schedule: { next_run_at: "2026-12-11T13:00:00Z" } };
}
test("TCP summary and province matrix use independent grade, carrier and sort filters", async () => {
  const tcp = tcpFixture(), view = await page({ home: true, tcp });
  assert.match(view.card.querySelector(".ys-tcp-mini").textContent, /电信 4\/4.*联通 4\/4.*移动 1\/4.*移动 1 个测点丢包率超过 20%/);
  assert.equal(view.card.querySelectorAll("table").length, 0);
  view.card.querySelector(".ys-tcp-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), panel = () => dialog.querySelector(".ys-tcp");
  assert.equal(panel().getAttribute("aria-labelledby"), "ys-route-tab-tcpquality");
  assert.match(panel().textContent, /2026\/12\/11 21:00:00 北京时间/);
  assert.equal(panel().querySelectorAll("tbody tr").length, 4);
  assert.match(panel().querySelector("tbody tr").textContent, /天津.*CN2GIA.*4837.*CMIN2.*172 ms.*90%/);
  panel().querySelector(".ys-tcp-filters").children[1].click();
  assert.equal(panel().querySelectorAll("tbody tr").length, 3);
  panel().querySelector(".ys-tcp-g1").click();
  assert.equal(panel().querySelectorAll("tbody tr").length, 2);
  const field = panel().querySelector("select.ys-tcp-carrier");
  field.value = "0"; field.dispatchEvent({ type: "change" });
  assert.match(panel().textContent, /未找到符合条件的测点/);
  field.value = "2"; field.dispatchEvent({ type: "change" });
  panel().querySelector(".ys-tcp-filters").firstElementChild.click();
  const sort = panel().querySelector(".ys-tcp-sort"); sort.value = "rtt"; sort.dispatchEvent({ type: "change" });
  assert.match(panel().querySelector("tbody tr").textContent, /海南.*192 ms/);
  assert.equal(panel().querySelectorAll("td").length, 4);
  dialog.querySelector("[data-ys-tab='tcpquality']").dispatchEvent({ type: "keydown", key: "ArrowRight" });
  assert.equal(dialog.querySelector("[data-ys-tab='quality']").getAttribute("aria-selected"), "true");
  dialog.querySelector("[data-ys-tab='quality']").dispatchEvent({ type: "keydown", key: "ArrowLeft" });
  assert.equal(panel().querySelectorAll("td").length, 4);
  assert.equal(panel().querySelector(".ys-tcp-sort").value, "rtt");
});
test("failed, unknown and skipped probes do not appear healthy or execute HTML", async () => {
  const tcp = tcpFixture(), rows = tcp.tcpquality_reports["node-1"].rows;
  rows[0].status = "failed"; rows[1].status = "skipped"; rows[2].loss_pct = null;
  rows[3].route = "<img src=x onerror=alert(1)>"; rows[4].rtt_ms = null;
  const view = await page({ tcp });
  view.body.querySelector(".ys-tcp-entry").click(); await view.flush();
  const panel = view.body.querySelector(".ys-tcp");
  assert.equal(panel.querySelectorAll("img").length, 0);
  assert.match(panel.textContent, /<img src=x onerror=alert\(1\)>/);
  assert.match(panel.textContent, /4 个省级地区/);
  assert.equal(panel.querySelector(".ys-tcp-bins .ys-tcp-g3 strong").textContent, "3");
  panel.querySelector(".ys-tcp-g3").click();
  assert.equal(panel.querySelectorAll("tbody tr").length, 1);
  assert.match(panel.textContent, /湖南.*检测失败.*已跳过.*数据无效/);
  assert.doesNotMatch(panel.querySelector("tbody").textContent, /0 ms|0%/);
});
test("TCP tasks poll and preserve the prior report without starting NodeQuality or other jobs", async () => {
  const tcp = tcpFixture(), view = await page({ home: true, table: true, nodequalityAvailable: true, tcp });
  view.nameCell.querySelector(".ys-tcp-entry").click(); await view.flush();
  const run = view.body.querySelector("dialog .ys-tcp-run"); run.click(); run.click(); await view.flush();
  const sent = view.calls.filter(c => c.url.endsWith("/run"));
  assert.equal(sent.length, 1); assert.equal(sent[0].settings.credentials, "same-origin");
  assert.deepEqual(JSON.parse(sent[0].settings.body), { uuid: "node-1", direction: "tcpquality" });
  assert.equal(view.body.querySelector("dialog .ys-tcp-run").disabled, true);
  assert.equal(view.pollDelays.includes(3000), true);
  assert.match(view.body.querySelector("dialog").textContent, /等待领取.*上次成功结果.*90%/);
  const job = tcp.tcpquality_jobs["node-1"];
  Object.assign(job, { status: "running", stage: "collecting", progress: 60 });
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.match(view.body.querySelector("dialog").textContent, /节点采集中 · 60%/);
  Object.assign(job, { status: "failed", stage: "failed", error: "采集超时" });
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.match(view.body.querySelector("dialog").textContent, /上次任务失败.*采集超时.*上次成功结果.*90%/);
  assert.equal(view.body.querySelector("dialog .ys-tcp-run").disabled, false);
});
test("TCP global actions respect administrator and worker capabilities", async () => {
  const tcp = tcpFixture(), view = await page({ home: true, tcp });
  view.body.querySelector(".ys-tcp-run").click(); await view.flush();
  assert.deepEqual(JSON.parse(view.calls.find(c => c.url.endsWith("/run")).settings.body), { all: true, direction: "tcpquality" });
  for (const offline of [false, true]) {
    const data = tcpFixture(); if (offline) data.tcpquality_available = [];
    const read = await page({ home: true, canRun: offline, tcp: data });
    read.card.querySelector(".ys-tcp-entry").click(); await read.flush();
    assert.ok(read.body.querySelectorAll(".ys-tcp-run").every(btn => btn.disabled));
    assert.equal(read.body.querySelectorAll(".ys-tcp-table tbody tr").length, 4);
    assert.equal(read.calls.some(c => c.url.endsWith("/run")), false);
  }
});
test("TCP service failure retains data but an access rejection removes it", async () => {
  const options = { home: true, tcp: tcpFixture() }, view = await page(options);
  view.card.querySelector(".ys-tcp-entry").click(); await view.flush();
  options.routeStatus = 503; view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.match(view.body.querySelector("dialog").textContent, /暂不可用.*上次成功结果.*90%/);
  options.routeStatus = 403; view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.equal(view.body.querySelectorAll(".ys-tcp-table").length, 0);
  assert.equal(view.body.querySelectorAll(".ys-tcp-bins").length, 0);
});
test("TCP export uses the complete report without exposing node identity", async () => {
  const view = await page({ home: true, tcp: tcpFixture() }), { document } = view.context;
  const draw = [], create = document.createElement;
  let png = null, blobCalled = false;
  document.createElement = function (name) {
    const node = create(name);
    if (name === "canvas") {
      png = node;
      node.getContext = () => ({ scale() {}, fillRect() {}, fillText(value) { draw.push(value); } });
      node.toBlob = (callback, type) => { blobCalled = type === "image/png"; callback(null); };
    }
    return node;
  };
  view.card.querySelector(".ys-tcp-entry").click(); await view.flush();
  view.body.querySelector("dialog .ys-tcp-g2").click();
  view.body.querySelector(".ys-tcp-export").click();
  assert.equal(blobCalled, true); assert.equal(png.width, 2240);
  assert.ok(["湖南", "天津", "上海", "海南"].every(p => draw.includes(p)));
  assert.doesNotMatch(draw.join(" "), /测试节点|node-1|must-not-retain/);
  assert.match(view.body.querySelector(".ys-tcp-export").textContent, /点击重试/);
});
function fullJob(extra = {}) {
  return { id: "full-1", uuid: "node-1", direction: "nodequality", status: "succeeded",
    created_at: "2026-12-10T01:00:00Z", finished_at: "2026-12-10T01:22:00Z",
    official_report_url: "https://nodequality.com/r/" + "Y".repeat(32), report_state: "available", ...extra };
}
test("legacy public remarks are never parsed or inserted, while user-owned markup survives", async () => {
  const view = await page({ home: true, tcp: tcpFixture() });
  const note = view.context.document.createElement("aside");
  note.textContent = "我的备注 · 仅供演示"; view.card.appendChild(note);
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  view.card.querySelector(".ys-tcp-entry").click(); await view.flush();
  assert.equal(view.card.querySelector("aside"), note);
  assert.match(view.card.textContent, /我的备注 · 仅供演示/);
  assert.doesNotMatch(view.body.textContent, /去程|逐跳|查看线路|线路实测|检测全部线路|must-not-retain|legacy-data|yunshao-route-v1/);
  const dialog = view.body.querySelector("dialog");
  assert.deepEqual(dialog.querySelectorAll("[role='tab']").map(n => n.textContent), ["三网质量", "IP 质量"]);
  assert.equal(dialog.querySelectorAll(".ys-nodequality-strip").length, 1);
  assert.match(dialog.textContent, /每天北京时间 08:00.*每天北京时间 09:00、21:00/);
  assert.equal(view.body.querySelectorAll("img").length, 0);
});
test("NodeQuality submits independently once, preserves its last official report and shares global controls", async () => {
  const options = { home: true, nodequalityAvailable: true, fullReports: [fullJob()], tcp: tcpFixture() };
  const view = await page(options);
  view.card.querySelector(".ys-tcp-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), run = dialog.querySelector(".ys-nodequality-run");
  const link = () => dialog.querySelector(".ys-route-report-link");
  assert.equal(link().href, fullJob().official_report_url);
  run.click(); run.click(); await view.flush();
  const calls = view.calls.filter(call => call.url.endsWith("/run"));
  assert.equal(calls.length, 1); assert.equal(calls[0].settings.credentials, "same-origin");
  assert.deepEqual(JSON.parse(calls[0].settings.body), { uuid: "node-1", direction: "nodequality" });
  assert.match(dialog.textContent, /上次成功.*等待领取/);
  assert.equal(link().href, fullJob().official_report_url);
  assert.equal(dialog.querySelector(".ys-nodequality-run").disabled, true);
  assert.equal(dialog.querySelector(".ys-tcp-run").disabled, false);
  assert.equal(view.body.querySelector(".ys-route-toolbar .ys-nodequality-run").disabled, true);
  assert.ok(view.pollDelays.includes(3000));
  dialog.querySelector("[data-ys-tab='quality']").click(); await view.flush();
  assert.equal(dialog.querySelectorAll(".ys-route-report-link").length, 1);
  assert.equal(link().href, fullJob().official_report_url);
  view.complete(); view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.equal(dialog.querySelector(".ys-nodequality-run").disabled, false);
  assert.match(dialog.textContent, /已完成/);
  assert.equal(link().href, "https://nodequality.com/r/" + "P".repeat(32));
});
test("NodeQuality all-node submissions are isolated from legacy jobs and TCP results", async () => {
  const view = await page({ home: true, nodequalityAvailable: true, jobs: [{ uuid: "node-1", id: "old", direction: "return", status: "running" }] });
  const toolbar = view.body.querySelector("[data-ys-route-toolbar]");
  assert.ok(toolbar && !view.grid.contains(toolbar));
  toolbar.querySelector(".ys-nodequality-run").click(); await view.flush();
  const runs = view.calls.filter(c => c.url.endsWith("/run"));
  assert.equal(runs.length, 1);
  assert.deepEqual(JSON.parse(runs[0].settings.body), { all: true, direction: "nodequality" });
  assert.equal(view.body.querySelectorAll("[data-ys-route-toolbar]").length, 1);
});
test("NodeQuality uses per-node capability and timestamped reports without falling back to other nodes", async () => {
  const view = await page({ home: true, nodequalityAvailable: true, nodequalityIDs: ["node-2"], fullReports: [fullJob({ uuid: "node-2" })] });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  assert.equal(view.body.querySelector("dialog .ys-nodequality-run").disabled, true);
  assert.equal(view.body.querySelectorAll(".ys-route-report-link").length, 0);
  assert.equal(view.body.querySelector(".ys-route-toolbar .ys-nodequality-run").disabled, false);
});
test("stale, unavailable and revoked reports do not leak local URLs or survive access revocation", async () => {
  const options = { home: true, fullReports: [fullJob()], nodequalityAvailable: true };
  const view = await page(options);
  view.card.querySelector(".ys-tcp-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  assert.equal(dialog.querySelectorAll(".ys-route-report-link").length, 1);
  options.fullReports = [fullJob({ report_state: "revoked" })];
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.match(dialog.textContent, /报告已撤销/);
  assert.equal(dialog.querySelectorAll(".ys-route-report-link").length, 0);
  options.fullReports = [fullJob()];
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.equal(dialog.querySelectorAll(".ys-route-report-link").length, 1);
  options.routeStatus = 403; view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.equal(dialog.querySelectorAll(".ys-route-report-link").length, 0);
  assert.equal(dialog.querySelector(".ys-nodequality-run").disabled, true);
});
test("concurrent NodeQuality job status is node-specific, with the same-second active task taking precedence", async () => {
  const active = fullJob({ id: "pending", status: "running", stage: "collecting", progress: 75, heartbeat_at: "2026-12-10T01:01:00Z" });
  const options = { home: true, fullReports: [fullJob()], nodequalityAvailable: true, nodequalityJobs: { "node-1": active } };
  const view = await page(options);
  view.card.querySelector(".ys-tcp-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  assert.match(dialog.textContent, /节点采集中 · 75% · 最近心跳 2026\/12\/10 09:01:00 北京时间/);
  assert.equal(dialog.querySelector(".ys-nodequality-run").disabled, true);
  Object.assign(active, { status: "failed", error: "时间已到" });
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.match(dialog.textContent, /本次检测失败 · 时间已到/);
  assert.equal(dialog.querySelector(".ys-route-report-link").href, fullJob().official_report_url);
});
test("NodeQuality manual permission errors preserve only reports the status endpoint still authorizes", async () => {
  const view = await page({ home: true, nodequalityAvailable: true, fullReports: [fullJob()], reject: true });
  view.card.querySelector(".ys-tcp-entry").click(); await view.flush();
  view.body.querySelector("dialog .ys-nodequality-run").click(); await view.flush();
  assert.equal(view.statusCode, 403);
  assert.match(view.body.textContent, /请先登录面板管理员账号/);
  assert.equal(view.body.querySelector("dialog .ys-nodequality-run").disabled, true);
  assert.equal(view.body.querySelector("dialog .ys-route-report-link").href, fullJob().official_report_url);
});
test("completed full reports expose one original official link and no converted-report destination", async () => {
  const future = new Date(Date.now() + 60 * 60 * 1000).toISOString();
  const view = await page({ home: true, fullReports: [
    { id: "report-full", uuid: "node-1", direction: "nodequality", status: "succeeded", created_at: "2026-12-08T07:00:00Z", finished_at: "2026-12-08T07:01:00Z",
      official_report_url: "https://nodequality.com/r/" + "T".repeat(32), report_id: "report_token_12345678901234567890", report_url: "/api/yunshao/routes/reports/report_token_12345678901234567890", report_data_url: "/api/yunshao/routes/reports/report_token_12345678901234567890/data", report_expires_at: future, report_state: "available" },
    { id: "report-forward", uuid: "node-1", direction: "forward", status: "succeeded", created_at: "2026-12-08T07:00:01Z", finished_at: "2026-12-08T07:01:01Z",
      report_url: "https://evil.example/api/yunshao/routes/reports/report_token_12345678901234567890", report_expires_at: future, report_state: "available" },
    { id: "legacy", uuid: "node-1", direction: "return", status: "succeeded", created_at: "2026-12-07T07:00:00Z", finished_at: "2026-12-07T07:01:00Z" }
  ] });
  view.card.querySelector(".ys-route-details-button").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), links = dialog.querySelectorAll(".ys-route-report-link");
  assert.equal(links.length, 1);
  assert.equal(links[0].getAttribute("href"), "https://nodequality.com/r/" + "T".repeat(32));
  assert.equal(links[0].getAttribute("referrerpolicy"), "no-referrer");
  assert.match(links[0].textContent, /完整检测报告/);
  assert.doesNotMatch(dialog.textContent, /evil\.example/);
  assert.doesNotMatch(dialog.textContent, /管理员|token/);
});

test("official links outlive local locator expiry and never fall back to a JSON report", async () => {
  const past = new Date(Date.now() - 60 * 60 * 1000).toISOString();
  const suffix = "/r/" + "T".repeat(32);
  for (const official of ["https://nodequality.com" + suffix]) {
    const view = await page({ home: true, fullReports: [{ id: "original", uuid: "node-1", direction: "nodequality", status: "succeeded",
      official_report_url: official, report_url: "/api/yunshao/routes/reports/report_token_12345678901234567890", report_expires_at: past, report_state: "available" }] });
    view.card.querySelector(".ys-route-details-button").click(); await view.flush();
    const links = view.body.querySelector("dialog").querySelectorAll(".ys-route-report-link");
    assert.equal(links.length, 1); assert.equal(links[0].getAttribute("href"), official);
  }
  for (const official of [undefined, "http://nodequality.com" + suffix, "https://nodequality.com.evil.test" + suffix, "https://evil.test@nodequality.com" + suffix,
    "https://nodequality.com:443" + suffix, "https://nodequality.com" + suffix + "?redirect=evil", "https://nodequality.com" + suffix + "#fragment",
    "javascript:alert(1)", "https://nodequality.com/r/short", "https://nodequality.com" + suffix + "\n"]) {
    const view = await page({ home: true, fullReports: [{ id: "unsafe", uuid: "node-1", direction: "nodequality", status: "succeeded",
      official_report_url: official, report_url: "/api/yunshao/routes/reports/report_token_12345678901234567890", report_state: "available" }] });
    view.card.querySelector(".ys-route-details-button").click(); await view.flush();
    assert.equal(view.body.querySelector("dialog").querySelectorAll(".ys-route-report-link").length, 0);
  }
});
test("expired and revoked reports remain explicit without rendering an unsafe link", async () => {
  const past = new Date(Date.now() - 60 * 60 * 1000).toISOString();
  const view = await page({ home: true, jobs: [
    { id: "expired", uuid: "node-1", direction: "nodequality", status: "succeeded", created_at: "2026-12-08T07:00:00Z", finished_at: "2026-12-08T07:01:00Z",
      report_url: "/api/yunshao/routes/reports/report_token_12345678901234567890", report_expires_at: past, report_state: "available" },
    { id: "revoked", uuid: "node-1", direction: "forward", status: "succeeded", created_at: "2026-12-08T07:00:01Z", finished_at: "2026-12-08T07:01:01Z",
      report_url: "/api/yunshao/routes/reports/report_token_12345678901234567891", report_expires_at: past, report_state: "revoked" }
  ] });
  view.card.querySelector(".ys-route-details-button").click(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  assert.equal(dialog.querySelectorAll(".ys-route-report-link").length, 0);
  assert.match(dialog.textContent, /报告已过期/);
  assert.doesNotMatch(dialog.textContent, /去程报告/);
});

test("management bar stays outside the deployed theme's double animation wrappers", async () => {
  const view = await page({ home: true, animation: true });
  const toolbar = view.body.querySelector("[data-ys-route-toolbar]");
  assert.equal(toolbar.parentElement.tagName, "MAIN");
  assert.equal(view.grid.contains(toolbar), false);
  assert.equal(view.card.closest(".km-node-card-motion").contains(toolbar), false);
  view.context.window.YunShaoRoutes.render(); await view.flush();
  assert.equal(view.body.querySelectorAll("[data-ys-route-toolbar]").length, 1);
});
test("homepage cards contain only a compact summary and a network details entry", async () => {
  const view = await page({ home: true });
  const root = view.card.querySelector("[data-ys-route-root]");
  assert.equal(root.dataset.ysRouteMode, "card");
  assert.ok(root.querySelector(".ys-route-details-button"));
  assert.equal(root.querySelectorAll(".ys-route-directions").length, 0);
  assert.equal(root.querySelectorAll("table").length, 0);
  assert.equal(root.querySelectorAll("details").length, 0);
});

test("table mode keeps the name cell compact, legal and separate from the toolbar", async () => {
  const view = await page({ home: true, table: true });
  const root = view.nameCell.querySelector("[data-ys-route-root]");
  assert.ok(root, "route entry must be inside the existing name cell");
  assert.equal(root.dataset.ysRouteMode, "table");
  assert.ok(root.querySelector(".ys-route-details-button"));
  assert.equal(root.querySelectorAll("button").length, 2);
  assert.equal(root.querySelectorAll(".ys-route-directions").length, 0);
  assert.equal(root.querySelectorAll("table").length, 0);
  assert.equal(root.querySelectorAll("details").length, 0);
  assert.equal(view.row.children.length, 2, "the extension must preserve the original column count");
  assert.ok(view.row.children.every((child) => child.tagName === "TD"));
  assert.ok(view.table.children.every((child) => ["THEAD", "TBODY", "TFOOT", "CAPTION", "COLGROUP"].includes(child.tagName)));
  assert.ok(view.table.querySelectorAll("tbody").every((body) => body.children.every((child) => child.tagName === "TR")));
  const toolbar = view.body.querySelector("[data-ys-route-toolbar]");
  assert.ok(toolbar);
  assert.equal(toolbar.closest("table"), null);
  assert.equal(view.tableWrapper.contains(toolbar), false);
});

test("table network details open once outside the table without invoking row navigation", async () => {
  const view = await page({ home: true, table: true }); let navigations = 0;
  view.row.addEventListener("click", () => { navigations++; });
  const trigger = view.nameCell.querySelector(".ys-route-details-button"); trigger.focus(); trigger.click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  assert.ok(dialog?.open);
  assert.equal(dialog.parentElement, view.body);
  assert.equal(view.table.contains(dialog), false);
  assert.equal(view.body.querySelectorAll("dialog[data-ys-route-modal]").length, 1);
  assert.equal(dialog.querySelector("[data-ys-route-root]").dataset.ysRouteMode, "modal");
  assert.ok(dialog.querySelector(".ys-tcp"));
  assert.equal(dialog.querySelectorAll("[role='tab']").length, 2);
  assert.equal(navigations, 0);
  assert.equal(dialog.querySelectorAll("img").length, 0);
  assert.doesNotMatch(dialog.textContent, /legacy-data|<img src=x onerror=alert\(1\)>/);
});

test("a table row carrying the node ID never becomes the route component host", async () => {
  const view = await page({ home: true, table: true, rowId: true });
  assert.equal(view.row.children.length, 2);
  assert.ok(view.row.children.every((child) => child.tagName === "TD"));
  assert.equal(view.nameCell.querySelector("[data-ys-route-root]").dataset.ysRouteMode, "table");
});

test("route dialog closes with its button and Escape and returns focus to its entry", async () => {
  const view = await page({ home: true, table: true });
  const trigger = view.nameCell.querySelector(".ys-route-details-button"); trigger.focus(); trigger.click(); await view.flush();
  let dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  dialog.querySelector(".ys-route-modal-close").click(); await view.flush();
  assert.ok(!dialog.isConnected || !dialog.open);
  assert.equal(view.context.document.activeElement, trigger);
  trigger.click(); await view.flush(); dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  assert.ok(dialog.open); dialog.escape(); await view.flush();
  assert.ok(!dialog.isConnected || !dialog.open);
  assert.equal(view.context.document.activeElement, trigger);
});

test("refreshing an open dialog restores focus to its replacement refresh button", async () => {
  const tcp = tcpFixture(), view = await page({ home: true, table: true, tcp });
  view.nameCell.querySelector(".ys-route-details-button").click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  const refresh = dialog.querySelector(".ys-tcp-controls .ys-route-button-secondary");
  assert.equal(refresh.textContent, "刷新结果"); refresh.focus();
  tcp.tcpquality_reports["node-1"].rows[0].rtt_ms = 398;
  refresh.click(); await view.flush();
  const replacement = dialog.querySelector(".ys-tcp-controls .ys-route-button-secondary");
  assert.equal(view.body.querySelector("dialog[data-ys-route-modal]"), dialog);
  assert.ok(dialog.open);
  assert.notEqual(replacement, refresh, "a changed report must replace the modal controls");
  assert.equal(refresh.isConnected, false);
  assert.equal(replacement.textContent, "刷新结果");
  assert.equal(view.context.document.activeElement, replacement);
});

test("hidden cards cannot steal a table entry and same-path layout changes move it", async () => {
  const view = await page({ home: true, table: true, hiddenLayouts: true });
  assert.equal(view.card.querySelectorAll("[data-ys-route-root]").length, 0);
  assert.equal(view.nameCell.querySelector("[data-ys-route-root]").dataset.ysRouteMode, "table");
  view.switchLayout("card"); await view.flush();
  assert.equal(view.context.location.pathname, "/");
  assert.equal(view.nameCell.querySelectorAll("[data-ys-route-root]").length, 0);
  assert.equal(view.card.querySelector("[data-ys-route-root]").dataset.ysRouteMode, "card");
  view.switchLayout("table"); await view.flush();
  assert.equal(view.card.querySelectorAll("[data-ys-route-root]").length, 0);
  assert.equal(view.nameCell.querySelectorAll("[data-ys-route-root]").length, 1);
  assert.equal(view.body.querySelectorAll("[data-ys-route-toolbar]").length, 1);
  assert.equal(view.tableWrapper.contains(view.body.querySelector("[data-ys-route-toolbar]")), false);
});

test("modal mutations settle without removing the dialog or mounting duplicate roots", async () => {
  const view = await page({ home: true });
  view.card.querySelector(".ys-route-details-button").click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]"), before = view.timerRuns;
  dialog.querySelector(".ys-route-modal-close").textContent = "关闭详情";
  await view.flush(); view.context.window.YunShaoRoutes.render(); await view.flush();
  assert.ok(view.observerDeliveries > 0, "the harness must actually deliver MutationObserver callbacks");
  assert.ok(view.timerRuns - before < 6, "own UI mutations must not continuously reschedule rendering");
  assert.ok(dialog.isConnected && dialog.open);
  assert.equal(view.body.querySelectorAll("dialog[data-ys-route-modal]").length, 1);
  assert.equal(dialog.querySelectorAll("[data-ys-route-root]").length, 1);
  assert.equal(view.card.querySelectorAll("[data-ys-route-root]").length, 1);
});

test("read-only viewers can open network details while modal manual actions stay disabled", async () => {
  const view = await page({ home: true, table: true, canRun: false });
  const trigger = view.nameCell.querySelector(".ys-route-details-button"); assert.equal(Boolean(trigger.disabled), false);
  trigger.click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  assert.ok(dialog.open);
  assert.equal(dialog.querySelector(".ys-nodequality-run").disabled, true);
  assert.equal(dialog.querySelector(".ys-tcp-run").disabled, true);
  assert.equal(view.calls.filter((call) => call.url.endsWith("/run")).length, 0);
});

test("navigating to a node closes the homepage dialog and keeps one full detail section", async () => {
  const view = await page({ home: true });
  view.card.querySelector(".ys-route-details-button").click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  view.navigate("/instance/node-1"); await view.flush();
  assert.ok(!dialog.isConnected || !dialog.open);
  const roots = view.body.querySelectorAll("[data-ys-route-root]");
  assert.equal(roots.length, 1);
  assert.equal(roots[0].dataset.ysRouteMode, "detail");
  assert.ok(roots[0].querySelector(".ys-tcp-entry"));
  assert.equal(view.body.querySelectorAll("[data-ys-route-toolbar]").length, 0);
});

test("IP quality opens in an independent tab without adding full data to overview rows", async () => {
  const view = await page({ home: true, table: true });
  const entry = view.nameCell.querySelector(".ys-quality-entry"); entry.focus(); entry.click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  assert.equal(dialog.parentElement, view.body);
  assert.equal(view.table.contains(dialog), false);
  assert.equal(view.nameCell.querySelectorAll("dl").length, 0);
  assert.equal(view.nameCell.querySelectorAll("details").length, 0);
  assert.equal(dialog.querySelector("[data-ys-tab='quality']").getAttribute("aria-selected"), "true");
  assert.equal(dialog.querySelector("[role='tabpanel']").getAttribute("aria-labelledby"), "ys-route-tab-quality");
  assert.equal(dialog.querySelectorAll("table").length, 0);
  assert.match(dialog.textContent, /IPv4 · 8\.8\.8\.8/);
  assert.match(dialog.textContent, /AS15169/);
  assert.match(dialog.textContent, /8\.8\.8\.0\/24/);
  assert.match(dialog.textContent, /Proxycheck 风险评分：未知/);
  assert.match(dialog.textContent, /未配置/);
  assert.doesNotMatch(dialog.textContent, /风险评分：0\/100|纯净度|黑名单未命中/);
  assert.equal(dialog.querySelectorAll("img").length, 0);
  assert.match(dialog.textContent, /<img src=x onerror=alert\(1\)>/);
});

test("IP quality tabs support arrow keys, Home, End and Escape focus restoration", async () => {
  const view = await page({ home: true, table: true });
  const entry = view.nameCell.querySelector(".ys-quality-entry"); entry.focus(); entry.click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  let selected = dialog.querySelector("[data-ys-tab='quality']");
  selected.dispatchEvent({ type: "keydown", key: "ArrowLeft" }); await view.flush();
  assert.equal(dialog.querySelector("[data-ys-tab='tcpquality']").getAttribute("aria-selected"), "true");
  assert.equal(view.context.document.activeElement, dialog.querySelector("[data-ys-tab='tcpquality']"));
  assert.ok(dialog.querySelector(".ys-tcp"));
  dialog.querySelector("[data-ys-tab='tcpquality']").dispatchEvent({ type: "keydown", key: "End" }); await view.flush();
  selected = dialog.querySelector("[data-ys-tab='quality']");
  assert.equal(selected.tabIndex, 0);
  assert.equal(dialog.querySelector("[data-ys-tab='tcpquality']").tabIndex, -1);
  assert.equal(view.context.document.activeElement, selected);
  assert.ok(dialog.querySelector(".ys-quality-content"));
  dialog.escape(); await view.flush();
  assert.equal(view.context.document.activeElement, entry);
  assert.equal(dialog.isConnected, false);
});

test("zero risk is shown only when a successful source explicitly returned numeric zero", async () => {
  const quality = qualityNode(), now = new Date().toISOString();
  quality.addresses[0].sources.risk = { status: "ok", checked_at: now, last_success_at: now, data: { score: 0, proxy: false, vpn: false, hosting: true } };
  const second = qualityNode().addresses[0]; second.ip = "2001:4860:4860::8888"; second.version = 6;
  second.sources.risk = { status: "error", checked_at: now, data: { score: "0", proxy: "no" } }; quality.addresses.push(second);
  const view = await page({ home: true, quality, qualityConfigured: true });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), scores = dialog.querySelectorAll(".ys-quality-score");
  assert.equal(scores.length, 2);
  assert.equal(scores[0].textContent, "Proxycheck 风险评分：0/100");
  assert.equal(scores[1].textContent, "Proxycheck 风险评分：未知");
  assert.match(dialog.textContent, /IPv6 · 2001:4860:4860::8888/);
  assert.match(view.card.textContent, /风险数据待更新/);
  assert.match(dialog.textContent, /数值越高/);
});

test("a failed source keeps its previous successful score with a visible stale warning", async () => {
  const quality = qualityNode();
  quality.addresses[0].sources.risk = { status: "error", checked_at: new Date().toISOString(), last_success_at: "2026-12-06T00:00:00Z", stale: true, data: { score: 66, vpn: true } };
  const view = await page({ home: true, quality, qualityConfigured: true });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  assert.match(dialog.textContent, /Proxycheck 风险评分：66\/100/);
  assert.match(dialog.textContent, /数据已过期，下方保留上次成功结果/);
  assert.match(dialog.textContent, /上次成功：2026\/12\/06 08:00:00 北京时间/);
  assert.match(view.card.textContent, /风险数据待更新/);
});

test("read-only IP quality viewers can inspect data but cannot submit or configure keys", async () => {
  const view = await page({ home: true, canRun: false });
  const entry = view.card.querySelector(".ys-quality-entry"); assert.equal(Boolean(entry.disabled), false); entry.click(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  assert.equal(dialog.querySelector(".ys-quality-run").disabled, true);
  assert.equal(dialog.querySelector(".ys-quality-config"), null);
  assert.match(dialog.textContent, /AS15169/);
  dialog.querySelector(".ys-quality-run").click(); await view.flush();
  assert.equal(view.calls.filter((call) => /ip-quality\/(run|config)$/.test(call.url)).length, 0);
});

test("saving a provider key uses only the same-origin backend and leaves no secret in the form", async () => {
  const view = await page({ home: true });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), input = dialog.querySelector(".ys-quality-key");
  assert.equal(input.type, "password"); assert.equal(input.autocomplete, "new-password");
  input.value = "example-test-secret-key";
  dialog.querySelector(".ys-quality-config-form").dispatchEvent({ type: "submit" }); await view.flush();
  const calls = view.calls.filter((call) => call.url.endsWith("/ip-quality/config"));
  assert.equal(calls.length, 1);
  assert.deepEqual(JSON.parse(calls[0].settings.body), { proxycheck_api_key: "example-test-secret-key" });
  assert.equal(calls[0].settings.credentials, "same-origin");
  assert.equal(calls[0].settings.method, "POST");
  assert.equal(input.value, "");
  assert.equal(dialog.querySelector(".ys-quality-key").value || "", "");
  assert.doesNotMatch(dialog.textContent, /example-test-secret-key/);
  assert.match(dialog.textContent, /已配置/);
});

test("background refresh preserves an unfinished key draft while switching tabs discards it", async () => {
  const view = await page({ home: true });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), input = dialog.querySelector(".ys-quality-key");
  input.value = "unfinished-key"; input.focus();
  const quality = qualityNode(); quality.status = "running"; view.setQuality(quality);
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.equal(dialog.querySelector(".ys-quality-key"), input);
  assert.equal(input.value, "unfinished-key");
  assert.equal(view.context.document.activeElement, input);
  assert.equal(view.calls.filter((call) => call.url.endsWith("/config")).length, 0);
  dialog.querySelector("[data-ys-tab='tcpquality']").click(); await view.flush();
  dialog.querySelector("[data-ys-tab='quality']").click(); await view.flush();
  assert.notEqual(dialog.querySelector(".ys-quality-key"), input);
  assert.equal(dialog.querySelector(".ys-quality-key").value || "", "");
  assert.doesNotMatch(dialog.textContent, /unfinished-key/);
});

test("refresh preserves focus in an empty API key field", async () => {
  const view = await page({ home: true });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), input = dialog.querySelector(".ys-quality-key"); input.focus();
  const quality = qualityNode(); quality.status = "running"; view.setQuality(quality);
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.notEqual(dialog.querySelector(".ys-quality-key"), input);
  assert.equal(view.context.document.activeElement, dialog.querySelector(".ys-quality-key"));
});

test("IP manual detection is separate from route jobs and prevents duplicate submissions", async () => {
  const view = await page({ home: true, table: true });
  view.nameCell.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), run = dialog.querySelector(".ys-quality-run"); run.click(); run.click(); await view.flush();
  const calls = view.calls.filter((call) => call.url.endsWith("/ip-quality/run"));
  assert.equal(calls.length, 1);
  assert.deepEqual(JSON.parse(calls[0].settings.body), { uuid: "node-1" });
  assert.equal(calls[0].settings.credentials, "same-origin");
  assert.equal(dialog.querySelector(".ys-quality-run").disabled, true);
  assert.equal(view.calls.filter((call) => call.url === "/api/yunshao/routes/run").length, 0);
  assert.match(dialog.textContent, /每小时北京时间整点/);
  assert.match(view.body.querySelector("[data-ys-route-toolbar]").textContent, /每天北京时间 08:00/);
});

test("clearing a configured key sends an explicit clear action", async () => {
  const view = await page({ home: true, qualityConfigured: true });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"); dialog.querySelector(".ys-quality-clear").click(); await view.flush();
  const call = view.calls.find((item) => item.url.endsWith("/ip-quality/config"));
  assert.deepEqual(JSON.parse(call.settings.body), { clear: true });
  assert.equal(dialog.querySelector(".ys-quality-clear"), null);
  assert.match(dialog.textContent, /密钥已移除/);
});

test("saving a blank provider field preserves the configured key", async () => {
  const view = await page({ home: true, qualityConfigured: true });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  dialog.querySelector(".ys-quality-config-form").dispatchEvent({ type: "submit" }); await view.flush();
  const call = view.calls.find((item) => item.url.endsWith("/ip-quality/config"));
  assert.deepEqual(JSON.parse(call.settings.body), { proxycheck_api_key: "" });
  assert.ok(dialog.querySelector(".ys-quality-clear"));
  assert.match(dialog.textContent, /已保留现有密钥配置/);
});

test("a node without public addresses has no fabricated source results", async () => {
  const view = await page({ home: true, quality: qualityNode({ status: "no_address", addresses: [] }) });
  assert.match(view.card.textContent, /未发现公网 IP/);
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  assert.match(dialog.textContent, /未发现可检测的公网 IP/);
  assert.equal(dialog.querySelectorAll(".ys-quality-source").length, 0);
  assert.equal(dialog.querySelectorAll(".ys-quality-score").length, 0);
});

test("losing IP read access clears cached data and any unfinished administrator form", async () => {
  for (const code of [401, 403]) {
    const view = await page({ home: true, quality: qualityNode(), qualityConfigured: true, fullReports: [fullJob()] });
    view.card.querySelector(".ys-quality-entry").click(); await view.flush();
    const dialog = view.body.querySelector("dialog"), input = dialog.querySelector(".ys-quality-key");
    input.value = "draft";
    assert.ok(dialog.querySelector(".ys-quality-address"));
    view.setQualityStatus(code); view.context.window.YunShaoRoutes.refresh(); await view.flush();
    assert.equal(input.value, "");
    assert.equal(dialog.querySelector(".ys-quality-config-form"), null);
    assert.equal(dialog.querySelector(".ys-quality-address"), null);
    assert.equal(dialog.querySelector(".ys-quality-run").disabled, true);
    assert.match(dialog.textContent, /登录状态和访问权限/);
    assert.equal(dialog.querySelector(".ys-route-report-link").href, fullJob().official_report_url);
    view.setQualityStatus(200); view.context.window.YunShaoRoutes.refresh(); await view.flush();
    assert.ok(dialog.querySelector(".ys-quality-address"));
    assert.ok(!dialog.querySelector(".ys-quality-key").value);
  }
});

test("service failures retain displayed successful data while marking the service unavailable", async () => {
  const quality = qualityNode(); quality.addresses[0].sources.risk = { status: "ok", checked_at: new Date().toISOString(), last_success_at: new Date().toISOString(), data: { score: 27 } };
  const view = await page({ home: true, quality, qualityConfigured: true });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  view.setQualityStatus(503); view.context.window.YunShaoRoutes.refresh(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  assert.match(dialog.textContent, /服务暂不可用，保留上次结果/);
  assert.match(dialog.textContent, /Proxycheck 风险评分：27\/100/);
  assert.equal(dialog.querySelector(".ys-quality-run").disabled, true);
  assert.match(view.card.textContent, /IP 质量暂不可用/);
});

test("IPPure keeps genuine zero and false values separate from Proxycheck and native claims", async () => {
  const quality = qualityNode(), now = new Date().toISOString();
  quality.addresses[0].sources.native = { status: "ok", source: "IPPure", checked_at: now, last_success_at: now,
    data: { score: 0, residential: false, broadcast: false, ip: "8.8.8.8" } };
  const view = await page({ home: true, quality });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const native = view.body.querySelector("[data-ys-quality-source='native']");
  assert.match(native.textContent, /住宅 \/ 广播属性 · IPPure/);
  assert.match(native.textContent, /IPPure 风险评分：0\/100/);
  assert.match(native.textContent, /住宅属性 否 广播标志 否/);
  assert.match(native.textContent, /采集出口 IP 8\.8\.8\.8/);
  assert.match(native.textContent, /来源：IPPure · 节点本机直连采集/);
  assert.match(native.textContent, /本次查询：.*北京时间/);
  assert.match(native.textContent, /上次成功：.*北京时间/);
  assert.doesNotMatch(native.textContent, /原生|纯净度|Proxycheck 风险评分/);
  assert.match(view.body.querySelector("[data-ys-quality-source='risk']").textContent, /Proxycheck 风险评分：未知/);
});

test("missing or malformed IPPure values stay unknown even when the query succeeded", async () => {
  const quality = qualityNode();
  quality.addresses[0].sources.native = { status: "ok", source: "IPPure", checked_at: new Date().toISOString(),
    data: { score: "0", residential: "false", broadcast: 0, ip: "<img src=x onerror=alert(1)>" } };
  const view = await page({ home: true, quality });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const native = view.body.querySelector("[data-ys-quality-source='native']");
  assert.match(native.textContent, /IPPure 风险评分：未知/);
  assert.match(native.textContent, /住宅属性 未知 广播标志 未知/);
  assert.doesNotMatch(native.textContent, /0\/100|住宅属性 否|广播标志 否/);
  assert.equal(native.querySelectorAll("img").length, 0);
});

test("failed IPPure refresh preserves previous values with source-specific stale timestamps", async () => {
  const quality = qualityNode();
  quality.addresses[0].sources.native = { status: "error", source: "IPPure", checked_at: new Date().toISOString(),
    last_success_at: "2026-12-06T00:00:00Z", stale: true, message: "节点 IPPure 查询失败，保留上次结果。",
    data: { score: 67, residential: true, broadcast: false, ip: "8.8.8.8" } };
  const view = await page({ home: true, quality });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const native = view.body.querySelector("[data-ys-quality-source='native']");
  assert.match(native.textContent, /查询失败/);
  assert.match(native.textContent, /数据已过期，下方保留上次成功结果/);
  assert.match(native.textContent, /IPPure 风险评分：67\/100/);
  assert.match(native.textContent, /住宅属性 是 广播标志 否/);
  assert.match(native.textContent, /上次成功：2026\/12\/06 08:00:00 北京时间/);
  assert.match(view.body.querySelector("[data-ys-quality-source='geo']").textContent, /已查询/);
});

test("an IPPure egress mismatch displays the reason without accepting the attempted measurement", async () => {
  const quality = qualityNode();
  quality.addresses[0].sources.native = { status: "ip_mismatch", source: "IPPure", checked_at: new Date().toISOString(),
    data: { score: 0, residential: true, broadcast: false, ip: "1.1.1.1" } };
  const view = await page({ home: true, quality });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  const native = view.body.querySelector("[data-ys-quality-source='native']");
  assert.match(native.textContent, /出口 IP 不匹配/);
  assert.match(native.textContent, /本次结果未采用/);
  assert.match(native.textContent, /IPPure 风险评分：未知/);
  assert.match(native.textContent, /住宅属性 未知 广播标志 未知/);
  assert.doesNotMatch(native.textContent, /0\/100|1\.1\.1\.1/);
  assert.equal(view.body.querySelector("dialog .ys-quality-run").disabled, false);
});

test("IPPure collector progress never blocks central lookups while active collectors are polled", async () => {
  const labels = { queued: /等待节点采集服务领取/, running: /节点正在查询自己的出口 IP/,
    awaiting_agent: /先升级该节点的采集服务/, not_supported: /先升级该节点的采集服务/ };
  for (const [status, reason] of Object.entries(labels)) {
    const quality = qualityNode(); quality.addresses[0].sources.native = { status, source: "IPPure", data: {} };
    const view = await page({ home: true, quality });
    view.card.querySelector(".ys-quality-entry").click(); await view.flush();
    const native = view.body.querySelector("[data-ys-quality-source='native']");
    assert.match(native.textContent, reason);
    assert.match(native.textContent, /住宅属性 未知 广播标志 未知/);
    assert.equal(view.body.querySelector("dialog .ys-quality-run").disabled, false, status);
    assert.equal(view.pollDelays.includes(3000), ["queued", "running"].includes(status), status);
    if (status === "awaiting_agent") {
      assert.match(native.textContent, /无需额外 API Key/);
      view.body.querySelector("dialog .ys-quality-run").click(); await view.flush();
      assert.equal(view.calls.filter(call => call.url.endsWith("/ip-quality/run")).length, 1);
    }
  }
});

test("Proxycheck residential and business types are translated with their source values intact", async () => {
  for (const [type, label] of [["Residential", "住宅"], ["Business", "商业"]]) {
    const quality = qualityNode(); quality.addresses[0].sources.risk = { status: "ok", checked_at: new Date().toISOString(),
      data: { score: 1, type, hosting: false } };
    const view = await page({ home: true, quality, qualityConfigured: true });
    view.card.querySelector(".ys-quality-entry").click(); await view.flush();
    const risk = view.body.querySelector("[data-ys-quality-source='risk']");
    assert.ok(risk.textContent.includes(label + "（" + type + "）"));
    assert.match(risk.textContent, /机房 \/ 托管 否/);
    assert.match(view.body.querySelector("[data-ys-quality-source='native']").textContent, /住宅属性 未知/);
  }
});

test("a new native-only manual task reports its queue without blocking central lookup controls", async () => {
  const view = await page({ home: true, centralQueued: 0, nativeQueued: 1 });
  view.card.querySelector(".ys-quality-entry").click(); await view.flush();
  view.body.querySelector("dialog .ys-quality-run").click(); await view.flush();
  const dialog = view.body.querySelector("dialog"), native = dialog.querySelector("[data-ys-quality-source='native']");
  assert.equal(view.calls.filter(call => call.url.endsWith("/ip-quality/run")).length, 1);
  assert.match(dialog.textContent, /节点本机检测已排队，主控查询结果已保留/);
  assert.doesNotMatch(dialog.textContent, /近期已有检测任务/);
  assert.match(native.textContent, /等待节点采集服务领取/);
  assert.match(dialog.querySelector("[data-ys-quality-source='geo']").textContent, /AS15169/);
  assert.equal(dialog.querySelector(".ys-quality-run").disabled, false);
  assert.ok(view.pollDelays.includes(3000));
});
