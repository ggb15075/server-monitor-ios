// Run with: node --test scripts/tests/routes_web.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

const source = await readFile(new URL("../../assets/routes.js", import.meta.url), "utf8");
function report(paths, marker = "yunshao-route-v1", metadata = {}) {
  return `[${marker}]${JSON.stringify({ schema: 1, checked_at: "2026-12-07T00:00:00Z", ip_version: "IPv4", paths, ...metadata })}[/${marker}]`;
}
function routePath(hops, extra = {}) {
  return { carrier: "电信", target: "219.141.140.10", reached_target: true, evidence: [], hops, ...extra };
}
function hop(ttl, ip, asn, extra = {}) { return { ttl, ip, asn, success: true, rtt_ms: 150.25, ...extra }; }
function detailedReport() {
  const targets = [
    ["电信", "上海", "sh-ct-v4.ip.zstaticcdn.com", [hop(1, "59.43.1.1", "AS4809")]],
    ["电信", "北京", "bj-ct-v4.ip.zstaticcdn.com", [hop(1, "59.43.1.2", null)]],
    ["联通", "北京", "bj-cu-v4.ip.zstaticcdn.com", [hop(1, "59.43.1.3", "AS4134")]],
    ["移动", "北京", "bj-cm-v4.ip.zstaticcdn.com", [hop(1, "223.120.1.1", "AS58807")]]
  ];
  return report(targets.map(([carrier, city, hostname, hops]) => routePath(hops, {
    carrier, target: hostname, target_city: city, target_hostname: hostname, target_ip: "8.8.8.8",
    label: "商家声称 CN2 GIA", cn2_evidence: "observed_asn", cn2_classification: "GIA"
  })), "yunshao-route-v1", { probe_mode: "detailed", protocol: "TCP", queries: 8, packet_size: 1400 });
}
function qualityNode(extra = {}) {
  const now = new Date().toISOString(), source = (data) => ({ status: "ok", checked_at: now, last_success_at: now, stale: false, data });
  return { uuid: "node-1", status: "completed", checked_at: now, last_success_at: now, history: [], addresses: [{ ip: "8.8.8.8", version: 4, status: "completed", checked_at: now,
    sources: { geo: source({ country: "美国", city: "纽约", asn: 15169, isp: "Google", organization: "<img src=x onerror=alert(1)>" }),
      network: source({ prefix: "8.8.8.0/24", asns: [15169] }), risk: { status: "not_configured", checked_at: now, data: {} },
      blacklist: { status: "not_configured", message: "黑名单数据源未配置，结果未知。" }, native: { status: "not_supported", message: "IPPure 本机评分需升级节点采集服务。" } } }], ...extra };
}
function parseOnly() {
  const context = { window: {}, document: { readyState: "loading", addEventListener() {} }, location: { pathname: "/", href: "https://panel.test/", origin: "https://panel.test" }, Intl, URL };
  vm.runInNewContext(source, context);
  return (value) => JSON.parse(JSON.stringify(context.window.YunShaoRoutes.parseRemark(value)));
}

