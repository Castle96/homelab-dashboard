(() => {
  'use strict';

  const state = {
    view: "catalog",
    snapshot: null,
    config: null,
    sshKey: null,
    events: [],
    transfers: [],
    notifications: [],
    notifUnread: 0,
    sseLive: false,
    scanning: false,
    selectedNodeId: null,
    podmanTab: "containers",
    podmanCache: {},
    podmanLoading: false,
    appSearch: "",
    appHostFilter: "all",
    deviceFilter: "all",
    deviceSearch: "",
    activityFilter: "all",
    pushFiles: [],
    pushTargets: new Set(),
    pushTransport: "auto",
    pushDest: "~/incoming",
    pushRunning: false,
    lastPushResult: null,
    automations: null,
    cmdTargets: new Set(),
    cmdText: "",
    cmdRunning: false,
    lastCmdRun: null,
    fleetUpdates: null,
    fleetUpdatesLoading: false,
    route: "catalog",
    nodeTab: "overview",
    catalog: null,
    catalogLoading: false,
    catalogError: "",
    catalogSearch: "",
    catalogStatus: "all",
    catalogTag: "all",
    life: null,
    lifeLoading: false,
    lifeError: "",
    lifeTab: "today",
    lifeUserId: null,
  };

  function esc(v) {
    return String(v != null ? v : "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtBytes(n) {
    let x = Number(n || 0);
    const units = ["B", "KB", "MB", "GB", "TB"];
    for (let i = 0; i < units.length; i++) {
      if (x < 1024) return x + " " + units[i];
      x /= 1024;
    }
    return x.toFixed(1) + " TB";
  }

  function fmtRelTime(ts) {
    if (!ts) return "";
    const diff = Date.now() - ts * 1000;
    const m = Math.floor(diff / 60000);
    if (m < 1) return "just now";
    const h = Math.floor(diff / 3600000);
    if (h < 24) return h + "h " + (m % 60) + "min ago";
    const d = Math.floor(h / 24);
    return d + "d " + (h % 24) + "h ago";
  }

  function fmtUptime(seconds) {
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = seconds % 60;
    return h + "h " + m + "m " + s + "s";
  }

  function fmtClock(ts) {
    const d = new Date(ts * 1000);
    return d.getHours().toString().padStart(2, "0") + ":" + d.getMinutes().toString().padStart(2, "0");
  }

  function toast(msg, type) {
    const container = document.getElementById("toasts");
    const toast = document.createElement("div");
    toast.className = "toast " + (type || "info");
    toast.textContent = msg;
    container.appendChild(toast);
    setTimeout(function () { toast.remove(); }, 5000);
  }

  function copyText(text) {
    navigator.clipboard.writeText(text).then(function () { toast("Copied!"); })
      .catch(function () { prompt("Copy this:", text); });
  }

  async function api(path, opts) {
    opts = opts || {};
    const url = path.startsWith("/") ? path : "/api" + path;
    const init = {};
    if (opts.method) init.method = opts.method;
    if (opts.body !== undefined) init.body = typeof opts.body === "string" ? opts.body : JSON.stringify(opts.body);
    if (opts.headers) init.headers = opts.headers;
    try {
      const res = await fetch(url, init);
      if (!res.ok) throw new Error("" + res.status + " " + res.statusText);
      const ctype = res.headers.get("content-type");
      if (ctype && ctype.includes("application/json")) return await res.json();
      return await res.text();
    } catch (e) {
      toast(e.message, "error");
      throw e;
    }
  }

  function openModal(title, bodyHtml) {
    document.getElementById("modal-title").textContent = title;
    document.getElementById("modal-body").innerHTML = bodyHtml;
    document.getElementById("modal-backdrop").classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }

  function closeModal() {
    document.getElementById("modal-backdrop").classList.add("hidden");
    document.body.style.overflow = "";
  }

  function updateChrome() {
    const snap = state.snapshot;
    const sum = snap ? (snap.summary || {}) : {};
    const tn = snap ? (snap.tailnet || {}) : {};

    document.getElementById("badge-devices").textContent = (sum.devices_online || 0) + "/" + (sum.devices_total || 0);
    document.getElementById("badge-podman").textContent = (sum.containers_running || 0) + "/" + (sum.containers_total || 0);

    var alertBadge = document.getElementById("badge-alerts");
    if (alertBadge) alertBadge.textContent = state.notifUnread > 0 ? state.notifUnread : "0";
    var eventsBadge = document.getElementById("badge-events");
    if (eventsBadge) eventsBadge.textContent = state.events.length;
    var catBadge = document.getElementById("badge-catalog");
    if (catBadge && state.catalog && state.catalog.counts) {
      catBadge.textContent = (state.catalog.counts.online || 0) + "/" + (state.catalog.counts.declared || 0);
    }

    document.getElementById("tailnet-subtitle").textContent = tn.magic_dns_suffix || "Tailnet Control";
    document.getElementById("owner-line").textContent = "Owner: " + (tn.owner_email || "kcastle96@gmail.com");

    var exclCount = (snap && snap.excluded ? snap.excluded.length : 0);
    var exclEl = document.getElementById("excluded-line");
    if (exclCount) exclEl.textContent = exclCount + " excluded (iPhone / other users)";
    else exclEl.textContent = "iPhone excluded automatically";

    var pill = document.getElementById("sse-pill");
    var lbl = document.getElementById("sse-label");
    if (state.sseLive) {
      pill.classList.add("live");
      lbl.textContent = "LIVE \u00b7 Auto-updating";
    } else {
      pill.classList.remove("live");
      lbl.textContent = "Connecting";
    }

    var rescanBtn = document.getElementById("btn-rescan");
    rescanBtn.disabled = state.scanning;
    rescanBtn.querySelector("svg").classList.toggle("spin", state.scanning);
    rescanBtn.querySelector("span").textContent = state.scanning ? "Scanning..." : "Rescan";

    var syncEl = document.getElementById("sync-time");
    if (snap && snap.last_port_scan) syncEl.textContent = "Synced " + fmtRelTime(snap.last_port_scan);
    else if (snap && snap.last_tailnet_scan) syncEl.textContent = "Tailnet " + fmtRelTime(snap.last_tailnet_scan);

    var titles = {
      fleet: ["Observatory Fleet", "Auto-discovered tailnet machines, apps, and live service status"],
      catalog: ["Star Chart", "Declared services from services.toml, matched against discovery, with drift"],
      life: ["Life & Crew", "Household chores, rewards, pets, vehicles, and life admin"],
      nodes: ["Orbital Nodes", "Inspect containers, manage images, deploy workloads, and check host metrics"],
      files: ["Signal Relay", "Broadcast files across tailnet nodes via Taildrop or SCP over SSH"],
      ops: ["Mission Control", "Policies, fleet commands, and update notifications"],
    };
    var t = (titles[state.route] || titles.catalog)[0];
    var sub = (titles[state.route] || titles.catalog)[1];
    document.getElementById("page-title").textContent = t;
    document.getElementById("page-sub").textContent = sub;

    document.querySelectorAll(".nav-item").forEach(function (b) {
      b.classList.toggle("active", b.dataset.view === state.route);
    });
  }

  function navigate(hash) {
    var h = hash || "catalog";
    if (h === "apps") h = "catalog";
    state.route = h;
    var routeParts = h.split("/");
    if (h.startsWith("#node/")) {
      state.route = "nodes";
      if (routeParts[2]) state.selectedNodeId = routeParts[1];
      if (routeParts[3]) state.nodeTab = routeParts[2];
    } else {
      state.selectedNodeId = null;
      state.nodeTab = "overview";
    }
    state.view = h;
    switchView();
  }

  function switchView(view) {
    state.view = view || state.route;
    document.getElementById("sidebar").classList.remove("open");
    updateChrome();
    render();
    if (state.route === "catalog" && !state.catalogLoading) loadCatalog();
    if (state.route === "life" && !state.life) loadLife();
  }

  async function loadInitial() {
    try {
      var res = await api("/api/snapshot");
      if (res && res.devices) {
        state.snapshot = res;
        state.notifUnread = res.notification_unread || 0;
      }
    } catch (e) {
      toast(e.message, "error");
    }
    connectSSE();
  }

  function connectSSE() {
    if (state.sseLive) return;
    state.sseLive = true;
    updateChrome();
    var es = new EventSource("/api/events");
    es.addEventListener("snapshot", function (e) {
      try {
        state.snapshot = JSON.parse(e.data);
        if (state.route === "catalog") refreshCatalogIfIdle();
        else render();
      } catch (err) {}
    });
    es.addEventListener("scan_state", function (e) {
      try {
        var d = JSON.parse(e.data);
        state.scanning = !!d.scanning;
        updateChrome();
      } catch (err) {}
    });
    es.addEventListener("event", function (e) {
      try {
        state.events.unshift(JSON.parse(e.data));
        if (state.events.length > 200) state.events.pop();
      } catch (err) {}
    });
    es.addEventListener("notification", function (e) {
      try {
        var d = JSON.parse(e.data);
        state.notifUnread = (state.notifUnread || 0) + 1;
        updateChrome();
        toast(d.message, d.severity);
      } catch (err) {}
    });
    es.onerror = function () {
      state.sseLive = false;
      updateChrome();
    };
  }

  function render() {
    var content = document.getElementById("content");
    if (!state.snapshot) {
      content.innerHTML = "<div class='empty'>Connecting to local Tailscale daemon and scanning fleet...</div>";
      return;
    }
    if (state.view === "fleet") content.innerHTML = renderFleet();
    else if (state.view === "catalog") content.innerHTML = renderCatalog();
    else if (state.view === "life") content.innerHTML = renderLife();
    else if (state.view === "nodes") content.innerHTML = renderNodes();
    else if (state.view === "files") content.innerHTML = renderFiles();
    else if (state.view === "ops") content.innerHTML = renderOps();
    else content.innerHTML = "<div class='empty'>Unknown view: " + state.view + "</div>";
    bindViewEvents();
  }

  function renderFleet() {
    var snap = state.snapshot;
    var sum = snap ? (snap.summary || {}) : {};
    var tn = snap ? (snap.tailnet || {}) : {};
    var appsCount = 0;
    if (snap && snap.apps) for (var i = 0; i < snap.apps.length; i++) { var a = snap.apps[i]; if (a.apps) appsCount += a.apps.length; }

    var html = "<div class='kpi-card'><div>Devices: " + (sum.devices_total || 0) + "</div>";
    html += "<div class='kpi-bar'><div style='width:" + (sum.devices_online / Math.max(sum.devices_total, 1) * 100) + "%'></div></div></div>";
    html += "<div class='kpi-card'><div>Apps: " + appsCount + "</div>";
    html += "<div class='kpi-bar'><div style='width:" + (sum.apps_total / Math.max(appsCount, 1) * 100) + "%'></div></div></div>";
    html += "<div class='kpi-card'><div>Unread: " + (state.notifUnread > 0 ? state.notifUnread : "0") + "</div></div>";
    html += "<div class='exceptions'><div>Offline: " + (sum.devices_total - sum.devices_online || 0) + "</div>";
    html += "<div>Pending: <button class='btn btn-sm' data-goto='ops'>Automate & Alert</button></div></div>";
    html += "<div class='device-grid'>" + deviceCards(8) + "</div>";
    return html;
  }

  function deviceCards(count) {
    var html = "";
    var devices = state.snapshot ? state.snapshot.devices : [];
    for (var i = 0; i < Math.min(devices.length, count); i++) {
      var d = devices[i];
      var online = d.online ? "ONLINE" : "OFFLINE";
      html += "<div class='device-card'><span>" + esc(d.name) + " (" + online + ")</span></div>";
    }
    return html;
  }

  function appLinkUrl(u) {
    var url = String(u || "").trim();
    return /^https?:\/\//i.test(url) ? url : "";
  }

  function renderNodes() {
    var dev = state.selectedNodeId ? state.snapshot ? state.snapshot.devices ? state.snapshot.devices[state.selectedNodeId] : null : null : null;
    if (!dev) return "<div class='empty'>Select a node from the fleet view.</div>";
    var mode = dev.pve_configured ? "proxmox" : dev.containers_running > 0 ? "containers" : "homeassistant";
    var html = "<div class='nodes-view'><div class='node-header'><span>" + esc(dev.name) + "</span>";
    html += "<button class='btn btn-sm' onclick='testSSH(" + esc(dev.id) + ")'>SSH Test</button></div>";
    html += "<div class='node-tabs'>";
    html += "<button class='node-tab " + (state.nodeTab === "overview" ? "active" : "") + "' onclick='setNodeTab(\"overview\")'>Overview</button>";
    html += "<button class='node-tab " + (state.nodeTab === "containers" ? "active" : "") + "' onclick='setNodeTab(\"containers\")'>Containers</button>";
    html += "<button class='node-tab " + (state.nodeTab === "proxmox" ? "active" : "") + "' onclick='setNodeTab(\"proxmox\")'>Proxmox</button>";
    html += "<button class='node-tab " + (state.nodeTab === "updates" ? "active" : "") + "' onclick='setNodeTab(\"updates\")'>Updates</button>";
    html += "<button class='node-tab " + (state.nodeTab === "settings" ? "active" : "") + "' onclick='setNodeTab(\"settings\")'>Settings & SSH</button>";
    html += "</div><div class='node-content' id='node-content-" + esc(dev.id) + "'>Loading...</div></div>";
    return html;
  }

  function setNodeTab(tab) {
    state.nodeTab = tab;
    render();
  }

  function renderFiles() {
    return "<div class='files-view'><h2>File Push</h2><p>Drag & drop files here or use the button below.</p><button class='btn btn-ghost' data-pick-files>Select Files</button><input type='file' id='file-input' multiple style='display:none;'></div>";
  }

  function renderOps() {
    return "<div class='ops-view'><div class='alert-inbox'><h3>Alert Inbox</h3><div id='alert-list'>Loading alerts...</div></div><div class='policies-section'><h3>Policies</h3><p>Policy table loaded from /api/automations</p></div><div class='fleet-command'><h3>Fleet Command</h3><button class='btn' onclick='runFleetCheck()'>Check Updates</button></div></div>";
  }

  function bindViewEvents() {
    document.querySelectorAll("#btn-rescan").forEach(function (b) {
      b.addEventListener("click", function () { toast("Starting fleet scan...", "info"); api("/api/scan", { method: "post" }); });
    });
    document.querySelectorAll("[data-ssh-test]").forEach(function (el) {
      el.addEventListener("click", function () { testSSH(el.dataset.sshTest); });
    });
    var settingsForm = document.getElementById("settings-form");
    if (settingsForm) {
      settingsForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var formData = new FormData(settingsForm);
        api("/api/config", { method: "post", body: Object.fromEntries(formData) });
        toast("Settings saved");
      });
    }
    var activityBtn = document.getElementById("btn-activity");
    if (activityBtn && !activityBtn.dataset.bound) {
      activityBtn.dataset.bound = "1";
      activityBtn.addEventListener("click", function () { document.getElementById("sidebar").classList.add("open"); });
    }
    document.querySelectorAll("[data-pick-files]").forEach(function (el) {
      el.addEventListener("click", function () {
        var input = document.getElementById("file-input");
        if (input) input.click();
      });
    });
    document.querySelectorAll("[data-goto]").forEach(function (el) {
      el.addEventListener("click", function () {
        var target = el.dataset.goto || "fleet";
        if (location.hash.replace(/^#/, "") !== target) location.hash = target;
        else navigate(target);
      });
    });
    if (state.view === "catalog") bindCatalogEvents();
    if (state.view === "life") bindLifeEvents();
  }

  function kpi(label, value, foot) {
    return "<div class='kpi-card'><div class='kpi-label'>" + esc(label) + "</div><div class='kpi-value'>" + esc(value) + "</div>" +
      (foot ? "<div class='kpi-foot'>" + esc(foot) + "</div>" : "") + "</div>";
  }

  async function loadCatalog(silent) {
    if (state.catalogLoading) return;
    state.catalogLoading = true;
    if (!silent && state.route === "catalog") render();
    try {
      var res = await api("/api/catalog");
      state.catalog = res && res.catalog ? res.catalog : null;
      state.catalogError = state.catalog ? "" : "Could not load the catalog.";
    } catch (e) {
      state.catalogError = e.message || "Catalog request failed";
    }
    state.catalogLoading = false;
    if (state.route === "catalog") {
      updateChrome();
      render();
    }
  }

  function refreshCatalogIfIdle() {
    var active = document.activeElement;
    var typing = active && active.id && active.id.indexOf("catalog-") === 0;
    var backdrop = document.getElementById("modal-backdrop");
    var modalOpen = backdrop && !backdrop.classList.contains("hidden");
    if (!typing && !modalOpen) loadCatalog(true);
  }

  function updateCatalogList() {
    var list = document.getElementById("catalog-list");
    if (list) list.innerHTML = catalogListHtml();
  }

  function renderCatalog() {
    var html = "<div class='catalog-view'>";
    if (state.catalogError) html += "<div class='notice err'>" + esc(state.catalogError) + "</div>";
    var cat = state.catalog;
    if (!cat) {
      if (state.catalogLoading || !state.catalogError) html += "<div class='empty'>Loading catalog from services.toml...</div>";
      return html + "</div>";
    }
    if (cat.ok === false) {
      html += "<div class='notice err'><strong>Could not read " + esc(cat.path || "services.toml") + "</strong><br>" +
        esc((cat.errors || []).join(" ")) + "</div></div>";
      return html;
    }
    var counts = cat.counts || {};
    html += "<div class='kpi-grid'>";
    html += kpi("Declared", counts.declared || 0, "services in services.toml");
    html += kpi("Online", counts.online || 0, "matched and healthy");
    html += kpi("Down", counts.down || 0, "matched but not healthy");
    html += kpi("Missing", counts.missing || 0, "declared but not detected");
    html += kpi("Undeclared", counts.undeclared || 0, "detected but not in the file");
    html += "</div>";
    if (cat.errors && cat.errors.length) {
      html += "<div class='notice warn'>File has warnings: " + esc(cat.errors.join(" ")) + "</div>";
    }
    var tags = [];
    (cat.services || []).forEach(function (s) {
      (s.tags || []).forEach(function (t) { if (tags.indexOf(t) === -1) tags.push(t); });
    });
    tags.sort();
    var tagOpts = "<option value='all'>All tags</option><option value='undeclared'>Undeclared</option>";
    tags.forEach(function (t) {
      tagOpts += "<option value='" + esc(t) + "'" + (state.catalogTag === t ? " selected" : "") + ">" + esc(t) + "</option>";
    });
    var statusOpts = [["all", "All statuses"], ["online", "Online"], ["down", "Down"], ["missing", "Missing"]].map(function (p) {
      return "<option value='" + p[0] + "'" + (state.catalogStatus === p[0] ? " selected" : "") + ">" + p[1] + "</option>";
    }).join("");
    html += "<div class='catalog-toolbar'>";
    html += "<input type='text' id='catalog-search' placeholder='Search name, id, tag, host...'>";
    html += "<select id='catalog-status'>" + statusOpts + "</select>";
    html += "<select id='catalog-tag'>" + tagOpts + "</select>";
    html += "<button class='btn btn-primary' id='catalog-add'>Add service</button>";
    html += "<button class='btn btn-ghost' id='catalog-reload'>Reload file</button>";
    html += "</div>";
    html += "<div class='catalog-source'>Source file: <code>" + esc(cat.path || "services.toml") + "</code>. Edit it directly in git, or use this page. Changes are saved to the file.</div>";
    html += "<div id='catalog-list'>" + catalogListHtml() + "</div></div>";
    return html;
  }

  function catalogListHtml() {
    var cat = state.catalog;
    if (!cat || cat.ok === false) return "";
    var q = String(state.catalogSearch || "").trim().toLowerCase();
    var statusF = state.catalogStatus || "all";
    var tagF = state.catalogTag || "all";
    var services = (cat.services || []).filter(function (s) {
      if (statusF !== "all" && s._status !== statusF) return false;
      if (tagF === "undeclared") return false;
      if (tagF !== "all" && (s.tags || []).indexOf(tagF) === -1) return false;
      if (!q) return true;
      var hay = [s.id, s.name, s.host, s.url, s.category, s.owner, s.container, s.notes, (s.tags || []).join(" ")].join(" ").toLowerCase();
      return hay.indexOf(q) !== -1;
    });
    var showUndeclared = statusF === "all" && (tagF === "all" || tagF === "undeclared");
    var undeclared = showUndeclared ? ((cat.drift && cat.drift.undeclared) || []).filter(function (a) {
      if (!q) return true;
      var hay = [a.name, a.device_name, a.dns_name, a.url, a.category, a.container_name, a.port].join(" ").toLowerCase();
      return hay.indexOf(q) !== -1;
    }) : [];

    var html = "<div class='section-head'><h2>Declared services</h2><span class='section-sub'>" + services.length + " shown</span></div>";
    if (!services.length) {
      html += "<div class='empty'>No services match this filter. Use <strong>Add service</strong> to add one, or edit services.toml.</div>";
    } else {
      html += "<div class='catalog-grid'>";
      services.forEach(function (s) { html += catalogCard(s); });
      html += "</div>";
    }
    if (undeclared.length) {
      html += "<div class='section-head'><h2>Detected but undeclared</h2><span class='section-sub'>" + undeclared.length + " detected service(s) not in services.toml</span></div>";
      html += "<div class='catalog-grid'>";
      undeclared.forEach(function (a) { html += undeclaredCard(a); });
      html += "</div>";
    }
    return html;
  }

  function catalogCard(s) {
    var st = s._status || "missing";
    var pillClass = st === "online" ? "green" : st === "down" ? "red" : "amber";
    var label = st === "online" ? "Online" : st === "down" ? "Down" : "Missing";
    var m = s._matched || null;
    var url = appLinkUrl(s.url || (m && m.url) || "");
    var host = s.host || (m && m.device_name) || "";
    var clickable = !!url && st === "online";
    var html = "<div class='card app-card" + (clickable ? " app-card-link" : "") + "'" +
      (clickable ? " data-open-url='" + esc(url) + "' tabindex='0' role='link' title='Open in a new tab'" : "") + ">";
    html += "<div class='app-card-top'><div><div class='app-title'>" + esc(s.name) + "</div><div class='app-host'>" + esc(s.id) + "</div></div><span class='pill " + pillClass + "'>" + label + "</span></div>";
    if ((s.tags || []).length) {
      html += "<div class='pill-row'>" + s.tags.map(function (t) { return "<span class='pill'>" + esc(t) + "</span>"; }).join("") + "</div>";
    }
    html += "<div class='catalog-meta'>";
    if (host) html += "<div><span class='text-dim'>Host</span> " + esc(host) + (s.port ? ":" + esc(s.port) : "") + "</div>";
    if (s.category) html += "<div><span class='text-dim'>Category</span> " + esc(s.category) + "</div>";
    html += "<div><span class='text-dim'>Priority</span> " + esc(s.criticality || "medium") + "</div>";
    if (s.owner) html += "<div><span class='text-dim'>Owner</span> " + esc(s.owner) + "</div>";
    if (s.container) html += "<div><span class='text-dim'>Container</span> " + esc(s.container) + "</div>";
    html += "</div>";
    if (s._reason) html += "<div class='text-sm text-muted'>" + esc(s._reason) + "</div>";
    if (m) {
      html += "<div class='text-sm text-dim'>Matched on " + esc(m.device_name) + ":" + esc(m.port) +
        (m.latency_ms != null ? " \u00b7 " + esc(m.latency_ms) + " ms" : "") + "</div>";
    }
    if (s.notes) html += "<div class='text-sm text-muted catalog-notes'>" + esc(s.notes) + "</div>";
    html += "<div class='device-actions'>";
    if (clickable) html += "<a class='btn btn-sm' href='" + esc(url) + "' target='_blank' rel='noopener noreferrer'>Open</a>";
    html += "<button class='btn btn-sm' data-cat-action='edit' data-svc-id='" + esc(s.id) + "'>Edit</button>";
    html += "<button class='btn btn-sm btn-danger' data-cat-action='delete' data-svc-id='" + esc(s.id) + "'>Delete</button>";
    html += "</div></div>";
    return html;
  }

  function undeclaredCard(a) {
    var aurl = appLinkUrl(a.url);
    var clickable = !!aurl && !!a.healthy;
    var html = "<div class='card app-card" + (clickable ? " app-card-link" : "") + "'" +
      (clickable ? " data-open-url='" + esc(aurl) + "' tabindex='0' role='link' title='Open in a new tab'" : "") + ">";
    html += "<div class='app-card-top'><div><div class='app-title'>" + esc(a.name || "Unknown") + "</div><div class='app-host'>" +
      esc(a.device_name || a.device_id || "") + (a.port ? ":" + esc(a.port) : "") + "</div></div><span class='pill " +
      (a.healthy ? "green" : "red") + "'>" + (a.healthy ? "Online" : "Down") + "</span></div>";
    if (a.category) html += "<div class='text-sm text-dim'>" + esc(a.category) + (a.container_name ? " \u00b7 " + esc(a.container_name) : "") + "</div>";
    if (a.url) html += "<div class='text-sm text-dim mono'>" + esc(a.url) + "</div>";
    html += "<div class='device-actions'>";
    if (clickable) html += "<a class='btn btn-sm' href='" + esc(aurl) + "' target='_blank' rel='noopener noreferrer'>Open</a>";
    html += "<button class='btn btn-sm btn-success' data-cat-action='adopt' data-app-key='" + esc(a.key) + "'>Add to catalog</button>";
    html += "</div></div>";
    return html;
  }

  function slugifyId(text) {
    return String(text || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "service";
  }

  function formField(name, label, value, attrs, placeholder) {
    return "<div class='field'><label for='sf-" + name + "'>" + esc(label) + "</label>" +
      "<input id='sf-" + name + "' name='" + name + "' value='" + esc(value) + "' " + (attrs || "") +
      " placeholder='" + esc(placeholder || "") + "'></div>";
  }

  function openServiceForm(svc, isNew) {
    var s = svc || {};
    var editing = !isNew && !!s.id;
    var tags = Array.isArray(s.tags) ? s.tags.join(", ") : "";
    var body = "<form id='service-form' class='service-form'>";
    body += "<div class='form-grid'>";
    body += formField("id", "ID (lowercase, stable)", s.id || "", editing ? "disabled" : "required", "immich");
    body += formField("name", "Name", s.name || "", "required", "Immich");
    body += formField("url", "URL", s.url || "", "", "https://immich.example.ts.net");
    body += formField("host", "Host (tailnet name or IP)", s.host || "", "", "fedora");
    body += formField("port", "Port", s.port != null ? s.port : "", "type='number' min='1' max='65535'", "2283");
    body += formField("category", "Category", s.category || "", "", "photos");
    body += formField("tags", "Tags (comma separated)", tags, "", "media, photos");
    body += formField("owner", "Owner", s.owner || "", "", "kyle");
    body += "<div class='field'><label for='sf-criticality'>Priority</label><select id='sf-criticality' name='criticality'>" +
      ["low", "medium", "high"].map(function (c) {
        return "<option value='" + c + "'" + ((s.criticality || "medium") === c ? " selected" : "") + ">" + c + "</option>";
      }).join("") + "</select></div>";
    body += formField("container", "Container name (optional)", s.container || "", "", "immich_server");
    body += "</div>";
    body += "<div class='field'><label for='sf-notes'>Notes</label><textarea id='sf-notes' name='notes' placeholder='Runbook, backup location, important links...'>" + esc(s.notes || "") + "</textarea></div>";
    body += "<label class='row text-sm'><input type='checkbox' name='maintenance' id='sf-maintenance'" + (s.maintenance ? " checked" : "") + " style='width:auto'> In maintenance window (planned downtime)</label>";
    body += "<div class='row'><button type='submit' class='btn btn-primary'>Save to services.toml</button><button type='button' class='btn btn-ghost' id='sf-cancel'>Cancel</button></div>";
    body += "</form>";
    openModal(editing ? "Edit service" : "Add service", body);
    var form = document.getElementById("service-form");
    document.getElementById("sf-cancel").addEventListener("click", closeModal);
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var fd = new FormData(form);
      var out = { maintenance: form.querySelector("[name=maintenance]").checked };
      ["id", "name", "url", "host", "category", "owner", "container", "notes"].forEach(function (k) {
        var v = String(fd.get(k) || "").trim();
        if (k === "id" && editing) out.id = s.id;
        else if (v) out[k] = v;
      });
      var portRaw = String(fd.get("port") || "").trim();
      if (portRaw) out.port = parseInt(portRaw, 10);
      out.tags = String(fd.get("tags") || "").split(",").map(function (t) { return t.trim().toLowerCase(); }).filter(Boolean);
      out.criticality = String(fd.get("criticality") || "medium");
      if (!editing) {
        var exists = ((state.catalog && state.catalog.services) || []).some(function (x) { return x.id === out.id; });
        if (exists && !confirm("A service with id '" + out.id + "' already exists. Replace it?")) return;
      }
      api("/api/catalog/services", { method: "post", body: { service: out } }).then(function (res) {
        if (!res || res.ok === false) {
          toast((res && res.error) || "Save failed", "error");
          return;
        }
        if (res.catalog) state.catalog = res.catalog;
        closeModal();
        toast("Saved to services.toml", "success");
        if (state.route === "catalog") render();
        updateChrome();
      });
    });
  }

  function bindCatalogEvents() {
    var search = document.getElementById("catalog-search");
    if (search) {
      search.value = state.catalogSearch || "";
      search.addEventListener("input", function () {
        state.catalogSearch = search.value;
        updateCatalogList();
      });
    }
    var statusSel = document.getElementById("catalog-status");
    if (statusSel) {
      statusSel.addEventListener("change", function () {
        state.catalogStatus = statusSel.value;
        updateCatalogList();
      });
    }
    var tagSel = document.getElementById("catalog-tag");
    if (tagSel) {
      tagSel.addEventListener("change", function () {
        state.catalogTag = tagSel.value;
        updateCatalogList();
      });
    }
    var addBtn = document.getElementById("catalog-add");
    if (addBtn) {
      addBtn.addEventListener("click", function () {
        openServiceForm({ criticality: "medium", tags: [] }, true);
      });
    }
    var reloadBtn = document.getElementById("catalog-reload");
    if (reloadBtn) {
      reloadBtn.addEventListener("click", function () {
        api("/api/catalog/reload", { method: "post", body: {} }).then(function (res) {
          if (res && res.catalog) {
            state.catalog = res.catalog;
            updateCatalogList();
            updateChrome();
            toast("Catalog reloaded from file");
          }
        });
      });
    }
    var list = document.getElementById("catalog-list");
    if (list) {
      list.addEventListener("keydown", function (ev) {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        var card = ev.target && ev.target.closest ? ev.target.closest("[data-open-url]") : null;
        if (!card) return;
        ev.preventDefault();
        window.open(card.dataset.openUrl, "_blank", "noopener,noreferrer");
      });
      list.addEventListener("click", function (ev) {
        var el = ev.target && ev.target.closest ? ev.target.closest("[data-cat-action]") : null;
        if (!el) {
          var card = ev.target && ev.target.closest ? ev.target.closest("[data-open-url]") : null;
          if (card) window.open(card.dataset.openUrl, "_blank", "noopener,noreferrer");
          return;
        }
        var act = el.dataset.catAction;
        var cat = state.catalog || {};
        if (act === "edit") {
          var sid = el.dataset.svcId || "";
          var svc = (cat.services || []).filter(function (x) { return x.id === sid; })[0];
          if (svc) openServiceForm(svc, false);
          return;
        }
        if (act === "delete") {
          var delId = el.dataset.svcId || "";
          if (!confirm("Delete '" + delId + "' from services.toml?")) return;
          api("/api/catalog/delete", { method: "post", body: { id: delId } }).then(function (res) {
            if (!res || res.ok === false) {
              toast((res && res.error) || "Delete failed", "error");
              return;
            }
            if (res.catalog) state.catalog = res.catalog;
            toast("Deleted " + delId, "success");
            if (state.route === "catalog") render();
            updateChrome();
          });
          return;
        }
        if (act === "adopt") {
          var key = el.dataset.appKey || "";
          var app = ((cat.drift && cat.drift.undeclared) || []).filter(function (a) { return a.key === key; })[0];
          if (!app) return;
          var dns = String(app.dns_name || "");
          var host = dns ? dns.split(".")[0] : (app.device_id || "");
          var rawName = app.name && app.name !== "Unknown" ? app.name : "Service on " + host;
          openServiceForm({
            id: slugifyId(rawName),
            name: rawName,
            url: app.url || "",
            host: host,
            port: app.port || "",
            category: app.category || "",
            tags: [],
            criticality: "medium",
            container: app.container_name || "",
            notes: ""
          }, true);
        }
      });
    }
  }

  // --- Life (ported from Lifetime) ---
  async function loadLife(silent) {
    if (state.lifeLoading) return;
    state.lifeLoading = true;
    if (!silent && state.route === "life") render();
    try {
      var q = state.lifeUserId ? "?user_id=" + state.lifeUserId : "";
      var res = await api("/api/life" + q);
      state.life = res;
      state.lifeError = "";
      if (!state.lifeUserId && res.current_user) state.lifeUserId = res.current_user.id;
    } catch (e) {
      state.lifeError = e.message || "Life request failed";
    }
    state.lifeLoading = false;
    if (state.route === "life") { updateChrome(); render(); }
  }

  function lifePost(action, body) {
    if (body && body.user_id === undefined && state.lifeUserId) body.user_id = state.lifeUserId;
    return api("/api/life/" + action, { method: "post", body: body || {} }).then(function (res) {
      if (res && res.state) {
        state.life = res.state;
        if (res.state.current_user) state.lifeUserId = res.state.current_user.id;
      }
      if (state.route === "life") { updateChrome(); render(); }
      return res;
    });
  }

  function lifeTabBar() {
    var tabs = [["today", "Today"], ["household", "Household"], ["rewards", "Rewards"], ["pets", "Pets"], ["vehicles", "Vehicles"], ["extras", "Errands & Events"], ["manage", "Manage"]];
    return "<div class='life-tabs'>" + tabs.map(function (t) {
      return "<button class='btn btn-sm " + (state.lifeTab === t[0] ? "btn-primary" : "btn-ghost") + "' data-la='tab' data-tab='" + t[0] + "'>" + t[1] + "</button>";
    }).join("") + "</div>";
  }

  function renderLife() {
    var html = "<div class='life-view' id='life-root'>";
    if (state.lifeError) html += "<div class='notice err'>" + esc(state.lifeError) + "</div>";
    var life = state.life;
    if (!life) {
      html += state.lifeError ? "" : "<div class='empty'>Loading life data...</div>";
      return html + "</div>";
    }
    html += lifeTabBar();
    var cur = life.current_user;
    if (cur) {
      html += "<div class='life-strip'><strong>" + esc(cur.name) + "</strong>";
      html += " <span class='pill green'>Level " + esc(cur.level) + "</span>";
      html += " <span class='pill'>XP " + esc(cur.xp_total) + "</span>";
      html += " <span class='pill amber'>" + esc(life.coins) + " coins</span>";
      html += " <span class='pill'>\uD83D\uDD25 " + esc(cur.current_streak) + " day streak</span>";
      html += " <span class='pill'>\u2B50 " + esc(cur.skill_points) + " skill points</span>";
      html += " <span class='text-sm text-dim'>" + esc(life.level_pct) + "% to next level</span>";
      if (life.members.length > 1) {
        html += "<span class='life-members'>" + life.members.map(function (m) {
          return "<button class='btn btn-sm " + (m.id === cur.id ? "btn-primary" : "btn-ghost") + "' data-la='member' data-id='" + esc(m.id) + "'>" + esc(m.name) + "</button>";
        }).join("") + "</span>";
      }
      html += "</div>";
    } else {
      html += "<div class='notice warn'>Add a household member to start tracking chores and rewards.</div>";
    }
    if (state.lifeTab === "today") html += lifeToday(life);
    else if (state.lifeTab === "household") html += lifeHousehold(life);
    else if (state.lifeTab === "rewards") html += lifeRewards(life);
    else if (state.lifeTab === "pets") html += lifePets(life);
    else if (state.lifeTab === "vehicles") html += lifeVehicles(life);
    else if (state.lifeTab === "extras") html += lifeExtras(life);
    else if (state.lifeTab === "manage") html += lifeManage(life);
    return html + "</div>";
  }

  function curIdOk(life) { return !!(life.current_user && life.current_user.id); }

  function lifeToday(life) {
    var byRoom = {};
    (life.today_chores || []).forEach(function (c) {
      var key = c.room || "";
      (byRoom[key] = byRoom[key] || []).push(c);
    });
    var html = "<div class='life-section'>";
    var doneCount = (life.today_chores || []).filter(function (c) { return c.done; }).length;
    html += "<div class='section-head'><h2>Today \u00B7 " + esc(life.today) + "</h2><span class='section-sub'>" + doneCount + " / " + (life.today_chores || []).length + " done</span></div>";
    if (!curIdOk(life)) html += "<div class='empty'>Add a member on the Manage tab first.</div>";
    else if (!(life.today_chores || []).length) html += "<div class='empty'>No chores for this member. Add chores or clear assignments.</div>";
    (life.rooms || []).forEach(function (r) {
      var list = byRoom[r.key] || [];
      if (!list.length) return;
      html += "<div class='life-room'><div class='life-room-head'><strong>" + esc(r.label) + "</strong><button class='btn btn-sm btn-ghost' data-la='room' data-room='" + esc(r.key) + "'>Toggle room</button></div><div class='life-chores'>";
      list.forEach(function (c) { html += lifeChoreButton(c); });
      html += "</div></div>";
    });
    var other = byRoom[""] || [];
    if (other.length) {
      html += "<div class='life-room'><div class='life-room-head'><strong>Other</strong></div><div class='life-chores'>";
      other.forEach(function (c) { html += lifeChoreButton(c); });
      html += "</div></div>";
    }
    return html + "</div>";
  }

  function lifeChoreButton(c) {
    return "<button class='life-chore " + (c.done ? "done" : "") + "' data-la='toggle' data-id='" + esc(c.id) + "'><span>" + esc(c.emoji) + "</span><span>" + esc(c.name) + "</span><span class='life-xp'>+" + esc(c.xp_preview) + " XP</span></button>";
  }

  function lifeHousehold(life) {
    var html = "<div class='life-section'>";
    var t = life.totals || {};
    html += "<div class='kpi-grid'>";
    html += kpi("Chores done", t.total || 0, "all time");
    html += kpi("Current streak", (t.current_streak || 0) + "d", "longest " + (t.longest_streak || 0) + "d");
    html += kpi("Perfect days", t.perfect_days || 0, "all chores in a day");
    html += kpi("Active days", t.days_active || 0, "days with a chore");
    html += "</div>";
    var cells = (life.heatmap && life.heatmap.cells) || [];
    html += "<div class='section-head'><h2>" + esc((life.heatmap && life.heatmap.year) || "") + " heatmap</h2><span class='section-sub'>" + cells.filter(function (c) { return c.level > 0; }).length + " active days</span></div>";
    html += "<div class='life-heatmap'>";
    cells.forEach(function (c) {
      html += "<span class='life-cell lvl-" + c.level + (c.is_today ? " today" : "") + "' title='" + esc(c.date) + ": " + c.count + " chore(s)'></span>";
    });
    html += "</div>";
    html += "<div class='section-head'><h2>Skills</h2><span class='section-sub'>" + esc((life.current_user && life.current_user.skill_points) || 0) + " points available</span></div><div class='life-grid'>";
    (life.skills || []).forEach(function (s) {
      html += "<div class='card app-card " + (s.unlocked ? "life-unlocked" : "") + "'><div class='app-card-top'><div class='app-title'>" + esc(s.emoji) + " " + esc(s.name) + "</div><span class='pill'>" + esc(s.branch) + " \u00B7 T" + esc(s.tier) + "</span></div><div class='text-sm text-muted'>" + esc(s.description) + "</div><div class='device-actions'>";
      if (s.unlocked) html += "<span class='pill green'>Unlocked</span>";
      else html += "<button class='btn btn-sm' data-la='unlock' data-id='" + esc(s.id) + "'" + (s.can_unlock ? "" : " disabled") + ">Unlock (" + esc(s.cost) + " pt)</button>";
      html += "</div></div>";
    });
    html += "</div>";
    html += "<div class='section-head'><h2>Achievements</h2></div><div class='life-grid'>";
    (life.achievements || []).forEach(function (a) {
      html += "<div class='card app-card " + (a.unlocked ? "life-unlocked" : "life-locked") + "'><div class='app-title'>" + esc(a.emoji) + " " + esc(a.name) + "</div><div class='text-sm text-muted'>" + esc(a.description) + "</div><div class='text-sm text-dim'>" + (a.unlocked ? "Unlocked" : "Locked") + "</div></div>";
    });
    html += "</div>";
    html += lifeAssignments(life);
    html += lifeDigest(life);
    return html + "</div>";
  }

  function lifeAssignments(life) {
    var cur = life.members.find(function (m) { return life.current_user && m.id === life.current_user.id; });
    var assigned = life.assigned_ids || [];
    var html = "<div class='section-head'><h2>Assignments for " + esc(cur ? cur.name : "") + "</h2><span class='section-sub'>No checks means all active chores</span></div>";
    html += "<form data-lform='assignments' class='life-form'><div class='life-checks'>";
    (life.chores || []).forEach(function (c) {
      html += "<label class='row text-sm'><input type='checkbox' name='chore_ids' value='" + esc(c.id) + "'" + (assigned.indexOf(c.id) !== -1 ? " checked" : "") + " style='width:auto'> " + esc(c.emoji) + " " + esc(c.name) + "</label>";
    });
    html += "</div><button type='submit' class='btn btn-sm btn-primary'>Save assignments</button></form>";
    return html;
  }

  function lifeDigest(life) {
    var d = life.digest || {};
    var html = "<div class='section-head'><h2>Weekly digest</h2><span class='section-sub'>" + esc(d.week_start) + " to " + esc(d.week_end) + " \u00B7 " + esc(d.total_week || 0) + " chores</span></div><div class='life-grid'>";
    (d.members || []).forEach(function (m) {
      html += "<div class='card app-card'><div class='app-title'>" + esc(m.name) + "</div><div class='text-sm text-dim'>Level " + esc(m.level) + " \u00B7 " + esc(m.xp) + " XP \u00B7 " + esc(m.streak) + "d streak \u00B7 " + esc(m.coins) + " coins</div><div class='text-sm text-muted'>" + esc(m.week_chores) + " chores this week</div></div>";
    });
    html += "</div>";
    if ((d.top_chores || []).length) {
      html += "<div class='text-sm text-muted'>Top chores: " + d.top_chores.map(function (c) { return esc(c.emoji) + " " + esc(c.name) + " (" + esc(c.count) + ")"; }).join(", ") + "</div>";
    }
    return html;
  }

  function lifeRewards(life) {
    var html = "<div class='life-section'><div class='section-head'><h2>Rewards</h2><span class='section-sub'>" + esc(life.coins) + " coins available \u00B7 " + esc(life.redemptions_mode) + " mode</span></div><div class='life-grid'>";
    (life.rewards || []).forEach(function (r) {
      html += "<div class='card app-card'><div class='app-card-top'><div class='app-title'>" + esc(r.emoji) + " " + esc(r.name) + "</div><span class='pill amber'>" + esc(r.cost) + " coins</span></div><div class='device-actions'><button class='btn btn-sm btn-primary' data-la='redeem' data-id='" + esc(r.id) + "'" + (curIdOk(life) ? "" : " disabled") + ">Redeem</button></div></div>";
    });
    html += "</div><div class='section-head'><h2>History</h2></div><div class='life-list'>";
    (life.redemptions || []).forEach(function (r) {
      html += "<div class='life-row'><span>" + esc(r.reward_emoji) + " " + esc(r.user_name) + " \u00B7 " + esc(r.reward_name) + " \u00B7 " + esc(r.cost) + " coins \u00B7 " + esc(r.status) + "</span>";
      if (r.status === "pending") html += "<span><button class='btn btn-sm btn-success' data-la='resolve' data-id='" + esc(r.id) + "' data-act='approve'>Approve</button> <button class='btn btn-sm btn-danger' data-la='resolve' data-id='" + esc(r.id) + "' data-act='decline'>Decline</button></span>";
      html += "</div>";
    });
    if (!(life.redemptions || []).length) html += "<div class='empty'>No redemptions yet.</div>";
    html += "</div>";
    html += "<div class='section-head'><h2>Add reward</h2></div><form data-lform='reward' class='life-form life-inline'>" +
      "<input name='emoji' value='\uD83C\uDF81' placeholder='emoji' style='width:60px'><input name='name' placeholder='Reward name' required><input name='cost' type='number' min='1' value='25' placeholder='Cost' style='width:90px'><button class='btn btn-sm btn-primary' type='submit'>Add</button></form>";
    html += "<div class='section-head'><h2>Existing rewards</h2></div>";
    (life.rewards || []).forEach(function (r) {
      html += "<div class='life-row'><span>" + esc(r.emoji) + " " + esc(r.name) + " \u00B7 " + esc(r.cost) + " coins</span><button class='btn btn-sm btn-danger' data-la='del' data-kind='rewards' data-id='" + esc(r.id) + "'>Delete</button></div>";
    });
    return html + "</div>";
  }

  function lifePets(life) {
    var p = life.pets || {};
    var html = "<div class='life-section'><div class='section-head'><h2>Pets</h2><span class='section-sub'>" + (p.pets || []).length + " pets</span></div><div class='life-grid'>";
    (p.pets || []).forEach(function (x) {
      html += "<div class='card app-card'><div class='app-card-top'><div class='app-title'>" + esc(x.emoji) + " " + esc(x.name) + "</div><span class='pill'>" + esc(x.pet_type) + "</span></div>";
      if (x.breed) html += "<div class='text-sm text-dim'>" + esc(x.breed) + "</div>";
      if (x.next_vet_date) html += "<div class='text-sm'>Next vet: " + esc(x.next_vet_date) + (x.vet_name ? " \u00B7 " + esc(x.vet_name) : "") + "</div>";
      html += "<div class='text-sm text-muted'>" + esc(x.notes) + "</div><div class='device-actions'><button class='btn btn-sm btn-danger' data-la='del' data-kind='pets' data-id='" + esc(x.id) + "'>Delete</button></div></div>";
    });
    if (!(p.pets || []).length) html += "<div class='empty'>No pets added.</div>";
    html += "</div>";
    html += "<div class='section-head'><h2>Add pet</h2></div><form data-lform='pet' class='life-form life-inline'>" +
      "<input name='emoji' value='\uD83D\uDC3E' style='width:60px'><input name='name' placeholder='Name' required><input name='pet_type' placeholder='dog / cat / ...' style='width:110px'><input name='breed' placeholder='Breed'><input name='next_vet_date' type='date'><input name='vet_name' placeholder='Vet name'><button class='btn btn-sm btn-primary' type='submit'>Add pet</button></form>";
    html += "<div class='section-head'><h2>Log pet event</h2></div><form data-lform='petevent' class='life-form life-inline'>" +
      "<select name='pet_id'>" + (p.pets || []).map(function (x) { return "<option value='" + esc(x.id) + "'>" + esc(x.name) + "</option>"; }).join("") + "</select>" +
      "<select name='event_type'><option value='feeding'>Feeding</option><option value='walk'>Walk</option><option value='meds'>Meds</option><option value='grooming'>Grooming</option><option value='vet'>Vet</option><option value='play'>Play</option><option value='note'>Note</option></select>" +
      "<input name='note' placeholder='Note'><input name='event_on' type='date'><button class='btn btn-sm btn-primary' type='submit'>Log event</button></form>";
    html += "<div class='life-list'>";
    (p.events || []).forEach(function (e) {
      html += "<div class='life-row'><span>" + esc(e.event_on) + " \u00B7 " + esc(e.pet_name) + " \u00B7 " + esc(e.event_type) + (e.note ? " \u00B7 " + esc(e.note) : "") + "</span></div>";
    });
    html += "</div></div>";
    return html;
  }

  function lifeVehicles(life) {
    var v = life.vehicles || {};
    var html = "<div class='life-section'>";
    if ((v.upcoming_services || []).length) {
      html += "<div class='notice warn'>Due soon: " + v.upcoming_services.map(function (s) { return esc(s.vehicle_name) + " " + esc(s.name) + " (" + esc(s.label) + ")"; }).join(", ") + "</div>";
    }
    html += "<div class='section-head'><h2>Vehicles</h2><span class='section-sub'>" + (v.vehicles || []).length + " vehicles</span></div><div class='life-grid'>";
    (v.vehicles || []).forEach(function (x) {
      html += "<div class='card app-card'><div class='app-card-top'><div class='app-title'>" + esc(x.emoji) + " " + esc(x.name) + "</div><span class='pill'>" + esc(x.plate || x.vehicle_type) + "</span></div><div class='text-sm text-dim'>" + esc([x.year, x.make, x.model].filter(Boolean).join(" ")) + " \u00B7 " + esc(x.odometer) + " mi \u00B7 " + esc(x.total_cost) + " spent</div>";
      (x.services || []).forEach(function (s) {
        html += "<div class='life-row'><span>" + esc(s.emoji) + " " + esc(s.name) + "</span><span class='pill " + (s.overdue ? "red" : s.first_time ? "amber" : "green") + "'>" + esc(s.label) + "</span></div>";
      });
      (x.events || []).slice(0, 5).forEach(function (e) {
        html += "<div class='text-sm text-muted'>" + esc(e.event_on) + " \u00B7 " + esc(e.event_type) + (e.odometer ? " \u00B7 " + esc(e.odometer) + " mi" : "") + (e.cost ? " \u00B7 $" + esc(e.cost) : "") + (e.note ? " \u00B7 " + esc(e.note) : "") + "</div>";
      });
      html += "<div class='device-actions'><button class='btn btn-sm btn-danger' data-la='del' data-kind='vehicles' data-id='" + esc(x.id) + "'>Delete</button></div></div>";
    });
    if (!(v.vehicles || []).length) html += "<div class='empty'>No vehicles added.</div>";
    html += "</div>";
    var vtypes = ["car", "suv", "truck", "motorcycle", "van", "bicycle", "electric", "other"];
    html += "<div class='section-head'><h2>Add vehicle</h2></div><form data-lform='vehicle' class='life-form life-inline'>" +
      "<input name='name' placeholder='Name' required><select name='vehicle_type'>" + vtypes.map(function (k) { return "<option value='" + k + "'>" + k + "</option>"; }).join("") + "</select>" +
      "<input name='make' placeholder='Make' style='width:100px'><input name='model' placeholder='Model' style='width:100px'><input name='year' type='number' placeholder='Year' style='width:80px'><input name='odometer' type='number' placeholder='Odometer' style='width:100px'><button class='btn btn-sm btn-primary' type='submit'>Add vehicle</button></form>";
    html += "<div class='section-head'><h2>Log service</h2></div><form data-lform='vehevent' class='life-form life-inline'>" +
      "<select name='vehicle_id'>" + (v.vehicles || []).map(function (x) { return "<option value='" + esc(x.id) + "'>" + esc(x.name) + "</option>"; }).join("") + "</select>" +
      "<select name='service_id'><option value=''>General</option>" + (v.vehicles || []).map(function (x) {
        return (x.services || []).map(function (s) { return "<option value='" + esc(s.id) + "'>" + esc(x.name) + " \u00B7 " + esc(s.name) + "</option>"; }).join("");
      }).join("") + "</select>" +
      "<input name='odometer' type='number' placeholder='Odometer' style='width:100px'><input name='cost' type='number' step='0.01' placeholder='Cost' style='width:90px'><input name='note' placeholder='Note'><input name='event_on' type='date'><button class='btn btn-sm btn-primary' type='submit'>Log service</button></form>";
    return html + "</div>";
  }

  function lifeExtras(life) {
    var html = "<div class='life-section'><div class='section-head'><h2>Errands</h2></div><div class='life-list'>";
    (life.errands || []).forEach(function (e) {
      html += "<div class='life-row'><span>" + esc(e.emoji) + " " + esc(e.name) + (e.quantity > 1 ? " \u00D7" + esc(e.quantity) : "") + (e.due_on ? " \u00B7 due " + esc(e.due_on) : "") + (e.assignee ? " \u00B7 " + esc(e.assignee) : "") + "</span><span><button class='btn btn-sm' data-la='errand-toggle' data-id='" + esc(e.id) + "' data-status='" + (e.status === "done" ? "open" : "done") + "'>" + (e.status === "done" ? "Reopen" : "Done") + "</button> <button class='btn btn-sm btn-danger' data-la='del' data-kind='errands' data-id='" + esc(e.id) + "'>Delete</button></span></div>";
    });
    if (!(life.errands || []).length) html += "<div class='empty'>No errands.</div>";
    html += "</div><form data-lform='errand' class='life-form life-inline'><input name='emoji' value='\uD83D\uDED2' style='width:60px'><input name='name' placeholder='Errand / shopping item' required><input name='quantity' type='number' min='1' value='1' style='width:70px'><input name='due_on' type='date'><input name='assignee' placeholder='Assignee' style='width:110px'><button class='btn btn-sm btn-primary' type='submit'>Add errand</button></form>";
    html += "<div class='section-head'><h2>Household events</h2></div><div class='life-list'>";
    (life.events || []).forEach(function (e) {
      html += "<div class='life-row'><span>" + esc(e.event_on) + " \u00B7 " + esc(e.title) + (e.note ? " \u00B7 " + esc(e.note) : "") + "</span><button class='btn btn-sm btn-danger' data-la='del' data-kind='events' data-id='" + esc(e.id) + "'>Delete</button></div>";
    });
    if (!(life.events || []).length) html += "<div class='empty'>No events.</div>";
    html += "</div><form data-lform='event' class='life-form life-inline'><input name='title' placeholder='Event title' required><input name='event_on' type='date'><input name='note' placeholder='Note'><button class='btn btn-sm btn-primary' type='submit'>Add event</button></form></div>";
    return html;
  }

  function lifeManage(life) {
    var html = "<div class='life-section'>";
    html += "<div class='section-head'><h2>Members</h2></div>";
    (life.members || []).forEach(function (m) {
      html += "<div class='life-row'><span>" + esc(m.name) + " \u00B7 " + esc(m.role) + " \u00B7 level " + esc(m.level) + " \u00B7 " + esc(m.xp_total) + " XP</span><button class='btn btn-sm btn-danger' data-la='del' data-kind='members' data-id='" + esc(m.id) + "'>Delete</button></div>";
    });
    html += "<form data-lform='member' class='life-form life-inline'><input name='name' placeholder='Member name' required><select name='role'><option value='member'>member</option><option value='admin'>admin</option><option value='owner'>owner</option></select><button class='btn btn-sm btn-primary' type='submit'>Add member</button></form>";
    html += "<div class='section-head'><h2>Chores</h2></div>";
    (life.chores || []).forEach(function (c) {
      html += "<div class='life-row'><span>" + esc(c.emoji) + " " + esc(c.name) + " \u00B7 " + esc(c.room || "no room") + " \u00B7 weight " + esc(c.weight) + "</span><button class='btn btn-sm btn-danger' data-la='del' data-kind='chores' data-id='" + esc(c.id) + "'>Delete</button></div>";
    });
    html += "<form data-lform='chore' class='life-form life-inline'><input name='emoji' value='\uD83E\uDDF9' style='width:60px'><input name='name' placeholder='Chore name' required><select name='room'><option value=''>No room</option>" + (life.rooms || []).map(function (r) { return "<option value='" + esc(r.key) + "'>" + esc(r.label) + "</option>"; }).join("") + "</select><input name='weight' type='number' min='1' value='1' style='width:70px' placeholder='Weight'><button class='btn btn-sm btn-primary' type='submit'>Add chore</button></form>";
    html += "<div class='section-head'><h2>Rooms</h2></div>";
    (life.rooms || []).forEach(function (r) {
      html += "<div class='life-row'><span>" + esc(r.label) + " \u00B7 " + esc(r.key) + "</span><button class='btn btn-sm btn-danger' data-la='del' data-kind='rooms' data-id='" + esc(r.key) + "'>Delete</button></div>";
    });
    html += "<form data-lform='room' class='life-form life-inline'><input name='label' placeholder='Room name' required><button class='btn btn-sm btn-primary' type='submit'>Add room</button></form>";
    html += "<div class='section-head'><h2>Reward mode</h2></div><div class='life-row'><span>Redemptions: " + esc(life.redemptions_mode) + "</span><select id='life-mode'><option value='instant'" + (life.redemptions_mode === "instant" ? " selected" : "") + ">instant</option><option value='approval'" + (life.redemptions_mode === "approval" ? " selected" : "") + ">approval</option></select></div>";
    return html + "</div>";
  }

  function bindLifeEvents() {
    var root = document.getElementById("life-root");
    if (!root) return;
    root.addEventListener("click", function (ev) {
      var el = ev.target && ev.target.closest ? ev.target.closest("[data-la]") : null;
      if (!el || el.tagName === "SELECT") return;
      var act = el.dataset.la;
      if (act === "tab") { state.lifeTab = el.dataset.tab; render(); return; }
      if (act === "member") { state.lifeUserId = parseInt(el.dataset.id, 10); loadLife(); return; }
      if (act === "toggle") {
        lifePost("chores/toggle", { chore_id: parseInt(el.dataset.id, 10) }).then(function (res) {
          if (res && res.new_achievements && res.new_achievements.length) res.new_achievements.forEach(function (a) { toast("Achievement: " + a.name, "success"); });
        });
        return;
      }
      if (act === "room") { lifePost("chores/complete-room", { room: el.dataset.room }); return; }
      if (act === "redeem") { lifePost("rewards/redeem", { reward_id: parseInt(el.dataset.id, 10) }); return; }
      if (act === "resolve") { lifePost("redemptions/resolve", { id: parseInt(el.dataset.id, 10), action: el.dataset.act }); return; }
      if (act === "unlock") { lifePost("skills/unlock", { skill_id: parseInt(el.dataset.id, 10) }); return; }
      if (act === "errand-toggle") { lifePost("errands/update", { id: parseInt(el.dataset.id, 10), status: el.dataset.status }); return; }
      if (act === "del") {
        var kind = el.dataset.kind;
        if (!confirm("Delete this item?")) return;
        var action = kind === "rooms" ? "rooms/delete" : kind + "/delete";
        var payload = kind === "rooms" ? { key: el.dataset.id } : { id: parseInt(el.dataset.id, 10) };
        lifePost(action, payload);
      }
    });
    root.querySelectorAll("form[data-lform]").forEach(function (form) {
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var kind = form.dataset.lform;
        var fd = new FormData(form);
        var body = {};
        if (kind === "assignments") {
          body = { chore_ids: fd.getAll("chore_ids").map(function (x) { return parseInt(x, 10); }) };
          lifePost("assignments", body);
          return;
        }
        fd.forEach(function (v, k) { if (v !== "") body[k] = v; });
        ["weight", "cost", "quantity", "odometer", "year"].forEach(function (k) { if (body[k] !== undefined) body[k] = Number(body[k]); });
        var action = kind === "petevent" ? "pets/event" : kind === "vehevent" ? "vehicles/event" : kind === "room" ? "rooms" : kind + "s";
        lifePost(action, body);
      });
    });
    var modeSel = document.getElementById("life-mode");
    if (modeSel) modeSel.addEventListener("change", function () { lifePost("mode", { mode: modeSel.value }); });
  }

  window.addEventListener("load", function () {
    document.querySelectorAll(".nav-item").forEach(function (b) {
      b.addEventListener("click", function () {
        if (!b.dataset.view) return;
        var target = b.dataset.view || "catalog";
        if (location.hash.replace(/^#/, "") !== target) location.hash = target;
        else navigate(target);
      });
    });
    window.addEventListener("hashchange", function () {
      navigate(location.hash.replace(/^#/, "") || "catalog");
    });
    var modalClose = document.getElementById("modal-close");
    if (modalClose) modalClose.addEventListener("click", closeModal);
    var modalBackdrop = document.getElementById("modal-backdrop");
    if (modalBackdrop) modalBackdrop.addEventListener("click", function (e) { if (e.target === modalBackdrop) closeModal(); });
    var startHash = location.hash.replace(/^#/, "");
    navigate(startHash || "catalog");
    loadInitial();
    updateChrome();
  });
})();
