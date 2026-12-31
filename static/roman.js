(function () {
  "use strict";

  function esc(v) {
    return String(v != null ? v : "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function pad(n) { return String(n).padStart(2, "0"); }

  function fmtUtc(d) {
    return d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1) + "-" + pad(d.getUTCDate()) + " " +
      pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes()) + " UTC";
  }

  function fmt1(v) { return v == null ? "—" : Number(v).toFixed(1); }
  function fmt2(v) { return v == null ? "—" : Number(v).toFixed(2); }

  function tickClock(mission) {
    var clock = document.getElementById("clock");
    if (clock) clock.textContent = fmtUtc(new Date());
    if (!mission) return;
    var tplus = document.getElementById("tplus");
    if (!tplus) return;
    var launch = new Date(mission.launch);
    var diff = Math.floor((Date.now() - launch.getTime()) / 1000);
    var sign = diff >= 0 ? "T+" : "T-";
    diff = Math.abs(diff);
    var days = Math.floor(diff / 86400);
    var hours = Math.floor((diff % 86400) / 3600);
    var minutes = Math.floor((diff % 3600) / 60);
    var daysEl = document.getElementById("days");
    var hoursEl = document.getElementById("hours");
    var minutesEl = document.getElementById("minutes");
    if (daysEl) daysEl.textContent = (sign === "T-" ? "-" : "") + String(days);
    if (hoursEl) hoursEl.textContent = String(hours);
    if (minutesEl) minutesEl.textContent = String(minutes);
    tplus.textContent = sign + days + "d " + hours + "h " + minutes + "m";
  }

  function render(data) {
    var m = data.mission || {};
    var repo = data.repo || {};
    var px = data.proxmox || {};
    var node = px.node || null;
    var repoName = String(data.github_repo || "roman_datamodels").split("/").pop();
    var t = (data.telemetry || {}).latest || null;
    var hist = (data.telemetry || {}).history || [];
    var arxiv = data.arxiv || {};
    var progress = data.progress || {};
    var quests = data.quests || [];

    var html = "";
    html += '<section class="hero">';
    html += '<div class="hero-copy">';
    html += '<div class="kicker">MISSION CLOCK / <span id="tplus" data-launch="' + esc(m.launch) + '">' + esc(m.text) + '</span></div>';
    html += '<h1>FIRST<br><span class="green">LIGHT</span></h1>';
    html += '<p class="blurb">A wide-field infrared observatory at Sun–Earth L2, hunting dark energy, exoplanets, and the physics of the early universe. This board is the home base for the campaign.</p>';
    html += '<div class="hero-actions">';
    html += '<a class="btn green" href="https://science.nasa.gov/mission/roman-space-telescope/" target="_blank" rel="noreferrer">NASA MISSION PAGE</a>';
    html += '<a class="btn ghost" href="https://roman.etc.stsci.edu/" target="_blank" rel="noreferrer">OPEN THE ETC</a>';
    html += '</div></div>';
    html += '<div class="hero-readout">';
    html += '<div class="readout-big"><span id="days">' + esc(m.days) + '</span><small>DAYS</small></div>';
    html += '<div class="readout-row"><span>HOURS</span><strong id="hours">' + esc(m.hours) + '</strong></div>';
    html += '<div class="readout-row"><span>MINUTES</span><strong id="minutes">' + esc(m.minutes) + '</strong></div>';
    html += '<div class="status-pill"><span class="dot"></span> ' + esc(m.mission_status || "L2 / Commissioning") + '</div>';
    html += '</div></section>';

    html += '<div class="layout"><section class="main-col">';
    html += '<div class="card-grid">';
    html += '<article class="card"><h2>OBSERVATORY</h2><div class="big-green">ONLINE</div>';
    html += '<p>Roman is operating from L2. First-light images have been released; the mission is in commissioning and early operations.</p>';
    html += '<a class="link" href="https://science.nasa.gov/mission/roman-space-telescope/" target="_blank" rel="noreferrer">VIEW MISSION →</a></article>';

    html += '<article class="card"><h2>FIRST LIGHT</h2><div class="big-green">' + esc(m.first_images || 7) + ' IMAGES</div>';
    html += '<p>NASA released the first Roman images, plus the “Adopt a Pixel” campaign. Each pixel is a piece of the cosmos.</p>';
    html += '<a class="link" href="https://science.nasa.gov/mission/roman-space-telescope/" target="_blank" rel="noreferrer">EXPLORE →</a></article>';

    html += '<article class="card"><h2>SOFTWARE</h2><div class="big-green">' + esc(repo.tag || "—") + '</div>';
    html += '<p>' + esc(repoName) + ' ' + esc(repo.tag || "latest release") + (repo.published ? ' · ' + esc(String(repo.published).slice(0, 10)) : '') + '. Datamodels for the Roman calibration pipeline.</p>';
    html += '<a class="link" href="' + esc(repo.url || ("https://github.com/" + (data.github_repo || ""))) + '" target="_blank" rel="noreferrer">GITHUB →</a></article>';

    html += '<article class="card"><h2>HOMELAB / ' + esc(node && node.name ? String(node.name).toUpperCase() : "NODE") + '</h2>';
    if (node && node.status === "online") {
      html += '<div class="big-green">NODE ONLINE</div>';
      html += '<p>' + esc(node.name) + ' · ' + fmt1((node.cpu || 0) * 100) + '% CPU · ' +
        fmt1((node.mem || 0) / 1024 / 1024 / 1024) + '/' + fmt1((node.maxmem || 1) / 1024 / 1024 / 1024) + ' GiB RAM.</p>';
    } else {
      html += '<div class="big-red">STATUS UNKNOWN</div><p>' + esc(px.error || "Proxmox is unavailable.") + '</p>';
    }
    html += '<a class="link" href="https://carl.tailb84042.ts.net:8006" target="_blank" rel="noreferrer">PROXMOX →</a></article>';
    html += '</div>';

    html += '<article class="card feed"><div class="card-head"><h2>TELEMETRY DECK // MODE A</h2>';
    var pillClass = !t ? "pill" : t.status === "nominal" ? "pill pill-ok" : t.status === "anomaly" ? "pill pill-bad" : "pill pill-warn";
    html += '<span class="' + pillClass + '">' + esc((t ? t.status : "OFFLINE").toUpperCase()) + '</span></div>';
    if (t) {
      html += '<div class="telemetry-grid">';
      html += '<div class="telemetry-metric"><div class="metric-label">TANK LEVEL</div><div class="metric-value">' + fmt1(t.level_pct) + '<small>%</small></div><div class="tank-bar"><i style="width:' + (t.level_pct == null ? 0 : t.level_pct) + '%"></i></div></div>';
      html += '<div class="telemetry-metric"><div class="metric-label">AMBIENT TEMP</div><div class="metric-value">' + fmt1(t.temp_c) + '<small>°C</small></div><div class="metric-sub">dew point ' + fmt1(t.dew_point_c) + '°C</div></div>';
      html += '<div class="telemetry-metric"><div class="metric-label">HUMIDITY</div><div class="metric-value">' + fmt1(t.humidity_pct) + '<small>%RH</small></div><div class="metric-sub">DHT11 bench environment</div></div>';
      html += '<div class="telemetry-metric"><div class="metric-label">RANGE (HC-SR04)</div><div class="metric-value">' + fmt2(t.distance_cm) + '<small>cm</small></div><div class="metric-sub">node ' + esc(t.node) + ' · ' + esc(t.mode) + '</div></div>';
      html += '</div>';
      html += '<div class="telemetry-history"><span class="metric-label">LEVEL HISTORY</span><div class="sparkline">';
      for (var i = 0; i < hist.length; i++) {
        var h = hist[i];
        html += '<i title="' + esc(h.received_at) + ' ' + (h.level_pct == null ? "" : h.level_pct) + '%" style="height:' + (h.level_pct == null ? 0 : h.level_pct) + '%"></i>';
      }
      html += '</div></div>';
      html += '<div class="fresh">last packet ' + esc(t.received_at) + ' · ' + esc((data.telemetry || {}).count || 0) + ' samples shown · POST /api/telemetry</div>';
    } else {
      html += '<p class="warn">No telemetry received yet. Bring the ESP32 node online (DHT11 + HC-SR04, Mode A tank level).</p>';
      html += '<div class="fresh">Endpoint ready: <span class="mono-inline">POST /api/telemetry</span> (JSON)</div>';
    }
    html += '</article>';

    html += '<article class="card feed"><div class="card-head"><h2>ARXIV // ROMAN</h2><span class="pill">' + esc(arxiv.total || "—") + ' PAPERS</span></div>';
    if (arxiv.error && !(arxiv.entries || []).length) {
      html += '<p class="warn">Feed unavailable: ' + esc(arxiv.error) + '</p>';
    } else {
      html += '<ol class="paper-list">';
      var entries = arxiv.entries || [];
      for (var j = 0; j < Math.min(entries.length, 6); j++) {
        var p = entries[j];
        html += '<li><a href="' + esc(p.link) + '" target="_blank" rel="noreferrer">' + esc(p.title) + '</a>';
        html += '<div class="paper-meta"><span>' + esc((p.authors || []).join(", ")) + '</span><span>' + esc(p.published ? p.published.slice(0, 10) : "") + '</span></div></li>';
      }
      if (!entries.length) html += '<li class="empty">No papers loaded.</li>';
      html += '</ol>';
      if (arxiv.error && entries.length) html += '<p class="warn">Showing cached feed (refresh failed: ' + esc(arxiv.error) + ').</p>';
      if (arxiv.fetched) html += '<div class="fresh">feed updated ' + esc(arxiv.fetched) + '</div>';
    }
    html += '</article></section>';

    html += '<aside class="side-col"><section class="card system">';
    html += '<div class="card-head"><h2>THE SYSTEM</h2><span class="live">ACTIVE</span></div>';
    html += '<div class="sys-row"><span>HP</span><div class="bar"><i style="width:100%"></i></div><strong>100/100</strong></div>';
    html += '<div class="sys-row"><span>MP</span><div class="bar"><i class="amber" style="width:100%"></i></div><strong>100/100</strong></div><hr>';
    html += '<div class="level">LEVEL <span class="green">' + esc(progress.level || 1) + '</span></div>';
    html += '<div class="xp-row"><span>XP</span><span>' + esc(progress.completed_xp || 0) + ' / ' + esc(progress.total_xp || 0) +
      (progress.quests_done < progress.quests_total ? ' (' + esc(progress.xp_to_next || 0) + ' to next level)' : ' (ALL QUESTS COMPLETE)') + '</span></div>';
    html += '<div class="bar xp"><i style="width:' + (progress.xp_pct || 0) + '%"></i></div>';
    html += '<div class="fresh">' + esc(progress.quests_done || 0) + '/' + esc(progress.quests_total || 0) + ' QUESTS COMPLETE</div></section>';

    html += '<section class="card quests"><div class="card-head"><h2>QUEST LOG</h2><span class="pill">DC CARL</span></div><ol class="quest-list">';
    for (var k = 0; k < quests.length; k++) {
      var q = quests[k];
      html += '<li class="quest ' + (q.completed ? "done" : "") + '">';
      html += '<div class="quest-top"><span class="qid">Q' + pad(q.id) + '</span><h3>' + esc(q.title) + '</h3><span class="xp">' + esc(q.xp) + ' XP</span></div>';
      html += '<div class="qsub">' + esc(q.subtitle) + '</div><p class="qdesc">' + esc(q.description) + '</p>';
      html += '<div class="quest-foot">';
      if (q.href) html += '<a class="link" href="' + esc(q.href) + '" target="_blank" rel="noreferrer">OPEN →</a>';
      else html += '<span class="muted">LOGBOOK</span>';
      if (q.completed) html += '<span class="done-mark">✓ LOOT ACQUIRED</span>';
      else html += '<button class="btn small" data-quest="' + esc(q.id) + '">COMPLETE</button>';
      html += '</div></li>';
    }
    html += '</ol></section></aside></div>';

    document.getElementById("roman-root").innerHTML = html;
    document.querySelectorAll("[data-quest]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        fetch("/api/roman/quests/" + encodeURIComponent(btn.dataset.quest) + "/complete", {
          method: "POST",
          headers: { "Accept": "application/json", "Content-Type": "application/json" },
          body: "{}"
        }).then(function () { load(); }).catch(function () {});
      });
    });
    tickClock(m);
  }

  async function load() {
    try {
      var res = await fetch("/api/roman/status", { headers: { "Accept": "application/json" } });
      if (!res.ok) throw new Error(res.status + " " + res.statusText);
      var data = await res.json();
      render(data);
      window.__romanMission = data.mission;
    } catch (e) {
      document.getElementById("roman-root").innerHTML = '<div class="card"><p class="warn">Roman Command failed to load: ' + esc(e.message) + '</p></div>';
    }
  }

  tickClock();
  load();
  setInterval(function () { tickClock(window.__romanMission); }, 15000);
  setInterval(load, 300000);
})();
