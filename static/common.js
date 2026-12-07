/* WardWatch shared front-end code: top bar, live connection, state store, charts, alert cards. */
(function () {
  const VITALS = ["hr", "spo2", "sbp", "rr", "temp"];
  const NAMES = { hr: "Heart rate", spo2: "SpO₂", sbp: "Systolic BP", rr: "Breathing", temp: "Temp" };
  const UNITS = { hr: "/min", spo2: "%", sbp: "mmHg", rr: "/min", temp: "°C" };
  const SHORT = { hr: "HR", spo2: "SpO₂", sbp: "BP", rr: "Resp", temp: "Temp" };
  const COLORS = { hr: "#e11d48", spo2: "#2563eb", sbp: "#7c3aed", rr: "#0d9488", temp: "#ea580c" };

  const TABS = [
    ["/", "Overview"], ["/dashboard", "Dashboard"], ["/simulator", "Simulator"],
    ["/agent", "AI Agent"], ["/admin", "Admin"],
  ];

  const listeners = [];
  const WW = {
    VITALS, NAMES, UNITS, COLORS,
    state: null,
    connected: false,
    on(fn) { listeners.push(fn); },
  };

  // ---------------- helpers ----------------
  WW.esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  WW.time = (t) => t ? new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  WW.hm = (t) => t ? new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  WW.ago = (t) => {
    const s = Math.max(0, Math.round(Date.now() / 1000 - t));
    return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`;
  };
  WW.fmt = (k, v) => v == null ? "–" : k === "temp" ? Number(v).toFixed(1) : Math.round(v);
  WW.isBad = (k, v) => {
    const r = WW.state?.settings?.screen?.[k];
    return r && v != null && (v < r[0] || v > r[1]);
  };
  WW.patient = (id) => WW.state?.patients.find((p) => p.id === id);
  WW.latest = (id) => { const h = WW.state?.history[id]; return h && h.length ? h[h.length - 1] : null; };
  WW.api = async (path, body) => {
    const r = await fetch(path, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!r.ok) {
      let msg = r.statusText;
      try { msg = (await r.json()).detail || msg; } catch (e) { /* ignore */ }
      throw new Error(msg);
    }
    return r.json();
  };
  WW.toast = (msg) => {
    const el = document.createElement("div");
    el.className = "toast"; el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 2600);
  };

  // ---------------- top bar ----------------
  const LOGO = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h4l2-4 3 8 2-4h7"/></svg>`;

  function renderTopbar(active) {
    const bar = document.createElement("header");
    bar.className = "topbar";
    bar.innerHTML = `
      <a class="logo" href="/">${LOGO}<span>WardWatch</span></a>
      <nav class="tabs">${TABS.map(([h, n]) => `<a href="${h}" class="${h === active ? "active" : ""}">${n}</a>`).join("")}</nav>
      <div class="topright">
        <span id="modelChip" class="status-dot">AI</span>
        <span id="connChip" class="status-dot">Connecting</span>
        <span id="clock" class="clock"></span>
      </div>`;
    document.body.prepend(bar);
    const tick = () => { document.getElementById("clock").textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); };
    tick(); setInterval(tick, 10000);
  }

  function updateChips() {
    const m = WW.state?.model;
    const mc = document.getElementById("modelChip");
    if (mc && m) {
      mc.className = `status-dot ${m.available ? "ok" : "warn"}`;
      mc.textContent = m.available ? "AI online" : "AI offline";
      mc.title = m.available ? `${m.model} running on this computer`
        : m.ollama ? `Model ${m.model} not downloaded. Run: ollama pull ${m.model}. Backup rules are in use.`
        : "Ollama is not running. Backup rules are in use.";
    }
    const cc = document.getElementById("connChip");
    if (cc) {
      cc.className = `status-dot ${WW.connected ? "ok" : "bad"}`;
      cc.textContent = WW.connected ? "Live" : "Reconnecting";
    }
  }

  // ---------------- state + websocket ----------------
  let pending = false;
  function emit(type, data) {
    updateChips();
    if (type === "vitals" || type === "status") {
      if (pending) return;
      pending = true;
      requestAnimationFrame(() => { pending = false; listeners.forEach((fn) => fn(type, data)); });
    } else {
      listeners.forEach((fn) => fn(type, data));
    }
  }

  function apply(type, data) {
    const s = WW.state;
    switch (type) {
      case "vitals":
        for (const r of data) {
          (s.history[r.patient_id] ||= []).push(r.vitals);
          if (s.history[r.patient_id].length > 120) s.history[r.patient_id].shift();
          s.status[r.patient_id] = r.status;
        }
        break;
      case "status": s.status[data.patient_id] = { ...s.status[data.patient_id], ...data }; break;
      case "mode": {
        const p = WW.patient(data.patient_id); if (p) p.mode = data.mode;
        if (s.status[data.patient_id]) { s.status[data.patient_id].mode = data.mode; s.status[data.patient_id].mode_label = data.label; }
        break;
      }
      case "alert": {
        const i = s.alerts.findIndex((a) => a.id === data.id);
        if (i >= 0) s.alerts[i] = data; else s.alerts.unshift(data);
        s.counts.open_alerts = s.alerts.filter((a) => !a.resolved).length;
        break;
      }
      case "family": s.family_updates.unshift(data); break;
      case "agent_run":
        s.runs.unshift(data); if (s.runs.length > 100) s.runs.pop();
        if (data.decision) s.counts.decisions++;
        break;
      case "patients":
        s.patients = data; s.counts.patients = data.length;
        for (const p of data) { s.history[p.id] ||= []; }
        break;
      case "settings": s.settings = data; break;
      case "model": s.model = data; break;
    }
  }

  async function loadState() { WW.state = await WW.api("/api/state"); }

  function connect() {
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    ws.onopen = async () => {
      WW.connected = true;
      try { await loadState(); } catch (e) { /* ignore */ }
      emit("init");
    };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (!WW.state) return;
      apply(msg.type, msg.data);
      emit(msg.type, msg.data);
    };
    ws.onclose = () => { WW.connected = false; updateChips(); setTimeout(connect, 2000); };
  }

  WW.init = async (active) => {
    renderTopbar(active);
    try { await loadState(); emit("init"); } catch (e) { WW.toast("Cannot reach the WardWatch server"); }
    connect();
  };

  // ---------------- charts (plain SVG) ----------------
  /* opts: key, height, width, points (number of readings), showAxis, baseline */
  WW.chart = (hist, key, opts = {}) => {
    const W = opts.width || 300, H = opts.height || 70, n = opts.points || 60;
    const padL = opts.showAxis ? 30 : 2, padR = 4, padT = 6, padB = opts.showAxis ? 16 : 4;
    const data = (hist || []).slice(-n).map((r) => r[key]);
    const range = WW.state?.settings?.screen?.[key] || [0, 1];
    const base = opts.baseline;
    let lo = Math.min(range[0], ...data, base ?? Infinity), hi = Math.max(range[1], ...data, base ?? -Infinity);
    if (key === "spo2") hi = Math.max(hi, 100);
    const pad = (hi - lo) * 0.08 || 1; lo -= pad; hi += pad;
    const x = (i) => padL + (i / Math.max(1, n - 1)) * (W - padL - padR);
    const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);
    const off = n - data.length;
    const path = data.map((v, i) => `${i ? "L" : "M"}${x(i + off).toFixed(1)},${y(v).toFixed(1)}`).join("");
    const rTop = y(Math.min(range[1], hi)), rBot = y(Math.max(range[0], lo));
    let svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="height:${H}px">`;
    svg += `<rect class="range" x="${padL}" y="${rTop}" width="${W - padL - padR}" height="${Math.max(0, rBot - rTop)}"/>`;
    if (opts.showAxis) {
      for (const v of [range[0], range[1]]) {
        svg += `<line class="grid" x1="${padL}" x2="${W - padR}" y1="${y(v)}" y2="${y(v)}"/><text x="${padL - 4}" y="${y(v) + 3}" text-anchor="end">${v}</text>`;
      }
      svg += `<text x="${padL}" y="${H - 3}">${Math.round(n * (WW.state?.settings?.tick || 2) / 60 * 10) / 10} min ago</text><text x="${W - padR}" y="${H - 3}" text-anchor="end">now</text>`;
    }
    if (base != null) svg += `<line class="base" x1="${padL}" x2="${W - padR}" y1="${y(base)}" y2="${y(base)}"/>`;
    if (path) {
      svg += `<path class="line" d="${path}" stroke="${COLORS[key]}" vector-effect="non-scaling-stroke"/>`;
      const last = data[data.length - 1];
      svg += `<circle cx="${x(n - 1)}" cy="${y(last)}" r="3" fill="${WW.isBad(key, last) ? "var(--red)" : COLORS[key]}"/>`;
    }
    return svg + "</svg>";
  };

  WW.vitalTiles = (v) => `<div class="vitals">${VITALS.map((k) => `
      <div class="vtile ${v && WW.isBad(k, v[k]) ? "bad" : ""}">
        <div class="k" title="${NAMES[k]}">${SHORT[k]}</div>
        <div><span class="v">${v ? WW.fmt(k, v[k]) : "–"}</span><span class="u">${UNITS[k]}</span></div>
      </div>`).join("")}</div>`;

  WW.passages = (ctx) => (ctx || []).map((c) => `
      <div class="passage ${c.kind}">
        <div class="src">${c.kind === "patient_record" ? "Patient record" : "Guideline"} · ${WW.esc(c.source)} · ${Math.round(c.similarity * 100)}% match</div>
        <div>${WW.esc(c.text)}</div>
      </div>`).join("");

  // ---------------- alert cards ----------------
  WW.alertCard = (a) => {
    const cls = ["alert", a.urgency, a.acknowledged ? "ack" : "", a.resolved ? "resolved" : ""].join(" ");
    const badges = [
      a.escalated ? `<span class="badge esc">Escalated to doctor</span>` : "",
      a.upgraded ? `<span class="badge up">Upgraded</span>` : "",
      a.acknowledged ? `<span class="badge ok">Acknowledged ${WW.hm(a.ack_time)}</span>` : "",
      a.resolved ? `<span class="badge ok">Resolved</span>` : "",
      a.family_sent ? `<span class="badge ok">Family updated</span>` : "",
    ].join(" ");
    return `<div class="${cls}" data-alert="${a.id}">
      <div class="head">
        <span class="who"><a href="/patient?id=${a.patient_id}">${WW.esc(a.patient_name)}</a> <span class="muted" style="font-weight:400">· ${WW.esc(a.bed)}</span></span>
        <span class="spacer"></span>
        <span class="pill ${a.urgency}">${a.urgency === "high" ? "High" : "Medium"}</span>
      </div>
      <div class="muted small">${a.findings.map(WW.esc).join(" · ")} · ${WW.ago(a.created)}</div>
      ${badges.trim() ? `<div class="row" style="gap:4px;margin-top:6px">${badges}</div>` : ""}
      <dl>
        <dt>Why</dt><dd>${WW.esc(a.reason)}</dd>
        <dt>Do first</dt><dd>${WW.esc(a.action)}</dd>
        <dt>Notified</dt><dd>${a.sent_to.join(", ")}</dd>
      </dl>
      <details><summary>Evidence · decided by ${WW.esc(a.decided_by)}</summary>${WW.passages(a.context)}</details>
      ${a.resolved ? "" : `<div class="row">
        <button class="small primary" data-act="ack" ${a.acknowledged ? "disabled" : ""}>Acknowledge</button>
        <button class="small" data-act="family">${a.family_sent ? "Send another update…" : "Update family…"}</button>
      </div>
      <div class="family-box hidden">
        <label>Message to ${WW.esc(WW.patient(a.patient_id)?.family?.name || "family")} (${WW.esc(WW.patient(a.patient_id)?.family?.relation || "")})</label>
        <textarea>${WW.esc(a.family_draft)}</textarea>
        <div class="row" style="margin-top:6px"><button class="small primary" data-act="send">Approve &amp; send</button><button class="small" data-act="cancel">Cancel</button></div>
      </div>`}
    </div>`;
  };

  // keep open family editors across re-renders
  WW.openFamily = new Set();
  WW.renderAlerts = (el, list) => {
    if (el.contains(document.activeElement) && document.activeElement.tagName === "TEXTAREA") return; // don't clobber typing
    el.innerHTML = list.length ? list.map(WW.alertCard).join("") : `<div class="empty">No alerts.</div>`;
    for (const id of WW.openFamily) {
      el.querySelector(`[data-alert="${id}"] .family-box`)?.classList.remove("hidden");
    }
  };

  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-act]");
    if (!btn) return;
    const card = btn.closest("[data-alert]");
    if (!card) return;
    const id = Number(card.dataset.alert);
    const box = card.querySelector(".family-box");
    try {
      if (btn.dataset.act === "ack") { await WW.api(`/api/alerts/${id}/acknowledge`, {}); WW.toast("Alert acknowledged"); }
      if (btn.dataset.act === "family") { box.classList.toggle("hidden"); box.classList.contains("hidden") ? WW.openFamily.delete(id) : WW.openFamily.add(id); }
      if (btn.dataset.act === "cancel") { box.classList.add("hidden"); WW.openFamily.delete(id); }
      if (btn.dataset.act === "send") {
        const msg = box.querySelector("textarea").value;
        WW.openFamily.delete(id);
        box.querySelector("textarea").blur();
        await WW.api(`/api/alerts/${id}/family`, { message: msg });
        WW.toast("Family update approved and sent");
      }
    } catch (e) { WW.toast(e.message); }
  });

  WW.familyList = (list) => list.length ? list.map((f) => `
      <div class="passage" style="border-left-color:var(--green)">
        <div class="src">To ${WW.esc(f.to?.name)} (${WW.esc(f.to?.relation)}) · about ${WW.esc(f.patient_name)} · approved ${WW.time(f.approved_time)}</div>
        <div>${WW.esc(f.message)}</div>
      </div>`).join("") : `<div class="empty">No family updates sent yet.</div>`;

  window.WW = WW;
})();
