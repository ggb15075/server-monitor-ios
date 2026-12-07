// Run with: node --test scripts/tests/ip_quality_web.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

const source = await readFile(new URL("../../assets/ip_quality.js", import.meta.url), "utf8");
const API = "/api/yunshao/routes/ip-quality";

class Node {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.parentElement = null; this.attributes = {}; this.events = {}; this.className = ""; this.dataset = {}; this.localText = ""; this.value = ""; this.disabled = false; }
  get textContent() { return this.localText + this.children.map(child => child.textContent).join(" "); }
  set textContent(value) { this.localText = String(value); this.children.forEach(child => { child.parentElement = null; }); this.children = []; }
  get isConnected() { return this.tagName === "BODY" || Boolean(this.parentElement?.isConnected); }
  get classList() { return { contains: name => this.className.split(/\s+/).includes(name) }; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? this[name] ?? null; }
  appendChild(child) { child.remove(); child.parentElement = this; this.children.push(child); return child; }
  replaceChildren(...children) { this.children.forEach(child => { child.parentElement = null; }); this.children = []; this.localText = ""; children.forEach(child => this.appendChild(child)); }
  remove() { if (this.parentElement) { this.parentElement.children = this.parentElement.children.filter(child => child !== this); this.parentElement = null; } }
  matches(selector) {
    return selector.split(",").some(value => {
      value = value.trim(); const tag = /^[a-z][a-z0-9-]*/i.exec(value);
      if (tag && this.tagName !== tag[0].toUpperCase()) return false;
      for (const match of value.matchAll(/\.([a-z0-9_-]+)/gi)) if (!this.classList.contains(match[1])) return false;
      for (const match of value.matchAll(/\[([a-z0-9_-]+)(?:=['"]?([^'"\]]*)['"]?)?\]/gi)) {
        const actual = this.getAttribute(match[1]); if (actual === null || (match[2] !== undefined && String(actual) !== match[2])) return false;
      }
      return true;
    });
  }
  querySelectorAll(selector) { return this.children.flatMap(child => [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)]); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(name, callback) { this.events[name] = callback; }
  click() { if (!this.disabled) this.events.click?.({ preventDefault() {}, stopPropagation() {}, target: this }); }
  submit() { this.events.submit?.({ preventDefault() {}, stopPropagation() {}, target: this }); }
}

function report(overrides = {}) {
  return { ip: "203.0.113.7", ip_version: "IPv4", checked_at: "2026-12-07T12:00:00Z", status: "success", stale: false,
    basic: { status: "success", source: "IP metadata", asn: 64500, isp: "Example ISP", organization: "Example Network", country: "中国", region: "上海", city: "上海" },
    bgp: { status: "success", source: "BGP source", prefix: "203.0.113.0/24", asns: [64500] }, rdns: { status: "success", hostname: "node.example.test" },
    security: { status: "unconfigured", source: "ProxyCheck", risk_score: null, proxy: null, vpn: null, hosting: null, tor: null, mobile: null },
    origin: { status: "unsupported", native: null }, blacklist: { status: "unconfigured", checks: [{ source: "Spamhaus DQS", status: "unconfigured", listed: null }] }, ...overrides };
}
function payload(overrides = {}) {
  return { status: "success", can_run: true, can_configure: true,
    schedule: { enabled: true, interval_seconds: 3600, next_run_at: "2026-12-07T13:00:00Z" },
    public_settings: { proxycheck_configured: false, spamhaus_dqs_configured: false }, reports: [report()], jobs: [], ...overrides };
}
async function page(options = {}) {
  const body = new Node("body"), host = new Node("div"); body.appendChild(host);
  const timers = new Map(), calls = []; let sequence = 0, data = options.payload || payload(), fail = false;
  const context = { document: { body, hidden: false, createElement: tag => new Node(tag) },
    window: { setTimeout(fn, delay) { timers.set(++sequence, { fn, delay }); return sequence; }, clearTimeout(id) { timers.delete(id); } },
    Intl, URL, AbortController, WeakMap, MutationObserver: class { constructor() { throw new Error("IP quality must not create observers"); } },
    console: { log() { throw new Error("No IP quality logging"); }, error() { throw new Error("No IP quality logging"); } },
    localStorage: new Proxy({}, { get() { throw new Error("No credential storage"); }, set() { throw new Error("No credential storage"); } }),
    fetch: async (url, settings) => {
      calls.push({ url, settings });
      if (options.defer) return await new Promise((resolve, reject) => settings.signal.addEventListener("abort", () => reject(new Error("aborted"))));
      if (fail) throw new Error("provider secret must not be displayed");
      if (url === API + "/settings") return { ok: true, status: 200, json: async () => ({ status: "success", proxycheck_api_key: "SERVER-KEY-MUST-NOT-RENDER" }) };
      if (url === API + "/run") { data = { ...data, jobs: [{ uuid: "node-1", status: "queued" }] }; return { ok: true, status: 202, json: async () => ({ status: "success" }) }; }
      return { ok: true, status: 200, json: async () => data };
    } };
  vm.runInNewContext(source, context);
  const dispose = context.window.YunShaoIPQuality.mount(host, "node-1");
  async function flush() { for (let index = 0; index < 40; index++) await Promise.resolve(); }
  await flush();
  return { body, host, context, calls, timers, flush, dispose, setPayload(value) { data = value; }, fail(value = true) { fail = value; },
    async poll() { const timer = [...timers.entries()].find(([, entry]) => entry.delay === 60000 || entry.delay === 3000); assert.ok(timer, "one poll timer should exist"); timers.delete(timer[0]); timer[1].fn(); await flush(); } };
}

