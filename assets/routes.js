/* YunShao route display and controls. Uses the current same-origin session only. */
(function () {
  "use strict";
  if (window.YunShaoRoutes) return;
  const BACKBONES = Object.freeze({
    AS58807: ["中国移动", "CMIN2 / CMI2", "mobile"], AS58453: ["中国移动", "CMI", "mobile"],
    AS4809: ["中国电信", "CN2（GT / GIA）", "telecom"], AS36678: ["中国电信", "CTGNet / CTG", "telecom"],
    AS4134: ["中国电信", "163", "telecom"], AS9929: ["中国联通", "CUII / 9929", "unicom"],
    AS10099: ["中国联通", "CUG", "unicom"], AS4837: ["中国联通", "4837", "unicom"]
  });
  const NETWORKS = Object.freeze({ AS2914: "NTT", AS3356: "Level3 / Lumen", AS174: "Cogent", AS1299: "Arelion",
    AS3257: "GTT", AS3491: "PCCW", AS6453: "Tata", AS6939: "Hurricane Electric",
    AS4847: "中国电信北京", AS4808: "北京联通", AS9808: "中国移动骨干网" });
  const DIRECTIONS = Object.freeze([
    { key: "forward", title: "去程", caption: "国内测点 → VPS", marker: "yunshao-forward-v1" },
    { key: "returnRoute", title: "回程", caption: "VPS → 国内目标", marker: "yunshao-route-v1" }
  ]);
  const ROOT_SELECTOR = "[data-ys-route-root]", OWN_SELECTOR = ROOT_SELECTOR + ", [data-ys-route-toolbar]";
  const MAX_REMARK = 256 * 1024, ACTIVE = new Set(["queued", "running"]);
  const state = { nodes: new Map(), jobs: [], fetchedAt: 0, fetching: false, timer: 0, path: location.pathname,
    statusFetching: false, statusAt: 0, pollTimer: 0, pollUntil: 0, pollExpired: false,
    submitting: new Set(), messages: new Map(), canRun: null, statusUnavailable: false, schedule: null };
  const dateFormat = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

  function text(value, max) { return typeof value === "string" ? value.trim().slice(0, max) : ""; }
  function asn(value) {
    if (typeof value !== "string") return null;
    const match = /^(?:AS)?([0-9]{1,10})$/i.exec(value.trim());
    if (!match) return null;
    const number = Number(match[1]);
    return number > 0 && number <= 4294967295 ? "AS" + number : null;
  }
  function adjacent(values) { return values.filter(function (value, index) { return index === 0 || value !== values[index - 1]; }); }
  function publicAddress(value) {
    if (value.includes(":")) return /^[23][0-9a-f]{0,3}:/i.test(value);
    const parts = value.split(".");
    if (parts.length !== 4 || parts.some(function (part) { return !/^\d{1,3}$/.test(part) || Number(part) > 255; })) return false;
    const a = Number(parts[0]), b = Number(parts[1]), c = Number(parts[2]);
    return !(a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b <= 127) ||
      (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && (b === 168 || (b === 0 && (c === 0 || c === 2)))) ||
      (a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) || (a === 203 && b === 0 && c === 113));
  }
  function parseHop(hop) {
    if (!hop || typeof hop !== "object" || !Number.isInteger(hop.ttl) || hop.ttl < 1 || hop.ttl > 255) return null;
    const ip = text(hop.ip, 64);
    return { ttl: hop.ttl, ip: ip, asn: hop.success === true && publicAddress(ip) ? asn(hop.asn) : null, organization: text(hop.organization, 160),
      location: text(hop.location, 160), hostname: text(hop.hostname, 253), success: hop.success === true,
      rtt: typeof hop.rtt_ms === "number" && Number.isFinite(hop.rtt_ms) && hop.rtt_ms >= 0 && hop.rtt_ms <= 600000 ? hop.rtt_ms : null };
  }
  function parseMeasurement(remark, marker) {
    const opening = "[" + marker + "]", closing = "[/" + marker + "]", start = remark.indexOf(opening);
    if (start < 0) return null;
    const end = remark.indexOf(closing, start + opening.length);
    if (end < 0) return null;
    try {
      const wire = JSON.parse(remark.slice(start + opening.length, end));
      if (!wire || wire.schema !== 1 || typeof wire.checked_at !== "string" || !Number.isFinite(Date.parse(wire.checked_at)) || !Array.isArray(wire.paths)) return null;
      const seen = new Set(), paths = [];
      wire.paths.slice(0, 3).forEach(function (path) {
        if (!path || typeof path !== "object" || typeof path.reached_target !== "boolean") return;
        const carrier = text(path.carrier, 32), target = text(path.target, 128);
        if (!carrier || !target || seen.has(carrier + "|" + target)) return;
        seen.add(carrier + "|" + target);
        const hops = Array.isArray(path.hops) ? path.hops.slice(0, 512).map(parseHop).filter(Boolean) : [];
        // Keep loops and distinct responders; collapse only neighbouring identical ASN annotations.
        const evidence = adjacent(hops.length ? hops.map(function (hop) { return hop.asn; }).filter(Boolean) :
          (Array.isArray(path.evidence) ? path.evidence.slice(0, 512).map(asn).filter(Boolean) : []));
        paths.push({ carrier: carrier, target: target, evidence: evidence, hops: hops, source: text(path.source, 256),
          reached: path.reached_target, error: text(path.error, 512) });
      });
      if (!paths.length) return null;
      return { checkedAt: Date.parse(wire.checked_at), ipVersion: /^(4|ipv4)$/i.test(wire.ip_version) ? "IPv4" :
        /^(6|ipv6)$/i.test(wire.ip_version) ? "IPv6" : "协议未提供", paths: paths };
    } catch (_) { return null; }
  }
  function parseRemark(remark) {
    if (typeof remark !== "string" || remark.length > MAX_REMARK) return { forward: null, returnRoute: null };
    return { forward: parseMeasurement(remark, DIRECTIONS[0].marker), returnRoute: parseMeasurement(remark, DIRECTIONS[1].marker) };
  }
  function element(tag, className, content) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined) node.textContent = content;
    return node;
  }
  function paragraph(parent, className, content) { parent.appendChild(element("p", className, content)); }
  function networkName(number, path) {
    if (Object.hasOwn(BACKBONES, number)) return BACKBONES[number][1];
    if (Object.hasOwn(NETWORKS, number)) return NETWORKS[number];
    const hop = path.hops.find(function (candidate) { return candidate.asn === number && candidate.organization; });
    return hop ? hop.organization : number;
  }
  function hopDetails(path, key) {
    const details = element("details", "ys-route-hops");
    details.dataset.ysRouteExpansion = key;
    details.appendChild(element("summary", "", "查看逐跳路由" + (path.hops.length ? " · " + path.hops.length + " 条响应记录" : "")));
    if (!path.hops.length) { paragraph(details, "ys-route-empty", "这份记录未包含逐跳详情，可重新检测获取。"); return details; }
    const scroll = element("div", "ys-route-table-scroll");
    scroll.tabIndex = 0; scroll.setAttribute("aria-label", "逐跳路由，可横向滚动");
    const table = element("table", "ys-route-table"), head = element("thead"), titles = element("tr");
    ["跳数", "IP / 主机名", "ASN / 网络", "地区", "延迟"].forEach(function (title) {
      const th = element("th", "", title); th.scope = "col"; titles.appendChild(th);
    });
    head.appendChild(titles); table.appendChild(head);
    const body = element("tbody");
    path.hops.forEach(function (hop) {
      const row = element("tr", hop.success ? "" : "ys-route-hop-timeout");
      row.appendChild(element("td", "ys-route-hop-ttl", String(hop.ttl)));
      const address = element("td");
      paragraph(address, "ys-route-hop-ip", hop.ip || "*");
      if (hop.hostname) paragraph(address, "ys-route-hop-host", hop.hostname);
      row.appendChild(address);
      const identity = element("td");
      paragraph(identity, "ys-route-hop-asn", hop.asn || "—");
      if (hop.organization || hop.asn) paragraph(identity, "ys-route-hop-owner", hop.organization || networkName(hop.asn, path));
      row.appendChild(identity);
      row.appendChild(element("td", "ys-route-hop-location", hop.location || "—"));
      row.appendChild(element("td", "ys-route-hop-rtt", hop.rtt !== null ? hop.rtt.toFixed(2) + " ms" : hop.success ? "—" : "未响应"));
      body.appendChild(row);
    });
    table.appendChild(body); scroll.appendChild(table); details.appendChild(scroll);
    paragraph(details, "ys-route-note", "中间跳不响应不等于线路中断，请结合终点到达情况判断。");
    return details;
  }
  function directionPanel(direction, report, detailed) {
    const panel = element("section", "ys-route-direction ys-route-" + direction.key);
    panel.setAttribute("aria-label", direction.title + "线路");
    const heading = element("div", "ys-route-heading");
    heading.appendChild(element("strong", "ys-route-title", direction.title));
    heading.appendChild(element("span", "ys-route-caption", direction.caption)); panel.appendChild(heading);
    if (!report) { paragraph(panel, "ys-route-empty", direction.title + "未检测"); return panel; }
    const stale = Date.now() - report.checkedAt > 48 * 60 * 60 * 1000;
    if (stale) panel.classList.add("ys-route-stale");
    paragraph(panel, "ys-route-meta", report.ipVersion + " · " + dateFormat.format(new Date(report.checkedAt)) + " 北京时间");
    if (stale) paragraph(panel, "ys-route-warning", "超过 48 小时 · 待重测，下方为上次结果");
    report.paths.forEach(function (path, index) {
      const group = element("div", "ys-route-path");
      paragraph(group, "ys-route-carrier", path.carrier + (direction.key === "forward" ? "测点" : "目标"));
      paragraph(group, "ys-route-summary", path.evidence.length ? path.evidence.map(function (number) { return networkName(number, path); }).join(" → ") : "尚无可用 ASN，无法判断线路");
      if (path.evidence.length) paragraph(group, "ys-route-evidence", path.evidence.join(" → "));
      const backbones = Array.from(new Set(path.evidence.filter(function (number) { return Object.hasOwn(BACKBONES, number); })));
      if (backbones.length) {
        const chips = element("div", "ys-route-backbones");
        backbones.forEach(function (number) {
          const backbone = BACKBONES[number];
          chips.appendChild(element("span", "ys-route-chip ys-route-" + backbone[2], number + " · " + backbone[1]));
        });
        group.appendChild(chips);
      }
      if (direction.key === "forward" || detailed || path.source) paragraph(group, "ys-route-meta", "来源：" + (path.source || (direction.key === "forward" ? "测点未提供" : "VPS 本机")));
      paragraph(group, "ys-route-target", "目标：" + path.target);
      paragraph(group, path.reached ? "ys-route-reached" : "ys-route-warning", path.reached ? "已到达目标" : "未确认到达目标 · 已显示可见路径");
      if (path.error) paragraph(group, "ys-route-error", path.error);
      group.appendChild(hopDetails(path, direction.key + "-" + index)); panel.appendChild(group);
    });
    return panel;
  }
  function scopeJobs(uuid) {
    const latest = new Map();
    state.jobs.filter(function (job) { return !uuid || job.uuid === uuid; }).forEach(function (job) {
      const key = job.uuid + "/" + job.direction, previous = latest.get(key);
      // The server sends newest first; timestamps have second precision, so retain that order on ties.
      if (!previous || Date.parse(job.created_at) > Date.parse(previous.created_at)) latest.set(key, job);
    });
    return Array.from(latest.values());
  }
  function isBusy(uuid) { return state.submitting.has("all") || state.submitting.has(uuid || "all") || scopeJobs(uuid).some(function (job) { return ACTIVE.has(job.status); }); }
  function taskMessage(uuid) {
    const message = state.messages.get(uuid || "all");
    if (message) return message;
    const jobs = scopeJobs(uuid), active = jobs.filter(function (job) { return ACTIVE.has(job.status); });
    if (active.length) {
      if (state.pollExpired) return "任务仍在后台执行，可稍后点刷新查看结果。";
      const running = active.filter(function (job) { return job.status === "running"; }).length;
      return running ? "正在检测线路…" + (active.length > 1 ? "（" + running + " 项进行中，" + (active.length - running) + " 项等待）" : "") : "已加入检测队列，等待测点领取…";
    }
    const recent = jobs.filter(function (job) { const time = Date.parse(job.finished_at || ""); return Number.isFinite(time) && Date.now() - time < 600000; });
    const failed = recent.find(function (job) { return job.status === "failed"; });
    if (failed) return "检测未完成" + (failed.error ? "：" + failed.error : "，请稍后重试");
    return recent.some(function (job) { return job.status === "succeeded"; }) ? "检测已完成，已更新线路结果。" : "";
  }
  function controls(uuid, detailed, toolbar) {
    const box = element("div", "ys-route-controls"), actions = element("div", "ys-route-actions");
    const button = element("button", "ys-route-button", isBusy(uuid) ? "检测中…" : uuid ? "立即检测" : "检测全部线路");
    button.type = "button"; button.disabled = isBusy(uuid) || state.canRun === false || state.statusUnavailable;
    if (state.canRun === false) button.title = "请先登录面板管理员账号";
    if (state.statusUnavailable) button.title = "线路检测服务暂不可用";
    button.addEventListener("click", function (event) { event.preventDefault(); event.stopPropagation(); requestRun(uuid); }); actions.appendChild(button);
    const refreshButton = element("button", "ys-route-button ys-route-button-secondary", "刷新结果");
    refreshButton.type = "button";
    refreshButton.addEventListener("click", function (event) { event.preventDefault(); event.stopPropagation(); refresh(true); refreshStatus(true); });
    actions.appendChild(refreshButton); box.appendChild(actions);
    paragraph(box, "ys-route-schedule", "自动检测：每天北京时间 08:00");
    if ((detailed || toolbar) && state.schedule && Number.isFinite(Date.parse(state.schedule.next_run_at || ""))) paragraph(box, "ys-route-meta", "下次：" + dateFormat.format(new Date(state.schedule.next_run_at)) + " 北京时间");
    const message = taskMessage(uuid);
    if (message) { const status = element("p", "ys-route-task-state", message); status.setAttribute("role", "status"); box.appendChild(status); }
    if (state.canRun === false && (detailed || toolbar)) paragraph(box, "ys-route-meta", "登录面板管理员账号后可手动检测。");
    if (state.statusUnavailable && (detailed || toolbar)) paragraph(box, "ys-route-warning", "暂时无法连接线路检测服务，仍显示上次结果。");
    return box;
  }
  function component(uuid, report, detailed) {
    const root = element("div", "ys-route-root" + (detailed ? " ys-route-detail" : " ys-route-compact"));
    root.dataset.ysRouteRoot = uuid; root.dataset.ysRouteMode = detailed ? "detail" : "card";
    // Theme cards may navigate on click; route controls and expandable tables stay interactive.
    root.addEventListener("click", function (event) { event.stopPropagation(); });
    if (detailed) root.appendChild(element("h2", "ys-route-section-title", "线路检测"));
    root.appendChild(controls(uuid, detailed, false));
    const directions = element("div", "ys-route-directions");
    DIRECTIONS.forEach(function (direction) { directions.appendChild(directionPanel(direction, report[direction.key], detailed)); }); root.appendChild(directions);
    if (detailed) {
      paragraph(root, "ys-route-note", "按实际观察到的路径显示。AS4809 表示 CN2，单凭 ASN 无法区分 GT 与 GIA。");
      paragraph(root, "ys-route-note", "去程仅代表所标注的国内测点，回程仅代表所列国内目标。线路可能随时间、目的地和协议变化。");
    }
    return root;
  }
  function instanceID(href) {
    try { const url = new URL(href, location.href); if (url.origin !== location.origin) return null;
      const match = /^\/instance\/([^/]+)\/?$/.exec(url.pathname); return match ? decodeURIComponent(match[1]) : null;
    } catch (_) { return null; }
  }
  function cardHost(anchor, uuid) {
    const card = document.getElementById(uuid);
    if (card && card.classList.contains("km-node-card") && card.contains(anchor) && card.firstElementChild) return { host: card.firstElementChild, placement: "after-header" };
    const explicit = document.getElementById(uuid) || document.querySelector('[data-uuid="' + CSS.escape(uuid) + '"]');
    if (explicit && explicit.contains(anchor) && explicit !== document.body) return { host: explicit, placement: "append" };
    const semantic = anchor.closest("article, [data-slot='card'], [data-card], .server-card, .node-card");
    if (semantic && semantic !== document.body) return { host: semantic, placement: "append" };
    return { host: anchor, placement: "after" };
  }
  function installAt(host, uuid, detailed, placement) {
    const node = state.nodes.get(uuid); if (!node) return;
    const report = parseRemark(node.remark), signature = JSON.stringify(report) + "|" + detailed + "|" + Math.floor(Date.now() / 60000) + "|" +
      JSON.stringify([scopeJobs(uuid), state.canRun, state.statusUnavailable, isBusy(uuid), taskMessage(uuid), state.schedule, state.pollExpired]);
    const existing = Array.from(document.querySelectorAll(ROOT_SELECTOR)).find(function (root) { return root.dataset.ysRouteRoot === uuid && root.dataset.ysRouteMode === (detailed ? "detail" : "card"); });
    if (existing && existing.dataset.ysRouteSignature === signature && existing.isConnected) return;
    const expanded = existing ? Array.from(existing.querySelectorAll("details[open]")).map(function (details) { return details.dataset.ysRouteExpansion; }) : [];
    const root = component(uuid, report, detailed); root.dataset.ysRouteSignature = signature;
    root.querySelectorAll("details").forEach(function (details) { details.open = expanded.includes(details.dataset.ysRouteExpansion); });
    if (existing) existing.replaceWith(root);
    else if (placement === "after") host.insertAdjacentElement("afterend", root);
    else if (placement === "after-header") host.insertBefore(root, host.children[1] || null);
    else host.appendChild(root);
  }
  function installToolbar(firstMount) {
    const toolbar = document.querySelector("[data-ys-route-toolbar]");
    if (!firstMount) { if (toolbar) toolbar.remove(); return; }
    const signature = JSON.stringify([state.jobs, state.canRun, state.statusUnavailable, isBusy(null), taskMessage(null), state.schedule, state.pollExpired]);
    if (toolbar && toolbar.dataset.signature === signature) return;
    const next = element("section", "ys-route-root ys-route-toolbar"); next.dataset.ysRouteToolbar = "true"; next.dataset.signature = signature;
    next.setAttribute("aria-label", "线路检测管理"); next.appendChild(element("strong", "ys-route-section-title", "线路检测")); next.appendChild(controls(null, false, true));
    if (toolbar) toolbar.replaceWith(next); else firstMount.insertAdjacentElement("beforebegin", next);
  }
  function render() {
    state.timer = 0;
    if (location.pathname !== state.path) { state.path = location.pathname; document.querySelectorAll(OWN_SELECTOR).forEach(function (root) { root.remove(); }); }
    const detail = instanceID(location.href);
    document.querySelectorAll(ROOT_SELECTOR).forEach(function (root) { if (!state.nodes.has(root.dataset.ysRouteRoot) || (detail ? root.dataset.ysRouteMode !== "detail" || root.dataset.ysRouteRoot !== detail : root.dataset.ysRouteMode !== "card")) root.remove(); });
    if (detail) {
      installToolbar(null); const header = document.querySelector(".km-instance-header");
      if (header) installAt(header, detail, true, "append");
      else { const heading = document.querySelector("main h1, h1"); if (heading && !heading.closest(OWN_SELECTOR)) installAt(heading, detail, true, "after"); }
      return;
    }
    const installed = new Set(); let firstMount = null;
    document.querySelectorAll("a[href*='/instance/']").forEach(function (anchor) {
      const uuid = instanceID(anchor.href); if (!uuid || installed.has(uuid) || anchor.closest(OWN_SELECTOR) || !state.nodes.has(uuid)) return;
      installed.add(uuid); const mount = cardHost(anchor, uuid);
      if (!firstMount) firstMount = document.getElementById(uuid) || anchor.closest("article, [data-slot='card'], [data-card], .server-card, .node-card") || anchor;
      installAt(mount.host, uuid, false, mount.placement);
    });
    const nodeList = firstMount && firstMount.closest(".km-node-list");
    if (nodeList) firstMount = nodeList;
    else if (firstMount && firstMount.parentElement && !firstMount.parentElement.matches("body, main") &&
        (firstMount.classList.contains("km-node-card") || firstMount.parentElement.children.length > 1)) firstMount = firstMount.parentElement;
    installToolbar(firstMount);
  }
  function schedule() { if (!state.timer) state.timer = window.setTimeout(render, 100); }
  function ownMutation(record) {
    if (record.target instanceof Element && record.target.closest(OWN_SELECTOR)) return true;
    const changed = Array.from(record.addedNodes).concat(Array.from(record.removedNodes));
    return changed.length > 0 && changed.every(function (node) { return node instanceof Element && (node.matches(OWN_SELECTOR) || !!node.closest(OWN_SELECTOR)); });
  }
  async function requestJSON(url, options) {
    const controller = new AbortController(), timeout = window.setTimeout(function () { controller.abort(); }, 12000);
    try { const response = await fetch(url, Object.assign({ credentials: "same-origin", cache: "no-store", signal: controller.signal }, options));
      let body = null; try { body = await response.json(); } catch (_) { /* Status code remains authoritative. */ }
      return { response: response, body: body };
    } finally { window.clearTimeout(timeout); }
  }
  async function refresh(force) {
    if (state.fetching || (!force && Date.now() - state.fetchedAt < 55000)) return;
    state.fetching = true; state.fetchedAt = Date.now();
    try {
      const result = await requestJSON("/api/rpc2", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ jsonrpc: "2.0", id: "yunshao-route-display", method: "common:getNodes", params: {} }) });
      const envelope = result.body;
      if (!result.response.ok || !envelope || envelope.error || !envelope.result || typeof envelope.result !== "object" || Array.isArray(envelope.result)) return;
      const next = new Map(); Object.entries(envelope.result).forEach(function (entry) { const uuid = entry[0], node = entry[1]; if (node && typeof node === "object" && uuid.length <= 128) next.set(uuid, { remark: text(node.public_remark, MAX_REMARK) }); });
      // Retain only public route metadata, never unrelated agent fields from the RPC response.
      state.nodes = next; schedule();
    } catch (_) { /* An unreachable panel must not disturb the theme. */ }
    finally { state.fetching = false; }
  }
  function normalizeJobs(jobs) {
    if (!Array.isArray(jobs)) return [];
    return jobs.slice(0, 2000).filter(function (job) { return job && typeof job.id === "string" && typeof job.uuid === "string" && ["forward", "return"].includes(job.direction) && ["queued", "running", "succeeded", "failed"].includes(job.status); }).map(function (job) {
      return { id: text(job.id, 128), uuid: text(job.uuid, 128), direction: job.direction, status: job.status, created_at: text(job.created_at, 64), started_at: text(job.started_at, 64), finished_at: text(job.finished_at, 64), error: text(job.error, 512) };
    });
  }
  function arrangePoll() {
    if (state.pollTimer) return;
    if (!state.jobs.some(function (job) { return ACTIVE.has(job.status); })) { state.pollUntil = 0; state.pollExpired = false; return; }
    if (!state.pollUntil) state.pollUntil = Date.now() + 900000;
    if (Date.now() >= state.pollUntil) { state.pollExpired = true; schedule(); return; }
    state.pollTimer = window.setTimeout(function () { state.pollTimer = 0; if (document.hidden) { arrangePoll(); return; } refreshStatus(true); }, 3000);
  }
  async function refreshStatus(force) {
    if (state.statusFetching || (!force && Date.now() - state.statusAt < 55000)) return;
    state.statusFetching = true; state.statusAt = Date.now();
    try {
      const detail = instanceID(location.href), result = await requestJSON("/api/yunshao/routes/status" + (detail ? "?uuid=" + encodeURIComponent(detail) : "")), body = result.body;
      if (!result.response.ok || !body || !Array.isArray(body.jobs)) { state.statusUnavailable = true; if (result.response.status === 401 || result.response.status === 403) state.canRun = false; return; }
      state.statusUnavailable = false; if (typeof body.can_run === "boolean") state.canRun = body.can_run;
      const previous = new Map(state.jobs.map(function (job) { return [job.id, job.status]; }));
      state.jobs = normalizeJobs(body.jobs); state.schedule = body.schedule && typeof body.schedule === "object" ? { next_run_at: text(body.schedule.next_run_at, 64) } : null;
      if (state.jobs.some(function (job) { return !ACTIVE.has(job.status) && ACTIVE.has(previous.get(job.id)); })) { state.messages.clear(); refresh(true); }
    } catch (_) { state.statusUnavailable = true; }
    finally { state.statusFetching = false; schedule(); arrangePoll(); }
  }
  async function requestRun(uuid) {
    const scope = uuid || "all"; if (isBusy(uuid)) return;
    state.submitting.add(scope); state.messages.delete(scope); schedule();
    try {
      const result = await requestJSON("/api/yunshao/routes/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(uuid ? { uuid: uuid, direction: "both" } : { all: true, direction: "both" }) });
      if (result.response.status === 401 || result.response.status === 403) { state.canRun = false; state.messages.set(scope, "请先登录面板管理员账号，再手动检测。"); }
      else if (!result.response.ok || !result.body || result.body.status !== "success") { state.messages.set(scope, result.response.status === 409 ? "已有检测任务，请刷新查看进度。" : "暂时无法启动检测，请稍后重试。"); }
      else {
        const jobs = normalizeJobs(result.body.jobs), updated = new Map(jobs.map(function (job) { return [job.id, job]; }));
        // A newly returned task takes precedence over old tasks created during the same second.
        state.jobs.forEach(function (job) { if (!updated.has(job.id)) updated.set(job.id, job); }); state.jobs = Array.from(updated.values()); state.canRun = true; state.statusUnavailable = false;
        state.pollExpired = false; state.pollUntil = Date.now() + 900000;
        if (!jobs.length) state.messages.set(scope, "检测任务已提交，正在获取进度…");
        refreshStatus(true);
      }
    } catch (_) { state.messages.set(scope, "连接检测服务失败，请检查网络后重试。"); }
    finally { state.submitting.delete(scope); schedule(); arrangePoll(); }
  }
  function start() {
    new MutationObserver(function (records) { if (records.some(function (record) { return !ownMutation(record); })) schedule(); }).observe(document.body, { childList: true, subtree: true });
    window.addEventListener("popstate", function () { schedule(); refreshStatus(true); });
    document.addEventListener("visibilitychange", function () { if (!document.hidden) { schedule(); refresh(false); refreshStatus(false); } });
    window.setInterval(function () { if (!document.hidden) { schedule(); refresh(false); refreshStatus(false); } }, 60000);
    refresh(true); refreshStatus(true); schedule();
  }
  window.YunShaoRoutes = Object.freeze({ refresh: function () { refresh(true); refreshStatus(true); }, render: schedule, parseRemark: parseRemark });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true }); else start();
})();