test("preserves screenshot upstreams, loops and separate responses from the same TTL", () => {
  const parse = parseOnly(), result = parse(report([routePath([
    hop(1, "129.250.1.1", "AS2914"), hop(2, "4.68.1.1", "AS3356"),
    hop(2, "129.250.1.2", "AS2914"), hop(3, "202.97.1.1", "AS4134"),
    hop(4, "202.97.1.2", "AS4134"), hop(5, "106.37.1.1", "AS4847")
  ])]));
  assert.deepEqual(result.returnRoute.paths[0].evidence, ["AS2914", "AS3356", "AS2914", "AS4134", "AS4847"]);
  assert.equal(result.returnRoute.paths[0].hops.length, 6);
  assert.equal(result.returnRoute.paths[0].hops[2].ttl, 2);
});
test("keeps private hop addresses but rejects their ASN as route evidence", () => {
  const parse = parseOnly(), result = parse(report([routePath([
    hop(1, "10.0.0.1", "AS4809"), hop(2, "100.64.0.1", "AS4809"),
    hop(3, "192.168.1.1", "AS4809"), hop(4, "202.97.1.1", "AS4134")
  ], { evidence: ["AS4809", "AS4134"] })]));
  assert.equal(result.returnRoute.paths[0].hops[0].ip, "10.0.0.1");
  assert.equal(result.returnRoute.paths[0].hops[0].asn, null);
  assert.deepEqual(result.returnRoute.paths[0].evidence, ["AS4134"]);
});
test("does not turn a missing, invalid or timed-out latency into zero", () => {
  const parse = parseOnly(), result = parse(report([routePath([
    hop(1, "129.250.1.1", "2914", { rtt_ms: null }),
    hop(2, null, null, { success: false, rtt_ms: "0" }),
    hop(3, "202.97.1.1", "4134", { rtt_ms: -1 }),
    hop(4, "106.37.1.1", "4847", { rtt_ms: 0 })
  ])]));
  assert.deepEqual(result.returnRoute.paths[0].hops.map((item) => item.rtt), [null, null, null, 0]);
});
test("reads old reports without fabricating hop details and keeps directions independent", () => {
  const parse = parseOnly();
  const value = report([routePath(undefined, { evidence: ["AS2914", "AS4134", "AS2914"] })]);
  const result = parse(value + "[yunshao-forward-v1]{bad}[/yunshao-forward-v1]");
  assert.equal(result.forward, null);
  assert.deepEqual(result.returnRoute.paths[0].hops, []);
  assert.deepEqual(result.returnRoute.paths[0].evidence, ["AS2914", "AS4134", "AS2914"]);
  assert.equal(parse("x".repeat(256 * 1024 + 1)).returnRoute, null);
});
test("detailed reports retain both telecom targets and derive CN2 evidence from responding hops", () => {
  const result = parseOnly()(detailedReport()).returnRoute;
  assert.equal(result.paths.length, 4);
  assert.deepEqual([result.probeMode, result.protocol, result.queries, result.packetSize], ["detailed", "TCP", 8, 1400]);
  assert.deepEqual(result.paths.map(path => path.targetCity), ["上海", "北京", "北京", "北京"]);
  assert.equal(result.paths[0].targetHostname, "sh-ct-v4.ip.zstaticcdn.com");
  assert.equal(result.paths[0].targetIP, "8.8.8.8");
  assert.deepEqual(result.paths.map(path => path.cn2Evidence), ["observed_asn", "address_inferred", "none", "none"]);
  assert.deepEqual(result.paths.map(path => path.cn2Classification), ["observed", "inferred", "none", "none"]);
  const oldPaths = Array.from({ length: 4 }, (_, index) => routePath([], { target: `8.8.8.${index + 1}` }));
  assert.equal(parseOnly()(report(oldPaths)).returnRoute.paths.length, 3);
});
test("timed-out 59.43 responses and forged uploaded CN2 labels do not establish CN2", () => {
  const result = parseOnly()(report([routePath([hop(1, "59.43.1.1", null, { success: false })], {
    cn2_evidence: "observed_asn", cn2_classification: "GIA", label: "CN2 GIA"
  })])).returnRoute.paths[0];
  assert.equal(result.cn2Evidence, "none");
  assert.equal(result.cn2Classification, "none");
});
test("CN2 provider annotations have their own evidence level without inventing an ASN", () => {
  const parse = parseOnly();
  const value = hops => parse(report([routePath(hops)])).returnRoute.paths[0];
  const annotated = value([hop(1, "202.97.1.1", "AS4134"), hop(2, "59.43.182.85", null, { organization: "中国电信/CN2" })]);
  assert.equal(annotated.cn2Evidence, "provider_annotation");
  assert.equal(annotated.cn2Classification, "annotated");
  assert.deepEqual(annotated.evidence, ["AS4134"]);
  assert.equal(value([hop(1, "59.43.1.1", null), hop(2, "8.8.8.8", null, { organization: "CN2" })]).cn2Evidence, "provider_annotation");
  assert.equal(value([hop(1, "59.43.1.1", null, { organization: "CN2" }), hop(2, "59.43.1.2", "AS4809")]).cn2Evidence, "observed_asn");
  for (const entry of [hop(1, "59.43.1.1", "AS4134", { organization: "中国电信/CN2" }),
    hop(1, "10.0.0.1", null, { organization: "CN2" }), hop(1, "8.8.8.8", null, { organization: "CN2", success: false }),
    hop(1, "8.8.8.8", null, { organization: "CN20" }), hop(1, "8.8.8.8", null, { organization: "notCN2" })]) {
    assert.equal(value([entry]).cn2Evidence, "none");
  }
});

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
  let payload = report([routePath([
    hop(1, "129.250.1.1", "AS2914", { organization: "<img src=x onerror=alert(1)>" }),
    hop(2, "202.97.1.1", "AS4134"), hop(3, "106.37.1.1", "AS4847")
  ])]);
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
      else if (url.startsWith("/api/yunshao/routes/status")) result = { can_run: options.canRun !== false, nodequality_available: options.nodequalityAvailable === true, jobs, full_reports: options.fullReports || [], schedule: { next_run_at: "2026-12-08T00:00:00Z" } };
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
      else { code = options.reject ? 403 : 202; jobs = [{ id: "job-1", uuid: "node-1", direction: "return", status: "queued", created_at: new Date().toISOString() }]; result = { status: "success", jobs }; }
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
    complete() { jobs = jobs.map((job) => ({ ...job, status: "succeeded", finished_at: new Date().toISOString() })); }, setReport(value) { payload = value; }, setQuality(value) { quality = value; }, setQualityStatus(value) { options.qualityStatus = value; },
    switchLayout(next) { layout = next; if (options.hiddenLayouts) { grid.hidden = next !== "card"; tableWrapper.hidden = next !== "table"; }
      else { grid?.remove(); tableWrapper?.remove(); if (next === "table") tableLayout(); else cardLayout(); } },
    navigate(pathname) { context.location.pathname = pathname; context.location.href = context.location.origin + pathname; main.replaceChildren(); const header = document.createElement("div"); header.className = "km-instance-header"; main.appendChild(header); for (const listener of events.get("popstate") || []) listener({ type: "popstate" }); }
  };
}
test("renders the screenshot route, Beijing clock and untrusted metadata as text", async () => {
  const view = await page();
  assert.match(view.body.querySelector(".ys-route-summary").textContent, /AS2914 · NTT → AS4134 · 163 → AS4847 · 中国电信北京/);
  assert.match(view.body.textContent, /2026\/12\/07 08:00:00 北京时间/);
  assert.match(view.body.textContent, /每天北京时间 08:00/);
  assert.match(view.body.textContent, /<img src=x onerror=alert\(1\)>/);
  assert.equal(view.body.querySelectorAll("img").length, 0);
  assert.equal(view.body.querySelectorAll("tbody")[0].children.length, 3);
  assert.doesNotMatch(view.body.textContent, /must-not-retain/);
});
test("detailed view renders four targets, TCP parameters and separate observed and inferred CN2 messages", async () => {
  const view = await page();
  view.setReport(detailedReport()); view.context.window.YunShaoRoutes.refresh(); await view.flush();
  const returned = view.body.querySelector(".ys-route-returnRoute");
  assert.equal(returned.querySelectorAll(".ys-route-path").length, 4);
  assert.match(returned.textContent, /详细回程 · TCP · 8 次\/跳 · 1400 字节/);
  assert.match(returned.textContent, /上海 · sh-ct-v4\.ip\.zstaticcdn\.com（8\.8\.8\.8）/);
  assert.match(returned.textContent, /北京 · bj-ct-v4\.ip\.zstaticcdn\.com/);
  assert.match(returned.textContent, /bj-cu-v4\.ip\.zstaticcdn\.com/);
  assert.match(returned.textContent, /bj-cm-v4\.ip\.zstaticcdn\.com/);
  assert.match(returned.querySelectorAll(".ys-route-path")[0].textContent, /实测观察到 CN2（AS4809）/);
  assert.match(returned.querySelectorAll(".ys-route-path")[1].textContent, /CN2 地址段推断（59\.43\.\*），待 ASN 确认/);
  assert.doesNotMatch(returned.querySelectorAll(".ys-route-path")[2].textContent, /CN2/);
  assert.doesNotMatch(returned.textContent, /GIA|GT/);
});
test("compact cards put CN2 provider evidence alongside real ASN and preserve each direction's origin", async () => {
  const view = await page({ home: true });
  const returned = report([routePath([hop(1, "202.97.1.1", "AS4134"), hop(2, "59.43.182.85", null, { organization: "中国电信/CN2" })], {
    target: "sh-ct-v4.ip.zstaticcdn.com", target_city: "上海", source: "3T 本机 · 104.233.146.20"
  })]);
  const forward = report([routePath([hop(1, "202.97.1.2", "AS4134")], { source: "139.196.141.4 · 阿里云上海单测点" })], "yunshao-forward-v1");
  view.setReport(returned + forward); view.context.window.YunShaoRoutes.refresh(); await view.flush();
  const card = view.card.querySelector(".ys-route-root");
  assert.match(card.textContent, /CN2（数据源标注）；已观测 ASN：AS4134 · 163/);
  assert.match(card.textContent, /139\.196\.141\.4 · 阿里云上海单测点/);
  assert.match(card.textContent, /VPS 本机 → 国内目标/);
  assert.match(card.textContent, /上海 · 电信/);
  assert.doesNotMatch(card.textContent, /AS4809|GIA|GT/);
  card.querySelector(".ys-route-details-button").click(); await view.flush();
  const dialog = view.body.querySelector("dialog");
  assert.match(dialog.textContent, /响应跳的网络机构包含 CN2，ASN 未返回/);
  assert.match(dialog.textContent, /3T 本机 · 104\.233\.146\.20/);
  assert.match(dialog.querySelector(".ys-route-returnRoute .ys-route-summary").textContent, /CN2（数据源标注）.*AS4134 · 163/);
});
test("active route progress and heartbeat are visible while the previous report remains", async () => {
  const view = await page({ jobs: [{ id: "running-3t", uuid: "node-1", direction: "return", status: "running", stage: "upload_pending", progress: 100,
    elapsed_seconds: 1840, heartbeat_at: "2026-12-08T07:30:00Z", created_at: "2026-12-08T07:00:00Z" }] });
  assert.match(view.body.textContent, /回程 · 等待上传结果 · 100% · 已用 30 分 40 秒/);
  assert.match(view.body.textContent, /最近心跳 2026\/12\/08 15:30:00 北京时间/);
  assert.match(view.body.querySelector(".ys-route-summary").textContent, /AS4134 · 163/);
  assert.equal(view.body.querySelector(".ys-route-button").disabled, true);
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
  assert.match(dialog.textContent, /完整检测报告已过期 · 刷新结果获取新链接/);
  assert.doesNotMatch(dialog.textContent, /去程报告/);
});

