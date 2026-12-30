(() => {
  const tg = window.Telegram && window.Telegram.WebApp;
  if (tg) {
    tg.ready();
    tg.expand();
  }

  let state = null;
  let activeTab = "today";
  let timerHandle = null;

  const $ = (id) => document.getElementById(id);

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function haptic(kind = "light") {
    try {
      if (!tg || !tg.HapticFeedback) return;
      if (kind === "success") tg.HapticFeedback.notificationOccurred("success");
      else tg.HapticFeedback.impactOccurred(kind);
    } catch (_) {}
  }

  function toast(msg, onUndo = null, durationMs = 2600) {
    const el = $("toast");
    el.innerHTML = "";
    const span = document.createElement("span");
    span.textContent = msg;
    el.appendChild(span);
    if (typeof onUndo === "function") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "toast-undo-btn";
      btn.textContent = "↩ Undo";
      btn.onclick = async () => {
        clearTimeout(toast._t);
        el.classList.add("hidden");
        await onUndo();
      };
      el.appendChild(btn);
    }
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), durationMs);
  }

  function applyTheme(user) {
    const html = document.documentElement;
    const mode = (user && user.theme_mode) || "comfort_dark";
    if (mode === "auto" && tg && tg.colorScheme === "light") {
      html.setAttribute("data-theme", "soft_light");
    } else if (mode === "soft_light") {
      html.setAttribute("data-theme", "soft_light");
    } else {
      html.setAttribute("data-theme", "comfort_dark");
    }
    html.classList.toggle("large-text", Boolean(user && user.large_text));
  }

  async function api(path, body = null) {
    const headers = {
      "X-Telegram-Init-Data": (tg && tg.initData) || "",
    };
    const opts = { method: body ? "POST" : "GET", headers };
    if (body) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    if (!res.ok) {
      const text = await res.text();
      throw new Error(text || `HTTP ${res.status}`);
    }
    return res.json();
  }

  function formatMinJS(mins) {
    const dayOff = Math.floor(mins / 1440);
    const mod = ((mins % 1440) + 1440) % 1440;
    const h = String(Math.floor(mod / 60)).padStart(2, "0");
    const m = String(mod % 60).padStart(2, "0");
    return dayOff > 0 ? `${h}:${m} (+${dayOff}d)` : `${h}:${m}`;
  }

  function computePreviewSlots(startMin, spanMin = 720) {
    const r5 = (x) => Math.round(x / 5) * 5;
    const six = [0, 1, 2, 3, 4, 5].map((i) => formatMinJS(r5(startMin + (i * spanMin) / 5)));
    const four = [0, 1, 2, 3].map((i) => formatMinJS(r5(startMin + (i * spanMin) / 3)));
    return { six, four, end: formatMinJS(startMin + spanMin), crosses: startMin + spanMin > 1440 };
  }

  function openSheet(html) {
    $("sheet-panel").innerHTML = html;
    $("sheet-backdrop").classList.remove("hidden");
  }

  function closeSheet() {
    $("sheet-backdrop").classList.add("hidden");
    $("sheet-panel").innerHTML = "";
  }

  $("sheet-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "sheet-backdrop") closeSheet();
  });

  function showWakeSheet() {
    const cur = state.anchor.start_min;
    const nowD = new Date();
    const nowMin = Math.round((nowD.getHours() * 60 + nowD.getMinutes()) / 5) * 5;
    const presets = [
      { label: "Now", min: nowMin },
      { label: "09:00", min: 540 },
      { label: "10:00", min: 600 },
      { label: "10:30", min: 630 },
      { label: "11:00", min: 660 },
      { label: "12:00", min: 720 },
      { label: "14:00", min: 840 },
    ];
    let selectedMin = cur;

    const renderBody = () => {
      const p = computePreviewSlots(selectedMin, state.user.span_min || 720);
      const valHHMM = formatMinJS(selectedMin).slice(0, 5);
      openSheet(`
        <p class="card-kicker">Dynamic 12-Hour Window</p>
        <h2 class="card-title">When did you start today?</h2>
        <p class="small muted">Today shifts cleanly and resets back to ${esc(state.user.default_start_time)} tomorrow.</p>
        <div class="chip-row">
          ${presets.map((pr) => `<button type="button" class="chip ${pr.min === selectedMin ? "selected" : ""}" data-preset="${pr.min}">${esc(pr.label)}</button>`).join("")}
        </div>
        <div class="field-group" style="margin-top:14px">
          <label class="field-label" for="wake-time-input">Custom start time</label>
          <input id="wake-time-input" class="input" type="time" value="${esc(valHHMM)}">
        </div>
        <div class="card" style="background:var(--surface-elev);margin-top:10px">
          <div class="small"><b>Window preview:</b> ${esc(valHHMM)} → ${esc(p.end)}</div>
          <div class="small muted" style="margin-top:6px"><b>6×/day:</b> ${esc(p.six.join(", "))}</div>
          <div class="small muted" style="margin-top:4px"><b>4×/day:</b> ${esc(p.four.join(", "))}</div>
          ${p.crosses ? `<div class="small" style="color:var(--warn);margin-top:6px">⚠ Crosses midnight. You can compress to finish by 23:55.</div>` : ""}
        </div>
        <div class="btn-row">
          <button type="button" class="btn btn-primary grow-2" id="wake-apply">Apply 12h Window</button>
          <button type="button" class="btn btn-ghost" id="wake-reset">Reset</button>
        </div>
        ${p.crosses ? `<div class="btn-row"><button type="button" class="btn" id="wake-compress">🌙 Compress ${esc(valHHMM)}–23:55</button></div>` : ""}
      `);
      document.querySelectorAll("[data-preset]").forEach((btn) => {
        btn.onclick = () => {
          selectedMin = Number(btn.dataset.preset);
          renderBody();
        };
      });
      $("wake-time-input").onchange = (e) => {
        const [h, m] = e.target.value.split(":").map(Number);
        if (!Number.isNaN(h) && !Number.isNaN(m)) {
          selectedMin = h * 60 + m;
          renderBody();
        }
      };
      $("wake-apply").onclick = async () => {
        haptic("light");
        state = await api("/api/wake", { mode: "set", start_min: selectedMin, service_date: state.service_date });
        closeSheet();
        renderAll();
        toast("Window updated!");
      };
      $("wake-reset").onclick = async () => {
        state = await api("/api/wake", { mode: "reset", service_date: state.service_date });
        closeSheet();
        renderAll();
        toast("Reset to default");
      };
      if ($("wake-compress")) {
        $("wake-compress").onclick = async () => {
          haptic("light");
          state = await api("/api/wake", { mode: "compress", start_min: selectedMin, service_date: state.service_date });
          closeSheet();
          renderAll();
          toast("Compressed before midnight");
        };
      }
    };
    renderBody();
  }

  function showShiftConfirmSheet(s) {
    openSheet(`
      <p class="card-kicker">Late First Drop Detected</p>
      <h2 class="card-title">Shift today to ${esc(s.start_time)}–${esc(s.end_time)}?</h2>
      <p class="small muted">You logged your first dose later than your default ${esc(state.user.default_start_time)}. Re-space today's remaining doses across 12 hours?</p>
      ${s.crosses_midnight ? `<p class="small" style="color:var(--warn)">This crosses midnight. You can compress before midnight instead.</p>` : ""}
      <div class="btn-row">
        <button type="button" class="btn btn-primary grow-2" id="shift-yes">Shift to ${esc(s.start_time)}–${esc(s.end_time)}</button>
        <button type="button" class="btn btn-ghost" id="shift-no">Keep default</button>
      </div>
      ${s.crosses_midnight ? `<div class="btn-row"><button type="button" class="btn" id="shift-comp">🌙 Compress ${esc(s.start_time)}–${esc(s.compressed_end_time)}</button></div>` : ""}
    `);
    $("shift-yes").onclick = async () => {
      state = await api("/api/wake", { mode: "set", start_min: s.start_min, service_date: s.service_date });
      closeSheet();
      renderAll();
      toast(`Shifted to ${s.start_time}–${s.end_time}`);
    };
    $("shift-no").onclick = () => closeSheet();
    if ($("shift-comp")) {
      $("shift-comp").onclick = async () => {
        state = await api("/api/wake", { mode: "compress", start_min: s.start_min, service_date: s.service_date });
        closeSheet();
        renderAll();
        toast("Compressed before midnight");
      };
    }
  }

  function showPostponeSheet(medId, slotIndex, label) {
    let selectedMins = 15;
    const presets = [
      { label: "5m", mins: 5 },
      { label: "10m", mins: 10 },
      { label: "15m", mins: 15 },
      { label: "30m", mins: 30 },
      { label: "45m", mins: 45 },
      { label: "1h", mins: 60 },
      { label: "2h", mins: 120 },
    ];
    const render = () => {
      openSheet(`
        <p class="card-kicker">Postpone Dose</p>
        <h2 class="card-title">How long to postpone${label ? ` ${esc(label)}` : ""}?</h2>
        <div class="chip-row">
          ${presets.map((p) => `<button type="button" class="chip ${selectedMins === p.mins ? "selected" : ""}" data-pmin="${p.mins}">${esc(p.label)}</button>`).join("")}
        </div>
        <div class="field-group" style="margin-top:14px">
          <label class="field-label" for="postpone-custom-min">Custom minutes (1–240)</label>
          <input id="postpone-custom-min" class="input" type="number" min="1" max="240" value="${selectedMins}">
        </div>
        <div class="btn-row">
          <button type="button" class="btn btn-primary grow-2" id="postpone-confirm">Postpone ${selectedMins} min</button>
          <button type="button" class="btn btn-ghost" id="postpone-cancel">Cancel</button>
        </div>
      `);
      document.querySelectorAll("[data-pmin]").forEach((btn) => {
        btn.onclick = () => {
          selectedMins = Number(btn.dataset.pmin);
          render();
        };
      });
      $("postpone-custom-min").oninput = (e) => {
        const v = Number(e.target.value);
        if (v >= 1 && v <= 240) {
          selectedMins = Math.round(v);
          $("postpone-confirm").textContent = `Postpone ${selectedMins} min`;
        }
      };
      $("postpone-cancel").onclick = closeSheet;
      $("postpone-confirm").onclick = async () => {
        const raw = Number($("postpone-custom-min").value);
        const mins = Math.max(1, Math.min(240, Math.round(raw || selectedMins)));
        closeSheet();
        await logDose(medId, slotIndex, "snooze", mins);
      };
    };
    render();
  }

  async function logDose(medId, slotIndex, action, minutes = 15) {
    try {
      haptic(action === "taken" ? "success" : "light");
      const payload = {
        med_id: medId,
        slot_index: slotIndex,
        action,
        service_date: state.service_date,
      };
      if (action === "snooze") payload.minutes = minutes;
      const res = await api("/api/dose", payload);
      const shift = res.suggest_shift;
      const timerStarted = Boolean(res.timer_started);
      delete res.suggest_shift;
      delete res.timer_started;
      state = res;
      const sum = (state.summaries || []).find((s) => s.med_id === medId);
      const medLabel = sum ? sum.short_name : "Dose";
      renderAll();
      if (action === "taken") {
        toast(timerStarted ? `${medLabel} timer started` : `${medLabel} logged (past slot — no timer)`, () => logDose(medId, slotIndex, "reset"), 8000);
      } else if (action === "already_taken") {
        toast(`${medLabel} marked done`, () => logDose(medId, slotIndex, "reset"), 8000);
      } else if (action === "reset") {
        toast(`Undid ${medLabel}`);
      } else if (action === "snooze") {
        toast(`Postponed ${minutes} min`, () => logDose(medId, slotIndex, "reset"), 8000);
      } else if (action === "skipped") {
        toast(`Skipped ${medLabel}`, () => logDose(medId, slotIndex, "reset"), 8000);
      }
      if (shift) showShiftConfirmSheet(shift);
    } catch (err) {
      toast(`Error: ${err.message}`);
    }
  }

  function renderOnboarding() {
    const el = $("view-onboarding");
    $("tab-bar").classList.add("hidden");
    $("wake-pill").classList.add("hidden");
    $("header-subtitle").textContent = "Welcome · Setup";
    el.classList.remove("hidden");

    const gt = state.ground_truth;
    el.innerHTML = `
      <div class="card hero">
        <p class="card-kicker">Step 1 · Ground Truth Course</p>
        <h2 class="card-title">Your ASA / PRK Medication Sheet</h2>
        <p class="small muted">Lower-bound defaults (Day 1 = Surgery Day, 30-day months). Editable anytime in Course &amp; Settings.</p>
        <div class="queue-list">
          ${gt.medications.map((m) => `
            <div class="queue-item">
              <div>
                <div><b>${esc(m.short_name)}</b> <span class="badge ${m.kind === "drop" ? "drop" : "tablet"}">${esc(m.role)}</span></div>
                <div class="small muted">${esc(m.printed_regimen)}</div>
                ${m.safety_note ? `<div class="small" style="color:var(--warn)">⚠ ${esc(m.safety_note)}</div>` : ""}
              </div>
            </div>
          `).join("")}
        </div>
        <p class="small muted" style="margin-top:10px">${esc(gt.drop_order_note)}</p>
      </div>
      <div class="card">
        <p class="card-kicker">Step 2 · Actual Surgery Date</p>
        <div class="field-group">
          <label class="field-label" for="onb-date">Surgery date (Day 1)</label>
          <input id="onb-date" class="input" type="date" value="${esc(state.today)}">
        </div>
        <div class="field-group">
          <label class="field-label" for="onb-mid">If joining mid-course, tablet counts:</label>
          <select id="onb-mid" class="input">
            <option value="estimate">Assume earlier days already taken</option>
            <option value="zero">Start all tablet counts fresh (0 taken)</option>
          </select>
        </div>
        <div class="field-group">
          <label class="field-label" for="onb-earlier">Earlier today (morning up to now):</label>
          <select id="onb-earlier" class="input">
            <option value="taken">Already used — mark earlier today taken (Recommended)</option>
            <option value="fresh">Start fresh from now (ignore past)</option>
          </select>
        </div>
        <div class="btn-row">
          <button type="button" class="btn btn-primary" id="onb-save">Start My Recovery Plan</button>
        </div>
      </div>
    `;
    $("onb-save").onclick = async () => {
      try {
        haptic("success");
        state = await api("/api/onboarding", {
          surgery_date: $("onb-date").value,
          tz: state.user.tz || "Asia/Kolkata",
          mid_course_mode: $("onb-mid").value,
          earlier_today_mode: $("onb-earlier").value,
        });
        el.classList.add("hidden");
        renderAll();
      } catch (err) {
        toast(`Error: ${err.message}`);
      }
    };
  }

  function startGapCountdown() {
    clearInterval(timerHandle);
    const activeEye = (state.active_eye_pings || [])[0];
    const activeGap = (state.active_gap_pings || [])[0];
    if (!activeEye && !activeGap) return;
    let buzzedOpen = false;
    let buzzedNext = false;

    const fmt = (sec) => {
      const mm = String(Math.floor(sec / 60)).padStart(2, "0");
      const ss = String(sec % 60).padStart(2, "0");
      return `${mm}:${ss}`;
    };

    const updateClock = () => {
      const label = document.getElementById("gap-countdown-label");
      const clock = document.getElementById("gap-countdown-clock");
      if (!label || !clock) return;
      const now = Math.floor(Date.now() / 1000);

      if (activeEye) {
        if (now < activeEye.hold_until_ts) {
          label.textContent = "Put 1 drop in each eye…";
          clock.textContent = fmt(activeEye.hold_until_ts - now);
          return;
        }
        if (now < activeEye.due_ts) {
          label.textContent = "😌 Keep eyes closed — open in";
          clock.textContent = fmt(activeEye.due_ts - now);
          return;
        }
        if (!buzzedOpen) {
          buzzedOpen = true;
          haptic("success");
          toast("👀 You can open your eyes now!");
        }
      }

      if (activeGap) {
        const rem = Math.max(0, activeGap.due_ts - now);
        if (rem > 0) {
          label.textContent = activeEye ? "👀 Open eyes! Next drop in" : "Wait gap before next drop";
          clock.textContent = fmt(rem);
        } else {
          if (!buzzedNext) {
            buzzedNext = true;
            haptic("light");
          }
          label.textContent = "💧 Ready for next drop!";
          clock.textContent = "Now";
        }
      } else if (activeEye) {
        label.textContent = "👀 You can open your eyes now!";
        clock.textContent = "Done";
      }
    };
    updateClock();
    timerHandle = setInterval(updateClock, 500);
  }

  function slotRelation(nominalMin, nowMin) {
    if (nominalMin >= nowMin - 30 && nominalMin <= nowMin + 15) return "due_now";
    if (nominalMin > nowMin + 15) return "upcoming";
    return "earlier";
  }

  function formatEta(deltaMin) {
    if (deltaMin <= 0) return "now";
    if (deltaMin < 60) return `in ${deltaMin}m`;
    const h = Math.floor(deltaMin / 60);
    const m = deltaMin % 60;
    return m ? `in ${h}h ${m}m` : `in ${h}h`;
  }

  function renderToday() {
    const el = $("view-today");
    const prog = state.progress;
    const pct = prog.total ? Math.round((prog.taken / prog.total) * 100) : 0;
    const activeOral = state.summaries.filter((s) => s.kind !== "drop" && !s.completed_course);
    const nowMin = typeof state.now_min === "number" ? state.now_min : (new Date().getHours() * 60 + new Date().getMinutes());
    const tzLabel = state.tz_label || "IST";

    const pendingSess = state.drop_sessions.filter((s) => !s.all_done);
    const dueNowSess = pendingSess.filter((s) => slotRelation(s.nominal_min, nowMin) === "due_now");
    const upcomingSess = pendingSess.filter((s) => slotRelation(s.nominal_min, nowMin) === "upcoming");
    const earlierSess = pendingSess.filter((s) => slotRelation(s.nominal_min, nowMin) === "earlier");

    let nextSess = null;
    let focusKind = "done";
    if (dueNowSess.length) {
      nextSess = dueNowSess[0];
      focusKind = "due_now";
    } else if (upcomingSess.length) {
      nextSess = upcomingSess[0];
      focusKind = "upcoming";
    } else if (earlierSess.length) {
      nextSess = earlierSess[earlierSess.length - 1];
      focusKind = "earlier";
    }

    const pendingTabs = state.tablet_events.filter((t) => t.status === "pending" || t.status === "snoozed");
    const nextTab = pendingTabs.find((t) => slotRelation(t.nominal_min, nowMin) !== "earlier") || pendingTabs[0];
    const activeGap = (state.active_gap_pings || [])[0];
    const activeEye = (state.active_eye_pings || [])[0];
    const timerHtml = (activeEye || activeGap) ? `
      <div class="timer-banner">
        <span id="gap-countdown-label">Timer active</span>
        <span id="gap-countdown-clock" class="timer-clock">--:--</span>
      </div>` : "";

    let heroHtml = "";
    if (nextSess) {
      const nextItem = nextSess.items.find((i) => i.status === "pending" || i.status === "snoozed");
      const kickerLabel =
        focusKind === "due_now"
          ? `Due Now · ${nextSess.nominal_time} ${tzLabel}`
          : focusKind === "upcoming"
            ? `Up Next · ${nextSess.nominal_time} ${tzLabel} (${formatEta(nextSess.nominal_min - nowMin)})`
            : `Latest Unlogged · ${nextSess.nominal_time} ${tzLabel}`;
      heroHtml = `
        <div class="card hero">
          <p class="card-kicker">${esc(kickerLabel)}</p>
          <h2 class="card-title">${esc(nextItem ? nextItem.name : "Done")}</h2>
          <p class="small muted">${esc(nextItem ? `${nextItem.dose_text} · ${nextItem.instruction}` : "")}</p>
          ${timerHtml}
          <div class="queue-list">
            ${nextSess.items.map((it) => `
              <div class="queue-item ${it.status === "taken" || it.status === "skipped" ? "done" : ""} ${nextItem && it.med_id === nextItem.med_id ? "current" : ""}">
                <div>
                  <span class="queue-time">${esc(it.guided_time)}</span>
                  <b>${esc(it.short_name)}</b>
                  ${it.is_lubricant && nextSess.items.length > 1 ? `<span class="badge drop">last</span>` : ""}
                  ${it.med_id === "flurisone" ? `<span class="small muted">shake well</span>` : ""}
                </div>
                ${it.status === "taken" || it.status === "skipped"
                  ? `<button type="button" class="queue-undo-btn" data-dose="${esc(it.med_id)}:${it.slot_index}:reset">↩ Undo</button>`
                  : `<span class="badge">Due</span>`}
              </div>
            `).join("")}
          </div>
          ${nextItem ? (focusKind === "earlier" ? `
            <p class="small muted" style="margin:10px 0 0">This session already passed (${esc(nextSess.nominal_time)} ${esc(tzLabel)}). Log it quietly below — no eyes-closed timer will fire.</p>
            <div class="btn-row">
              <button type="button" class="btn btn-primary grow-2" data-dose="${esc(nextItem.med_id)}:${nextItem.slot_index}:already_taken">✅ Already took ${esc(nextItem.short_name)}</button>
              <button type="button" class="btn btn-ghost" data-dose="${esc(nextItem.med_id)}:${nextItem.slot_index}:skipped">⏭ Skip</button>
            </div>
          ` : `
            <p class="small muted" style="margin:10px 0 0">Tap when bottle is in hand: ${state.user.drop_hold_sec || 7}s apply → ${state.user.eye_close_min || 3}m eyes closed → next drop at ${state.user.drop_gap_min || 5}m.</p>
            <div class="btn-row">
              <button type="button" class="btn btn-primary" data-dose="${esc(nextItem.med_id)}:${nextItem.slot_index}:taken">💧 Apply ${esc(nextItem.short_name)} (${state.user.drop_hold_sec || 7}s → ${state.user.eye_close_min || 3}m)</button>
            </div>
            <div class="btn-row">
              <button type="button" class="btn" data-dose="${esc(nextItem.med_id)}:${nextItem.slot_index}:already_taken">✅ Already took</button>
              <button type="button" class="btn" data-dose="${esc(nextItem.med_id)}:${nextItem.slot_index}:snooze">⏰ Postpone</button>
              <button type="button" class="btn btn-ghost" data-dose="${esc(nextItem.med_id)}:${nextItem.slot_index}:skipped">⏭ Skip</button>
            </div>
          `) : ""}
          ${nextItem && state.recovery_day >= 6 && nextItem.med_id === "cequa" && (state.user.cyclosporine_brand || "cequa") !== "cizia" ? `
            <div class="btn-row"><button type="button" class="btn" id="hero-switch-cizia">🔄 Switched to Cizia (no fridge)</button></div>` : ""}
          ${nextItem && state.recovery_day >= 6 && nextItem.med_id === "nevanac" ? `
            <div class="btn-row"><button type="button" class="btn btn-ghost" id="hero-fin-nevanac">🏁 Nevanac bottle finished — stop</button></div>` : ""}
          ${nextItem && state.recovery_day >= 6 && nextItem.med_id === "ducira_gel" ? `
            <div class="btn-row"><button type="button" class="btn btn-ghost" id="hero-fin-ducira">🏁 Ducira tube finished — stop</button></div>` : ""}
        </div>`;
    } else if (nextTab) {
      const sum = state.summaries.find((s) => s.med_id === nextTab.med_id);
      const unit = nextTab.kind === "capsule" ? "caps" : "tabs";
      heroHtml = `
        <div class="card hero-tablet">
          <p class="card-kicker">Next Oral Dose · ${esc(nextTab.nominal_time)}</p>
          <h2 class="card-title">${esc(nextTab.name)}</h2>
          <p class="small muted">${esc(nextTab.dose_text)} · ${esc(nextTab.instruction)} · <b>${sum ? sum.remaining : 0} ${unit} left</b></p>
          <div class="btn-row">
            <button type="button" class="btn btn-amber grow-2" data-dose="${esc(nextTab.med_id)}:${nextTab.slot_index}:taken">✓ Taken</button>
            <button type="button" class="btn" data-dose="${esc(nextTab.med_id)}:${nextTab.slot_index}:snooze">Postpone</button>
            <button type="button" class="btn btn-ghost" data-dose="${esc(nextTab.med_id)}:${nextTab.slot_index}:skipped">Skip</button>
          </div>
        </div>`;
    } else {
      heroHtml = `
        <div class="card hero">
          <p class="card-kicker">All Caught Up</p>
          <h2 class="card-title">Every dose logged today ✨</h2>
          ${timerHtml}
          <p class="small muted">Rest your eyes and wear UV goggles outdoors.</p>
        </div>`;
    }

    const timelineItems = [
      ...state.drop_sessions.map((s) => ({
        min: s.nominal_min,
        time: s.nominal_time,
        done: s.all_done,
        rel: slotRelation(s.nominal_min, nowMin),
        kind: "drop",
        title: s.items.map((i) => i.short_name).join(" → "),
        sub: `${s.items.filter((i) => i.status === "taken").length}/${s.items.length} done`,
        actionItem: s.items.find((i) => i.status === "pending" || i.status === "snoozed"),
        undoItems: s.items.filter((i) => i.status === "taken" || i.status === "skipped"),
      })),
      ...state.tablet_events.map((t) => ({
        min: t.nominal_min,
        time: t.nominal_time,
        done: t.status === "taken" || t.status === "skipped",
        rel: slotRelation(t.nominal_min, nowMin),
        kind: "tablet",
        title: t.name,
        sub: `Dose ${t.dose_number}/${t.total_doses} · ${t.remaining_after_done} left after`,
        actionItem: (t.status === "pending" || t.status === "snoozed") ? t : null,
        undoItems: (t.status === "taken" || t.status === "skipped") ? [t] : [],
      })),
    ].sort((a, b) => a.min - b.min);

    const nowAndUpcoming = timelineItems.filter((it) => it.rel !== "earlier");
    const earlierItems = timelineItems.filter((it) => it.rel === "earlier");

    const renderTimelineRow = (it) => {
      const statusBadge = it.done
        ? `<span class="badge ok">✓</span>`
        : it.rel === "due_now"
          ? `<button type="button" class="chip selected" data-dose="${esc(it.actionItem.med_id)}:${it.actionItem.slot_index}:taken">Now · ✓</button>`
          : it.rel === "upcoming"
            ? `<button type="button" class="chip" data-dose="${esc(it.actionItem.med_id)}:${it.actionItem.slot_index}:already_taken">✓</button>`
            : `<button type="button" class="chip" data-dose="${esc(it.actionItem.med_id)}:${it.actionItem.slot_index}:already_taken">Log</button>`;
      const stateTag = !it.done && it.rel === "due_now"
        ? ` <span class="badge drop">NOW</span>`
        : !it.done && it.rel === "upcoming"
          ? ` <span class="badge">${esc(formatEta(it.min - nowMin))}</span>`
          : !it.done && it.rel === "earlier"
            ? ` <span class="badge warn">Earlier</span>`
            : "";
      const undoChips = (it.undoItems || []).length
        ? `<div class="chip-row" style="margin-top:6px">${it.undoItems.map((u) => `<button type="button" class="queue-undo-btn" data-dose="${esc(u.med_id)}:${u.slot_index}:reset">↩ Undo ${esc(u.short_name)}</button>`).join("")}</div>`
        : "";
      return `
        <div class="timeline-row ${it.done ? "done" : ""}">
          <div>
            <span class="queue-time">${esc(it.time)}</span>
            <span class="badge ${it.kind}">${it.kind === "drop" ? "💧 Drops" : "💊 Tablet"}</span>${stateTag}
            <div style="margin-top:4px;font-weight:600">${esc(it.title)}</div>
            <div class="small muted">${esc(it.sub)}</div>
            ${undoChips}
          </div>
          ${statusBadge}
        </div>`;
    };

    el.innerHTML = `
      ${state.midnight_warning ? `
        <div class="card warn-card">
          <b>Window runs past midnight (${esc(state.anchor.end_time)})</b>
          <div class="small muted">Tap your window pill above to compress before midnight if sleeping earlier.</div>
        </div>` : ""}
      ${(state.care_today || []).map((c) => `
        <div class="card">
          <p class="card-kicker">Today's Milestone</p>
          <div class="card-title" style="font-size:1em">${esc(c.title)}</div>
          <div class="small muted">${esc(c.body)}</div>
        </div>`).join("")}
      ${activeOral.length ? `
        <div class="tablet-strip">
          ${activeOral.map((s) => `
            <div class="tablet-pill">
              <div class="name">${esc(s.short_name)}</div>
              <div class="count">${s.remaining}/${s.total_doses} ${s.kind === "capsule" ? "caps" : "tabs"} left</div>
            </div>`).join("")}
        </div>` : ""}
      ${heroHtml}
      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <span class="card-kicker" style="margin:0">Now &amp; Upcoming (${esc(state.now_time || "")} ${esc(tzLabel)})</span>
          <span class="small"><b>${prog.taken}/${prog.total}</b> done</span>
        </div>
        <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
        <div style="margin-top:8px">
          ${nowAndUpcoming.length ? nowAndUpcoming.map(renderTimelineRow).join("") : `<div class="small muted" style="padding:8px 0">No more scheduled doses left today.</div>`}
        </div>
      </div>
      ${earlierItems.length ? `
      <div class="card" style="opacity:0.86">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
          <span class="card-kicker" style="margin:0">Earlier Today (since ${esc(state.anchor.start_time)})</span>
          <span class="small muted">${earlierItems.filter((i) => !i.done).length} unlogged</span>
        </div>
        <div>${earlierItems.map(renderTimelineRow).join("")}</div>
      </div>` : ""}
    `;

    el.querySelectorAll("[data-dose]").forEach((btn) => {
      btn.onclick = () => {
        const [medId, slot, action] = btn.dataset.dose.split(":");
        if (action === "snooze") {
          const sum = state.summaries.find((s) => s.med_id === medId);
          showPostponeSheet(medId, Number(slot), sum ? sum.short_name : "");
          return;
        }
        logDose(medId, Number(slot), action);
      };
    });
    if ($("hero-switch-cizia")) {
      $("hero-switch-cizia").onclick = async () => {
        haptic("success");
        state = await api("/api/settings", { cyclosporine_brand: "cizia" });
        renderAll();
        toast("Switched to Cizia (room temp)");
      };
    }
    if ($("hero-fin-nevanac")) {
      $("hero-fin-nevanac").onclick = async () => {
        haptic("light");
        state = await api("/api/med-override", { med_id: "nevanac", paused: true, custom_note: "finished" });
        renderAll();
        toast("Nevanac marked finished");
      };
    }
    if ($("hero-fin-ducira")) {
      $("hero-fin-ducira").onclick = async () => {
        haptic("light");
        state = await api("/api/med-override", { med_id: "ducira_gel", paused: true, custom_note: "finished" });
        renderAll();
        toast("Ducira Gel marked finished");
      };
    }
    startGapCountdown();
  }

  function renderCourse() {
    const el = $("view-course");
    el.innerHTML = `
      <div class="card">
        <p class="card-kicker">Full Recovery Roadmap · Day ${state.recovery_day}</p>
        <p class="small muted" style="margin:0">Surgery Date: <b>${esc(state.user.surgery_date)}</b> · 30-day months · Lower-bound defaults. Adjust any duration below if your doctor extends it.</p>
      </div>
      ${state.summaries.map((s) => {
        const pct = s.duration_days ? Math.min(100, Math.round((Math.max(0, s.current_day) / s.duration_days) * 100)) : 0;
        const unit = s.kind === "capsule" ? "caps" : "tabs";
        return `
          <div class="card">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px">
              <div>
                <div class="card-title">${esc(s.name)}</div>
                <div class="small muted">${esc(s.phase_label)} · ends ${esc(s.end_date)}</div>
              </div>
              <span class="badge ${s.paused ? "warn" : s.completed_course ? "ok" : s.kind === "drop" ? "drop" : "tablet"}">
                ${s.paused ? "Paused" : s.completed_course ? "Done" : `${s.days_left}d left`}
              </span>
            </div>
            <div class="progress-track"><div class="progress-fill ${s.kind === "drop" ? "" : "tablet"}" style="width:${pct}%"></div></div>
            <div class="small muted">${esc(s.printed_regimen)}</div>
            ${s.safety_note ? `<div class="small" style="color:var(--warn);margin-top:6px">⚠ ${esc(s.safety_note)}</div>` : ""}
            ${s.total_doses !== null ? `
              <div class="setting-row" style="padding-bottom:0;margin-top:8px">
                <div>
                  <div class="small"><b>${s.remaining}/${s.total_doses} ${unit} remaining</b></div>
                  <div class="small muted">Already taken before bot: ${s.taken_offset}</div>
                </div>
                <div class="stepper">
                  <button type="button" class="btn" data-off="${esc(s.med_id)}:${Math.max(0, s.taken_offset - 1)}">−</button>
                  <button type="button" class="btn" data-off="${esc(s.med_id)}:${s.taken_offset + 1}">+</button>
                </div>
              </div>` : ""}
            <div class="chip-row">
              ${s.med_id === "cequa" ? `
                <button type="button" class="chip ${(state.user.cyclosporine_brand || "cequa") === "cequa" ? "selected" : ""}" data-brand="cequa">Cequa (fridge)</button>
                <button type="button" class="chip ${(state.user.cyclosporine_brand || "cequa") === "cizia" ? "selected" : ""}" data-brand="cizia">Cizia (no fridge)</button>
              ` : ""}
              ${s.duration_choices.length > 1 ? s.duration_choices.map((d) => `
                <button type="button" class="chip ${s.duration_days === d ? "selected" : ""}" data-dur="${esc(s.med_id)}:${d}">${d >= 60 ? `${Math.round(d / 30)} mo (${d}d)` : `${d} days`}</button>
              `).join("") : ""}
              <button type="button" class="chip ${s.paused ? "selected" : ""}" data-mpause="${esc(s.med_id)}:${s.paused ? 0 : 1}">${s.paused ? "Resume med" : (s.med_id === "nevanac" || s.med_id === "ducira_gel") ? "Bottle/tube finished" : "Pause med"}</button>
            </div>
          </div>`;
      }).join("")}
    `;

    el.querySelectorAll("[data-brand]").forEach((btn) => {
      btn.onclick = async () => {
        haptic("light");
        state = await api("/api/settings", { cyclosporine_brand: btn.dataset.brand });
        renderAll();
        toast(`Switched to ${btn.dataset.brand === "cizia" ? "Cizia (room temp)" : "Cequa (fridge)"}`);
      };
    });
    el.querySelectorAll("[data-dur]").forEach((btn) => {
      btn.onclick = async () => {
        const [medId, d] = btn.dataset.dur.split(":");
        state = await api("/api/med-override", { med_id: medId, duration_days: Number(d) });
        renderAll();
        toast("Duration updated");
      };
    });
    el.querySelectorAll("[data-off]").forEach((btn) => {
      btn.onclick = async () => {
        const [medId, off] = btn.dataset.off.split(":");
        state = await api("/api/med-override", { med_id: medId, taken_offset: Number(off) });
        renderAll();
      };
    });
    el.querySelectorAll("[data-mpause]").forEach((btn) => {
      btn.onclick = async () => {
        const [medId, p] = btn.dataset.mpause.split(":");
        state = await api("/api/med-override", { med_id: medId, paused: p === "1" });
        renderAll();
        toast(p === "1" ? "Medication paused" : "Medication resumed");
      };
    });
  }

  function renderCare() {
    const el = $("view-care");
    const gt = state.ground_truth;
    el.innerHTML = `
      <div class="card hero">
        <p class="card-kicker">Multi-Drop Spacing Rule</p>
        <div class="small">${esc(gt.drop_order_note)}</div>
      </div>
      <div class="card">
        <p class="card-kicker">Post-Op Expectations (Ground Truth)</p>
        <ol style="margin:8px 0 0;padding-left:20px" class="small">
          ${gt.guidance.map((g) => `<li style="margin-bottom:8px">${esc(g)}</li>`).join("")}
        </ol>
      </div>
      <div class="card">
        <p class="card-kicker">Recovery Milestones</p>
        ${gt.milestones.map((m) => `
          <div class="timeline-row ${state.recovery_day > m.day ? "done" : ""}">
            <div>
              <b>${esc(m.title)}</b>
              <div class="small muted">${esc(m.body)}</div>
            </div>
            <span class="badge ${state.recovery_day === m.day ? "drop" : ""}">D${m.day}</span>
          </div>`).join("")}
      </div>
      <div class="card warn-card">
        <div class="small">${esc(gt.disclaimer)}</div>
      </div>
    `;
  }

  function renderSettings() {
    const el = $("view-settings");
    const u = state.user;
    el.innerHTML = `
      <div class="card">
        <p class="card-kicker">Schedule Defaults</p>
        <div class="field-group">
          <label class="field-label" for="set-sd">Surgery Date (Day 1)</label>
          <input id="set-sd" class="input" type="date" value="${esc(u.surgery_date)}">
        </div>
        <div class="field-group">
          <label class="field-label" for="set-start">Default Daily Start Time (12h span)</label>
          <input id="set-start" class="input" type="time" value="${esc(u.default_start_time)}">
        </div>
        <div class="field-group">
          <label class="field-label" for="set-tz">Timezone</label>
          <select id="set-tz" class="input">
            ${["Asia/Kolkata", "UTC", "Asia/Dubai", "Asia/Singapore", "Europe/London", "America/New_York"].map((z) => `<option value="${z}" ${u.tz === z ? "selected" : ""}>${z}</option>`).join("")}
          </select>
        </div>
        <div class="btn-row">
          <button type="button" class="btn btn-primary" id="set-save">Save Defaults</button>
        </div>
      </div>
      <div class="card">
        <p class="card-kicker">Drop Timers &amp; Notifications</p>
        <div class="setting-row">
          <span>Apply hold buffer</span>
          <div class="chip-row" style="margin:0">
            ${[5, 7, 10, 15].map((h) => `<button type="button" class="chip ${(u.drop_hold_sec || 7) === h ? "selected" : ""}" data-hold="${h}">${h}s</button>`).join("")}
          </div>
        </div>
        <div class="setting-row">
          <span>Eyes closed timer</span>
          <div class="chip-row" style="margin:0">
            ${[1, 2, 3, 4, 5].map((e) => `<button type="button" class="chip ${(u.eye_close_min || 3) === e ? "selected" : ""}" data-eye="${e}">${e}m</button>`).join("")}
          </div>
        </div>
        <div class="setting-row">
          <span>Next-drop gap</span>
          <div class="chip-row" style="margin:0">
            ${[3, 5, 10].map((g) => `<button type="button" class="chip ${u.drop_gap_min === g ? "selected" : ""}" data-gap="${g}">${g}m</button>`).join("")}
          </div>
        </div>
        <div class="setting-row">
          <span>5-min follow-up pings</span>
          <button type="button" class="chip ${u.step_gap_pings ? "selected" : ""}" id="toggle-pings">${u.step_gap_pings ? "ON" : "OFF"}</button>
        </div>
        <div class="setting-row">
          <span>All reminders</span>
          <button type="button" class="chip ${u.paused ? "selected" : ""}" id="toggle-pause">${u.paused ? "Paused" : "Active"}</button>
        </div>
      </div>
      <div class="card">
        <p class="card-kicker">Eye-Comfort Display</p>
        <div class="setting-row">
          <span>Theme</span>
          <div class="chip-row" style="margin:0">
            ${[["comfort_dark", "Dark"], ["soft_light", "Cream"], ["auto", "Auto"]].map(([k, l]) => `<button type="button" class="chip ${u.theme_mode === k ? "selected" : ""}" data-theme-pick="${k}">${l}</button>`).join("")}
          </div>
        </div>
        <div class="setting-row">
          <span>Larger text (eye rest)</span>
          <button type="button" class="chip ${u.large_text ? "selected" : ""}" id="toggle-font">${u.large_text ? "Large" : "Normal"}</button>
        </div>
        <div class="btn-row">
          <button type="button" class="btn btn-ghost" id="btn-undo">↩ Undo Last Dose / Shift</button>
        </div>
      </div>
    `;

    $("set-save").onclick = async () => {
      state = await api("/api/settings", {
        surgery_date: $("set-sd").value,
        default_start_time: $("set-start").value,
        tz: $("set-tz").value,
      });
      renderAll();
      toast("Defaults saved");
    };
    el.querySelectorAll("[data-gap]").forEach((b) => {
      b.onclick = async () => {
        state = await api("/api/settings", { drop_gap_min: Number(b.dataset.gap) });
        renderAll();
      };
    });
    el.querySelectorAll("[data-hold]").forEach((b) => {
      b.onclick = async () => {
        state = await api("/api/settings", { drop_hold_sec: Number(b.dataset.hold) });
        renderAll();
        toast(`Hold buffer: ${b.dataset.hold}s`);
      };
    });
    el.querySelectorAll("[data-eye]").forEach((b) => {
      b.onclick = async () => {
        state = await api("/api/settings", { eye_close_min: Number(b.dataset.eye) });
        renderAll();
        toast(`Eyes closed timer: ${b.dataset.eye}m`);
      };
    });
    $("toggle-pings").onclick = async () => {
      state = await api("/api/settings", { step_gap_pings: !u.step_gap_pings });
      renderAll();
    };
    $("toggle-pause").onclick = async () => {
      state = await api("/api/settings", { paused: !u.paused });
      renderAll();
      toast(state.user.paused ? "Reminders paused" : "Reminders active");
    };
    el.querySelectorAll("[data-theme-pick]").forEach((b) => {
      b.onclick = async () => {
        state = await api("/api/settings", { theme_mode: b.dataset.themePick });
        renderAll();
      };
    });
    $("toggle-font").onclick = async () => {
      state = await api("/api/settings", { large_text: !u.large_text });
      renderAll();
    };
    $("btn-undo").onclick = async () => {
      state = await api("/api/dose", { action: "undo" });
      renderAll();
      toast("Undid last action");
    };
  }

  function renderAll() {
    applyTheme(state.user);
    if (state.needs_onboarding) {
      renderOnboarding();
      return;
    }
    $("view-onboarding").classList.add("hidden");
    $("tab-bar").classList.remove("hidden");
    $("wake-pill").classList.remove("hidden");
    const clockPart = state.now_time ? ` · ${state.now_time} ${state.tz_label || "IST"}` : "";
    $("header-subtitle").textContent = `Day ${state.recovery_day}${clockPart}`;
    $("wake-pill-text").textContent = `${state.anchor.start_time}–${state.anchor.end_time}`;
    $("wake-pill").onclick = showWakeSheet;

    ["today", "course", "care", "settings"].forEach((t) => {
      $(`view-${t}`).classList.toggle("hidden", t !== activeTab);
    });
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === activeTab);
    });

    if (activeTab === "today") renderToday();
    else if (activeTab === "course") renderCourse();
    else if (activeTab === "care") renderCare();
    else renderSettings();
  }

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.onclick = () => {
      haptic("light");
      activeTab = btn.dataset.tab;
      renderAll();
    };
  });

  async function boot() {
    try {
      state = await api("/api/state");
      renderAll();
    } catch (err) {
      $("header-subtitle").textContent = "Open inside Telegram";
      $("view-today").classList.remove("hidden");
      $("view-today").innerHTML = `
        <div class="card warn-card">
          <h2 class="card-title">Open from @Hana_Drops_Bot</h2>
          <p class="small muted">This Mini App authenticates securely using your Telegram session (${esc(err.message)}).</p>
        </div>`;
    }
  }

  boot();
})();
