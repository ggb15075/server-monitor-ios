/* YunShao route display and controls. Uses the current same-origin session only. */
(function () {
  "use strict";
  if (window.YunShaoRoutes) return;
  const BACKBONES = Object.freeze({
    AS58807: ["中国移动", "CMIN2 / CMI2", "mobile"], AS58453: ["中国移动", "CMI", "mobile"],
    AS4809: ["中国电信", "CN2", "telecom"], AS36678: ["中国电信", "CTGNet / CTG", "telecom"],
    AS4134: ["中国电信", "163", "telecom"], AS9929: ["中国联通", "CUII / 9929", "unicom"],
    AS10099: ["中国联通", "CUG", "unicom"], AS4837: ["中国联通", "4837", "unicom"]
  });
  const NETWORKS = Object.freeze({ AS2914: "NTT", AS3356: "Level3 / Lumen", AS174: "Cogent", AS1299: "Arelion",
    AS3257: "GTT", AS3491: "PCCW", AS6453: "Tata", AS6939: "Hurricane Electric",
    AS4847: "中国电信北京", AS4808: "北京联通", AS9808: "中国移动骨干网" });
  const DIRECTIONS = Object.freeze([
    { key: "forward", title: "去程", caption: "所列国内测点 → VPS", marker: "yunshao-forward-v1" },
    { key: "returnRoute", title: "回程", caption: "VPS 本机 → 国内目标", marker: "yunshao-route-v1" }
  ]);
  const ROOT_SELECTOR = "[data-ys-route-root]", OWN_SELECTOR = ROOT_SELECTOR + ", [data-ys-route-toolbar], [data-ys-route-modal]";
  const MAX_REMARK = 256 * 1024, ACTIVE = new Set(["queued", "running"]);
  const state = { nodes: new Map(), jobs: [], fetchedAt: 0, fetching: false, timer: 0, path: location.pathname,
    statusFetching: false, statusAt: 0, pollTimer: 0, pollUntil: 0, pollExpired: false,
    submitting: new Set(), messages: new Map(), canRun: null, statusUnavailable: false, schedule: null,
    workers: null, nodequalityAvailable: false, modal: null, quality: new Map(), qualityConfigured: false, qualityCanRun: null,
    qualitySchedule: null, qualityAt: 0, qualityFetching: false, qualityUnavailable: false,
    qualitySubmitting: new Set(), qualityMessages: new Map(), qualityPoll: 0, qualityPollUntil: 0, qualitySaving: false };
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
      const detailed = wire.probe_mode === "detailed";
      wire.paths.slice(0, detailed ? 4 : 3).forEach(function (path) {
        if (!path || typeof path !== "object" || typeof path.reached_target !== "boolean") return;
        const carrier = text(path.carrier, 32), target = text(path.target, 128);
        if (!carrier || !target || seen.has(carrier + "|" + target)) return;
        seen.add(carrier + "|" + target);
        const hops = Array.isArray(path.hops) ? path.hops.slice(0, 512).map(parseHop).filter(Boolean) : [];
        // Keep loops and distinct responders; collapse only neighbouring identical ASN annotations.
        const evidence = adjacent(hops.length ? hops.map(function (hop) { return hop.asn; }).filter(Boolean) :
          (Array.isArray(path.evidence) ? path.evidence.slice(0, 512).map(asn).filter(Boolean) : []));
        const observedCN2 = evidence.includes("AS4809"), annotatedCN2 = !observedCN2 && hops.some(function (hop) {
          return hop.success && !hop.asn && publicAddress(hop.ip) && /(^|[^A-Za-z0-9])CN2(?=$|[^A-Za-z0-9])/i.test(hop.organization);
        }), inferredCN2 = !observedCN2 && !annotatedCN2 && hops.some(function (hop) {
          return hop.success && !hop.asn && publicAddress(hop.ip) && hop.ip.startsWith("59.43.");
        });
        const cn2Evidence = observedCN2 ? "observed_asn" : annotatedCN2 ? "provider_annotation" : inferredCN2 ? "address_inferred" : "none";
        paths.push({ carrier: carrier, target: target, evidence: evidence, hops: hops, source: text(path.source, 256),
          reached: path.reached_target, error: text(path.error, 512), targetCity: text(path.target_city, 32),
          targetHostname: text(path.target_hostname, 128), targetIP: text(path.target_ip, 64),
          cn2Evidence: cn2Evidence, cn2Classification: observedCN2 ? "observed" : annotatedCN2 ? "annotated" : inferredCN2 ? "inferred" : "none" });
      });
      if (!paths.length) return null;
      return { checkedAt: Date.parse(wire.checked_at), ipVersion: /^(4|ipv4)$/i.test(wire.ip_version) ? "IPv4" :
        /^(6|ipv6)$/i.test(wire.ip_version) ? "IPv6" : "协议未提供", paths: paths,
        probeMode: text(wire.probe_mode, 32), protocol: text(wire.protocol, 16), queries: Number.isInteger(wire.queries) ? wire.queries : null,
        packetSize: Number.isInteger(wire.packet_size) ? wire.packet_size : null };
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
    if (report.probeMode === "detailed") paragraph(panel, "ys-route-meta", "详细回程 · " + (report.protocol || "TCP") + " · " +
      (report.queries || 8) + " 次/跳 · " + (report.packetSize || 1400) + " 字节");
    if (stale) paragraph(panel, "ys-route-warning", "超过 48 小时 · 待重测，下方为上次结果");
    report.paths.forEach(function (path, index) {
      const group = element("div", "ys-route-path");
      paragraph(group, "ys-route-carrier", (path.targetCity ? path.targetCity + " · " : "") + path.carrier + (direction.key === "forward" ? "测点" : "目标"));
      paragraph(group, "ys-route-summary", pathSummary(path));
      if (path.evidence.length) paragraph(group, "ys-route-evidence", path.evidence.join(" → "));
      if (path.cn2Evidence === "observed_asn") paragraph(group, "ys-route-evidence", "实测观察到 CN2（AS4809）");
      else if (path.cn2Evidence === "provider_annotation") paragraph(group, "ys-route-warning", "CN2 数据源标注：响应跳的网络机构包含 CN2，ASN 未返回；未作为 AS4809 实测。");
      else if (path.cn2Evidence === "address_inferred") paragraph(group, "ys-route-warning", "CN2 地址段推断（59.43.*），待 ASN 确认");
      const backbones = Array.from(new Set(path.evidence.filter(function (number) { return Object.hasOwn(BACKBONES, number); })));
      if (backbones.length) {
        const chips = element("div", "ys-route-backbones");
        backbones.forEach(function (number) {
          const backbone = BACKBONES[number];
          chips.appendChild(element("span", "ys-route-chip ys-route-" + backbone[2], number + " · " + backbone[1]));
        });
        group.appendChild(chips);
      }
      paragraph(group, "ys-route-meta", "执行位置：" + (path.source || (direction.key === "forward" ? "测点未提供" : "VPS 本机")));
      paragraph(group, "ys-route-target", "目标：" + (path.targetCity ? path.targetCity + " · " : "") + (path.targetHostname || path.target) +
        (path.targetIP ? "（" + path.targetIP + "）" : ""));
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
  function safeReportURL(value, data) {
    if (typeof value !== "string" || value.length < 20 || value.length > 256) return null;
    try {
      const url = new URL(value, location.origin);
      if (url.origin !== location.origin || url.username || url.password || url.search || url.hash) return null;
      const path = data ? /^\/api\/yunshao\/routes\/reports\/[A-Za-z0-9_-]{24,80}\/data$/ : /^\/api\/yunshao\/routes\/reports\/[A-Za-z0-9_-]{24,80}$/;
      if (!path.test(url.pathname)) return null;
      return url.pathname;
    } catch (_) { return null; }
  }
  function safeOfficialReportURL(value) {
    return typeof value === "string" && !/\s/.test(value) && /^https:\/\/nodequality\.com\/r\/[A-Za-z0-9]{32}$/.test(value) ? value : null;
  }
  function reportLinks(uuid) {
    if (!uuid) return null;
    const job = state.jobs.find(function (item) { return item.uuid === uuid && item.direction === "nodequality" && item.status === "succeeded"; });
    if (!job) return null;
    const box = element("div", "ys-route-reports");
      const expired = job.report_expires_at && Date.parse(job.report_expires_at) <= Date.now();
      const url = job.report_state === "available" ? safeOfficialReportURL(job.official_report_url) : null;
      const label = "完整检测报告";
      if (url) {
        const link = element("a", "ys-route-report-link", "查看" + label);
        link.href = url; link.setAttribute("aria-label", "查看" + label); link.setAttribute("referrerpolicy", "no-referrer"); box.appendChild(link);
      } else if (job.report_state === "revoked") {
        box.appendChild(element("span", "ys-route-report-muted", label + "已撤销"));
      } else if (expired || job.report_state === "expired") {
        box.appendChild(element("span", "ys-route-report-muted", label + "已过期 · 刷新结果获取新链接"));
      }
    return box.children.length ? box : null;
  }
  function isBusy(uuid) { return state.submitting.has("all") || state.submitting.has(uuid || "all") || scopeJobs(uuid).some(function (job) { return ACTIVE.has(job.status); }); }
  function taskMessage(uuid) {
    const message = state.messages.get(uuid || "all");
    if (message) return message;
    const jobs = scopeJobs(uuid), active = jobs.filter(function (job) { return ACTIVE.has(job.status); });
    if (active.length) {
      if (state.workers) {
        const waiting = active.filter(function (job) { return job.direction === "return" && job.status === "queued" && !state.workers[job.uuid]; });
        if (uuid && waiting.length) return "采集服务未接入，等待节点升级。";
        if (!uuid && waiting.length === active.length) return waiting.length + " 台节点等待接入采集服务。";
      }
      const progress = active.map(jobProgress).filter(Boolean).join("；");
      if (state.pollExpired) return "任务仍在后台执行，可稍后点刷新查看结果。" + (progress ? " " + progress : "");
      const running = active.filter(function (job) { return job.status === "running"; }).length;
      return (running ? "正在检测线路…" + (active.length > 1 ? "（" + running + " 项进行中，" + (active.length - running) + " 项等待）" : "") : "已加入检测队列，等待测点领取…") + (progress ? " " + progress : "");
    }
    const recent = jobs.filter(function (job) { const time = Date.parse(job.finished_at || ""); return Number.isFinite(time) && Date.now() - time < 600000; });
    const failed = recent.find(function (job) { return job.status === "failed"; });
    if (failed) return "检测未完成" + (failed.error ? "：" + failed.error : "，请稍后重试");
    return recent.some(function (job) { return job.status === "succeeded"; }) ? "检测已完成，已更新线路结果。" : "";
  }
  function jobProgress(job) {
    const stages = { queued: "等待领取", collecting: "节点采集中", upload_pending: "等待上传结果", completed: "已完成", interrupted: "执行中断", failed: "检测失败", timed_out: "已超时" };
    if (!job.stage) return "";
    const pieces = [job.direction === "nodequality" ? "完整检测报告" : job.direction === "return" ? "回程" : "去程", stages[job.stage] || "执行中"];
    if (job.progress !== null) pieces.push(job.progress + "%");
    if (job.elapsed_seconds !== null) pieces.push("已用 " + Math.floor(job.elapsed_seconds / 60) + " 分 " + job.elapsed_seconds % 60 + " 秒");
    if (Number.isFinite(Date.parse(job.heartbeat_at))) pieces.push("最近心跳 " + dateFormat.format(new Date(job.heartbeat_at)) + " 北京时间");
    return pieces.join(" · ");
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
    const reports = reportLinks(uuid); if (reports) box.appendChild(reports);
    if (state.canRun === false && (detailed || toolbar)) paragraph(box, "ys-route-meta", "登录面板管理员账号后可手动检测。");
    if (state.statusUnavailable && (detailed || toolbar)) paragraph(box, "ys-route-warning", "暂时无法连接线路检测服务，仍显示上次结果。");
    return box;
  }
  function pathSummary(path) {
    const chain = path.evidence.length ? path.evidence.map(function (number) { return number + " · " + networkName(number, path); }).join(" → ") : "尚无可用 ASN";
    const cn2 = { observed_asn: "CN2（AS4809 实测）", provider_annotation: "CN2（数据源标注）", address_inferred: "CN2（地址段推断）" };
    return Object.hasOwn(cn2, path.cn2Evidence) ? cn2[path.cn2Evidence] + "；已观测 ASN：" + chain : chain;
  }
  function qualitySource(value) {
    value = value && typeof value === "object" ? value : {};
    const data = value.data && typeof value.data === "object" ? value.data : {}, safe = {};
    ["country", "country_code", "region", "city", "isp", "organization", "prefix", "type", "provider"].forEach(function (key) { safe[key] = text(data[key], 256); });
    safe.ip = text(data.ip, 64);
    safe.asn = asn(typeof data.asn === "number" ? String(data.asn) : data.asn);
    safe.asns = Array.isArray(data.asns) ? data.asns.slice(0, 32).map(function (item) { return asn(typeof item === "number" ? String(item) : item); }).filter(Boolean) : [];
    safe.score = typeof data.score === "number" && Number.isFinite(data.score) && data.score >= 0 && data.score <= 100 ? data.score : null;
    ["proxy", "vpn", "hosting", "residential", "broadcast"].forEach(function (key) { safe[key] = typeof data[key] === "boolean" ? data[key] : null; });
    return { status: ["ok", "error", "not_configured", "not_supported", "queued", "running", "awaiting_agent", "ip_mismatch"].includes(value.status) ? value.status : "unknown",
      checked_at: text(value.checked_at, 64), last_success_at: text(value.last_success_at, 64), stale: value.stale === true,
      source: text(value.source, 64), message: text(value.message, 512), data: safe };
  }
  function normalizeQuality(value, uuid) {
    if (!value || typeof value !== "object" || !Array.isArray(value.addresses)) return null;
    return { uuid: uuid, status: text(value.status, 32), checked_at: text(value.checked_at, 64), last_success_at: text(value.last_success_at, 64),
      addresses: value.addresses.slice(0, 8).filter(function (address) { return address && typeof address.ip === "string" && [4, 6].includes(address.version); }).map(function (address) {
        const sources = address.sources && typeof address.sources === "object" ? address.sources : {}, safe = {};
        ["geo", "network", "risk", "blacklist", "native"].forEach(function (key) { safe[key] = qualitySource(sources[key]); });
        return { ip: text(address.ip, 64), version: address.version, status: text(address.status, 32), checked_at: text(address.checked_at, 64), sources: safe };
      }), history: (Array.isArray(value.history) ? value.history : []).slice(0, 30).filter(function (entry) { return entry && typeof entry === "object"; }).map(function (entry) {
        return { checked_at: text(entry.checked_at, 64), ip: text(entry.ip, 64), message: text(entry.message, 512) };
      }) };
  }
  function qualityBusy(uuid) {
    // Node status describes the central lookups. A disconnected native collector
    // has its own source status and must not block another central lookup.
    if (state.qualitySubmitting.has("all") || state.qualitySubmitting.has(uuid || "all")) return true;
    return Array.from(state.quality.values()).some(function (node) { return (!uuid || node.uuid === uuid) && ACTIVE.has(node.status); });
  }
  function qualityNeedsPoll() {
    return qualityBusy(null) || Array.from(state.quality.values()).some(function (node) {
      return node.addresses.some(function (address) { return ACTIVE.has(address.sources.native.status); });
    });
  }
  function qualitySummary(uuid) {
    const node = state.quality.get(uuid);
    if (node && ACTIVE.has(node.status)) return "IP 质量检测中…";
    if (state.qualityUnavailable) return "IP 质量暂不可用";
    if (!node) return "IP 质量未检测";
    if (node.status === "no_address") return "未发现公网 IP";
    const risks = node.addresses.map(function (address) { return address.sources.risk; });
    if (risks.some(function (risk) { return risk.stale || risk.status === "error"; })) return "风险数据待更新";
    if (risks.some(function (risk) { return risk.status === "not_configured"; })) return "风险数据未配置";
    const scores = risks.filter(function (risk) { return risk.status === "ok" && risk.data.score !== null; }).map(function (risk) { return risk.data.score; });
    return scores.length ? "Proxycheck 风险 " + Math.max.apply(null, scores) + "/100" : "风险评分未知";
  }
  function qualityTime(value) { return Number.isFinite(Date.parse(value)) ? dateFormat.format(new Date(value)) + " 北京时间" : "—"; }
  function qualityExpired(source) {
    const time = Date.parse(source.last_success_at || source.checked_at);
    return source.stale || (Number.isFinite(time) && Date.now() - time > 90 * 60 * 1000);
  }
  function qualityFields(parent, rows) {
    const fields = element("dl", "ys-quality-fields"); rows.forEach(function (row) {
      fields.appendChild(element("dt", "", row[0])); fields.appendChild(element("dd", "", row[1] === null || row[1] === undefined || row[1] === "" ? "—" : String(row[1]))); }); parent.appendChild(fields);
  }
  function qualityType(value) {
    const names = { residential: "住宅", business: "商业", wireless: "移动网络", hosting: "机房 / 托管", datacenter: "数据中心", "data center": "数据中心" };
    return value ? (Object.hasOwn(names, value.toLowerCase()) ? names[value.toLowerCase()] + "（" + value + "）" : value) : "未知";
  }
  function qualitySourcePanel(key, source) {
    const names = { geo: "基础信息 · ipwho.is", network: "BGP 网段 · RIPEstat", risk: "风险标签 · Proxycheck", blacklist: "黑名单", native: "住宅 / 广播属性 · IPPure" };
    const panel = element("section", "ys-quality-source"), header = element("div", "ys-quality-source-heading");
    panel.dataset.ysQualitySource = key;
    header.appendChild(element("h3", "ys-quality-source-title", names[key]));
    const labels = { ok: "已查询", error: "查询失败", not_configured: "未配置", not_supported: "未接入", unknown: "未知", queued: "等待采集", running: "采集中", awaiting_agent: "等待节点升级", ip_mismatch: "出口 IP 不匹配" };
    header.appendChild(element("span", "ys-quality-badge", labels[source.status])); panel.appendChild(header);
    if (["error", "ip_mismatch"].includes(source.status) || qualityExpired(source)) paragraph(panel, "ys-route-warning", source.last_success_at ? "数据已过期，下方保留上次成功结果。" : "本次查询未成功，结果未知。");
    const data = source.data, hasData = source.status === "ok" || Boolean(source.last_success_at);
    if (key === "geo" && hasData) qualityFields(panel, [["国家 / 地区", [data.country, data.country_code].filter(Boolean).join(" · ")], ["省 / 城市", [data.region, data.city].filter(Boolean).join(" · ")], ["ASN", data.asn], ["ISP", data.isp], ["机构", data.organization]]);
    if (key === "network" && hasData) { qualityFields(panel, [["宣告网段", data.prefix], ["宣告 ASN", data.asns.join(" · ")]]); paragraph(panel, "ys-route-meta", "基于 RIPEstat 周期性路由数据。"); }
    if (key === "risk") {
      const score = hasData ? data.score : null;
      paragraph(panel, "ys-quality-score", "Proxycheck 风险评分：" + (score === null ? "未知" : score + "/100"));
      if (score !== null) paragraph(panel, "ys-route-meta", "数值越高表示该数据源评估的风险越高。");
      const flag = function (value) { return hasData && value !== null ? value ? "是" : "否" : "未知"; };
      qualityFields(panel, [["代理", flag(data.proxy)], ["VPN", flag(data.vpn)], ["机房 / 托管", flag(data.hosting)], ["类型", hasData ? qualityType(data.type) : "未知"], ["服务商", hasData ? data.provider : "未知"]]);
      if (source.status === "not_configured") paragraph(panel, "ys-route-empty", "配置 Proxycheck API Key 后开始查询风险数据。");
    }
    if (key === "native") {
      const flag = function (value) { return hasData && value !== null ? value ? "是" : "否" : "未知"; };
      const score = hasData ? data.score : null;
      paragraph(panel, "ys-quality-native-score", "IPPure 风险评分：" + (score === null ? "未知" : score + "/100"));
      qualityFields(panel, [["住宅属性", flag(data.residential)], ["广播标志", flag(data.broadcast)], ["采集出口 IP", hasData && data.ip ? data.ip : "未知"]]);
      paragraph(panel, "ys-route-meta", "来源：IPPure · 节点本机直连采集；住宅属性与广播标志分别显示该来源的判断。");
      if (score !== null) paragraph(panel, "ys-route-meta", "数值越高表示 IPPure 评估的风险越高，与 Proxycheck 分数分别展示。");
      const reasons = { queued: "已安排本机检测，等待节点采集服务领取。", running: "节点正在查询自己的出口 IP，请稍后刷新。",
        awaiting_agent: "节点尚未接入 IPPure 采集，请先升级该节点的采集服务；无需额外 API Key。",
        not_supported: "节点尚未接入 IPPure 采集，请先升级该节点的采集服务；无需额外 API Key。",
        ip_mismatch: "采集出口与节点登记 IP 不一致，本次结果未采用；请检查节点的直连出口及公网 IP。" };
      if (!source.message && reasons[source.status]) paragraph(panel, "ys-route-empty", reasons[source.status]);
    }
    if (source.message) paragraph(panel, ["error", "not_configured", "not_supported", "awaiting_agent", "ip_mismatch"].includes(source.status) ? "ys-route-empty" : "ys-route-meta", source.message);
    if (key === "blacklist" && !source.message) paragraph(panel, "ys-route-empty", "尚未接入可靠的黑名单查询源，当前结果未知。");
    if (key === "native" && source.status === "unknown" && !source.message) paragraph(panel, "ys-route-empty", "尚无节点本机采集结果，住宅与广播属性未知。");
    if (source.checked_at) paragraph(panel, "ys-quality-source-time", "本次查询：" + qualityTime(source.checked_at));
    if (source.last_success_at) paragraph(panel, "ys-quality-source-time", "上次成功：" + qualityTime(source.last_success_at));
    return panel;
  }
  function qualityControls(uuid, toolbar) {
    const root = element("div", "ys-quality-controls"), actions = element("div", "ys-route-actions");
    const run = element("button", "ys-route-button ys-quality-run", qualityBusy(uuid) ? "IP 检测中…" : uuid ? "立即检测 IP" : "检测全部 IP");
    run.type = "button"; run.disabled = qualityBusy(uuid) || state.qualityCanRun !== true || state.qualityUnavailable;
    run.addEventListener("click", function () { requestQualityRun(uuid); }); actions.appendChild(run);
    if (!toolbar) { const refresh = element("button", "ys-route-button ys-route-button-secondary ys-quality-refresh", "刷新结果"); refresh.type = "button";
      refresh.addEventListener("click", function () { refreshQuality(true); }); actions.appendChild(refresh); }
    root.appendChild(actions); paragraph(root, "ys-route-schedule", "IP 自动检测：每小时北京时间整点");
    if (!toolbar && state.qualitySchedule) paragraph(root, "ys-route-meta", "下次：" + qualityTime(state.qualitySchedule.next_run_at));
    const message = state.qualityMessages.get(uuid || "all"); if (message) { const status = element("p", "ys-route-task-state", message); status.setAttribute("role", "status"); root.appendChild(status); }
    if (state.qualityUnavailable) paragraph(root, "ys-route-warning", "IP 质量服务暂不可用，保留上次结果。");
    else if (state.qualityCanRun === false && !toolbar) paragraph(root, "ys-route-meta", "登录面板管理员账号后可手动检测及配置数据源。");
    return root;
  }
  function qualityConfiguration() {
    const section = element("details", "ys-quality-config"); section.dataset.ysRouteExpansion = "quality-config";
    section.appendChild(element("summary", "", "Proxycheck 数据源 · " + (state.qualityConfigured ? "已配置" : "未配置")));
    paragraph(section, "ys-route-note", "API Key 仅保存在主控后台，保存后不会回显。留空保留现有配置。");
    const form = element("form", "ys-quality-config-form"), label = element("label", "", "Proxycheck API Key"), input = element("input", "ys-quality-key");
    input.type = "password"; input.id = "ys-quality-api-key"; input.name = "proxycheck_api_key"; input.autocomplete = "new-password"; input.maxLength = 256;
    input.setAttribute("autocomplete", "new-password"); input.setAttribute("spellcheck", "false"); label.setAttribute("for", input.id); form.appendChild(label); form.appendChild(input);
    const actions = element("div", "ys-route-actions"), save = element("button", "ys-route-button ys-quality-save", state.qualitySaving ? "保存中…" : "保存密钥"); save.type = "submit"; save.disabled = state.qualitySaving;
    actions.appendChild(save); if (state.qualityConfigured) { const clear = element("button", "ys-route-button ys-route-button-secondary ys-quality-clear", "移除密钥"); clear.type = "button"; clear.disabled = state.qualitySaving;
      clear.addEventListener("click", function () { input.value = ""; saveQualityConfig(null); }); actions.appendChild(clear); }
    form.appendChild(actions); form.addEventListener("submit", function (event) { event.preventDefault(); const key = (input.value || "").trim(); input.value = ""; saveQualityConfig(key); }); section.appendChild(form);
    const link = element("a", "ys-quality-registration", state.qualityConfigured ? "管理 Proxycheck API Key" : "免费注册 Proxycheck API Key"); link.href = state.qualityConfigured ? "https://proxycheck.io/dashboard/" : "https://proxycheck.io/pricing/#signup"; link.target = "_blank"; link.rel = "noopener noreferrer"; section.appendChild(link);
    return section;
  }
  function qualityComponent(uuid) {
    const root = element("div", "ys-route-root ys-route-modal-content ys-quality-content"); root.dataset.ysRouteRoot = uuid; root.dataset.ysRouteMode = "modal";
    root.appendChild(qualityControls(uuid, false));
    const node = state.quality.get(uuid);
    if (!node) paragraph(root, "ys-route-empty", state.qualityFetching ? "正在读取 IP 质量结果…" : "尚无检测结果，服务将自动检查节点的公网 IP。");
    else {
      const statuses = { queued: "已排队，等待检测", running: "正在查询 IP 数据源…", completed: "检测完成", partial: "部分数据源未完成", error: "检测未完成", no_address: "未发现可检测的公网 IP" };
      paragraph(root, "ys-quality-node-status", statuses[node.status] || "检测状态未知");
      node.addresses.forEach(function (address) { const block = element("section", "ys-quality-address");
        const heading = element("h3", "ys-quality-address-title", "IPv" + address.version + " · " + address.ip); block.appendChild(heading);
        const grid = element("div", "ys-quality-grid"); ["geo", "network", "risk", "blacklist", "native"].forEach(function (key) { grid.appendChild(qualitySourcePanel(key, address.sources[key])); }); block.appendChild(grid); root.appendChild(block); });
      if (node.history.length) { const history = element("details", "ys-quality-history"); history.dataset.ysRouteExpansion = "quality-history"; history.appendChild(element("summary", "", "最近变化记录 · " + node.history.length + " 条"));
        const list = element("ol"); node.history.forEach(function (entry) { list.appendChild(element("li", "", qualityTime(entry.checked_at) + (entry.ip ? " · " + entry.ip : "") + " · " + (entry.message || "数据发生变化"))); }); history.appendChild(list); root.appendChild(history); }
    }
    if (state.qualityCanRun === true) root.appendChild(qualityConfiguration());
    paragraph(root, "ys-route-note", "基础信息与 Proxycheck 由主控查询，IPPure 由各节点直连采集自己的出口 IP，分别保留来源和查询时间。风险标签不能直接证明流媒体、ChatGPT 或 Claude 的实际可用性。");
    return root;
  }
  function qualitySignature(uuid) {
    return "quality|" + JSON.stringify([state.quality.get(uuid), state.qualityConfigured, state.qualityCanRun, state.qualitySchedule, state.qualityUnavailable,
      state.qualityFetching && !state.quality.has(uuid), qualityBusy(uuid), state.qualitySaving, state.qualityMessages.get(uuid), Math.floor(Date.now() / 60000)]);
  }
  function detailsButton(uuid, quality) {
    const button = element("button", "ys-route-details-button" + (quality ? " ys-quality-entry" : ""), quality ? "IP 质量" : "查看线路");
    button.type = "button"; button.setAttribute("aria-haspopup", "dialog");
    button.addEventListener("click", function (event) { event.preventDefault(); event.stopPropagation(); openRouteDialog(uuid, button, quality ? "quality" : "routes"); });
    return button;
  }
  function compactComponent(uuid, report, mode) {
    const root = element("div", "ys-route-root " + (mode === "table" ? "ys-route-inline" : "ys-route-compact"));
    root.dataset.ysRouteRoot = uuid; root.dataset.ysRouteMode = mode;
    root.addEventListener("click", function (event) { event.stopPropagation(); });
    if (mode === "table") { root.appendChild(detailsButton(uuid)); root.appendChild(detailsButton(uuid, true)); return root; }
    const header = element("div", "ys-route-mini-header");
    header.appendChild(element("strong", "ys-route-mini-title", "线路")); header.appendChild(detailsButton(uuid)); root.appendChild(header);
    DIRECTIONS.forEach(function (direction) {
      const row = element("div", "ys-route-mini-direction"), paths = report[direction.key] && report[direction.key].paths;
      row.appendChild(element("span", "ys-route-mini-label ys-route-mini-" + direction.key, direction.title));
      const values = element("div", "ys-route-mini-values");
      values.appendChild(element("span", "ys-route-mini-empty", direction.caption));
      if (!paths) values.appendChild(element("span", "ys-route-mini-empty", "未检测"));
      else paths.forEach(function (path) {
        const line = element("div", "ys-route-mini-path");
        if (direction.key === "returnRoute") line.appendChild(element("span", "ys-route-mini-carrier", (path.targetCity ? path.targetCity + " · " : "") + path.carrier));
        const value = element("span", "ys-route-mini-value", pathSummary(path)); value.title = pathSummary(path); line.appendChild(value); values.appendChild(line);
        if (direction.key === "forward") values.appendChild(element("span", "ys-route-mini-empty", "执行位置：" + (path.source || "测点未提供")));
      });
      row.appendChild(values); root.appendChild(row);
    });
    const quality = element("div", "ys-quality-mini"); quality.appendChild(element("span", "ys-route-mini-empty", qualitySummary(uuid)));
    quality.appendChild(detailsButton(uuid, true)); root.appendChild(quality);
    return root;
  }
  function component(uuid, report, detailed, mode) {
    mode = mode || (detailed ? "detail" : "card");
    if (!detailed) return compactComponent(uuid, report, mode);
    const root = element("div", "ys-route-root " + (mode === "modal" ? "ys-route-modal-content" : "ys-route-detail"));
    root.dataset.ysRouteRoot = uuid; root.dataset.ysRouteMode = mode;
    // Theme cards may navigate on click; route controls and expandable tables stay interactive.
    root.addEventListener("click", function (event) { event.stopPropagation(); });
    if (mode !== "modal") { const heading = element("div", "ys-route-detail-heading"); heading.appendChild(element("h2", "ys-route-section-title", "线路检测")); heading.appendChild(detailsButton(uuid, true)); root.appendChild(heading); }
    root.appendChild(controls(uuid, detailed, false));
    const directions = element("div", "ys-route-directions");
    DIRECTIONS.forEach(function (direction) { directions.appendChild(directionPanel(direction, report[direction.key], detailed)); }); root.appendChild(directions);
    if (detailed) {
      paragraph(root, "ys-route-note", "按实际观察到的路径显示。AS4809 表示 CN2，单凭 ASN 无法区分 GT 与 GIA。");
      paragraph(root, "ys-route-note", "去程仅代表所标注的国内测点，回程仅代表所列国内目标。线路可能随时间、目的地和协议变化。");
    }
    return root;
  }
  function routeSignature(uuid, report, mode) {
    return JSON.stringify(report) + "|" + mode + "|" + Math.floor(Date.now() / 60000) + "|" +
      JSON.stringify([scopeJobs(uuid), state.canRun, state.statusUnavailable, isBusy(uuid), taskMessage(uuid), state.schedule, state.pollExpired, qualitySummary(uuid)]);
  }
  function closeRouteDialog(restoreFocus) {
    const modal = state.modal; if (!modal) return;
    state.modal = null;
    if (modal.element.open && typeof modal.element.close === "function") modal.element.close();
    modal.element.remove(); document.body.classList.remove("ys-route-modal-lock");
    if (restoreFocus) {
      const root = Array.from(document.querySelectorAll(ROOT_SELECTOR)).find(function (item) { return item.dataset.ysRouteRoot === modal.uuid && ["card", "table"].includes(item.dataset.ysRouteMode); });
      const target = modal.opener && modal.opener.isConnected ? modal.opener : root && root.querySelector(modal.tab === "quality" ? ".ys-quality-entry" : ".ys-route-details-button");
      if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
    }
  }
  function updateRouteDialog() {
    const modal = state.modal; if (!modal) return;
    const node = state.nodes.get(modal.uuid); if (!node) { closeRouteDialog(false); return; }
    const report = parseRemark(node.remark), signature = modal.tab === "quality" ? qualitySignature(modal.uuid) : routeSignature(modal.uuid, report, "modal");
    if (modal.signature === signature) return;
    // A background refresh must not remove a partially entered secret.
    const draft = modal.body.querySelector(".ys-quality-key"); if (draft && draft.value) return;
    const previous = modal.body.querySelector(ROOT_SELECTOR), scrollTop = modal.body.scrollTop || 0;
    const expanded = previous ? Array.from(previous.querySelectorAll("details[open]")).map(function (details) { return details.dataset.ysRouteExpansion; }) : [];
    const active = document.activeElement, focusedDetails = active && typeof active.closest === "function" ? active.closest("details") : null;
    const focusedButton = previous && active && previous.contains(active) ? Array.from(previous.querySelectorAll("button")).indexOf(active) : -1;
    const focusedKey = previous && active && previous.contains(active) && active.classList.contains("ys-quality-key");
    const root = modal.tab === "quality" ? qualityComponent(modal.uuid) : component(modal.uuid, report, true, "modal");
    root.id = "ys-route-tabpanel"; root.setAttribute("role", "tabpanel"); root.setAttribute("aria-labelledby", "ys-route-tab-" + modal.tab);
    root.querySelectorAll("details").forEach(function (details) { details.open = expanded.includes(details.dataset.ysRouteExpansion); });
    modal.body.replaceChildren(root); modal.body.scrollTop = scrollTop; modal.signature = signature;
    if (focusedKey && root.querySelector(".ys-quality-key")) root.querySelector(".ys-quality-key").focus({ preventScroll: true });
    else if (focusedDetails) {
      const details = Array.from(root.querySelectorAll("details")).find(function (item) { return item.dataset.ysRouteExpansion === focusedDetails.dataset.ysRouteExpansion; });
      if (details && details.querySelector("summary")) details.querySelector("summary").focus({ preventScroll: true });
    } else if (focusedButton >= 0 && root.querySelectorAll("button")[focusedButton]) root.querySelectorAll("button")[focusedButton].focus({ preventScroll: true });
  }
  function switchDialogTab(tab, focus) {
    const modal = state.modal; if (!modal) return;
    modal.tab = tab; modal.signature = "";
    modal.tabs.querySelectorAll("button").forEach(function (button) { const selected = button.dataset.ysTab === tab;
      button.setAttribute("aria-selected", String(selected)); button.tabIndex = selected ? 0 : -1;
      if (selected && focus) button.focus({ preventScroll: true }); });
    modal.body.replaceChildren(); modal.body.scrollTop = 0; updateRouteDialog();
    if (tab === "quality") refreshQuality(true);
  }
  function openRouteDialog(uuid, opener, tab) {
    const node = state.nodes.get(uuid); if (!node) return;
    closeRouteDialog(false);
    const dialog = element("dialog", "ys-route-root ys-route-modal"); dialog.dataset.ysRouteModal = uuid;
    dialog.setAttribute("aria-labelledby", "ys-route-modal-title");
    const header = element("div", "ys-route-modal-header"), titles = element("div");
    const title = element("h2", "ys-route-modal-title", (node.name || "服务器") + " · 网络详情"); title.id = "ys-route-modal-title";
    titles.appendChild(title); paragraph(titles, "ys-route-meta", "线路实测 · IP 信息与信誉数据"); header.appendChild(titles);
    const close = element("button", "ys-route-button ys-route-modal-close", "关闭"); close.type = "button"; close.setAttribute("aria-label", "关闭网络详情");
    close.addEventListener("click", function () { closeRouteDialog(true); }); header.appendChild(close); dialog.appendChild(header);
    const tabs = element("div", "ys-route-tabs"); tabs.setAttribute("role", "tablist"); tabs.setAttribute("aria-label", "网络详情类别");
    [["routes", "线路"], ["quality", "IP 质量"]].forEach(function (entry) { const button = element("button", "ys-route-tab", entry[1]);
      button.type = "button"; button.id = "ys-route-tab-" + entry[0]; button.dataset.ysTab = entry[0]; button.setAttribute("role", "tab"); button.setAttribute("aria-controls", "ys-route-tabpanel");
      button.addEventListener("click", function () { switchDialogTab(entry[0], false); });
      button.addEventListener("keydown", function (event) { if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) { event.preventDefault(); switchDialogTab(event.key === "Home" ? "routes" : event.key === "End" ? "quality" : entry[0] === "routes" ? "quality" : "routes", true); } }); tabs.appendChild(button); }); dialog.appendChild(tabs);
    const body = element("div", "ys-route-modal-body"); dialog.appendChild(body);
    dialog.addEventListener("cancel", function (event) { event.preventDefault(); closeRouteDialog(true); });
    dialog.addEventListener("close", function () { if (state.modal && state.modal.element === dialog) closeRouteDialog(true); });
    dialog.addEventListener("click", function (event) { if (event.target === dialog) closeRouteDialog(true); });
    document.body.appendChild(dialog); state.modal = { uuid: uuid, element: dialog, body: body, tabs: tabs, tab: tab || "routes", opener: opener, signature: "" };
    switchDialogTab(tab || "routes", false); document.body.classList.add("ys-route-modal-lock");
    if (typeof dialog.showModal === "function") dialog.showModal();
    else { dialog.setAttribute("open", ""); dialog.setAttribute("role", "dialog"); dialog.setAttribute("aria-modal", "true"); }
    if (typeof close.focus === "function") close.focus({ preventScroll: true });
  }
  function instanceID(href) {
    try { const url = new URL(href, location.href); if (url.origin !== location.origin) return null;
      const match = /^\/instance\/([^/]+)\/?$/.exec(url.pathname); return match ? decodeURIComponent(match[1]) : null;
    } catch (_) { return null; }
  }
  function cardHost(anchor, uuid) {
    const cell = anchor.closest("td, [role='cell'], [role='gridcell']");
    const table = cell && cell.closest("table, [role='table'], [role='grid']");
    if (cell && table) return { host: cell, placement: "append", mode: "table",
      list: table.closest(".km-node-table, .km-node-table-wrapper, .node-table-container") || table };
    const card = anchor.closest(".km-node-card, article, [data-slot='card'], [data-card], .server-card, .node-card");
    if (card && card.firstElementChild) return { host: card.classList.contains("km-node-card") ? card.firstElementChild : card,
      placement: card.classList.contains("km-node-card") ? "after-header" : "append", mode: "card",
      list: card.closest(".km-node-list") || card.parentElement };
    const explicit = document.getElementById(uuid) || document.querySelector('[data-uuid="' + CSS.escape(uuid) + '"]');
    if (explicit && explicit.contains(anchor) && explicit !== document.body && !explicit.matches("table, thead, tbody, tfoot, tr"))
      return { host: explicit, placement: "append", mode: "card", list: explicit.closest(".km-node-list") || explicit.parentElement };
    return { host: anchor, placement: "after", mode: "table", list: null };
  }
  function installAt(host, uuid, detailed, placement, mode) {
    const node = state.nodes.get(uuid); if (!node) return;
    mode = mode || (detailed ? "detail" : "card");
    const report = parseRemark(node.remark), signature = routeSignature(uuid, report, mode);
    const existing = Array.from(document.querySelectorAll(ROOT_SELECTOR)).find(function (root) { return root.dataset.ysRouteRoot === uuid && root.dataset.ysRouteMode === mode; });
    const correctHost = existing && (placement === "after" ? existing.parentElement === host.parentElement && host.nextElementSibling === existing : existing.parentElement === host);
    if (existing && existing.dataset.ysRouteSignature === signature && existing.isConnected && correctHost) return existing;
    const expanded = existing ? Array.from(existing.querySelectorAll("details[open]")).map(function (details) { return details.dataset.ysRouteExpansion; }) : [];
    const root = component(uuid, report, detailed, mode); root.dataset.ysRouteSignature = signature;
    root.querySelectorAll("details").forEach(function (details) { details.open = expanded.includes(details.dataset.ysRouteExpansion); });
    if (existing && correctHost) existing.replaceWith(root);
    else if (placement === "after") host.insertAdjacentElement("afterend", root);
    else if (placement === "after-header") host.insertBefore(root, host.children[1] || null);
    else host.appendChild(root);
    if (existing && !correctHost) existing.remove();
    return root;
  }
  function installToolbar(firstMount) {
    const toolbar = document.querySelector("[data-ys-route-toolbar]");
    if (!firstMount || firstMount === document.body || firstMount.matches("td, th, tr, thead, tbody, tfoot")) { if (toolbar) toolbar.remove(); return; }
    const signature = JSON.stringify([state.jobs, state.canRun, state.statusUnavailable, isBusy(null), taskMessage(null), state.schedule, state.pollExpired,
      qualityBusy(null), state.qualityCanRun, state.qualityUnavailable, state.qualityMessages.get("all")]);
    if (toolbar && toolbar.dataset.signature === signature) {
      if (toolbar.nextElementSibling !== firstMount) firstMount.insertAdjacentElement("beforebegin", toolbar);
      return;
    }
    const next = element("section", "ys-route-root ys-route-toolbar"); next.dataset.ysRouteToolbar = "true"; next.dataset.signature = signature;
    next.setAttribute("aria-label", "网络检测管理"); next.appendChild(element("strong", "ys-route-section-title", "线路检测")); next.appendChild(controls(null, false, true)); next.appendChild(qualityControls(null, true));
    if (toolbar) toolbar.remove(); firstMount.insertAdjacentElement("beforebegin", next);
  }
  function render() {
    state.timer = 0;
    if (location.pathname !== state.path) { closeRouteDialog(false); state.path = location.pathname; document.querySelectorAll(OWN_SELECTOR).forEach(function (root) { root.remove(); }); }
    const detail = instanceID(location.href);
    document.querySelectorAll(ROOT_SELECTOR).forEach(function (root) {
      if (root.dataset.ysRouteMode === "modal") return;
      if (!state.nodes.has(root.dataset.ysRouteRoot) || (detail ? root.dataset.ysRouteMode !== "detail" || root.dataset.ysRouteRoot !== detail : !["card", "table"].includes(root.dataset.ysRouteMode))) root.remove();
    });
    updateRouteDialog();
    if (detail) {
      installToolbar(null); const header = document.querySelector(".km-instance-header");
      if (header) installAt(header, detail, true, "append");
      else { const heading = document.querySelector("main h1, h1"); if (heading && !heading.closest(OWN_SELECTOR)) installAt(heading, detail, true, "after"); }
      return;
    }
    const installed = new Set(), mounted = new Set(); let firstMount = null;
    document.querySelectorAll("a[href*='/instance/']").forEach(function (anchor) {
      const uuid = instanceID(anchor.href); if (!uuid || installed.has(uuid) || anchor.closest(OWN_SELECTOR) || !state.nodes.has(uuid)) return;
      if (anchor.closest('[hidden], [aria-hidden="true"]') || (typeof anchor.getClientRects === "function" && !anchor.getClientRects().length)) return;
      const mount = cardHost(anchor, uuid);
      if (!mount.host || !mount.host.isConnected) return;
      installed.add(uuid); if (!firstMount && mount.list) firstMount = mount.list;
      const root = installAt(mount.host, uuid, false, mount.placement, mount.mode); if (root) mounted.add(root);
    });
    document.querySelectorAll(ROOT_SELECTOR).forEach(function (root) { if (["card", "table"].includes(root.dataset.ysRouteMode) && !mounted.has(root)) root.remove(); });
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
      const next = new Map(); Object.entries(envelope.result).forEach(function (entry) { const uuid = entry[0], node = entry[1]; if (node && typeof node === "object" && uuid.length <= 128) next.set(uuid, { name: text(node.name, 160), remark: text(node.public_remark, MAX_REMARK) }); });
      // Retain only public route metadata, never unrelated agent fields from the RPC response.
      state.nodes = next; schedule();
    } catch (_) { /* An unreachable panel must not disturb the theme. */ }
    finally { state.fetching = false; }
  }
  function normalizeJobs(jobs) {
    if (!Array.isArray(jobs)) return [];
    return jobs.slice(0, 2000).filter(function (job) { return job && typeof job.id === "string" && typeof job.uuid === "string" && ["forward", "return", "nodequality"].includes(job.direction) && ["queued", "running", "succeeded", "failed"].includes(job.status); }).map(function (job) {
      return { id: text(job.id, 128), uuid: text(job.uuid, 128), direction: job.direction, status: job.status, created_at: text(job.created_at, 64), started_at: text(job.started_at, 64), finished_at: text(job.finished_at, 64), error: text(job.error, 512),
        stage: ["queued", "collecting", "upload_pending", "completed", "interrupted", "failed", "timed_out"].includes(job.stage) ? job.stage : "",
        progress: Number.isInteger(job.progress) && job.progress >= 0 && job.progress <= 100 ? job.progress : null,
        heartbeat_at: text(job.heartbeat_at, 64), hard_deadline: text(job.hard_deadline, 64),
        elapsed_seconds: Number.isInteger(job.elapsed_seconds) && job.elapsed_seconds >= 0 ? job.elapsed_seconds : null,
        report_id: typeof job.report_id === "string" && /^[A-Za-z0-9_-]{24,80}$/.test(job.report_id) ? job.report_id : null,
        report_url: safeReportURL(job.report_url), report_data_url: safeReportURL(job.report_data_url, true),
        official_report_url: safeOfficialReportURL(job.official_report_url),
        report_expires_at: text(job.report_expires_at, 64),
        report_state: ["available", "expired", "revoked", "unavailable"].includes(job.report_state) ? job.report_state : "unavailable" };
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
      state.nodequalityAvailable = body.nodequality_available === true;
      const previous = new Map(state.jobs.map(function (job) { return [job.id, job.status]; }));
      const allJobs = body.jobs.concat(Array.isArray(body.full_reports) ? body.full_reports : [], body.full_report ? [body.full_report] : [], body.full_report_job ? [body.full_report_job] : []);
      state.jobs = Array.from(new Map(normalizeJobs(allJobs).map(function (job) { return [job.id, job]; })).values()); state.schedule = body.schedule && typeof body.schedule === "object" ? { next_run_at: text(body.schedule.next_run_at, 64) } : null;
      state.workers = body.workers && typeof body.workers === "object" && !Array.isArray(body.workers) ? body.workers : null;
      if (state.jobs.some(function (job) { return !ACTIVE.has(job.status) && ACTIVE.has(previous.get(job.id)); })) { state.messages.clear(); refresh(true); }
    } catch (_) { state.statusUnavailable = true; }
    finally { state.statusFetching = false; schedule(); arrangePoll(); }
  }
  async function requestRun(uuid) {
    const scope = uuid || "all"; if (isBusy(uuid)) return;
    state.submitting.add(scope); state.messages.delete(scope); schedule();
    try {
      const request = uuid ? { uuid: uuid, direction: "both" } : { all: true, direction: "both" };
      if (state.nodequalityAvailable) request.include_nodequality = true;
      const result = await requestJSON("/api/yunshao/routes/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) });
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
  function arrangeQualityPoll() {
    if (state.qualityPoll) return;
    if (!qualityNeedsPoll()) { state.qualityPollUntil = 0; return; }
    if (!state.qualityPollUntil) state.qualityPollUntil = Date.now() + 600000;
    if (Date.now() >= state.qualityPollUntil) return;
    state.qualityPoll = window.setTimeout(function () { state.qualityPoll = 0; if (document.hidden) { arrangeQualityPoll(); return; } refreshQuality(true); }, 3000);
  }
  async function refreshQuality(force) {
    if (state.qualityFetching || (!force && Date.now() - state.qualityAt < 55000)) return;
    state.qualityFetching = true; state.qualityAt = Date.now();
    try {
      const result = await requestJSON("/api/yunshao/routes/ip-quality"), body = result.body;
      if (!result.response.ok || !body || body.status !== "success" || !body.nodes || typeof body.nodes !== "object" || Array.isArray(body.nodes)) {
        state.qualityUnavailable = true; if ([401, 403].includes(result.response.status)) state.qualityCanRun = false; return;
      }
      const next = new Map(); Object.entries(body.nodes).slice(0, 10000).forEach(function (entry) {
        const uuid = entry[0], value = normalizeQuality(entry[1], uuid); if (uuid.length <= 128 && value) next.set(uuid, value);
      }); state.quality = next; state.qualityUnavailable = false; state.qualityCanRun = body.can_run === true;
      state.qualityConfigured = Boolean(body.configured && body.configured.proxycheck === true);
      state.qualitySchedule = body.schedule && typeof body.schedule === "object" ? { next_run_at: text(body.schedule.next_run_at, 64) } : null;
    } catch (_) { state.qualityUnavailable = true; }
    finally { state.qualityFetching = false; schedule(); arrangeQualityPoll(); }
  }
  async function requestQualityRun(uuid) {
    const scope = uuid || "all"; if (qualityBusy(uuid)) return;
    state.qualitySubmitting.add(scope); state.qualityMessages.delete(scope); schedule();
    try {
      const result = await requestJSON("/api/yunshao/routes/ip-quality/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(uuid ? { uuid: uuid } : { all: true }) });
      if ([401, 403].includes(result.response.status)) { state.qualityCanRun = false; state.qualityMessages.set(scope, "请先登录面板管理员账号，再检测 IP。"); }
      else if (!result.response.ok || !result.body || result.body.status !== "success") state.qualityMessages.set(scope, "暂时无法启动 IP 检测，请稍后重试。");
      else {
        const nativeQueued = Number.isInteger(result.body.native_queued) && result.body.native_queued > 0;
        state.qualityMessages.set(scope, result.body.queued === 0 ? nativeQueued ? "节点本机检测已排队，主控查询结果已保留。" : "近期已有检测任务，请刷新结果查看。" :
          nativeQueued ? "IP 检测已排队，主控查询与节点本机采集分别执行。" : "IP 检测已排队，正在查询数据源。");
        state.qualityPollUntil = Date.now() + 600000; refreshQuality(true);
      }
    } catch (_) { state.qualityMessages.set(scope, "连接 IP 检测服务失败，请检查网络后重试。"); }
    finally { state.qualitySubmitting.delete(scope); schedule(); arrangeQualityPoll(); }
  }
  async function saveQualityConfig(key) {
    if (state.qualitySaving || state.qualityCanRun !== true) return;
    const scope = state.modal ? state.modal.uuid : "all"; state.qualitySaving = true; state.qualityMessages.delete(scope); schedule();
    try {
      const result = await requestJSON("/api/yunshao/routes/ip-quality/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(key === null ? { clear: true } : { proxycheck_api_key: key }) });
      if ([401, 403].includes(result.response.status)) { state.qualityCanRun = false; state.qualityMessages.set(scope, "请先登录面板管理员账号，再配置数据源。"); }
      else if (!result.response.ok || !result.body || result.body.status !== "success") state.qualityMessages.set(scope, "配置未保存，请检查密钥格式后重试。");
      else { state.qualityMessages.set(scope, key === null ? "密钥已移除，风险数据将显示未配置。" : key ? "密钥已保存。可立即检测 IP 验证连接。" : "已保留现有密钥配置。"); refreshQuality(true); }
    } catch (_) { state.qualityMessages.set(scope, "保存配置失败，请检查网络后重试。"); }
    finally { key = null; state.qualitySaving = false; schedule(); }
  }
  function start() {
    new MutationObserver(function (records) { if (records.some(function (record) {
      if (record.type === "attributes" && record.target instanceof Element && !record.target.matches("a[href*='/instance/']") && !record.target.querySelector("a[href*='/instance/']")) return false;
      return !ownMutation(record);
    })) schedule(); }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "hidden", "style", "aria-hidden"] });
    window.addEventListener("popstate", function () { schedule(); refreshStatus(true); refreshQuality(true); });
    document.addEventListener("visibilitychange", function () { if (!document.hidden) { schedule(); refresh(false); refreshStatus(false); refreshQuality(false); } });
    window.setInterval(function () { if (!document.hidden) { schedule(); refresh(false); refreshStatus(false); refreshQuality(false); } }, 60000);
    refresh(true); refreshStatus(true); refreshQuality(true); schedule();
  }
  window.YunShaoRoutes = Object.freeze({ refresh: function () { refresh(true); refreshStatus(true); refreshQuality(true); }, render: schedule, parseRemark: parseRemark });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true }); else start();
})();
