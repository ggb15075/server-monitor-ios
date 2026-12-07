// Run with: node --test scripts/tests/routes_web.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

const source = await readFile(new URL("../../assets/routes.js", import.meta.url), "utf8");
function report(paths, marker = "yunshao-route-v1") {
  return `[${marker}]${JSON.stringify({ schema: 1, checked_at: "2026-12-07T00:00:00Z", ip_version: "IPv4", paths })}[/${marker}]`;
}
function routePath(hops, extra = {}) {
  return { carrier: "电信", target: "219.141.140.10", reached_target: true, evidence: [], hops, ...extra };
}
function hop(ttl, ip, asn, extra = {}) { return { ttl, ip, asn, success: true, rtt_ms: 150.25, ...extra }; }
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

// A small DOM harness exercises the shipped script, including the public UI and HTTP calls.
class Node {
  constructor(tag) { this.tagName = tag; this.children = []; this.dataset = {}; this.attributes = {}; this.events = {}; this.className = ""; this.localText = ""; this.parentElement = null; this.open = false; }
  get classList() { return { contains: (value) => this.className.split(" ").includes(value), add: (value) => { this.className += " " + value; } }; }
  get textContent() { return this.localText + this.children.map((child) => child.textContent).join(" "); }
  set textContent(value) { this.localText = String(value); this.children = []; }
  get isConnected() { return this.tagName === "body" || Boolean(this.parentElement?.isConnected); }
  get firstElementChild() { return this.children[0]; }
  contains(node) { return this === node || this.children.some((child) => child.contains(node)); }
  appendChild(node) { node.parentElement = this; this.children.push(node); return node; }
  insertBefore(node, reference) { node.parentElement = this; const index = this.children.indexOf(reference); this.children.splice(index < 0 ? this.children.length : index, 0, node); }
  insertAdjacentElement(position, node) {
    const parent = this.parentElement, index = parent.children.indexOf(this);
    node.parentElement = parent; parent.children.splice(index + (position === "afterend" ? 1 : 0), 0, node);
  }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(name, callback) { this.events[name] = callback; }
  matches(selector) {
    return selector.split(",").some((item) => {
      const value = item.trim();
      if (value === "[data-ys-route-root]") return this.dataset.ysRouteRoot !== undefined;
      if (value === "[data-ys-route-toolbar]") return this.dataset.ysRouteToolbar !== undefined;
      if (value === "details[open]") return this.tagName === "details" && this.open;
      if (value === "a[href*='/instance/']") return this.tagName === "a" && this.href.includes("/instance/");
      if (value.startsWith(".")) return this.classList.contains(value.slice(1));
      return value === this.tagName;
    });
  }
  closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) || null; }
  querySelectorAll(selector) { return this.children.flatMap((child) => [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)]); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  replaceWith(node) { const parent = this.parentElement; parent.children[parent.children.indexOf(this)] = node; node.parentElement = parent; this.parentElement = null; }
  remove() { if (this.parentElement) { this.parentElement.children.splice(this.parentElement.children.indexOf(this), 1); this.parentElement = null; } }
  click() { this.events.click?.({ preventDefault() {}, stopPropagation() {} }); }
}
async function page(options = {}) {
  const body = new Node("body"), header = new Node("div"); header.className = "km-instance-header"; body.appendChild(header);
  let card = null, grid = null;
  if (options.home) {
    header.remove(); const main = new Node("main"); grid = new Node("div"); card = new Node("article");
    card.id = "node-1"; card.className = "km-node-card";
    const inside = new Node("div"), anchor = new Node("a"); anchor.href = "https://panel.test/instance/node-1";
    inside.appendChild(anchor); card.appendChild(inside);
    if (options.animation) {
      grid.className = "km-node-list gap-km-block";
      const motion = new Node("div"), animated = new Node("div"); motion.className = "km-node-card-motion";
      animated.appendChild(card); motion.appendChild(animated); grid.appendChild(motion);
    } else grid.appendChild(card);
    main.appendChild(grid); body.appendChild(main);
  }
  const timers = new Map(), calls = []; let sequence = 0, jobs = options.jobs || [], statusCode = 200;
  const payload = report([routePath([
    hop(1, "129.250.1.1", "AS2914", { organization: "<img src=x onerror=alert(1)>" }),
    hop(2, "202.97.1.1", "AS4134"), hop(3, "106.37.1.1", "AS4847")
  ])]);
  const context = {
    window: { setTimeout: (fn, delay) => { timers.set(++sequence, { fn, delay }); return sequence; }, clearTimeout: (id) => timers.delete(id), setInterval() {}, addEventListener() {} },
    document: { readyState: "complete", body, hidden: false, createElement: (tag) => new Node(tag), querySelector: (selector) => body.querySelector(selector), querySelectorAll: (selector) => body.querySelectorAll(selector), addEventListener() {}, getElementById(id) { return card?.id === id ? card : null; } },
    location: { pathname: options.home ? "/" : "/instance/node-1", href: "https://panel.test/" + (options.home ? "" : "instance/node-1"), origin: "https://panel.test" },
    Intl, URL, AbortController, Element: Node, MutationObserver: class { observe() {} }, CSS: { escape: (value) => value },
    fetch: async (url, settings) => {
      calls.push({ url, settings });
      let result, code = 200;
      if (url === "/api/rpc2") result = { result: { "node-1": { public_remark: payload, token: "must-not-retain" } } };
      else if (url.startsWith("/api/yunshao/routes/status")) result = { can_run: options.canRun !== false, jobs, schedule: { next_run_at: "2026-12-08T00:00:00Z" } };
      else { code = options.reject ? 403 : 202; jobs = [{ id: "job-1", uuid: "node-1", direction: "return", status: "queued", created_at: new Date().toISOString() }]; result = { status: "success", jobs }; }
      statusCode = code; return { ok: code >= 200 && code < 300, status: code, json: async () => result };
    }
  };
  vm.runInNewContext(source, context);
  async function flush() {
    for (let n = 0; n < 15; n++) await Promise.resolve();
    for (const [id, entry] of timers) if (entry.delay <= 100) { timers.delete(id); entry.fn(); }
    for (let n = 0; n < 15; n++) await Promise.resolve();
  }
  await flush();
  return { body, calls, context, flush, card, grid, get statusCode() { return statusCode; }, complete() { jobs = jobs.map((job) => ({ ...job, status: "succeeded", finished_at: new Date().toISOString() })); } };
}
test("renders the screenshot route, Beijing clock and untrusted metadata as text", async () => {
  const view = await page();
  assert.match(view.body.querySelector(".ys-route-summary").textContent, /NTT → 163 → 中国电信北京/);
  assert.match(view.body.textContent, /2026\/12\/07 08:00:00 北京时间/);
  assert.match(view.body.textContent, /每天北京时间 08:00/);
  assert.match(view.body.textContent, /<img src=x onerror=alert\(1\)>/);
  assert.equal(view.body.querySelectorAll("img").length, 0);
  assert.equal(view.body.querySelectorAll("tbody")[0].children.length, 3);
  assert.doesNotMatch(view.body.textContent, /must-not-retain/);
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
  assert.match(view.body.textContent, /NTT → 163/);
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
  assert.match(view.body.textContent, /NTT → 163/);
  assert.equal(view.calls.filter((call) => call.url.endsWith("/run")).length, 0);
});
test("management bar stays outside the deployed theme's double animation wrappers", async () => {
  const view = await page({ home: true, animation: true });
  const toolbar = view.body.querySelector("[data-ys-route-toolbar]");
  assert.equal(toolbar.parentElement.tagName, "main");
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