test("unconfigured providers never become zero risk or clean blacklists", async () => {
  const view = await page({ payload: payload({ reports: [report({ last_success_at: "2026-12-06T12:00:00Z", security: { status: "unconfigured", risk_score: 0, proxy: false, vpn: false, hosting: false, mobile: false } })] }) });
  assert.match(view.host.textContent, /ProxyCheck：未配置/);
  assert.match(view.host.textContent, /Spamhaus DQS：未配置/);
  assert.match(view.host.textContent, /风险未知/);
  assert.match(view.host.textContent, /VPN：未知/);
  assert.match(view.host.textContent, /原生 IP：未知/);
  assert.equal(view.host.querySelectorAll("meter").length, 0);
  assert.doesNotMatch(view.host.textContent, /0 \/ 100|命中 0 个/);
  assert.equal(view.host.querySelectorAll(".ys-ipq-blacklist-state").filter(node => node.textContent === "未命中").length, 0);
  assert.match(view.host.textContent, /每小时/);
  assert.match(view.host.textContent, /2026\/12\/07 21:00:00 北京时间/);
  assert.equal(view.timers.size, 1); view.dispose();
});

test("genuine zero scores stay numeric while unknown and failed tags stay unknown", async () => {
  const view = await page({ payload: payload({ public_settings: { proxycheck_configured: true, spamhaus_dqs_configured: true },
    reports: [report({ security: { status: "success", source: "ProxyCheck", risk_score: 0, proxy: false, vpn: false, hosting: true, mobile: false, tor: null },
      blacklist: { status: "success", checks: [{ source: "List A", status: "success", listed: false }, { source: "List B", status: "failed", listed: false }] } })] }) });
  assert.equal(view.host.querySelector("meter").value, 0);
  assert.match(view.host.textContent, /VPN：否/); assert.match(view.host.textContent, /机房：是/); assert.match(view.host.textContent, /Tor：未知/);
  assert.match(view.host.textContent, /已检测 1 个来源，命中 0 个/); assert.match(view.host.textContent, /请求失败/);
  assert.equal(view.host.querySelectorAll(".ys-ipq-blacklist-state").filter(node => node.textContent === "未命中").length, 1); view.dispose();
});

test("failed refresh keeps prior measurements and visibly marks them stale", async () => {
  const view = await page({ payload: payload({ public_settings: { proxycheck_configured: true }, reports: [report({ security: { status: "success", risk_score: 61, source: "ProxyCheck" } })] }) });
  view.fail(); view.host.querySelector(".ys-ipq-button-secondary").click(); await view.flush();
  assert.match(view.host.textContent, /Example ISP/); assert.equal(view.host.querySelector("meter").value, 61);
  assert.match(view.host.textContent, /已过期 · 上次结果/);
  assert.doesNotMatch(view.host.textContent, /provider secret/); view.dispose();
});

test("failed and unknown reports do not invent scores and historical data is labelled", async () => {
  const view = await page({ payload: payload({ reports: [report({ status: "failed", stale: true, last_success_at: "2026-12-06T12:00:00Z",
    security: { status: "failed", source: "ProxyCheck", risk_score: 48 }, basic: { status: "failed", isp: "Previous ISP" } })] }) });
  assert.equal(view.host.querySelector("meter").value, 48); assert.match(view.host.textContent, /上次成功结果/);
  assert.match(view.host.textContent, /2026\/12\/06 20:00:00 北京时间/); assert.match(view.host.textContent, /Previous ISP/);
  view.setPayload(payload({ reports: [report({ status: "failed", security: { status: "failed", risk_score: 0 } })] }));
  await view.poll(); assert.equal(view.host.querySelectorAll("meter").length, 0); assert.match(view.host.textContent, /风险未知/); view.dispose();
});