test("the existing manual detection includes the full report only for a capable node", async () => {
  const view = await page({ nodequalityAvailable: true });
  view.body.querySelector(".ys-route-button").click(); await view.flush();
  const runs = view.calls.filter(call => call.url.endsWith("/run"));
  assert.equal(runs.length, 1);
  assert.deepEqual(JSON.parse(runs[0].settings.body), { uuid: "node-1", direction: "both", include_nodequality: true });
});
test("manual click submits once with the session, disables duplicates and refreshes completion", async () => {
  const view = await page(), button = view.body.querySelector(".ys-route-button");
  button.click(); button.click(); await view.flush();
  const runs = view.calls.filter((call) => call.url.endsWith("/run"));
  assert.equal(runs.length, 1);
  assert.equal(runs[0].settings.credentials, "same-origin");
  assert.deepEqual(JSON.parse(runs[0].settings.body), { uuid: "node-1", direction: "both" });
  assert.equal(view.body.querySelector(".ys-route-button").disabled, true);
  assert.match(view.body.textContent, /等待测点领取/);
  const details = view.body.querySelector("details"); details.open = true;
  view.complete(); view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.match(view.body.textContent, /检测已完成/);
  assert.equal(view.body.querySelector(".ys-route-button").disabled, false);
  assert.equal(view.body.querySelector("details").open, true);
});
test("a rejected manual request requires administrator login and keeps prior data", async () => {
  const view = await page({ reject: true });
  view.body.querySelector(".ys-route-button").click(); await view.flush();
  assert.equal(view.statusCode, 403);
  assert.match(view.body.textContent, /请先登录面板管理员账号/);
  assert.match(view.body.textContent, /AS2914 · NTT → AS4134 · 163/);
});
test("homepage has one management bar outside the cards and submits an all-node task", async () => {
  const view = await page({ home: true }), toolbar = view.body.querySelector("[data-ys-route-toolbar]");
  assert.ok(toolbar);
  assert.notEqual(toolbar.parentElement, view.grid);
  assert.equal(view.body.querySelectorAll("[data-ys-route-toolbar]").length, 1);
  assert.equal(view.card.querySelectorAll("[data-ys-route-root]").length, 1);
  toolbar.querySelector(".ys-route-button").click(); await view.flush();
  const runs = view.calls.filter((call) => call.url.endsWith("/run"));
  assert.equal(runs.length, 1);
  assert.deepEqual(JSON.parse(runs[0].settings.body), { all: true, direction: "both" });
});
test("public viewers can read paths while manual actions stay disabled", async () => {
  const view = await page({ canRun: false });
  assert.equal(view.body.querySelector(".ys-route-button").disabled, true);
  assert.match(view.body.textContent, /登录面板管理员账号后可手动检测/);
  assert.match(view.body.textContent, /AS2914 · NTT → AS4134 · 163/);
  assert.equal(view.calls.filter((call) => call.url.endsWith("/run")).length, 0);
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
test("same-second older completed job cannot hide the latest queued task", async () => {
  const timestamp = new Date().toISOString();
  const view = await page({ jobs: [
    { id: "latest", uuid: "node-1", direction: "return", status: "queued", created_at: timestamp },
    { id: "old", uuid: "node-1", direction: "return", status: "succeeded", created_at: timestamp, finished_at: timestamp }
  ] });
  assert.equal(view.body.querySelector(".ys-route-button").disabled, true);
  assert.match(view.body.textContent, /等待测点领取/);
  assert.doesNotMatch(view.body.textContent, /检测已完成/);
});

test("homepage cards contain only a compact summary and a route-details entry", async () => {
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

test("table route details open once outside the table without invoking row navigation", async () => {
  const view = await page({ home: true, table: true }); let navigations = 0;
  view.row.addEventListener("click", () => { navigations++; });
  const trigger = view.nameCell.querySelector(".ys-route-details-button"); trigger.focus(); trigger.click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  assert.ok(dialog?.open);
  assert.equal(dialog.parentElement, view.body);
  assert.equal(view.table.contains(dialog), false);
  assert.equal(view.body.querySelectorAll("dialog[data-ys-route-modal]").length, 1);
  assert.equal(dialog.querySelector("[data-ys-route-root]").dataset.ysRouteMode, "modal");
  assert.match(dialog.querySelector(".ys-route-summary").textContent, /AS2914 · NTT → AS4134 · 163 → AS4847 · 中国电信北京/);
  assert.equal(dialog.querySelectorAll("tbody")[0].children.length, 3);
  assert.equal(navigations, 0);
  assert.equal(dialog.querySelectorAll("img").length, 0);
  assert.match(dialog.textContent, /<img src=x onerror=alert\(1\)>/);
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

test("refreshing routes keeps the same open dialog and expanded hop section", async () => {
  const view = await page({ home: true, table: true });
  view.nameCell.querySelector(".ys-route-details-button").click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]"); dialog.querySelector("details").open = true;
  view.setReport(report([routePath([hop(1, "129.250.1.1", "AS2914"), hop(2, "59.43.1.1", "AS4809")])]));
  view.context.window.YunShaoRoutes.refresh(); await view.flush();
  assert.equal(view.body.querySelector("dialog[data-ys-route-modal]"), dialog);
  assert.ok(dialog.open);
  assert.match(dialog.querySelector(".ys-route-summary").textContent, /AS2914 · NTT → AS4809 · CN2/);
  assert.equal(dialog.querySelector("details").open, true);
  assert.equal(dialog.querySelectorAll("tbody")[0].children.length, 2);
  assert.equal(view.nameCell.querySelectorAll("[data-ys-route-root]").length, 1);
});

test("refreshing an open dialog restores focus to its replacement refresh button", async () => {
  const view = await page({ home: true, table: true });
  view.nameCell.querySelector(".ys-route-details-button").click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  const refresh = dialog.querySelector(".ys-route-controls .ys-route-button-secondary");
  assert.equal(refresh.textContent, "刷新结果"); refresh.focus();
  view.setReport(report([routePath([hop(1, "129.250.1.1", "AS2914"), hop(2, "59.43.1.1", "AS4809")])]));
  refresh.click(); await view.flush();
  const replacement = dialog.querySelector(".ys-route-controls .ys-route-button-secondary");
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

test("read-only viewers can open route details while modal manual actions stay disabled", async () => {
  const view = await page({ home: true, table: true, canRun: false });
  const trigger = view.nameCell.querySelector(".ys-route-details-button"); assert.equal(Boolean(trigger.disabled), false);
  trigger.click(); await view.flush();
  const dialog = view.body.querySelector("dialog[data-ys-route-modal]");
  assert.ok(dialog.open);
  assert.equal(dialog.querySelector(".ys-route-controls .ys-route-button").disabled, true);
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
  assert.ok(roots[0].querySelector(".ys-route-directions"));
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
  assert.equal(dialog.querySelector("[data-ys-tab='routes']").getAttribute("aria-selected"), "true");
  assert.equal(view.context.document.activeElement, dialog.querySelector("[data-ys-tab='routes']"));
  assert.ok(dialog.querySelector(".ys-route-directions"));
  dialog.querySelector("[data-ys-tab='routes']").dispatchEvent({ type: "keydown", key: "End" }); await view.flush();
  selected = dialog.querySelector("[data-ys-tab='quality']");
  assert.equal(selected.tabIndex, 0);
  assert.equal(dialog.querySelector("[data-ys-tab='routes']").tabIndex, -1);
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
  dialog.querySelector("[data-ys-tab='routes']").click(); await view.flush();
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
