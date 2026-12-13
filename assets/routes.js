/* YunShao network quality dashboard. Uses the current same-origin session only. */
(function () {
  "use strict";
  if (window.YunShaoRoutes) return;
  const ROOT_SELECTOR = "[data-ys-route-root]", OWN_SELECTOR = ROOT_SELECTOR + ", [data-ys-route-toolbar], [data-ys-route-modal]";
  const ACTIVE = new Set(["queued", "running"]);
  const state = { nodes: new Map(), jobs: [], fetchedAt: 0, fetching: false, timer: 0, path: location.pathname,
    statusFetching: false, statusAt: 0, pollTimer: 0, pollUntil: 0, pollExpired: false,
    submitting: new Set(), messages: new Map(), canRun: null, statusUnavailable: false,
    nodequalityIDs: null, nodequalityAvailable: false, modal: null, quality: new Map(), qualityConfigured: false, qualityCanRun: null,
    qualitySchedule: null, qualityAt: 0, qualityFetching: false, qualityUnavailable: false,
    qualitySubmitting: new Set(), qualityMessages: new Map(), qualityPoll: 0, qualityPollUntil: 0, qualitySaving: false };
  const dateFormat = new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  const CARRIERS = ["电信", "联通", "移动"];
  const tcp = { supported: false, available: new Set(), reports: new Map(), jobs: new Map(),
    submitting: new Set(), messages: new Map(), nextRun: "", refreshPending: false };

  function text(value, max) { return typeof value === "string" ? value.trim().slice(0, max) : ""; }
  function asn(value) {
    if (typeof value !== "string") return null;
    const match = /^(?:AS)?([0-9]{1,10})$/i.exec(value.trim());
    if (!match) return null;
    const number = Number(match[1]);
    return number > 0 && number <= 4294967295 ? "AS" + number : null;
  }
  function element(tag, className, content) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined) node.textContent = content;
    return node;
  }
  function paragraph(parent, className, content) { parent.appendChild(element("p", className, content)); }
  function scopeJobs(uuid) {
    const latest = new Map();
    state.jobs.filter(function (job) { return !uuid || job.uuid === uuid; }).forEach(function (job) {
      const key = job.uuid + "/" + job.direction, previous = latest.get(key);
      // The server sends newest first; timestamps have second precision, so retain that order on ties.
      if (!previous || Date.parse(job.created_at) > Date.parse(previous.created_at)) latest.set(key, job);
    });
    return Array.from(latest.values());
  }
  function safeOfficialReportURL(value) {
    return typeof value === "string" && !/\s/.test(value) && /^https:\/\/nodequality\.com\/r\/[A-Za-z0-9]{32}$/.test(value) ? value : null;
  }
  function nodeCapable(uuid) {
    return state.nodequalityIDs ? (uuid ? state.nodequalityIDs.has(uuid) : state.nodequalityIDs.size > 0) : state.nodequalityAvailable;
  }
  function nodeBusy(uuid) {
    return state.submitting.has("all") || (uuid ? state.submitting.has(uuid) : state.submitting.size > 0) ||
      scopeJobs(uuid).some(job => ACTIVE.has(job.status));
  }
  function nodeEnabled(uuid) {
    return state.canRun === true && nodeCapable(uuid) && !state.statusUnavailable && !nodeBusy(uuid);
  }
  function nodeStatus(uuid) {
    const message = state.messages.get(uuid || "all");
    if (message) return message;
    if (state.statusUnavailable) return "状态暂不可用";
    if (state.submitting.has(uuid || "all")) return "正在提交";
    const jobs = scopeJobs(uuid), active = jobs.filter(job => ACTIVE.has(job.status));
    if (active.length) {
      if (state.pollExpired) return "任务仍在后台执行，点击刷新获取进度";
      if (!uuid) return active.length + " 台排队或检测中";
      return jobProgress(active[0]) || (active[0].status === "queued" ? "等待节点领取" : "正在检测");
    }
    if (!uuid) return nodeCapable(null) ? "" : "等待采集服务接入";
    const job = jobs[0];
    if (job?.status === "failed") return "本次检测失败" + (job.error ? " · " + job.error : "");
    if (!nodeCapable(uuid)) return "等待采集服务接入";
    return job?.status === "succeeded" ? "已完成" : "暂无检测记录";
  }
  function nodeButton(uuid) {
    const busy = nodeBusy(uuid);
    const btn = tcpButton(busy ? "检测中…" : uuid ? "重新检测" : "检测全部 NodeQuality",
      "ys-route-button ys-nodequality-run", () => requestRun(uuid));
    btn.setAttribute("aria-label", uuid ? "重新检测 NodeQuality" : "检测全部 NodeQuality");
    btn.disabled = !nodeEnabled(uuid);
    if (state.canRun !== true) btn.title = "仅管理员可手动检测";
    else if (!nodeCapable(uuid)) btn.title = "等待采集服务接入";
    return btn;
  }
  function nodeStrip(modal) {
    const uuid = modal.uuid;
    const job = state.jobs.find(item => item.uuid === uuid && item.status === "succeeded");
    const url = job?.report_state === "available" ? safeOfficialReportURL(job.official_report_url) : null;
    const message = nodeStatus(uuid);
    const signature = JSON.stringify([job, message, nodeEnabled(uuid), nodeBusy(uuid), state.canRun]);
    if (modal.stripSignature === signature) return;
    const focused = document.activeElement;
    const focusClass = focused && modal.strip.contains(focused) ? (focused.classList.contains("ys-nodequality-run") ? ".ys-nodequality-run" : ".ys-route-report-link") : "";
    const entry = element(url ? "a" : "div", "ys-nodequality-entry" + (url ? " ys-route-report-link" : ""));
    if (url) {
      entry.href = url; entry.setAttribute("referrerpolicy", "no-referrer");
      entry.setAttribute("aria-label", "查看 NodeQuality 完整检测报告");
    }
    entry.appendChild(element("strong", "", "NodeQuality 完整检测报告"));
    let info = "每天北京时间 08:00";
    if (url) info += "　·　上次成功 " + qualityTime(job.finished_at);
    else if (job?.report_state === "revoked") info += "　·　报告已撤销";
    else if (job?.report_state === "expired" || Date.parse(job?.report_expires_at) <= Date.now()) info += "　·　报告已过期";
    else if (job) info += "　·　暂无可用官方链接";
    entry.appendChild(element("span", "ys-route-meta", info));
    const controls = element("div", "ys-nodequality-actions"), status = element("span", "ys-route-task-state", message);
    status.setAttribute("role", "status");
    controls.appendChild(status); controls.appendChild(nodeButton(uuid));
    modal.strip.replaceChildren(entry, controls); modal.stripSignature = signature;
    if (focusClass) modal.strip.querySelector(focusClass)?.focus({ preventScroll: true });
  }
  function nodeToolbar() {
    const box = element("div", "ys-nodequality-toolbar");
    box.appendChild(nodeButton(null));
    box.appendChild(element("span", "ys-route-schedule", "每天北京时间 08:00"));
    const message = nodeStatus(null);
    if (message) paragraph(box, "ys-route-task-state", message);
    return box;
  }
  function jobProgress(job) {
    const stages = { queued: "等待领取", collecting: "节点采集中", upload_pending: "等待上传结果", completed: "已完成", interrupted: "执行中断", failed: "检测失败", timed_out: "已超时" };
    if (!job.stage) return "";
    const pieces = [stages[job.stage] || "执行中"];
    if (job.progress !== null) pieces.push(job.progress + "%");
    if (job.elapsed_seconds !== null) pieces.push("已用 " + Math.floor(job.elapsed_seconds / 60) + " 分 " + job.elapsed_seconds % 60 + " 秒");
    if (Number.isFinite(Date.parse(job.heartbeat_at))) pieces.push("最近心跳 " + dateFormat.format(new Date(job.heartbeat_at)) + " 北京时间");
    return pieces.join(" · ");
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
    if (state.qualityUnavailable) paragraph(root, "ys-route-warning", state.quality.size
      ? "IP 质量服务暂不可用，保留上次结果。" : "暂时无法读取 IP 质量，请检查面板登录状态和访问权限。");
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
    if (!node && state.qualityUnavailable) return root;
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
  // The large-packet probe reports loss, not business TCP retransmissions.
  // Unknown, skipped and failed probes do not contribute a zero measurement.
  function tcpReport(raw) {
    if (!raw || !Array.isArray(raw.rows) || !raw.rows.length || raw.rows.length > 93 ||
        typeof raw.checked_at !== "string" || !Number.isFinite(Date.parse(raw.checked_at))) return null;
    const provinces = new Map(), bins = [0, 0, 0, 0], byCarrier = CARRIERS.map(() => [0, 0, 0, 0]);
    for (const row of raw.rows) {
      const province = text(row && row.province, 16), index = row && CARRIERS.indexOf(row.carrier);
      if (!province || index < 0) return null;
      if (!provinces.has(province)) provinces.set(province, { province, cells: [null, null, null] });
      const group = provinces.get(province);
      if (group.cells[index] || provinces.size > 31) return null;
      const valid = row.status === "ok" && Number.isFinite(row.loss_pct) && row.loss_pct >= 0 && row.loss_pct <= 100;
      const loss = valid ? row.loss_pct : null;
      const rtt = valid && loss < 100 && Number.isFinite(row.rtt_ms) && row.rtt_ms >= 0 ? row.rtt_ms : null;
      group.cells[index] = { loss, rtt, route: text(row.route, 48) || "未识别",
        grade: !valid ? 3 : loss > 20 ? 2 : loss > 0 ? 1 : 0,
        status: valid ? "" : row.status === "skipped" ? "已跳过" : row.status === "failed" ? "检测失败" : "数据无效" };
    }
    const groups = Array.from(provinces.values());
    for (const group of groups) {
      group.cells.forEach(function (cell, k) {
        const grade = cell ? cell.grade : 3;
        bins[grade]++; byCarrier[k][grade]++;
      });
    }
    return { checkedAt: raw.checked_at, groups, bins, byCarrier };
  }
  function readTcpStatus(body) {
    tcp.supported = Array.isArray(body.tcpquality_available) || !!body.tcpquality_reports;
    tcp.available = new Set(Array.isArray(body.tcpquality_available) ? body.tcpquality_available.filter(id => typeof id === "string" && id) : []);
    tcp.nextRun = text(body.tcpquality_schedule && body.tcpquality_schedule.next_run_at, 64);
    tcp.reports.clear(); tcp.jobs.clear();
    for (const [uuid, raw] of Object.entries(body.tcpquality_reports || {})) {
      const report = tcpReport(raw);
      if (report) tcp.reports.set(uuid, report);
    }
    for (const [uuid, raw] of Object.entries(body.tcpquality_jobs || {})) {
      const job = normalizeJobs([raw], true)[0];
      if (job && job.uuid === uuid) tcp.jobs.set(uuid, job);
    }
  }
  function tcpRunning(uuid) {
    return uuid ? ACTIVE.has(tcp.jobs.get(uuid)?.status) : Array.from(tcp.jobs.values()).some(job => ACTIVE.has(job.status));
  }
  function tcpEnabled(uuid) {
    return state.canRun === true && !state.statusUnavailable && (uuid ? tcp.available.has(uuid) : tcp.available.size > 0) &&
      !tcpRunning(uuid) && !tcp.submitting.has("all") && (uuid ? !tcp.submitting.has(uuid) : !tcp.submitting.size);
  }
  function tcpSignature(uuid) {
    const report = tcp.reports.get(uuid);
    return [tcp.supported, tcpEnabled(uuid), uuid ? tcp.available.has(uuid) : tcp.available.size,
      uuid ? tcp.jobs.get(uuid) : Array.from(tcp.jobs.values()), tcp.messages.get(uuid || "all"),
      tcp.submitting.has(uuid || "all"), tcp.nextRun, report?.checkedAt, report?.byCarrier];
  }
  function tcpButton(label, cls, action) {
    const button = element("button", cls, label);
    button.type = "button";
    button.addEventListener("click", function (event) { event.preventDefault(); event.stopPropagation(); action(button); });
    return button;
  }
  async function runTcp(uuid) {
    if (!tcpEnabled(uuid)) return;
    const key = uuid || "all";
    tcp.submitting.add(key); tcp.messages.delete(key); schedule();
    try {
      const payload = uuid ? { uuid, direction: "tcpquality" } : { all: true, direction: "tcpquality" };
      const { response, body } = await requestJSON("/api/yunshao/routes/run", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
      });
      if (response.status === 401 || response.status === 403) {
        state.canRun = false; tcp.messages.set(key, "请先登录面板管理员账号。");
      } else if (!response.ok || body?.status !== "success") {
        tcp.messages.set(key, response.status === 409 ? "请检查节点采集服务或正在执行的任务。" : "无法启动三网检测，请刷新后重试。");
      } else {
        const jobs = normalizeJobs(body.jobs, true);
        jobs.forEach(job => tcp.jobs.set(job.uuid, job));
        if (!jobs.length) tcp.messages.set(key, "当前没有可提交的三网任务，请刷新状态。");
        state.pollExpired = false; state.pollUntil = Date.now() + 900000;
        if (state.statusFetching) tcp.refreshPending = true;
        else refreshStatus(true);
      }
    } catch (_) { tcp.messages.set(key, "连接三网检测服务失败，请刷新确认任务状态。"); }
    finally { tcp.submitting.delete(key); schedule(); arrangePoll(); }
  }
  function tcpControls(uuid) {
    const key = uuid || "all", job = tcp.jobs.get(uuid), active = tcpRunning(uuid);
    const root = element("div", "ys-tcp-controls"), actions = element("div", "ys-route-actions");
    const run = tcpButton(tcp.submitting.has(key) ? "提交中…" : active ? "三网检测中…" : uuid ? "立即检测" : "检测全部三网质量",
      "ys-route-button ys-tcp-run", () => runTcp(uuid));
    run.disabled = !tcpEnabled(uuid); actions.appendChild(run);
    if (uuid) actions.appendChild(tcpButton("刷新结果", "ys-route-button ys-route-button-secondary", function () {
      tcp.messages.delete(key); state.pollExpired = false; state.pollUntil = 0; refreshStatus(true);
    }));
    root.appendChild(actions);
    if (!uuid) paragraph(root, "ys-route-schedule", "每天北京时间 09:00、21:00");
    let message = tcp.messages.get(key) || "";
    if (state.statusUnavailable) message = "检测服务暂不可用，请刷新。";
    else if (!message && active) {
      const count = Array.from(tcp.jobs.values()).filter(item => ACTIVE.has(item.status)).length;
      message = uuid ? (jobProgress(job) || (job.status === "queued" ? "等待节点领取" : "三网检测中")) : count + " 台节点正在排队或检测";
      if (state.pollExpired) message += " · 自动轮询已暂停，可手动刷新";
    } else if (!message && job?.status === "failed") message = "上次任务失败" + (job.error ? " · " + job.error : "");
    else if (!message && !(uuid ? tcp.available.has(uuid) : tcp.available.size)) message = "等待节点升级或重新连接采集服务。";
    else if (!message && uuid && state.canRun !== true) message = "仅管理员可手动检测。";
    if (message) {
      if (tcp.reports.has(uuid) && (active || job?.status === "failed" || state.statusUnavailable)) message += " · 下方保留上次成功结果";
      const notice = element("p", job?.status === "failed" ? "ys-route-warning" : "ys-route-task-state", message);
      notice.setAttribute("role", "status"); root.appendChild(notice);
    }
    return root;
  }
  function tcpEntry(uuid) {
    const button = tcpButton("三网质量", "ys-route-details-button ys-tcp-entry", opener => openRouteDialog(uuid, opener, "tcpquality"));
    button.setAttribute("aria-haspopup", "dialog"); return button;
  }
  function tcpMini(uuid) {
    const section = element("div", "ys-tcp-mini"), report = tcp.reports.get(uuid);
    const heading = element("div", "ys-route-mini-header");
    const label = report ? "IPv4 大包 · 零丢包测点" : tcp.available.has(uuid) ? "三网质量未检测" : "等待三网采集服务";
    heading.appendChild(element("span", "ys-route-mini-title", label)); heading.appendChild(tcpEntry(uuid)); section.appendChild(heading);
    if (report) {
      const row = element("div", "ys-tcp-bins");
      report.byCarrier.forEach(function (bins, index) {
        const grade = bins[2] ? 2 : bins[1] ? 1 : bins[3] ? 3 : 0;
        row.appendChild(element("span", "ys-tcp-g" + grade, CARRIERS[index] + " " + bins[0] + "/" + report.groups.length));
      });
      section.appendChild(row);
      const notices = report.byCarrier.map((bins, i) => bins[2] ? CARRIERS[i] + " " + bins[2] + " 个测点丢包率超过 20%" : "").filter(Boolean);
      if (report.bins[3]) notices.push(report.bins[3] + " 个测点无有效数据");
      if (notices.length) paragraph(section, "ys-route-warning", notices.join(" · "));
      paragraph(section, "ys-route-meta", qualityTime(report.checkedAt));
    }
    if (tcpRunning(uuid)) paragraph(section, "ys-route-meta", "三网检测中…");
    else if (tcp.jobs.get(uuid)?.status === "failed") paragraph(section, "ys-route-warning", "上次三网任务失败");
    return section;
  }
  function tcpCellText(cell) {
    if (!cell || cell.status) return ["—", "—", cell ? cell.status : "无数据"];
    return [cell.route, cell.rtt === null ? "—" : Number(cell.rtt.toFixed(2)) + " ms", cell.loss + "%"];
  }
  function tcpMatrix(groups, carrier) {
    const table = element("table", "ys-tcp-table"), head = element("thead"), body = element("tbody"), hr = element("tr");
    table.setAttribute("aria-label", "各地三网 IPv4 大包回程，依次为线路标注、平均延迟、探测丢包率");
    for (const title of ["地区"].concat(CARRIERS.filter((_, index) => carrier < 0 || carrier === index))) {
      const th = element("th", "", title); th.scope = "col"; hr.appendChild(th);
    }
    head.appendChild(hr); table.appendChild(head);
    for (const group of groups) {
      const row = element("tr"), name = element("th", "", group.province);
      name.scope = "row"; row.appendChild(name);
      group.cells.forEach(function (cell, k) {
        if (carrier >= 0 && carrier !== k) return;
        const td = element("td"), box = element("div", "ys-tcp-cell");
        const [route, rtt, loss] = tcpCellText(cell);
        box.appendChild(element("span", "ys-tcp-carrier", CARRIERS[k]));
        box.appendChild(element("span", "ys-tcp-route", route));
        box.appendChild(element("span", "ys-tcp-rtt", rtt));
        box.appendChild(element("span", "ys-tcp-loss ys-tcp-g" + (cell ? cell.grade : 3), loss));
        td.appendChild(box); row.appendChild(td);
      });
      body.appendChild(row);
    }
    table.appendChild(body); return table;
  }
  function tcpImage(report) {
    // Render the full, unfiltered report locally. Never include VPS IP, hostname or credentials.
    const width = 1120, height = 312 + report.groups.length * 48, pad = 36, col = 320;
    const canvas = element("canvas");
    canvas.width = width * 2; canvas.height = height * 2;
    const ctx = canvas.getContext("2d");
    ctx.scale(2, 2);
    const ink = "#122f37", secondary = "#536779", hues = ["#047754", "#a45b0a", "#bb3333", "#667381"];
    function draw(value, x, y, size, weight, color, maxWidth, align) {
      ctx.fillStyle = color; ctx.textAlign = align || "left";
      ctx.font = weight + " " + size + 'px system-ui, "Microsoft YaHei", sans-serif';
      ctx.fillText(value, x, y, maxWidth);
    }
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, width, height);
    draw("云哨   /   IPv4 大包回程", pad, 53, 28, 700, ink, 560);
    draw(qualityTime(report.checkedAt), width - pad, 53, 17, 500, secondary, 460, "right");
    draw("地区", pad + 6, 220, 16, 600, secondary, 73);
    report.byCarrier.forEach(function (bins, k) {
      const left = pad + k * 354;
      ctx.fillStyle = "#f1f7f7"; ctx.fillRect(left, 78, 338, 70);
      draw(CARRIERS[k], left + 14, 105, 17, 650, ink, 96);
      draw("零丢包  " + bins[0] + " / " + report.groups.length, left + 324, 105, 16, 600, secondary, 200, "right");
      const step = 312 / report.groups.length;
      report.groups.forEach(function (group, i) {
        ctx.fillStyle = hues[group.cells[k]?.grade ?? 3]; ctx.fillRect(left + 14 + i * step, 119, step - 2, 13);
      });
      draw(CARRIERS[k], pad + 88 + col * (k + 0.5), 220, 16, 600, secondary, col, "center");
    });
    draw("线路标注   ·   平均延迟   ·   探测丢包率", pad, 183, 16, 500, secondary, 420);
    ["零丢包", "0% 以上至 20%", "超过 20%", "无数据"].forEach(function (label, i) {
      draw(label + "  " + report.bins[i], [534, 755, 930, 1084][i], 183, 16, 600, hues[i], 182, "right");
    });
    report.groups.forEach(function (group, index) {
      const top = 234 + index * 48;
      if (index % 2 === 0) { ctx.fillStyle = "#f5f8fb"; ctx.fillRect(pad, top, width - pad * 2, 48); }
      draw(group.province, pad + 6, top + 30, 16, 600, ink, 73);
      group.cells.forEach(function (cell, k) {
        const left = pad + 88 + col * k, [route, rtt, loss] = tcpCellText(cell);
        ctx.fillStyle = "#e1e9ed"; ctx.fillRect(left, top + 8, 1, 32);
        draw(route, left + 16, top + 30, 16, 500, secondary, 123);
        draw(rtt, left + 222, top + 30, 16, 500, ink, 79, "right");
        draw(loss, left + 305, top + 30, 16, 650, hues[cell?.grade ?? 3], 73, "right");
      });
    });
    draw("来源  TcpQuality     ·     线路名称沿用原始标注，探测丢包率不代表业务连接的 TCP 重传率。", pad, height - 33, 15, 500, secondary, width - 72);
    return canvas;
  }
  function exportTcp(report, button) {
    const failed = function () { button.disabled = false; button.textContent = "导出失败，点击重试"; };
    button.disabled = true;
    try {
      tcpImage(report).toBlob(function (blob) {
        if (!blob) return failed();
        try {
          const url = URL.createObjectURL(blob), link = element("a");
          window.setTimeout(() => URL.revokeObjectURL(url), 60000);
          link.download = "云哨-三网质量-" + dateFormat.format(new Date(report.checkedAt)).replace(/\D/g, "") + ".png";
          link.href = url; link.click();
          button.disabled = false; button.textContent = "导出完整 PNG";
        } catch (_) { failed(); }
      }, "image/png");
    } catch (_) { failed(); }
  }
  function tcpComponent(modal) {
    const uuid = modal.uuid, report = tcp.reports.get(uuid), root = element("div", "ys-route-root ys-route-modal-content ys-tcp");
    root.dataset.ysRouteRoot = uuid; root.dataset.ysRouteMode = "modal";
    const header = element("div", "ys-tcp-heading"), title = element("div");
    title.appendChild(element("strong", "ys-tcp-title", "IPv4 大包回程"));
    if (report) paragraph(title, "ys-route-meta", qualityTime(report.checkedAt) + " · " + report.groups.length + " 个省级地区");
    header.appendChild(title); header.appendChild(tcpControls(uuid)); root.appendChild(header);
    paragraph(root, "ys-route-schedule", "每天北京时间 09:00、21:00" + (tcp.nextRun ? "　·　下次 " + qualityTime(tcp.nextRun) : ""));
    if (!report) { paragraph(root, "ys-route-empty", "暂无有效三网报告。"); return root; }
    if (Date.now() - Date.parse(report.checkedAt) > 48 * 3600000) paragraph(root, "ys-route-warning", "上次成功报告已超过 48 小时，请重测。");

    const filters = modal.tcpFilters || (modal.tcpFilters = { carrier: -1, grade: -1, sort: "loss" });
    const bins = element("div", "ys-tcp-bins"), controls = element("div", "ys-tcp-filters");
    const all = tcpButton("", "ys-route-button ys-route-button-secondary", () => { filters.grade = -1; update(); });
    const lossy = tcpButton("", "ys-route-button ys-route-button-secondary", () => { filters.grade = 4; update(); });
    controls.appendChild(all); controls.appendChild(lossy);
    function select(name, key, entries) {
      const field = element("select", "ys-route-button ys-route-button-secondary ys-tcp-" + key);
      field.setAttribute("aria-label", name);
      entries.forEach(function ([value, label]) {
        const option = element("option", "", label); option.value = String(value); field.appendChild(option);
      });
      field.value = String(filters[key]);
      field.addEventListener("change", function () { filters[key] = key === "carrier" ? Number(field.value) : field.value; update(); });
      controls.appendChild(field);
    }
    select("运营商", "carrier", [[-1, "全部运营商"], [0, "电信"], [1, "联通"], [2, "移动"]]);
    select("测点排序", "sort", [["loss", "最高丢包率 ↓"], ["rtt", "最高延迟 ↓"], ["original", "报告顺序"]]);
    const gradeButtons = ["零丢包", "0% 以上至 20%", "超过 20%", "无有效数据"].map(function (label, grade) {
      const button = tcpButton("", "ys-tcp-g" + grade, function () {
        filters.grade = filters.grade === grade ? -1 : grade; update();
      });
      button.appendChild(element("span", "", label)); button.appendChild(element("strong"));
      bins.appendChild(button); return button;
    });
    const results = element("div", "ys-tcp-results"), caption = element("p", "ys-route-meta");
    caption.setAttribute("role", "status");
    function update() {
      const carrier = filters.carrier, grade = filters.grade, summary = carrier < 0 ? report.bins : report.byCarrier[carrier];
      const selected = group => carrier < 0 ? group.cells : [group.cells[carrier]];
      const match = (group, filter) => filter === -1 || selected(group).some(cell =>
        filter === 4 ? cell?.loss > 0 : (cell?.grade ?? 3) === filter);
      const groups = report.groups.filter(group => match(group, grade));
      if (filters.sort !== "original") {
        const peak = group => Math.max(...selected(group).map(cell => cell?.[filters.sort] ?? -1));
        groups.sort((a, b) => peak(b) - peak(a));
      }
      gradeButtons.forEach(function (btn, i) {
        btn.lastElementChild.textContent = String(summary[i]);
        btn.setAttribute("aria-pressed", String(i === grade)); btn.hidden = i === 3 && !report.bins[i] && grade !== i;
      });
      all.textContent = "全部地区 " + report.groups.length; all.setAttribute("aria-pressed", String(grade === -1));
      lossy.textContent = "有丢包 " + report.groups.filter(group => match(group, 4)).length;
      lossy.setAttribute("aria-pressed", String(grade === 4));
      caption.textContent = "符合条件的地区 " + groups.length + " 个　·　线路标注 / 平均延迟 / 探测丢包率";
      results.replaceChildren(groups.length ? tcpMatrix(groups, carrier) : element("p", "ys-route-empty", "未找到符合条件的测点。"));
    }
    update();
    root.appendChild(bins); root.appendChild(controls); root.appendChild(caption); root.appendChild(results);
    const footer = element("div", "ys-tcp-footer");
    paragraph(footer, "ys-route-meta", "TcpQuality 线路为原报告标注。探测丢包率不代表业务连接的 TCP 重传率。");
    footer.appendChild(tcpButton("导出完整 PNG", "ys-route-button ys-tcp-export", button => exportTcp(report, button)));
    root.appendChild(footer); return root;
  }
  function component(uuid, mode) {
    const variant = mode === "table" ? "ys-route-inline" : mode === "detail" ? "ys-route-detail" : "ys-route-compact";
    const root = element("div", "ys-route-root " + variant);
    root.dataset.ysRouteRoot = uuid; root.dataset.ysRouteMode = mode;
    root.addEventListener("click", function (event) { event.stopPropagation(); });
    const quality = tcpButton("IP 质量", "ys-route-details-button ys-quality-entry", opener => openRouteDialog(uuid, opener, "quality"));
    quality.setAttribute("aria-haspopup", "dialog");
    if (mode === "table") {
      root.appendChild(tcpEntry(uuid)); root.appendChild(quality); return root;
    }
    if (mode === "detail") root.appendChild(element("h2", "ys-route-section-title", "网络详情"));
    root.appendChild(tcpMini(uuid));
    const summary = element("div", "ys-quality-mini");
    summary.appendChild(element("span", "ys-route-mini-empty", qualitySummary(uuid)));
    summary.appendChild(quality); root.appendChild(summary);
    return root;
  }
  function closeRouteDialog(restoreFocus) {
    const modal = state.modal; if (!modal) return;
    state.modal = null;
    if (modal.element.open && typeof modal.element.close === "function") modal.element.close();
    modal.element.remove(); document.body.classList.remove("ys-route-modal-lock");
    if (restoreFocus) {
      const root = Array.from(document.querySelectorAll(ROOT_SELECTOR)).find(function (item) { return item.dataset.ysRouteRoot === modal.uuid && ["card", "table", "detail"].includes(item.dataset.ysRouteMode); });
      const target = modal.opener && modal.opener.isConnected ? modal.opener : root && root.querySelector(modal.tab === "quality" ? ".ys-quality-entry" : ".ys-tcp-entry");
      if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
    }
  }
  function updateRouteDialog() {
    const modal = state.modal; if (!modal) return;
    const node = state.nodes.get(modal.uuid); if (!node) { closeRouteDialog(false); return; }
    nodeStrip(modal);
    const signature = modal.tab === "quality" ? qualitySignature(modal.uuid) :
      JSON.stringify([tcpSignature(modal.uuid), tcp.reports.get(modal.uuid), state.statusUnavailable, state.canRun, state.pollExpired]);
    if (modal.signature === signature) return;
    // Preserve a draft only while the viewer still owns the configuration form.
    const draft = modal.body.querySelector(".ys-quality-key");
    if (draft && draft.value && state.qualityCanRun === true) return;
    if (draft) draft.value = "";
    const previous = modal.body.querySelector(ROOT_SELECTOR), scrollTop = modal.body.scrollTop || 0;
    const expanded = previous ? Array.from(previous.querySelectorAll("details[open]")).map(function (details) { return details.dataset.ysRouteExpansion; }) : [];
    const active = document.activeElement, focusedDetails = active && typeof active.closest === "function" ? active.closest("details") : null;
    const focusedButton = previous && active && previous.contains(active) ? Array.from(previous.querySelectorAll("button")).indexOf(active) : -1;
    const focusedKey = previous && active && previous.contains(active) && active.classList.contains("ys-quality-key");
    const root = modal.tab === "quality" ? qualityComponent(modal.uuid) : tcpComponent(modal);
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
    refreshStatus(true);
  }
  function openRouteDialog(uuid, opener, tab) {
    const node = state.nodes.get(uuid); if (!node) return;
    closeRouteDialog(false);
    const dialog = element("dialog", "ys-route-root ys-route-modal"); dialog.dataset.ysRouteModal = uuid;
    dialog.setAttribute("aria-labelledby", "ys-route-modal-title");
    const header = element("div", "ys-route-modal-header"), titles = element("div");
    const title = element("h2", "ys-route-modal-title", (node.name || "服务器") + " · 网络详情"); title.id = "ys-route-modal-title";
    titles.appendChild(title); header.appendChild(titles);
    const close = element("button", "ys-route-button ys-route-modal-close", "关闭"); close.type = "button"; close.setAttribute("aria-label", "关闭网络详情");
    close.addEventListener("click", function () { closeRouteDialog(true); }); header.appendChild(close); dialog.appendChild(header);
    const strip = element("section", "ys-nodequality-strip"); dialog.appendChild(strip);
    const tabs = element("div", "ys-route-tabs"); tabs.setAttribute("role", "tablist"); tabs.setAttribute("aria-label", "网络详情类别");
    [["tcpquality", "三网质量"], ["quality", "IP 质量"]].forEach(function (entry) { const button = element("button", "ys-route-tab", entry[1]);
      button.type = "button"; button.id = "ys-route-tab-" + entry[0]; button.dataset.ysTab = entry[0]; button.setAttribute("role", "tab"); button.setAttribute("aria-controls", "ys-route-tabpanel");
      button.addEventListener("click", function () { switchDialogTab(entry[0], false); });
      button.addEventListener("keydown", function (event) {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const keys = Array.from(tabs.querySelectorAll("button")).filter(b => !b.hidden).map(b => b.dataset.ysTab);
        const index = keys.indexOf(entry[0]) + (event.key === "ArrowLeft" ? -1 : 1);
        switchDialogTab(event.key === "Home" ? "tcpquality" : event.key === "End" ? "quality" : keys[(index + keys.length) % keys.length], true);
      }); tabs.appendChild(button); }); dialog.appendChild(tabs);
    const body = element("div", "ys-route-modal-body"); dialog.appendChild(body);
    dialog.addEventListener("cancel", function (event) { event.preventDefault(); closeRouteDialog(true); });
    dialog.addEventListener("close", function () { if (state.modal && state.modal.element === dialog) closeRouteDialog(true); });
    dialog.addEventListener("click", function (event) { if (event.target === dialog) closeRouteDialog(true); });
    document.body.appendChild(dialog); state.modal = { uuid: uuid, element: dialog, body: body, strip, tabs: tabs, tab: tab || "tcpquality", opener: opener, signature: "" };
    switchDialogTab(tab || "tcpquality", false); document.body.classList.add("ys-route-modal-lock");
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
    const signature = JSON.stringify([mode, qualitySummary(uuid), tcpSignature(uuid)]);
    const existing = Array.from(document.querySelectorAll(ROOT_SELECTOR)).find(function (root) { return root.dataset.ysRouteRoot === uuid && root.dataset.ysRouteMode === mode; });
    const correctHost = existing && (placement === "after" ? existing.parentElement === host.parentElement && host.nextElementSibling === existing : existing.parentElement === host);
    if (existing && existing.dataset.ysRouteSignature === signature && existing.isConnected && correctHost) return existing;
    const root = component(uuid, mode); root.dataset.ysRouteSignature = signature;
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
    const signature = JSON.stringify([nodeStatus(null), nodeEnabled(null), nodeBusy(null), state.canRun,
      qualityBusy(null), state.qualityCanRun, state.qualityUnavailable, state.qualityMessages.get("all"), tcpSignature(null)]);
    if (toolbar && toolbar.dataset.signature === signature) {
      if (toolbar.nextElementSibling !== firstMount) firstMount.insertAdjacentElement("beforebegin", toolbar);
      return;
    }
    const next = element("section", "ys-route-root ys-route-toolbar"); next.dataset.ysRouteToolbar = "true"; next.dataset.signature = signature;
    next.setAttribute("aria-label", "网络检测管理");
    next.appendChild(element("strong", "ys-route-section-title", "网络检测"));
    next.appendChild(nodeToolbar()); next.appendChild(tcpControls(null)); next.appendChild(qualityControls(null, true));
    next.appendChild(tcpButton("刷新结果", "ys-route-button ys-route-button-secondary", function () {
      state.messages.clear(); tcp.messages.clear(); state.pollUntil = 0; state.pollExpired = false;
      refresh(true); refreshStatus(true); refreshQuality(true);
    }));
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
      // Leave user remarks and historical measurements untouched; only the theme owns that markup.
      const next = new Map();
      Object.entries(envelope.result).forEach(function ([uuid, node]) {
        if (node && typeof node === "object" && uuid.length <= 128) next.set(uuid, { name: text(node.name, 160) });
      });
      state.nodes = next; schedule();
    } catch (_) { /* An unreachable panel must not disturb the theme. */ }
    finally { state.fetching = false; }
  }
  function normalizeJobs(jobs, tcpOnly) {
    if (!Array.isArray(jobs)) return [];
    const directions = tcpOnly ? ["tcpquality"] : ["nodequality"];
    return jobs.slice(0, 2000).filter(function (job) { return job && typeof job.id === "string" && typeof job.uuid === "string" && directions.includes(job.direction) && ["queued", "running", "succeeded", "failed"].includes(job.status); }).map(function (job) {
      return { id: text(job.id, 128), uuid: text(job.uuid, 128), direction: job.direction, status: job.status, created_at: text(job.created_at, 64), started_at: text(job.started_at, 64), finished_at: text(job.finished_at, 64), error: text(job.error, 512),
        stage: ["queued", "collecting", "upload_pending", "completed", "interrupted", "failed", "timed_out"].includes(job.stage) ? job.stage : "",
        progress: Number.isInteger(job.progress) && job.progress >= 0 && job.progress <= 100 ? job.progress : null,
        heartbeat_at: text(job.heartbeat_at, 64), hard_deadline: text(job.hard_deadline, 64),
        elapsed_seconds: Number.isInteger(job.elapsed_seconds) && job.elapsed_seconds >= 0 ? job.elapsed_seconds : null,
        official_report_url: safeOfficialReportURL(job.official_report_url),
        report_expires_at: text(job.report_expires_at, 64),
        report_state: ["available", "expired", "revoked", "unavailable"].includes(job.report_state) ? job.report_state : "unavailable" };
    });
  }
  function arrangePoll() {
    if (state.pollTimer) return;
    if (!tcpRunning(null) && !state.jobs.some(function (job) { return ACTIVE.has(job.status); })) { state.pollUntil = 0; state.pollExpired = false; return; }
    if (!state.pollUntil) state.pollUntil = Date.now() + 900000;
    if (Date.now() >= state.pollUntil) { state.pollExpired = true; schedule(); return; }
    state.pollTimer = window.setTimeout(function () { state.pollTimer = 0; if (document.hidden) { arrangePoll(); return; } refreshStatus(true); }, 3000);
  }
  async function refreshStatus(force) {
    if (state.statusFetching || (!force && Date.now() - state.statusAt < 55000)) return;
    state.statusFetching = true; state.statusAt = Date.now();
    try {
      const detail = instanceID(location.href), result = await requestJSON("/api/yunshao/routes/status" + (detail ? "?uuid=" + encodeURIComponent(detail) : "")), body = result.body;
      if (tcp.refreshPending || detail !== instanceID(location.href)) { tcp.refreshPending = true; return; }
      if (!result.response.ok || !body || !Array.isArray(body.jobs)) {
        state.statusUnavailable = true;
        if (result.response.status === 401 || result.response.status === 403) { state.canRun = false; state.jobs = []; state.nodequalityAvailable = false; state.nodequalityIDs = null; readTcpStatus({}); }
        return;
      }
      readTcpStatus(body);
      state.statusUnavailable = false; state.canRun = body.can_run === true;
      state.nodequalityAvailable = body.nodequality_available === true;
      state.nodequalityIDs = Array.isArray(body.nodequality_available_ids) ? new Set(body.nodequality_available_ids) : null;
      // The most recent task and the most recent successful official report may be different jobs.
      const latest = Object.entries(body.nodequality_jobs || {}).filter(([id, job]) => id === job?.uuid).map(([, job]) => job);
      const allJobs = latest.concat(body.full_report_job || [], body.jobs, Array.isArray(body.full_reports) ? body.full_reports : [], body.full_report || []);
      const normalized = normalizeJobs(allJobs);
      const byId = new Map();
      for (const job of normalized) {
        const existing = byId.get(job.id);
        if (!existing || (existing.report_state !== "revoked" && job.report_state !== "unavailable")) byId.set(job.id, job);
      }
      state.jobs = Array.from(byId.values());
    } catch (_) { state.statusUnavailable = true; }
    finally {
      state.statusFetching = false; schedule(); arrangePoll();
      if (tcp.refreshPending) { tcp.refreshPending = false; refreshStatus(true); }
    }
  }
  async function requestRun(uuid) {
    const scope = uuid || "all"; if (!nodeEnabled(uuid)) return;
    state.submitting.add(scope); state.messages.delete(scope); schedule();
    try {
      const request = uuid ? { uuid: uuid, direction: "nodequality" } : { all: true, direction: "nodequality" };
      const result = await requestJSON("/api/yunshao/routes/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) });
      if (result.response.status === 401 || result.response.status === 403) { state.canRun = false; state.messages.set(scope, "请先登录面板管理员账号，再手动检测。"); }
      else if (!result.response.ok || !result.body || result.body.status !== "success") { state.messages.set(scope, result.response.status === 409 ? "已有检测任务，请刷新查看进度。" : "暂时无法启动检测，请稍后重试。"); }
      else {
        const jobs = normalizeJobs(result.body.jobs), updated = new Map(jobs.map(function (job) { return [job.id, job]; }));
        // A newly returned task takes precedence over old tasks created during the same second.
        state.jobs.forEach(function (job) { if (!updated.has(job.id)) updated.set(job.id, job); }); state.jobs = Array.from(updated.values()); state.canRun = true; state.statusUnavailable = false;
        state.pollExpired = false; state.pollUntil = Date.now() + 900000;
        if (!jobs.length) state.messages.set(scope, "暂无可提交的 NodeQuality 任务。");
        if (state.statusFetching) tcp.refreshPending = true;
        else refreshStatus(true);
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
        state.qualityUnavailable = true;
        if ([401, 403].includes(result.response.status)) {
          state.qualityCanRun = false; state.qualityConfigured = false;
          state.quality.clear(); state.qualityMessages.clear(); state.qualitySchedule = null;
        }
        return;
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
  window.YunShaoRoutes = Object.freeze({ refresh: function () { refresh(true); refreshStatus(true); refreshQuality(true); }, render: schedule });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true }); else start();
})();
