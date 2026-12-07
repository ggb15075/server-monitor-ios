/* YunShao route display for the existing Komari theme. No credentials are stored. */
(function () {
  "use strict";
  if (window.YunShaoRoutes) return;

  const BACKBONES = Object.freeze({
    AS58807: ["中国移动", "CMIN2 / CMI2", true, "mobile"],
    AS58453: ["中国移动", "CMI", false, "mobile"],
    AS4809: ["中国电信", "CN2（GT / GIA）", true, "telecom"],
    AS36678: ["中国电信", "CTGNet / CTG", true, "telecom"],
    AS4134: ["中国电信", "ChinaNet（163 骨干网）", false, "telecom"],
    AS9929: ["中国联通", "CUII（A 网）", true, "unicom"],
    AS10099: ["中国联通", "CUG", true, "unicom"],
    AS4837: ["中国联通", "China169（骨干网）", false, "unicom"]
  });
  const DIRECTIONS = Object.freeze([
    { key: "forward", title: "去程", caption: "国内测点 → VPS", marker: "yunshao-forward-v1" },
    { key: "returnRoute", title: "回程", caption: "VPS → 国内目标", marker: "yunshao-route-v1" }
  ]);
  const ROOT_SELECTOR = "[data-ys-route-root]";
  const state = { nodes: new Map(), fetchedAt: 0, fetching: false, timer: 0, path: location.pathname };
  const dateFormat = new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false
  });

  function text(value, max) { return typeof value === "string" ? value.trim().slice(0, max) : ""; }
  function asn(value) {
    if (typeof value !== "string") return null;
    const match = /^(?:AS)?([0-9]{1,10})$/i.exec(value.trim());
    if (!match) return null;
    const number = Number(match[1]);
    return number > 0 && number <= 4294967295 ? "AS" + number : null;
  }
  function parseMeasurement(remark, marker) {
    const startMarker = "[" + marker + "]", endMarker = "[/" + marker + "]";
    const start = remark.indexOf(startMarker);
    if (start < 0) return null;
    const end = remark.indexOf(endMarker, start + startMarker.length);
    if (end < 0) return null;
    try {
      const wire = JSON.parse(remark.slice(start + startMarker.length, end));
      if (!wire || wire.schema !== 1 || typeof wire.checked_at !== "string" ||
          !Number.isFinite(Date.parse(wire.checked_at)) || !Array.isArray(wire.paths)) return null;
      const seen = new Set(), paths = [];
      wire.paths.slice(0, 3).forEach(function (path) {
        if (!path || typeof path !== "object" || !Array.isArray(path.evidence) ||
            typeof path.reached_target !== "boolean") return;
        const carrier = text(path.carrier, 32), target = text(path.target, 128);
        if (!carrier || !target || seen.has(carrier + "|" + target)) return;
        seen.add(carrier + "|" + target);
        const evidence = Array.from(new Set(path.evidence.slice(0, 32).map(asn).filter(Boolean)));
        paths.push({ carrier: carrier, target: target, evidence: evidence,
          source: text(path.source, 256), reached: path.reached_target });
      });
      if (!paths.length) return null;
      return { checkedAt: Date.parse(wire.checked_at), ipVersion: /^(4|ipv4)$/i.test(wire.ip_version) ? "IPv4" :
        /^(6|ipv6)$/i.test(wire.ip_version) ? "IPv6" : "协议未提供", paths: paths };
    } catch (_) { return null; }
  }
  function parseRemark(remark) {
    if (typeof remark !== "string" || remark.length > 65536) return { forward: null, returnRoute: null };
    return { forward: parseMeasurement(remark, DIRECTIONS[0].marker),
      returnRoute: parseMeasurement(remark, DIRECTIONS[1].marker) };
  }
  function element(tag, className, content) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined) node.textContent = content;
    return node;
  }
  function paragraph(parent, className, content) { parent.appendChild(element("p", className, content)); }
  function directionPanel(direction, report, detailed) {
    const panel = element("section", "ys-route-direction ys-route-" + direction.key);
    panel.setAttribute("aria-label", direction.title + "线路");
    const heading = element("div", "ys-route-heading");
    heading.appendChild(element("strong", "ys-route-title", direction.title));
    heading.appendChild(element("span", "ys-route-caption", direction.caption));
    panel.appendChild(heading);
    if (!report) {
      paragraph(panel, "ys-route-empty", direction.title + "未检测");
      if (detailed) paragraph(panel, "ys-route-meta", direction.key === "forward" ?
        "等待国内测点向 VPS 发起探测。" : "等待 VPS 向国内目标发起探测。");
      return panel;
    }
    const stale = Date.now() - report.checkedAt > 48 * 60 * 60 * 1000;
    if (stale) panel.classList.add("ys-route-stale");
    paragraph(panel, "ys-route-meta", report.ipVersion + " · " + dateFormat.format(new Date(report.checkedAt)));
    if (stale) paragraph(panel, "ys-route-warning", "超过 48 小时 · 待重测，下方为上次结果");
    const hasCN2 = report.paths.some(function (path) { return path.evidence.includes("AS4809"); });
    const hasEvidence = report.paths.every(function (path) { return path.evidence.length > 0; });
    paragraph(panel, "ys-route-cn2" + (hasCN2 ? " ys-route-cn2-found" : ""),
      hasCN2 ? "观察到 CN2 · AS4809" : hasEvidence ? "未观察到 CN2" : "CN2 待确认");
    report.paths.forEach(function (path) {
      const group = element("div", "ys-route-path");
      paragraph(group, "ys-route-carrier", path.carrier + (direction.key === "forward" ? "测点" : "目标"));
      const backbones = path.evidence.filter(function (number) { return Object.hasOwn(BACKBONES, number); });
      if (!backbones.length) paragraph(group, "ys-route-empty", "无法判断 · 未识别到表内 ASN");
      backbones.forEach(function (number) {
        const backbone = BACKBONES[number], row = element("div", "ys-route-network ys-route-" + backbone[3]);
        const identity = element("div", "ys-route-identity");
        identity.appendChild(element("span", "ys-route-name", number + " · " + backbone[1]));
        identity.appendChild(element("span", "ys-route-owner", backbone[0]));
        row.appendChild(identity);
        row.appendChild(element("span", "ys-route-tier", backbone[2] ? "精品" : "普通"));
        group.appendChild(row);
      });
      if (direction.key === "forward" || detailed) paragraph(group, "ys-route-meta", "来源：" +
        (path.source || (direction.key === "forward" ? "测点未提供" : "VPS 本机")));
      if (detailed) {
        paragraph(group, "ys-route-target", "目标：" + path.target);
        paragraph(group, path.reached ? "ys-route-meta" : "ys-route-warning",
          path.reached ? "已到达目标" : "未确认到达目标 · 已显示可见网段");
        if (path.evidence.length) paragraph(group, "ys-route-evidence", path.evidence.join(" → "));
      } else if (!path.reached) paragraph(group, "ys-route-warning", "未确认到达目标");
      panel.appendChild(group);
    });
    return panel;
  }
  function component(uuid, report, detailed) {
    const root = element("div", "ys-route-root" + (detailed ? " ys-route-detail" : " ys-route-compact"));
    root.dataset.ysRouteRoot = uuid;
    root.dataset.ysRouteMode = detailed ? "detail" : "card";
    if (detailed) root.appendChild(element("h2", "ys-route-section-title", "线路检测"));
    const directions = element("div", "ys-route-directions");
    DIRECTIONS.forEach(function (direction) { directions.appendChild(directionPanel(direction, report[direction.key], detailed)); });
    root.appendChild(directions);
    if (detailed) {
      paragraph(root, "ys-route-note", "按实际观察到的 ASN 展示网络。“精品 / 普通”表示该 ASN 的网络分类；AS4809 表示 CN2，单凭 ASN 无法区分 GT 与 GIA。");
      paragraph(root, "ys-route-note", "去程仅代表所标注的国内测点，回程仅代表所列国内目标。线路可能随时间、目的地和协议变化。");
    }
    return root;
  }
  function instanceID(href) {
    try {
      const url = new URL(href, location.href);
      if (url.origin !== location.origin) return null;
      const match = /^\/instance\/([^/]+)\/?$/.exec(url.pathname);
      return match ? decodeURIComponent(match[1]) : null;
    } catch (_) { return null; }
  }
  function cardHost(anchor, uuid) {
    // The active Komari theme exposes a UUID card and a vertical child whose first item is its header.
    const card = document.getElementById(uuid);
    if (card && card.classList.contains("km-node-card") && card.contains(anchor) && card.firstElementChild) {
      return { host: card.firstElementChild, placement: "after-header" };
    }
    // Semantic fallbacks keep other compatible themes usable without guessing arbitrary layout wrappers.
    const explicit = document.getElementById(uuid) || document.querySelector('[data-uuid="' + CSS.escape(uuid) + '"]');
    if (explicit && explicit.contains(anchor) && explicit !== document.body) return { host: explicit, placement: "append" };
    const semantic = anchor.closest("article, [data-slot='card'], [data-card], .server-card, .node-card");
    if (semantic && semantic !== document.body) return { host: semantic, placement: "append" };
    // Do not guess layout wrappers: attaching immediately after the node link is a safe fallback.
    return { host: anchor, placement: "after" };
  }
  function installAt(host, uuid, detailed, placement) {
    const node = state.nodes.get(uuid);
    if (!node) return;
    const report = parseRemark(node.remark);
    const signature = JSON.stringify(report) + "|" + detailed + "|" + Math.floor(Date.now() / 60000);
    const existing = Array.from(document.querySelectorAll(ROOT_SELECTOR)).find(function (root) {
      return root.dataset.ysRouteRoot === uuid && root.dataset.ysRouteMode === (detailed ? "detail" : "card");
    });
    if (existing && existing.dataset.ysRouteSignature === signature && existing.isConnected) return;
    const root = component(uuid, report, detailed);
    root.dataset.ysRouteSignature = signature;
    if (existing) existing.replaceWith(root);
    else if (placement === "after") host.insertAdjacentElement("afterend", root);
    else if (placement === "after-header") host.insertBefore(root, host.children[1] || null);
    else host.appendChild(root);
  }
  function render() {
    state.timer = 0;
    if (location.pathname !== state.path) {
      state.path = location.pathname;
      document.querySelectorAll(ROOT_SELECTOR).forEach(function (root) { root.remove(); });
    }
    const detail = instanceID(location.href);
    document.querySelectorAll(ROOT_SELECTOR).forEach(function (root) {
      if (!state.nodes.has(root.dataset.ysRouteRoot) ||
          (detail ? root.dataset.ysRouteMode !== "detail" || root.dataset.ysRouteRoot !== detail : root.dataset.ysRouteMode !== "card")) root.remove();
    });
    if (detail) {
      const header = document.querySelector(".km-instance-header");
      if (header) installAt(header, detail, true, "append");
      else {
        const heading = document.querySelector("main h1, h1");
        if (heading && !heading.closest(ROOT_SELECTOR)) installAt(heading, detail, true, "after");
      }
      return;
    }
    const installed = new Set();
    document.querySelectorAll("a[href*='/instance/']").forEach(function (anchor) {
      const uuid = instanceID(anchor.href);
      if (!uuid || installed.has(uuid) || anchor.closest(ROOT_SELECTOR)) return;
      installed.add(uuid);
      const mount = cardHost(anchor, uuid);
      installAt(mount.host, uuid, false, mount.placement);
    });
  }
  function schedule() { if (!state.timer) state.timer = window.setTimeout(render, 100); }
  function ownMutation(record) {
    if (record.target instanceof Element && record.target.closest(ROOT_SELECTOR)) return true;
    const changed = Array.from(record.addedNodes).concat(Array.from(record.removedNodes));
    return changed.length > 0 && changed.every(function (node) {
      return node instanceof Element && (node.matches(ROOT_SELECTOR) || !!node.closest(ROOT_SELECTOR));
    });
  }
  async function refresh(force) {
    if (state.fetching || (!force && Date.now() - state.fetchedAt < 55000)) return;
    state.fetching = true;
    state.fetchedAt = Date.now();
    const controller = new AbortController(), timeout = window.setTimeout(function () { controller.abort(); }, 12000);
    try {
      const response = await fetch("/api/rpc2", {
        method: "POST", credentials: "same-origin", cache: "no-store", signal: controller.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", id: "yunshao-route-display", method: "common:getNodes", params: {} })
      });
      if (!response.ok) return;
      const envelope = await response.json();
      if (!envelope || envelope.error || !envelope.result || typeof envelope.result !== "object" || Array.isArray(envelope.result)) return;
      const next = new Map();
      Object.entries(envelope.result).forEach(function (entry) {
        const uuid = entry[0], node = entry[1];
        if (node && typeof node === "object" && uuid.length <= 128) next.set(uuid, { remark: text(node.public_remark, 65536) });
      });
      // Never retain node objects: the RPC response may contain unrelated agent fields.
      state.nodes = next;
      schedule();
    } catch (_) { /* A missing session or an unreachable panel must not disturb the theme. */ }
    finally { window.clearTimeout(timeout); state.fetching = false; }
  }
  function start() {
    new MutationObserver(function (records) {
      if (records.some(function (record) { return !ownMutation(record); })) schedule();
    }).observe(document.body, { childList: true, subtree: true });
    window.addEventListener("popstate", schedule);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) { schedule(); refresh(false); } });
    window.setInterval(function () { if (!document.hidden) { schedule(); refresh(false); } }, 60000);
    refresh(true);
    schedule();
  }
  window.YunShaoRoutes = Object.freeze({ refresh: function () { refresh(true); }, render: schedule, parseRemark: parseRemark });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
  else start();
})();
