/* WardWatch shared front-end code: top bar, live connection, state store, charts, alert cards. */
(function () {
  const VITALS = ["hr", "spo2", "sbp", "rr", "temp"];
  const NAMES = { hr: "Heart rate", spo2: "SpO₂", sbp: "Systolic BP", rr: "Breathing", temp: "Temp" };
  const UNITS = { hr: "/min", spo2: "%", sbp: "mmHg", rr: "/min", temp: "°C" };
  const SHORT = { hr: "HR", spo2: "SpO₂", sbp: "BP", rr: "Resp", temp: "Temp" };
  const COLORS = { hr: "#e11d48", spo2: "#2563eb", sbp: "#7c3aed", rr: "#0d9488", temp: "#ea580c" };

  const TABS = [
    ["/overview", "Overview", ["admin", "doctor"]], ["/dashboard", "Dashboard", ["admin", "doctor"]],
    ["/simulator", "Simulator", ["admin"]], ["/agent", "AI Agent", ["admin", "doctor"]], ["/admin", "Admin", ["admin"]],
  ];
  // Which sign-in this page uses: staff (admin/doctor), the nurse dock, or a caretaker.
  const AS = location.pathname.startsWith("/dock") ? "dock" : location.pathname.startsWith("/care") ? "care" : "staff";

  const listeners = [];
  const WW = {
    VITALS, NAMES, UNITS, COLORS, as: AS,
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
  // Red only when outside the screening range AND away from this patient's usual value
  // (e.g. SpO2 90% is normal for a COPD patient whose baseline is 90%).
  const TOL = { hr: 10, spo2: 2, sbp: 12, rr: 3, temp: 0.6 };
  WW.isBad = (k, v, p) => {
    const r = WW.state?.settings?.screen?.[k];
    if (!r || v == null || (v >= r[0] && v <= r[1])) return false;
    const b = p?.baseline?.[k];
    return b == null || Math.abs(v - b) > TOL[k];
  };
  WW.patient = (id) => WW.state?.patients.find((p) => p.id === id);
  WW.latest = (id) => { const h = WW.state?.history[id]; return h && h.length ? h[h.length - 1] : null; };
  WW.api = async (path, body) => {
    const headers = { "X-WW-As": AS };
    const r = await fetch(path, body === undefined ? { headers } : {
      method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (r.status === 401 && AS === "staff" && location.pathname !== "/login") {
      location.href = `/login?next=${encodeURIComponent(location.pathname + location.search)}`;
    }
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
      <a class="logo" href="/" title="WardWatch home">${LOGO}<span>WardWatch</span></a>
      <nav class="tabs" id="tabs"></nav>
      <div class="topright">
        <span id="modelChip" class="status-dot">AI</span>
        <span id="connChip" class="status-dot">Connecting</span>
        <span id="clock" class="clock"></span>
        <span id="meChip" class="small muted"></span>
        <button class="small" id="logoutBtn">Sign out</button>
      </div>`;
    document.body.prepend(bar);
    WW.active = active;
    document.getElementById("logoutBtn").onclick = async () => { await WW.api("/api/logout", {}); location.href = "/login"; };
    const tick = () => { document.getElementById("clock").textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); };
    tick(); setInterval(tick, 10000);
  }

  function renderTabs() {
    const role = WW.state?.me?.role, el = document.getElementById("tabs");
    if (!el || !role) return;
    el.innerHTML = TABS.filter(([, , roles]) => roles.includes(role))
      .map(([h, n]) => `<a href="${h}" class="${h === WW.active ? "active" : ""}">${n}</a>`).join("");
    const me = document.getElementById("meChip");
    if (me) me.textContent = WW.state.me.label;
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
      case "request": {
        const i = s.requests.findIndex((r) => r.id === data.id);
        if (i >= 0) s.requests[i] = data; else s.requests.unshift(data);
        break;
      }
      case "caretakers": s.caretakers = data; break;
      case "on_duty": s.on_duty = data; break;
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

  async function loadState() { WW.state = await WW.api("/api/state"); renderTabs(); }

  function connect() {
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?as=${AS}`);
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
    ws.onclose = (ev) => {
      WW.connected = false; updateChips();
      if (ev.code === 4401) { // signed out or access revoked
        if (AS === "staff") location.href = `/login?next=${encodeURIComponent(location.pathname + location.search)}`;
        else location.reload();
        return;
      }
      setTimeout(connect, 2000);
    };
  }

  WW.init = async (active) => {
    if (active !== null) renderTopbar(active);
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
      svg += `<circle cx="${x(n - 1)}" cy="${y(last)}" r="3" fill="${WW.isBad(key, last, base != null ? { baseline: { [key]: base } } : null) ? "var(--red)" : COLORS[key]}"/>`;
    }
    return svg + "</svg>";
  };

  WW.vitalTiles = (v, p) => `<div class="vitals">${VITALS.map((k) => `
      <div class="vtile ${v && WW.isBad(k, v[k], p) ? "bad" : ""}">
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
      a.acknowledged ? `<span class="badge ok">${WW.esc(a.ack_by || "Acknowledged")} · ${WW.hm(a.ack_time)}</span>` : "",
      a.no_nurse_on_duty ? `<span class="badge esc" title="No nurse was checked in at a dock, so the doctor was told straight away">No nurse on duty</span>` : "",
      a.caretakers_alerted ? `<span class="badge" title="The caretaker portal showed a plain-language alert">Caretaker alerted</span>` : "",
      a.resolved ? `<span class="badge ok">Resolved</span>` : "",
      a.family_sent ? `<span class="badge ok">Family updated</span>` : "",
    ].join(" ");
    return `<div class="${cls}" data-alert="${a.id}">
      <div class="head">
        <span class="who"><a href="${AS === "staff" ? `/patient?id=${a.patient_id}` : "#"}">${WW.esc(a.patient_name)}</a> <span class="muted" style="font-weight:400">· ${WW.esc(a.bed)}</span></span>
        <span class="spacer"></span>
        <span class="pill ${a.urgency}">${a.urgency === "high" ? "High" : "Medium"}</span>
      </div>
      <div class="muted small">${a.findings.map(WW.esc).join(" · ")} · since ${WW.hm(a.created)}</div>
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
    const html = list.length ? list.map(WW.alertCard).join("") : `<div class="empty">No alerts.</div>`;
    if (el._html === html) return; // unchanged: keep the DOM so taps are never lost
    el._html = html;
    el.innerHTML = html;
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
      if (btn.dataset.act === "ack") {
        const pin = await WW.pinFor("Acknowledge alert");
        if (pin === null) return;
        const a = await WW.api(`/api/alerts/${id}/acknowledge`, { pin });
        WW.toast(`Acknowledged by ${a.ack_by}`);
      }
      if (btn.dataset.act === "family") { box.classList.toggle("hidden"); box.classList.contains("hidden") ? WW.openFamily.delete(id) : WW.openFamily.add(id); }
      if (btn.dataset.act === "cancel") { box.classList.add("hidden"); WW.openFamily.delete(id); }
      if (btn.dataset.act === "send") {
        const msg = box.querySelector("textarea").value;
        const pin = await WW.pinFor("Approve message to family");
        if (pin === null) return;
        WW.openFamily.delete(id);
        box.querySelector("textarea").blur();
        await WW.api(`/api/alerts/${id}/family`, { message: msg, pin });
        WW.toast("Family update approved and sent");
      }
    } catch (e) { WW.toast(e.message); }
  });

  WW.familyList = (list) => list.length ? list.map((f) => `
      <div class="passage" style="border-left-color:var(--green)">
        <div class="src">To ${WW.esc(f.to?.name)} (${WW.esc(f.to?.relation)}) · about ${WW.esc(f.patient_name)} · approved ${WW.time(f.approved_time)}</div>
        <div>${WW.esc(f.message)}</div>
      </div>`).join("") : `<div class="empty">No family updates sent yet.</div>`;

  // ---------------- PIN pad (nurse dock: every action is signed with a personal PIN) ----------------
  WW.askPin = (title, sub = "Enter your personal PIN") => new Promise((resolve) => {
    const bg = document.createElement("div");
    bg.className = "modal-bg";
    bg.innerHTML = `<div class="modal pinpad" role="dialog" aria-label="${WW.esc(title)}">
      <h2>${WW.esc(title)}</h2><div class="muted small">${WW.esc(sub)}</div>
      <input class="pin-input" type="password" inputmode="numeric" autocomplete="off" maxlength="6" aria-label="PIN">
      <div class="keys">${[1, 2, 3, 4, 5, 6, 7, 8, 9, "C", 0, "OK"].map((k) => `<button type="button" data-k="${k}" class="${k === "OK" ? "primary" : ""}">${k}</button>`).join("")}</div>
      <button type="button" class="small" data-k="cancel" style="width:100%;margin-top:8px">Cancel</button></div>`;
    document.body.appendChild(bg);
    const inp = bg.querySelector("input");
    setTimeout(() => inp.focus(), 30);
    const done = (v) => { bg.remove(); resolve(v); };
    const submit = () => { if (/^\d{4,6}$/.test(inp.value)) done(inp.value); else inp.classList.add("shake"); };
    bg.addEventListener("click", (e) => {
      const k = e.target.closest("[data-k]")?.dataset.k;
      if (k === undefined) { if (e.target === bg) done(null); return; }
      inp.classList.remove("shake");
      if (k === "cancel") done(null);
      else if (k === "C") inp.value = "";
      else if (k === "OK") submit();
      else if (inp.value.length < 6) inp.value += k;
    });
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); if (e.key === "Escape") done(null); });
  });
  /* At the dock ask for a PIN; signed-in staff act as themselves. */
  WW.pinFor = (title) => AS === "dock" ? WW.askPin(title) : Promise.resolve("");

  // ---------------- alarm sound (Web Audio; browsers need one tap first) ----------------
  let actx = null, alarmTimer = null;
  WW.unlockSound = () => {
    try { actx ||= new (window.AudioContext || window.webkitAudioContext)(); actx.resume(); } catch (e) { /* no audio */ }
    return !!actx;
  };
  document.addEventListener("pointerdown", WW.unlockSound, { once: true });
  WW.beep = (freq = 880, ms = 180, when = 0) => {
    if (!actx) return;
    const o = actx.createOscillator(), g = actx.createGain(), t = actx.currentTime + when;
    o.type = "square"; o.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.25, t + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, t + ms / 1000);
    o.connect(g).connect(actx.destination); o.start(t); o.stop(t + ms / 1000 + 0.02);
  };
  WW.chime = (urgent) => { // one alarm burst
    const f = urgent ? [988, 784, 988, 784] : [880, 660];
    f.forEach((hz, i) => WW.beep(hz, 170, i * 0.22));
  };
  /* Repeats until stopped (dock: while any alert is unacknowledged). */
  WW.alarm = (on, urgent = false) => {
    if (!on) { clearInterval(alarmTimer); alarmTimer = null; return; }
    if (alarmTimer) return;
    WW.chime(urgent);
    alarmTimer = setInterval(() => WW.chime(urgent), urgent ? 2500 : 4000);
  };

  // ---------------- caretakers & their requests ----------------
  WW.caretakersOf = (pid) => (WW.state?.caretakers || []).filter((c) => c.patient_id === pid);
  WW.presenceChip = (pid) => {
    const cs = WW.caretakersOf(pid);
    if (!cs.length) return `<span class="badge">No caretaker pass</span>`;
    const out = cs.filter((c) => c.presence === "outside");
    return out.length
      ? `<span class="badge ok" title="Caretaker marked themselves as waiting outside the ward">${WW.esc(out.map((c) => c.name).join(", "))} outside</span>`
      : `<span class="badge" title="Has a caretaker pass but is not marked as outside">${WW.esc(cs.map((c) => c.name).join(", "))} · away</span>`;
  };
  WW.requestCard = (r) => `<div class="req ${r.open ? "open" : ""}" data-req="${r.id}">
      <div class="row"><b>${WW.esc(r.from)}</b><span class="muted small">${WW.esc(r.relation)} of ${WW.esc(r.patient_name)} · ${WW.esc(r.bed)}</span><span class="spacer"></span><span class="muted small">${WW.hm(r.created)}</span></div>
      <div>${WW.esc(r.kind_label)}${r.text ? `: <i>${WW.esc(r.text)}</i>` : ""}</div>
      ${r.open ? `<div class="row" style="margin-top:6px">
          <input class="reply" placeholder="Reply (optional)" maxlength="300" style="flex:1;min-width:140px">
          <button class="small primary" data-reply="${r.id}">Reply</button></div>`
        : `<div class="muted small" style="margin-top:4px">↳ ${WW.esc(r.reply)} · ${WW.esc(r.replied_by)} ${WW.hm(r.replied_time)}</div>`}
    </div>`;
  WW.renderRequests = (el, showDone = false) => {
    if (el.contains(document.activeElement) && document.activeElement.classList.contains("reply")) return;
    const list = (WW.state.requests || []).filter((r) => showDone || r.open || Date.now() / 1000 - r.replied_time < 600);
    const html = list.length ? list.slice(0, 30).map(WW.requestCard).join("") : `<div class="empty">No caretaker requests.</div>`;
    if (el._html === html) return;
    el._html = html;
    el.innerHTML = html;
  };
  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-reply]");
    if (!b) return;
    const reply = b.closest("[data-req]").querySelector(".reply").value;
    const pin = await WW.pinFor("Reply to caretaker");
    if (pin === null) return;
    try { await WW.api(`/api/requests/${b.dataset.reply}/reply`, { reply, pin }); WW.toast("Reply sent to caretaker"); } catch (e) { WW.toast(e.message); }
  });

  window.WW = WW;
})();