test("read-only viewers cannot run tasks or see the administrator settings form", async () => {
  const view = await page({ payload: payload({ can_run: false, can_configure: false }) });
  assert.equal(view.host.querySelector(".ys-ipq-button").disabled, true);
  assert.equal(view.host.querySelectorAll("form").length, 0); assert.equal(view.host.querySelectorAll("input").length, 0);
  view.host.querySelector(".ys-ipq-button").click(); await view.flush();
  assert.equal(view.calls.filter(call => call.url.endsWith("/run")).length, 0); assert.match(view.host.textContent, /只读查看/); view.dispose();
});

test("provider metadata is rendered as text and never creates injected markup", async () => {
  const attack = '<img src=x onerror=alert(1)>';
  const view = await page({ payload: payload({ reports: [report({ ip: attack, basic: { status: "success", source: attack, isp: attack }, rdns: { status: "success", hostname: attack },
    blacklist: { status: "success", checks: [{ source: attack, status: "success", listed: true }] } })] }) });
  assert.match(view.host.textContent, /<img src=x onerror=alert\(1\)>/); assert.equal(view.host.querySelectorAll("img").length, 0);
  assert.equal(view.host.querySelectorAll("script").length, 0); view.dispose();
});

test("settings use password inputs, retain blank fields and clear submitted keys", async () => {
  const view = await page(); const inputs = view.host.querySelectorAll("input");
  assert.equal(inputs.length, 2); assert.ok(inputs.every(input => input.type === "password"));
  inputs[0].value = "sensitive-client-key"; inputs[1].value = ""; view.host.querySelector("form").submit();
  assert.ok(inputs.every(input => input.value === "")); await view.flush();
  const settings = view.calls.find(call => call.url.endsWith("/settings")); assert.ok(settings);
  assert.deepEqual(JSON.parse(settings.settings.body), { proxycheck_api_key: "sensitive-client-key" });
  assert.equal(settings.settings.credentials, "same-origin"); assert.equal(settings.settings.cache, "no-store");
  assert.doesNotMatch(view.host.textContent, /sensitive-client-key|SERVER-KEY-MUST-NOT-RENDER/);
  assert.ok(view.host.querySelectorAll("input").every(input => input.value === "")); view.dispose();
});

test("manual tasks are scoped to the current node and repeated clicks are suppressed", async () => {
  const view = await page(); const button = view.host.querySelector(".ys-ipq-button"); button.click(); button.click(); await view.flush();
  const runs = view.calls.filter(call => call.url.endsWith("/run")); assert.equal(runs.length, 1);
  assert.deepEqual(JSON.parse(runs[0].settings.body), { uuid: "node-1" });
  assert.equal(runs[0].settings.credentials, "same-origin"); assert.equal(runs[0].settings.cache, "no-store");
  assert.equal(view.timers.size, 1); assert.equal([...view.timers.values()][0].delay, 3000); view.dispose();
});

test("repeated mount replaces the old view and cleanup never accumulates timers", async () => {
  const view = await page(); const oldDispose = view.dispose;
  const dispose = view.context.window.YunShaoIPQuality.mount(view.host, "node-1"); await view.flush();
  assert.equal(view.host.querySelectorAll(".ys-ipq-root").length, 1); assert.equal(view.timers.size, 1);
  oldDispose(); assert.equal(view.host.querySelectorAll(".ys-ipq-root").length, 1);
  dispose(); assert.equal(view.host.children.length, 0); assert.equal(view.timers.size, 0);
  view.context.window.YunShaoIPQuality.unmount(view.host); assert.equal(view.timers.size, 0);
});

test("unmount aborts requests and removed hosts stop polling", async () => {
  const pending = await page({ defer: true }); assert.equal(pending.calls.length, 1); const signal = pending.calls[0].settings.signal;
  pending.dispose(); await pending.flush(); assert.equal(signal.aborted, true); assert.equal(pending.timers.size, 0); assert.equal(pending.host.children.length, 0);
  const view = await page(); const requests = view.calls.length; view.host.remove(); await view.poll();
  assert.equal(view.calls.length, requests); assert.equal(view.timers.size, 0); assert.equal(view.host.children.length, 0);
});
