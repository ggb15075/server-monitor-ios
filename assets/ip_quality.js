/* Same-origin IP quality view. Mount only inside an existing detail surface. */
(function () {
  "use strict";
  if (window.YunShaoIPQuality) return;
  const API = "/api/yunshao/routes/ip-quality", mounts = new WeakMap();
  const ACTIVE = new Set(["queued", "pending", "running"]);
  const GOOD = new Set(["ok", "success", "succeeded", "ready", "complete", "completed", "available", "cached"]);
  const UNCONFIGURED = new Set(["unconfigured", "not_configured", "missing_key"]);
  const FAILED = new Set(["failed", "error", "timeout", "unavailable"]);
  const clock = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

  function object(value) { return value && typeof value === "object" && !Array.isArray(value) ? value : {}; }
  function text(value, maximum) { return typeof value === "string" ? value.trim().slice(0, maximum || 200) : ""; }
  function scalar(value, maximum) { return typeof value === "number" && Number.isFinite(value) ? String(value) : text(value, maximum); }
  function stateName(value) { return text(value, 40).toLowerCase(); }
  function boolean(value) { return typeof value === "boolean" ? value : null; }
  function stamp(value) { const time = typeof value === "string" ? Date.parse(value) : NaN; return Number.isFinite(time) ? value : ""; }
  function timestamp(value) { return value ? clock.format(new Date(value)) + " 北京时间" : "时间未提供"; }
  function asn(value) { const match = /^(?:AS)?([0-9]{1,10})$/i.exec(scalar(value, 32)); return match && Number(match[1]) > 0 && Number(match[1]) <= 4294967295 ? "AS" + Number(match[1]) : ""; }
  function statusText(value) {
    if (GOOD.has(value)) return "已获取";
    if (UNCONFIGURED.has(value)) return "未配置";
    if (FAILED.has(value)) return "请求失败";
    if (["unsupported", "not_supported", "needs_node", "requires_node"].includes(value)) return "未接入";
    if (ACTIVE.has(value)) return "检测中";
    return value === "stale" ? "已过期" : "未知";
  }
  function element(tag, className, content) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined) node.textContent = content;
    return node;
  }
  function paragraph(parent, className, content) { const node = element("p", className, content); parent.appendChild(node); return node; }
  function configured(payload, name, keyName) {
    const providers = object(payload.providers), settings = object(payload.settings), publicSettings = object(payload.public_settings);
    for (const value of [providers[name], settings[name], object(settings.providers)[name],
      settings[name + "_configured"], settings[keyName + "_configured"], providers[name + "_configured"],
      settings[name === "spamhaus" ? "spamhaus_dqs_configured" : "proxycheck_configured"],
      publicSettings[name === "spamhaus" ? "spamhaus_dqs_configured" : "proxycheck_configured"]]) {
      if (typeof value === "boolean") return value;
      if (typeof object(value).configured === "boolean") return value.configured;
    }
    return null;
  }
  function normalizeReport(value) {
    const report = object(value), basic = object(report.basic), bgp = object(report.bgp), rdns = object(report.rdns);
    const security = object(report.security), origin = object(report.origin), blacklist = object(report.blacklist);
    const score = typeof security.risk_score === "number" && Number.isFinite(security.risk_score) && security.risk_score >= 0 && security.risk_score <= 100 ? security.risk_score : null;
    return {
      ip: text(report.ip, 64), version: /6/.test(scalar(report.ip_version, 16)) ? "IPv6" : /4/.test(scalar(report.ip_version, 16)) ? "IPv4" : "IP",
      checkedAt: stamp(report.checked_at), lastSuccessAt: stamp(report.last_success_at), status: stateName(report.status), stale: report.stale === true,
      basic: { status: stateName(basic.status), source: text(basic.source, 120), asn: asn(basic.asn), isp: text(basic.isp),
        organization: text(basic.organization), country: text(basic.country, 80), countryCode: text(basic.country_code, 8), region: text(basic.region, 80), city: text(basic.city, 80) },
      bgp: { status: stateName(bgp.status), source: text(bgp.source, 120), prefix: text(bgp.prefix, 80),
        asns: Array.isArray(bgp.asns) ? Array.from(new Set(bgp.asns.slice(0, 16).map(asn).filter(Boolean))) : [] },
      rdns: { status: stateName(rdns.status), hostname: text(rdns.hostname, 253) },
      security: { status: stateName(security.status), source: text(security.source, 120), score: score,
        proxy: boolean(security.proxy), vpn: boolean(security.vpn), hosting: boolean(security.hosting), tor: boolean(security.tor), mobile: boolean(security.mobile) },
      origin: { status: stateName(origin.status), native: boolean(origin.native), source: text(origin.source, 120) },
      blacklist: { status: stateName(blacklist.status), source: text(blacklist.source, 120), checks: Array.isArray(blacklist.checks) ? blacklist.checks.slice(0, 32).map(function (check) {
        check = object(check); return { source: text(check.source, 120) || "未注明来源", status: stateName(check.status), listed: boolean(check.listed) };
      }) : [] }
    };
  }
  function normalizePayload(value, uuid) {
    const payload = object(value), schedule = object(payload.schedule);
    return {
      canRun: payload.can_run === true, canConfigure: payload.can_configure === true,
      schedule: { enabled: boolean(schedule.enabled), interval: typeof schedule.interval_seconds === "number" && schedule.interval_seconds > 0 ? schedule.interval_seconds : null, next: stamp(schedule.next_run_at) },
      providers: { proxycheck: configured(payload, "proxycheck", "proxycheck_api_key"), spamhaus: configured(payload, "spamhaus", "spamhaus_dqs_key") },
      reports: Array.isArray(payload.reports) ? payload.reports.slice(0, 16).map(normalizeReport).filter(function (report) { return report.ip; }) : [],
      jobs: Array.isArray(payload.jobs) ? payload.jobs.slice(0, 128).map(function (job) { job = object(job); return { uuid: text(job.uuid, 128), status: stateName(job.status) }; }).filter(function (job) { return !job.uuid || job.uuid === uuid; }) : []
    };
  }
  function section(title) { const node = element("section", "ys-ipq-section"); node.appendChild(element("h4", "ys-ipq-section-title", title)); return node; }
  function field(parent, title, value) {
    const row = element("div", "ys-ipq-field"); row.appendChild(element("dt", "", title)); row.appendChild(element("dd", "", value || "未知")); parent.appendChild(row);
  }
  function sourceNote(parent, source, status) { paragraph(parent, "ys-ipq-source", "来源：" + (source || "未提供") + " · " + statusText(status)); }
  function securityUsable(report, provider) {
    if (UNCONFIGURED.has(report.security.status) || !report.security.status || report.security.status === "unknown") return false;
    return (GOOD.has(report.security.status) && provider !== false) || Boolean(report.lastSuccessAt);
  }
  function drawRisk(parent, report, provider) {
    const security = report.security, usable = securityUsable(report, provider), score = usable ? security.score : null;
    const risk = section("风险与网络属性");
    if (score !== null) {
      const row = element("div", "ys-ipq-risk-heading");
      row.appendChild(element("span", "", "风险评分")); row.appendChild(element("strong", "ys-ipq-score", String(score) + " / 100")); risk.appendChild(row);
      const meter = element("meter", "ys-ipq-meter " + (score >= 70 ? "ys-ipq-risk-high" : score >= 30 ? "ys-ipq-risk-medium" : "ys-ipq-risk-low"));
      meter.min = 0; meter.max = 100; meter.low = 30; meter.high = 70; meter.optimum = 0; meter.value = score;
      meter.setAttribute("aria-label", "风险评分"); meter.textContent = String(score) + " / 100"; risk.appendChild(meter);
      if (!GOOD.has(security.status) || provider === false) paragraph(risk, "ys-ipq-warning", "上次成功结果，当前来源未就绪。");
    } else {
      paragraph(risk, "ys-ipq-unknown", "风险未知");
      paragraph(risk, "ys-ipq-source", provider === false || UNCONFIGURED.has(security.status) ? "ProxyCheck 未配置，注册获取 Key 后可在下方填写。" : FAILED.has(security.status) ? "风险来源请求失败，未生成风险分数。" : "尚无可用的风险评分，未知不代表零风险。");
    }
    const tags = element("div", "ys-ipq-tags");
    [["vpn", "VPN"], ["proxy", "代理"], ["hosting", "机房"], ["mobile", "移动"], ["tor", "Tor"]].forEach(function (entry) {
      const value = usable ? security[entry[0]] : null;
      tags.appendChild(element("span", "ys-ipq-tag " + (value === true ? "ys-ipq-tag-yes" : value === false ? "ys-ipq-tag-no" : "ys-ipq-tag-unknown"), entry[1] + "：" + (value === null ? "未知" : value ? "是" : "否")));
    });
    risk.appendChild(tags); sourceNote(risk, security.source, security.status); parent.appendChild(risk);
  }
  function drawBlacklist(parent, report, provider) {
    const blacklist = report.blacklist, box = section("黑名单检查"), checks = blacklist.checks;
    const verified = checks.filter(function (check) { return GOOD.has(check.status) && check.listed !== null; });
    if (verified.length) paragraph(box, "ys-ipq-source", "已检测 " + verified.length + " 个来源，命中 " + verified.filter(function (check) { return check.listed; }).length + " 个。");
    else paragraph(box, "ys-ipq-unknown", provider === false || UNCONFIGURED.has(blacklist.status) ? "尚未配置完整黑名单来源" : "尚无有效黑名单结果");
    const list = element("ul", "ys-ipq-blacklist-list");
    checks.forEach(function (check) {
      const row = element("li", "ys-ipq-blacklist-row"), known = GOOD.has(check.status) && check.listed !== null;
      row.appendChild(element("span", "ys-ipq-blacklist-name", check.source));
      row.appendChild(element("span", "ys-ipq-blacklist-state " + (known && check.listed ? "ys-ipq-warning" : ""), known ? check.listed ? "已命中" : "未命中" : statusText(check.status)));
      list.appendChild(row);
    });
    if (checks.length) box.appendChild(list);
    if (provider === false || UNCONFIGURED.has(blacklist.status)) paragraph(box, "ys-ipq-source", "Spamhaus DQS 未配置；未配置的来源不视为未命中。");
    sourceNote(box, blacklist.source || "各名单来源", blacklist.status); parent.appendChild(box);
  }
  function reportCard(report, state) {
    const stale = report.stale || report.status === "stale" || FAILED.has(report.status) || Boolean(state.error);
    const card = element("article", "ys-ipq-report" + (stale ? " ys-ipq-stale" : ""));
    const header = element("div", "ys-ipq-report-header"), address = element("div", "ys-ipq-address");
    address.appendChild(element("span", "ys-ipq-version", report.version)); address.appendChild(element("h3", "ys-ipq-ip", report.ip)); header.appendChild(address);
    header.appendChild(element("span", "ys-ipq-report-status" + (stale ? " ys-ipq-warning" : ""), stale ? "已过期 · 上次结果" : statusText(report.status))); card.appendChild(header);
    paragraph(card, "ys-ipq-source", "最近查询：" + timestamp(report.checkedAt));
    if (stale && report.lastSuccessAt) paragraph(card, "ys-ipq-source", "上次成功：" + timestamp(report.lastSuccessAt));
    const basic = section("基础信息"), fields = element("dl", "ys-ipq-fields");
    field(fields, "ASN", report.basic.asn || report.bgp.asns.join(" / "));
    field(fields, "ISP", report.basic.isp);
    field(fields, "组织", report.basic.organization);
    field(fields, "地区", [report.basic.country || report.basic.countryCode, report.basic.region, report.basic.city].filter(Boolean).join(" · "));
    field(fields, "网段", report.bgp.prefix);
    field(fields, "rDNS", report.rdns.hostname);
    basic.appendChild(fields); sourceNote(basic, report.basic.source, report.basic.status);
    paragraph(basic, "ys-ipq-source", "BGP：" + (report.bgp.source || "来源未提供") + " · " + statusText(report.bgp.status) + "；rDNS：" + statusText(report.rdns.status)); card.appendChild(basic);
    const columns = element("div", "ys-ipq-result-columns"); drawRisk(columns, report, state.data.providers.proxycheck); drawBlacklist(columns, report, state.data.providers.spamhaus); card.appendChild(columns);
    const origin = section("原生 IP / IPPure"), nativeKnown = GOOD.has(report.origin.status) && report.origin.native !== null;
    paragraph(origin, "ys-ipq-native", nativeKnown ? "原生 IP：" + (report.origin.native ? "是" : "否") : "原生 IP：未知");
    paragraph(origin, "ys-ipq-source", nativeKnown ? "原生 IP 判定以所标注来源为准；未接入的数据源不参与判定。" : "原生 IP / IPPure 尚未接入可用来源，需要节点采集或来源支持后再判定。");
    sourceNote(origin, report.origin.source, report.origin.status); card.appendChild(origin); return card;
  }
  function providerLabel(name, value) { return name + "：" + (value === true ? "已配置" : value === false ? "未配置" : "配置状态未知"); }
  function scheduleText(schedule) {
    if (schedule.enabled === false) return "自动检测未启用";
    if (schedule.enabled !== true) return "自动检测日程待获取";
    const interval = schedule.interval === 3600 ? "每小时" : schedule.interval ? schedule.interval < 60 ? "每 " + schedule.interval + " 秒" : "每 " + Math.round(schedule.interval / 60) + " 分钟" : "按服务器日程";
    return "自动检测：" + interval + (schedule.next ? " · 下次 " + timestamp(schedule.next) : "");
  }
  function clearConfig(state) {
    if (!state.config) return;
    state.config.proxy.value = ""; state.config.spamhaus.value = ""; state.config.details.remove(); state.config = null;
  }
  function ensureConfig(state) {
    if (!state.data || !state.data.canConfigure) { clearConfig(state); return; }
    if (!state.config) {
      const details = element("details", "ys-ipq-config"), summary = element("summary", "", "注册后配置（管理员）"); details.appendChild(summary);
      paragraph(details, "ys-ipq-source", "先在 ProxyCheck / Spamhaus 注册获取 Key，之后再填写。暂不配置也可查看无需 Key 的基础信息。");
      const form = element("form", "ys-ipq-config-form");
      const config = { details: details, form: form };
      [["proxy", "ProxyCheck API Key", "proxycheck_api_key"], ["spamhaus", "Spamhaus DQS Key", "spamhaus_dqs_key"]].forEach(function (entry) {
        const label = element("label", "ys-ipq-config-label"); label.appendChild(element("span", "", entry[1]));
        const input = element("input", "ys-ipq-secret"); input.type = "password"; input.name = entry[2]; input.autocomplete = "new-password"; input.maxLength = 4096; input.spellcheck = false;
        input.setAttribute("aria-label", entry[1]); input.placeholder = "注册后填写，留空保留已有配置"; label.appendChild(input); form.appendChild(label); config[entry[0]] = input;
      });
      const button = element("button", "ys-ipq-button", "保存配置"); button.type = "submit"; config.button = button; form.appendChild(button);
      paragraph(form, "ys-ipq-source", "已有 Key 不会回显。仅更新本次填写的字段，提交后清空输入框。");
      form.addEventListener("submit", function (event) { event.preventDefault(); saveConfig(state); }); details.appendChild(form); state.view.config.appendChild(details); state.config = config;
    }
    state.config.button.disabled = state.saving; state.config.proxy.disabled = state.saving; state.config.spamhaus.disabled = state.saving;
  }
  function render(state) {
    if (state.disposed) return;
    const data = state.data, jobs = data ? data.jobs : [], busy = jobs.some(function (job) { return ACTIVE.has(job.status); });
    state.view.run.disabled = state.loading || state.submitting || !data || !data.canRun || busy;
    state.view.run.textContent = state.submitting || busy ? "检测中…" : "立即检测";
    state.view.refresh.disabled = state.loading;
    state.view.schedule.textContent = data ? scheduleText(data.schedule) : "正在读取检测日程…";
    state.view.providers.textContent = data ? providerLabel("ProxyCheck", data.providers.proxycheck) + " · " + providerLabel("Spamhaus DQS", data.providers.spamhaus) : "";
    state.view.message.textContent = state.error || state.message || (busy ? "检测任务已提交，等待采集结果。" : !data ? "正在读取 IP 质量…" : !data.canRun ? "当前为只读查看；管理员登录后可手动检测。" : "");
    state.view.message.className = "ys-ipq-message" + (state.error ? " ys-ipq-warning" : "");
    const reports = data ? data.reports.map(function (report) { return reportCard(report, state); }) : [];
    if (!reports.length) reports.push(element("p", "ys-ipq-empty", data ? "尚无 IP 质量报告。可等待自动检测，或由管理员手动检测。" : state.error ? "暂无可显示的报告；未知不代表零风险。" : "正在加载报告…"));
    state.view.reports.replaceChildren(...reports); ensureConfig(state);
  }
  function cancelTimer(state) { if (state.pollTimer) { window.clearTimeout(state.pollTimer); state.pollTimer = 0; } }
  function arm(state) {
    cancelTimer(state); if (state.disposed) return;
    const active = state.data && state.data.jobs.some(function (job) { return ACTIVE.has(job.status); });
    state.pollTimer = window.setTimeout(function () {
      state.pollTimer = 0;
      if (state.disposed) return;
      if (!state.host.isConnected) { unmount(state.host); return; }
      if (document.hidden) { arm(state); return; }
      load(state);
    }, active ? 3000 : 60000);
  }
  async function request(state, path, options) {
    const controller = new AbortController(), timeout = window.setTimeout(function () { controller.abort(); }, 12000);
    state.requests.set(controller, timeout);
    try {
      const response = await fetch(API + path, Object.assign({ credentials: "same-origin", cache: "no-store", signal: controller.signal }, options));
      let body = null; try { body = await response.json(); } catch (_) { /* The HTTP status remains authoritative. */ }
      return { response: response, body: object(body) };
    } finally { window.clearTimeout(timeout); state.requests.delete(controller); }
  }
  async function load(state) {
    if (state.disposed || state.loading) return;
    cancelTimer(state); state.loading = true; render(state);
    try {
      const result = await request(state, "?uuid=" + encodeURIComponent(state.uuid));
      if (state.disposed) return;
      if (!result.response.ok || result.body.status !== "success") {
        if ([401, 403].includes(result.response.status) && state.data) { state.data.canRun = false; state.data.canConfigure = false; }
        state.error = [401, 403].includes(result.response.status) ? "请先登录面板，再查看 IP 质量。" : "暂时无法刷新 IP 质量，已保留上次结果。";
      } else { state.data = normalizePayload(result.body, state.uuid); state.error = ""; }
    } catch (_) { if (!state.disposed) state.error = "暂时无法连接 IP 质量服务，已保留上次结果。"; }
    finally { state.loading = false; if (!state.disposed) { render(state); arm(state); } }
  }
  async function run(state) {
    if (state.disposed || state.loading || state.submitting || !state.data || !state.data.canRun || state.data.jobs.some(function (job) { return ACTIVE.has(job.status); })) return;
    state.submitting = true; state.message = ""; state.error = ""; render(state);
    try {
      const result = await request(state, "/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ uuid: state.uuid }) });
      if (state.disposed) return;
      if (result.response.ok && result.body.status === "success") state.message = "检测任务已提交。";
      else if ([401, 403].includes(result.response.status)) { state.data.canRun = false; state.error = "管理员登录后才能手动检测。"; }
      else state.error = "暂时无法启动检测，请稍后重试。";
    } catch (_) { if (!state.disposed) state.error = "连接检测服务失败，请稍后重试。"; }
    finally { state.submitting = false; if (!state.disposed) { render(state); if (!state.error) load(state); else arm(state); } }
  }
  async function saveConfig(state) {
    if (state.disposed || state.saving || !state.config || !state.data || !state.data.canConfigure) return;
    const fields = {}, config = state.config;
    if (config.proxy.value.trim()) fields.proxycheck_api_key = config.proxy.value.trim();
    if (config.spamhaus.value.trim()) fields.spamhaus_dqs_key = config.spamhaus.value.trim();
    if (!Object.keys(fields).length) { state.message = "请至少填写一个 Key；留空不会修改已有配置。"; render(state); return; }
    config.proxy.value = ""; config.spamhaus.value = "";
    state.saving = true; state.error = ""; state.message = "正在保存配置…"; render(state);
    try {
      const result = await request(state, "/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(fields) });
      if (state.disposed) return;
      if (result.response.ok && result.body.status === "success") state.message = "配置已保存，Key 不会回显。";
      else if ([401, 403].includes(result.response.status)) { state.data.canConfigure = false; state.error = "管理员权限已失效，请重新登录。"; }
      else state.error = "配置未能保存，请稍后重新填写并重试。";
    } catch (_) { if (!state.disposed) state.error = "暂时无法保存配置，请稍后重新填写。"; }
    finally { state.saving = false; if (!state.disposed) { render(state); if (!state.error) load(state); } }
  }
  function unmount(host) {
    const state = mounts.get(host); if (!state) return;
    state.disposed = true; cancelTimer(state);
    state.requests.forEach(function (timeout, controller) { window.clearTimeout(timeout); controller.abort(); }); state.requests.clear();
    clearConfig(state); state.root.remove(); mounts.delete(host);
  }
  function mount(host, uuid) {
    if (!host || typeof host.appendChild !== "function") throw new TypeError("An IP quality host element is required.");
    unmount(host);
    const root = element("section", "ys-ipq-root"); root.dataset.ysIpQuality = "true"; root.setAttribute("aria-label", "IP 质量");
    const state = { host: host, uuid: text(uuid, 128), root: root, requests: new Map(), pollTimer: 0, disposed: false,
      loading: false, submitting: false, saving: false, data: null, error: "", message: "", config: null, view: {} };
    const header = element("div", "ys-ipq-header"), heading = element("div");
    heading.appendChild(element("h3", "ys-ipq-title", "IP 质量")); paragraph(heading, "ys-ipq-subtitle", "基础信息、风险来源与黑名单记录"); header.appendChild(heading);
    const actions = element("div", "ys-ipq-actions"), runButton = element("button", "ys-ipq-button", "立即检测"), refresh = element("button", "ys-ipq-button ys-ipq-button-secondary", "刷新结果");
    runButton.type = "button"; refresh.type = "button"; runButton.addEventListener("click", function () { run(state); }); refresh.addEventListener("click", function () { load(state); });
    actions.appendChild(runButton); actions.appendChild(refresh); header.appendChild(actions); root.appendChild(header);
    state.view.run = runButton; state.view.refresh = refresh; state.view.schedule = paragraph(root, "ys-ipq-schedule", ""); state.view.providers = paragraph(root, "ys-ipq-providers", "");
    state.view.message = paragraph(root, "ys-ipq-message", ""); state.view.message.setAttribute("role", "status"); state.view.message.setAttribute("aria-live", "polite");
    state.view.reports = element("div", "ys-ipq-reports"); root.appendChild(state.view.reports); state.view.config = element("div", "ys-ipq-config-host"); root.appendChild(state.view.config);
    host.appendChild(root); mounts.set(host, state);
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/.test(state.uuid)) { state.error = "节点标识不可用。"; render(state); }
    else load(state);
    return function () { if (mounts.get(host) === state) unmount(host); };
  }
  window.YunShaoIPQuality = Object.freeze({ mount: mount, unmount: unmount });
})();
