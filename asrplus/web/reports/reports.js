(() => {
  "use strict";
  const $ = (s, p = document) => p.querySelector(s),
    $$ = (s, p = document) => [...p.querySelectorAll(s)];
  const state = { dates: [], analytics: null, hourly: null, active: "", liveBusy: false, liveStamp: null, navToken: 0, zone: "", today: "", message: "" };
  const networkName = document.body.dataset.networkName || "Network";
  const fileStem = networkName.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "network";
  const zoneLabel = (z) => String(z || "").replaceAll("_", " ") || "this node's time zone";
  const VIEWS = ["latest", "daily", "analytics", "station", "activity", "export"];
  const esc = (v) =>
    String(v ?? "").replace(
      /[&<>'"]/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          "'": "&#39;",
          '"': "&quot;",
        })[c],
    );
  const num = (v) => (v == null ? "N/A" : Number(v).toLocaleString());
  const duration = (v) => {
    if (v == null) return "N/A";
    let s = Math.max(0, Math.round(Number(v))),
      h = Math.floor(s / 3600);
    s %= 3600;
    let m = Math.floor(s / 60);
    s %= 60;
    return h ? `${h}h ${m}m ${s}s` : m ? `${m}m ${s}s` : `${s}s`;
  };
  const niceDate = (d) =>
    new Date(d + "T12:00:00").toLocaleDateString(undefined, {
      year: "numeric",
      month: "long",
      day: "numeric",
    });
  const nodeToday = () => {
    try {
      const parts = new Intl.DateTimeFormat("en-US", {
        timeZone: state.zone || undefined,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).formatToParts(new Date());
      const value = Object.fromEntries(parts.map((part) => [part.type, part.value]));
      return `${value.year}-${value.month}-${value.day}`;
    } catch {
      return state.today || new Date().toISOString().slice(0, 10);
    }
  };
  const addDays = (day, n) => {
    const d = new Date(day + "T12:00:00Z");
    d.setUTCDate(d.getUTCDate() + n);
    return d.toISOString().slice(0, 10);
  };
  async function api(params) {
    const r = await fetch("api.php?" + new URLSearchParams(params), {
      credentials: "same-origin",
    });
    let data;
    try {
      data = await r.json();
    } catch {
      throw new Error(`Request failed (${r.status})`);
    }
    if (!r.ok || !data.ok)
      throw new Error(data.error || `Request failed (${r.status})`);
    return data;
  }
  function notice(message = "") {
    $("#notice").textContent = message;
  }
  function show(view, activeView = view) {
    state.active = activeView;
    $$(".view").forEach((v) => (v.hidden = v.id !== `view-${view}`));
    // The address names the view, so the shared menu and chips mark it.
    if (location.hash !== `#${activeView}`)
      history.replaceState(null, "", `${location.pathname}${location.search}#${activeView}`);
    document.dispatchEvent(new Event("asrplus-nav-sync"));
  }
  function openView(view) {
    if (view === "latest") openLive();
    else { ++state.navToken; show(view); }
    // Opening the log shows the last week at once.
    if (view === "activity" && !$("#activity-results").childElementCount)
      activitySearch().catch((e) => notice(e.message));
  }
  function card(label, value, detail = "") {
    return `<div class="card"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div>${detail ? `<div class="detail">${esc(detail)}</div>` : ""}</div>`;
  }
  function stationRows(rows, showHub = false) {
    return rows
      .map(
        (r, i) =>
          `<tr data-default="${i}"><td>${esc(r.call ?? r.callsign)}</td><td>${esc(r.id ?? r.node_id)}</td>${showHub ? `<td>${esc(r.hub || "—")}</td>` : ""}<td>${esc(r.mode)}</td><td class="dir-${String(r.direction).toLowerCase()}">${esc(r.direction || "—")}</td><td class="location">${esc(r.location || "—")}</td><td class="num" data-value="${Number(r.connected_seconds) || 0}">${duration(r.connected_seconds)}</td><td class="num" data-value="${r.keyups ?? -1}">${num(r.keyups)}</td><td class="num" data-value="${Number(r.airtime_seconds) || 0}">${duration(r.airtime_seconds)}</td></tr>`,
      )
      .join("");
  }
  function stationTable(rows, id, showHub = false) {
    const headers = showHub
        ? [
            "Callsign",
            "Node / ID",
            "Hub",
            "Mode",
            "Direction",
            "Location",
            "Connected",
            "Key-ups",
            "Talk time",
          ]
        : [
            "Callsign",
            "Node / ID",
            "Mode",
            "Direction",
            "Location",
            "Connected",
            "Key-ups",
            "Talk time",
          ],
      numericStart = showHub ? 6 : 5;
    return `<div class="table-tools"><input type="search" placeholder="Search these results" aria-label="Search these results"><button class="reset-sort" type="button">Reset sorting</button></div><div class="table-wrap"><table id="${id}"><thead><tr>${headers.map((h, i) => `<th class="${i >= numericStart ? "num" : ""}"><button type="button" data-col="${i}">${h}</button></th>`).join("")}</tr></thead><tbody>${stationRows(rows, showHub)}</tbody></table></div>`;
  }
  function defaultSort(rows) {
    const order = { OUT: 0, IN: 1, BOTH: 2, "—": 3 };
    return [...rows].sort(
      (a, b) =>
        (order[a.direction ?? "—"] ?? 3) - (order[b.direction ?? "—"] ?? 3) ||
        (b.keyups ?? -1) - (a.keyups ?? -1) ||
        (b.airtime_seconds ?? 0) - (a.airtime_seconds ?? 0) ||
        String(a.call).localeCompare(String(b.call)),
    );
  }
  function bindTables(root) {
    $$("table", root).forEach((table) => {
      const body = $("tbody", table);
      $$("th button", table).forEach((button) =>
        button.addEventListener("click", () => {
          const col = +button.dataset.col,
            th = button.parentElement,
            asc = th.dataset.order !== "asc";
          $$("th", table).forEach((x) => {
            delete x.dataset.order;
            x.removeAttribute("aria-sort");
          });
          th.dataset.order = asc ? "asc" : "desc";
          th.setAttribute("aria-sort", asc ? "ascending" : "descending");
          const rows = $$("tr", body).sort((a, b) => {
            const ac = a.children[col],
              bc = b.children[col],
              av = ac.dataset.value ?? ac.textContent.trim().toLowerCase(),
              bv = bc.dataset.value ?? bc.textContent.trim().toLowerCase(),
              an = Number(av),
              bn = Number(bv),
              cmp =
                Number.isFinite(an) && Number.isFinite(bn)
                  ? an - bn
                  : String(av).localeCompare(String(bv), undefined, {
                      numeric: true,
                    });
            return asc ? cmp : -cmp;
          });
          rows.forEach((r) => body.append(r));
        }),
      );
      const tools = table
        .closest(".hub, #station-results")
        ?.querySelector(".table-tools");
      if (tools) {
        $("input", tools)?.addEventListener("input", (e) =>
          $$("tr", body).forEach(
            (r) =>
              (r.hidden = !r.textContent
                .toLowerCase()
                .includes(e.target.value.toLowerCase())),
          ),
        );
        $(".reset-sort", tools)?.addEventListener("click", () => {
          $$("tr", body)
            .sort((a, b) => +a.dataset.default - +b.dataset.default)
            .forEach((r) => body.append(r));
          $$("th", table).forEach((x) => {
            delete x.dataset.order;
            x.removeAttribute("aria-sort");
          });
        });
      }
    });
  }
  const localStamp = (value) => new Date(value).toLocaleString(undefined,{dateStyle:"medium",timeStyle:"long",timeZone:state.zone||undefined});
  async function loadReport(day, context = "daily") {
    const token = ++state.navToken;
    notice();
    const data = await api({ action: "report", date: day });
    if (token !== state.navToken) return;
    renderReport(data.report, context, day);
  }
  function renderReport(r, context, day) {
    const live = context === "latest",
      s = r.summary || {},
      idx = state.dates.findIndex((x) => x.day === day),
      prev = state.dates[idx + 1]?.day,
      next = state.dates[idx - 1]?.day;
    let html = live ? `<div class="report-head"><div><div class="eyebrow">TODAY SO FAR</div><h2>Today's activity</h2><div class="muted">Since ${esc(localStamp(r.window_start))}<br>Recorded up to ${esc(localStamp(r.window_end))}</div><div class="muted" id="live-freshness" role="status">Updates by itself</div></div><div class="report-nav"><button type="button" id="live-refresh">Refresh</button>${r.previous_report_day ? `<button type="button" data-day="${esc(r.previous_report_day)}">Yesterday's report</button>` : ""}</div></div><p class="muted">A transmission is counted when it ends. Today's numbers grow during the day; the daily report is saved after midnight (${esc(zoneLabel(r.timezone || state.zone))}).</p>` : `<div class="report-head"><div><div class="eyebrow">DAILY REPORT</div><h2>${niceDate(r.day)}</h2><div class="muted">Midnight to midnight, ${esc(zoneLabel(r.timezone || state.zone))} &nbsp;|&nbsp; Saved ${esc(localStamp(r.generated_at))}</div></div><div class="report-nav">${prev ? `<button type="button" data-day="${prev}">Previous day</button>` : ""}${next ? `<button type="button" data-day="${next}">Next day</button>` : ""}<a class="button" href="export.php?kind=stations&amp;dates=${esc(r.day)}">Download CSV</a></div></div>`;
    html += `<div class="coverage ${s.coverage_complete ? "" : "partial"}"><strong>${s.coverage_complete ? "Recorded the whole time" : "Not recorded the whole time"}</strong>${(r.coverage_notes || []).map((n) => `<div>${esc(n)}</div>`).join("")}</div><div class="cards">${card("Stations connected", num(s.unique_connections))}${card("Most at once", num(s.peak))}${card("Key-ups", num(s.keyups))}${card("Talk time", duration(s.airtime_seconds))}${card("Connected time", duration(s.connected_seconds))}</div>`;
    const breakdown = s.transmission_breakdown;
    if (breakdown) {
      const unknown = breakdown.unclassified || {};
      const rows = [["Incoming", "incoming"], ["Outgoing", "outgoing"]];
      if (Object.hasOwn(breakdown, "digital_ingress")) rows.push(["Bridges", "digital_ingress"]);
      if (Number(unknown.keyups) || Number(unknown.airtime_seconds)) rows.push(["Direction not known", "unclassified"]);
      rows.push(["Total", "total"]);
      html += `<section class="panel direction-panel"><h2>Who started the link</h2><div class="direction-wrap"><table class="direction-table" aria-label="Transmissions by link direction"><thead><tr><th scope="col">Link</th><th scope="col">Key-ups</th><th scope="col">Talk time</th></tr></thead><tbody>${rows.map(([label,key]) => `<tr class="direction-${key}"><th scope="row">${label}</th><td>${esc(num(breakdown[key]?.keyups))}</td><td>${esc(duration(breakdown[key]?.airtime_seconds))}</td></tr>`).join("")}</tbody></table></div><p class="direction-note muted">Incoming: the other station connected to your hub. Outgoing: your hub connected to the other station. Only recorded activity is counted.</p></section>`;
    }
    if ((r.digital || []).length) html += `<div class="panel"><h2>Bridge activity</h2><div class="cards">${r.digital.map((d) => card(d.mode, num(d.keyups) + " key-ups", `${num(d.unique_stations)} stations · ${duration(d.airtime_seconds)}`)).join("")}</div></div>`;
    for (const hub of r.hubs || []) {
      const rows = defaultSort(
        (r.stations || []).filter((x) => x.hub === hub.name),
      );
      html += `<section class="hub"><div class="hub-head"><h2>${esc(hub.name)}</h2><span class="status ${hub.available ? "" : "missing"}">${esc(hub.available ? hub.health || "Available" : "Not reachable")}</span></div><div class="cards">${card("Most at once", num(hub.peak))}${card("Key-ups", num(hub.keyups))}${card("Talk time", duration(hub.airtime_seconds))}${card("Stations", hub.available ? num(rows.length) : "N/A")}</div>${rows.length ? stationTable(rows, "hub-" + esc(hub.node)) : `<div class="panel empty">${hub.coverage_complete ? "No station activity recorded." : "No stations recorded. The hub was not recorded the whole time."}</div>`}</section>`;
    }
    html += `<section class="panel"><h2>Hub outages</h2>${(r.health_events || []).length ? `<ul>${r.health_events.map((x) => `<li>${esc(typeof x === "string" ? x : JSON.stringify(x))}</li>`).join("")}</ul>` : '<p class="muted">No hub went offline.</p>'}</section>`;
    const root = $("#daily-report");
    const saved = live ? $$(".hub table", root).map(t => ({
      id: t.id, search: t.closest(".hub").querySelector("input[type=search]")?.value || "",
      col: t.querySelector("th[data-order] button")?.dataset.col,
      order: t.querySelector("th[data-order]")?.dataset.order
    })) : [];
    root.innerHTML = html;
    $$("[data-day]", root).forEach((b) =>
      b.addEventListener("click", () =>
        loadReport(b.dataset.day, "daily").catch((e) => notice(e.message)),
      ),
    );
    bindTables(root);
    for (const old of saved) {
      const t = document.getElementById(old.id);
      if (!t) continue;
      const input = t.closest(".hub").querySelector("input[type=search]");
      if (input && old.search) { input.value = old.search; input.dispatchEvent(new Event("input")); }
      if (old.col != null) {
        const button = t.querySelector(`th button[data-col="${old.col}"]`);
        if (button) { button.click(); if (old.order === "desc") button.click(); }
      }
    }
    if (live) $("#live-refresh").addEventListener("click", () => loadLive());
    else { state.liveStamp = null; $("#daily-date").value = day; }
    if (!live) show("latest", context);
  }
  function liveFreshness(message = "") {
    const el = $("#live-freshness");
    if (!el) return;
    const age = state.liveStamp ? Math.max(0, Math.round((Date.now() - Date.parse(state.liveStamp))/1000)) : null;
    el.textContent = message || (age > 120 ? "Not updated for " + Math.round(age / 60) + " minutes. Is the report recorder running?" :
      "Updates by itself · last update " + age + " seconds ago");
  }
  async function loadLive() {
    if (state.liveBusy || state.active !== "latest" || document.hidden) return;
    state.liveBusy = true;
    const token = state.navToken;
    try {
      const data = await api({action:"live"});
      if (state.active !== "latest" || token !== state.navToken) return;
      if (!data.ready) {
        state.liveStamp = null;
        $("#daily-report").innerHTML = `<div class="panel empty-state"><h2>Today's activity</h2><p>${esc(state.message || "Nothing recorded yet today.")}</p><p class="muted">If this does not change within a few minutes, run <code>sudo asrplus check</code> on the node.</p><button type="button" id="live-refresh">Refresh</button></div>`;
        $("#live-refresh").addEventListener("click", () => loadLive());
        return;
      }
      if (state.liveStamp !== data.report.window_end && !$("#daily-report input:focus")) {
        state.liveStamp = data.report.window_end;
        renderReport(data.report, "latest", data.report.day);
      }
      notice();
      liveFreshness();
    } catch (e) {
      if (state.active === "latest" && token === state.navToken) {
        notice("Today so far: " + e.message);
        liveFreshness("Could not update. The numbers shown may be out of date.");
      }
    } finally { state.liveBusy = false; }
  }
  function openLive() {
    ++state.navToken;
    state.liveStamp = null;
    notice();
    $("#daily-report").innerHTML = '<div class="panel"><h2>Today\'s activity</h2><p>Loading…</p></div>';
    show("latest");
    void loadLive();
  }
  function renderDates() {
    const list = state.dates
      .map(
        (d) =>
          `<a href="?date=${d.day}" class="report-link" data-date="${d.day}"><span>${niceDate(d.day)}</span><span class="${+d.coverage_complete ? "" : "partial-tag"}">${+d.coverage_complete ? "Complete" : "Partly recorded"}</span></a>`,
      )
      .join("");
    $("#report-calendar").innerHTML = list;
    $("#export-dates").innerHTML = state.dates
      .map(
        (d) =>
          `<label><span><input type="checkbox" value="${d.day}"> ${niceDate(d.day)}</span><span class="${+d.coverage_complete ? "" : "partial-tag"}">${+d.coverage_complete ? "" : "Partly recorded"}</span></label>`,
      )
      .join("");
    $$("[data-date]", $("#report-calendar")).forEach((a) =>
      a.addEventListener("click", (e) => {
        e.preventDefault();
        loadReport(a.dataset.date, "daily").catch((x) => notice(x.message));
      }),
    );
  }
  const NETWORK_METRICS = {
    keyups: {
      label: "Key-ups",
      axis: "Transmission starts (key-ups)",
      detail: "A key-up is one transmission start.",
    },
    unique_connections: {
      label: "Connections",
      axis: "Stations connected",
      detail: "Each point is the number of different stations connected.",
    },
    connected_seconds: {
      label: "Connected time",
      axis: "Total connected time",
      seconds: true,
      detail:
        "Connected time adds up how long stations stayed connected.",
    },
    airtime_seconds: {
      label: "Talk time",
      axis: "Total talk time",
      seconds: true,
      detail: "Talk time adds up how long stations transmitted.",
    },
    peak: {
      label: "Most at once",
      axis: "Most stations connected at once",
      detail:
        "Each point is the most stations connected at the same time.",
    },
  };
  const BAR_COLORS = [
    "#46c3ff",
    "#87c7a4",
    "#d9bb83",
    "#9ab9df",
    "#c5a7e8",
    "#e6a09a",
  ];

  function completeDailySeries(rows, from, to) {
    const byDay = new Map(rows.map((row) => [row.day, row]));
    const series = [];
    const end = Date.parse(to + "T12:00:00Z");
    const cursor = new Date(from + "T12:00:00Z");
    while (cursor.getTime() <= end) {
      const day = cursor.toISOString().slice(0, 10);
      series.push(byDay.get(day) || { day, coverage_complete: null });
      cursor.setUTCDate(cursor.getUTCDate() + 1);
    }
    return series;
  }
  function completeHourlySeries(rows) {
    if (!rows.length) return [];
    const byHour = new Map(rows.map((row) => [row.hour_start, row]));
    const series = [];
    const start = new Date(rows[0].hour_start);
    const end = new Date(rows.at(-1).hour_start);
    for (let cursor = start; cursor <= end; cursor = new Date(cursor.getTime() + 3600000)) {
      const hour_start = cursor.toISOString().replace(".000Z", "Z");
      series.push(byHour.get(hour_start) || { hour_start, hour_local: hour_start, coverage_complete: null });
    }
    return series;
  }
  function activeAnalytics() {
    const hourly = $("#analytics-resolution").value === "hourly";
    return hourly
      ? { hourly, unit: "hour", rows: completeHourlySeries(state.hourly?.hours || []), hubs: state.hourly?.hubs || [], digital: state.hourly?.digital || [], stations: state.hourly?.stations || [] }
      : { hourly, unit: "day", rows: completeDailySeries(state.analytics?.daily || [], $("#analytics-from").value, $("#analytics-to").value), hubs: state.analytics?.hubs || [], digital: state.analytics?.digital || [], stations: state.analytics?.stations || [] };
  }
  function periodLabel(row, hourly) {
    if (!hourly) return row.day.slice(5);
    const stamp = new Date(row.hour_start);
    if (!Number.isFinite(stamp.getTime())) return "Unknown hour";
    return stamp.toLocaleString(undefined, {month:"2-digit",day:"2-digit",hour:"numeric",minute:"2-digit",timeZoneName:"short"});
  }
  function formatMetric(metric, value) {
    return NETWORK_METRICS[metric]?.seconds ? duration(value) : num(value);
  }
  function aggregateBy(rows, groupField, metric, method = "sum") {
    const grouped = new Map();
    for (const row of rows) {
      const label = String(row[groupField] || "Unknown");
      if (row[metric] == null || !Number.isFinite(Number(row[metric]))) continue;
      const value = Number(row[metric]);
      grouped.set(
        label,
        method === "max"
          ? Math.max(grouped.get(label) || 0, value)
          : (grouped.get(label) || 0) + value,
      );
    }
    return [...grouped].map(([label, value]) => ({ label, value }));
  }
  function renderBars(target, items, metric, limit = 12) {
    const sorted = [...items]
      .sort((a, b) => b.value - a.value || a.label.localeCompare(b.label))
      .slice(0, limit);
    const max = Math.max(1, ...sorted.map((item) => item.value));
    target.setAttribute("role", "img");
    target.setAttribute(
      "aria-label",
      sorted
        .map((item) => `${item.label}: ${formatMetric(metric, item.value)}`)
        .join("; ") || "No activity available",
    );
    target.innerHTML = sorted.length
      ? sorted
          .map(
            (item, index) =>
              `<div class="bar-row"><span class="bar-label">${esc(item.label)}</span><span class="bar-track"><i class="bar-fill" style="--bar-width:${Math.max(1, (item.value / max) * 100)}%;--bar-color:${BAR_COLORS[index % BAR_COLORS.length]}"></i></span><strong class="bar-value">${formatMetric(metric, item.value)}</strong></div>`,
          )
          .join("")
      : '<div class="empty">No activity is available for this range.</div>';
  }
  function drawChart(data) {
    const metric = $("#analytics-metric").value;
    const style = $("#analytics-style").value;
    const config = NETWORK_METRICS[metric];
    const canvas = $("#analytics-chart");
    const ctx = canvas.getContext("2d");
    const active = activeAnalytics();
    const series = active.rows;
    const W = canvas.width;
    const H = canvas.height;
    const p = { l: 125, r: 25, t: 35, b: 72 };
    const valid = series.filter((row) => row[metric] != null);
    const missing = series.length - valid.length;
    const partial = valid.filter((row) => !+row.coverage_complete).length;
    const max = Math.max(1, ...valid.map((row) => +row[metric] || 0));
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#090d12";
    ctx.fillRect(0, 0, W, H);
    $("#chart-description").textContent =
      `${config.label} from ${niceDate($("#analytics-from").value)} through ${niceDate($("#analytics-to").value)}. ${config.detail} ${valid.length} ${active.unit}${valid.length === 1 ? "" : "s"} recorded${partial ? `, ${partial} of them only partly` : ""}${missing ? `; ${missing} ${active.unit}${missing === 1 ? " was" : "s were"} not recorded.` : "."}`;
    $("#analytics-figure").setAttribute(
      "aria-label",
      `${active.hourly ? "Hourly" : "Daily"} ${config.label.toLowerCase()} by activity period`,
    );
    ctx.strokeStyle = "#293d52";
    ctx.fillStyle = "#bbc9d8";
    ctx.font = "12px system-ui";
    ctx.textAlign = "right";
    for (let i = 0; i <= 5; i++) {
      const y = p.t + ((H - p.t - p.b) * i) / 5;
      const tick = (max * (5 - i)) / 5;
      ctx.beginPath();
      ctx.moveTo(p.l, y);
      ctx.lineTo(W - p.r, y);
      ctx.stroke();
      ctx.fillText(
        config.seconds ? duration(tick) : Math.round(tick).toLocaleString(),
        p.l - 16,
        y + 4,
      );
    }
    ctx.save();
    ctx.translate(26, p.t + (H - p.t - p.b) / 2);
    ctx.rotate(-Math.PI / 2);
    ctx.fillStyle = "#e8eff7";
    ctx.font = "600 13px system-ui";
    ctx.textAlign = "center";
    ctx.fillText(config.axis, 0, 0);
    ctx.restore();
    ctx.fillStyle = "#e8eff7";
    ctx.font = "600 13px system-ui";
    ctx.textAlign = "center";
    ctx.fillText(
      active.hourly ? "Hour · your browser's time zone" : "Day · " + zoneLabel(state.zone),
      p.l + (W - p.l - p.r) / 2,
      H - 8,
    );
    const plotWidth = W - p.l - p.r;
    const x = (index) =>
      style === "bar"
        ? p.l + plotWidth * ((index + 0.5) / Math.max(1, series.length))
        : p.l +
          plotWidth * (series.length < 2 ? 0.5 : index / (series.length - 1));
    const y = (value) => H - p.b - (+value / max) * (H - p.t - p.b);
    if (style === "bar") {
      const width = Math.min(
        52,
        (plotWidth / Math.max(1, series.length)) * 0.68,
      );
      series.forEach((row, index) => {
        if (row[metric] == null) return;
        ctx.fillStyle = +row.coverage_complete ? "#46c3ff" : "#d9bb83";
        ctx.fillRect(
          x(index) - width / 2,
          y(row[metric]),
          width,
          H - p.b - y(row[metric]),
        );
      });
    } else {
      ctx.lineWidth = 3;
      ctx.strokeStyle = "#46c3ff";
      ctx.beginPath();
      let open = false;
      series.forEach((row, index) => {
        if (row[metric] == null) {
          open = false;
          return;
        }
        if (!open) {
          ctx.moveTo(x(index), y(row[metric]));
          open = true;
        } else ctx.lineTo(x(index), y(row[metric]));
      });
      ctx.stroke();
      series.forEach((row, index) => {
        if (row[metric] == null) return;
        ctx.fillStyle = +row.coverage_complete ? "#87c7a4" : "#d9bb83";
        ctx.beginPath();
        ctx.arc(x(index), y(row[metric]), 5, 0, Math.PI * 2);
        ctx.fill();
      });
    }
    const labelEvery = Math.max(1, Math.ceil(series.length / 8));
    series.forEach((row, index) => {
      if (index !== 0 && index !== series.length - 1 && index % labelEvery)
        return;
      ctx.save();
      ctx.translate(
        Math.min(W - p.r - 24, Math.max(p.l + 24, x(index))),
        H - p.b + 18,
      );
      ctx.rotate(-0.45);
      ctx.fillStyle = "#bbc9d8";
      ctx.fillText(periodLabel(row, active.hourly), 0, 0);
      ctx.restore();
    });
    $("#chart-legend").innerHTML =
      `<span><i class="legend-line"></i>${active.hourly ? "Hourly" : "Daily"} ${esc(config.label.toLowerCase())}</span><span><i class="legend-complete"></i>Recorded the whole time</span><span><i class="legend-partial"></i>Partly recorded</span><span><i class="legend-gap"></i>Not recorded</span>`;
    $("#chart-note").textContent = `Green: recorded the whole ${active.unit}. Amber: partly recorded. A gap means nothing was recorded for that ${active.unit}; it does not mean there was no activity.`;
  }
  function renderComparisons(data) {
    const active = activeAnalytics();
    const hubMetric = $("#hub-metric").value;
    const hubMethod = hubMetric === "peak" ? "max" : "sum";
    const availableHubs = active.hubs.filter((row) => +row.available !== 0);
    const hubRows = active.hourly && hubMetric === "connections"
      ? availableHubs.map((row) => ({ ...row, connections: row.unique_connections }))
      : availableHubs;
    renderBars(
      $("#hub-chart"),
      aggregateBy(hubRows, "name", hubMetric, hubMethod),
      hubMetric,
    );
    $("#hub-description").textContent =
      hubMethod === "max"
        ? "Most stations connected at once on each hub."
        : active.hourly && hubMetric === "connections"
          ? "Stations connected, added up hour by hour, for each hub."
          : `Total ${NETWORK_METRICS[hubMetric]?.label.toLowerCase() || hubMetric} for each hub in this range.`;

    $("#bridge-panel").hidden = !active.digital.length;
    const bridgeMetric = $("#bridge-metric").value;
    const bridgeMethod = bridgeMetric === "unique_stations" ? "max" : "sum";
    renderBars(
      $("#bridge-chart"),
      aggregateBy(active.digital, "mode", bridgeMetric, bridgeMethod),
      bridgeMetric,
    );
    $("#bridge-description").textContent =
      bridgeMethod === "max"
        ? `Most stations in one ${active.hourly ? "hour" : "day"} on each bridge.`
        : `Total ${NETWORK_METRICS[bridgeMetric]?.label.toLowerCase() || bridgeMetric.replace("_", " ")} for each bridge.`;

    const stationMetric = $("#station-metric").value;
    const stations = active.stations.map((row) => ({
      label: row.callsign,
      value: Number(row[stationMetric]) || 0,
    }));
    renderBars($("#ranking-chart"), stations, stationMetric, 10);
    $("#ranking-description").textContent =
      `The 10 busiest callsigns by ${NETWORK_METRICS[stationMetric].label.toLowerCase()} in this range.`;
  }
  function renderCoverage(data) {
    const active = activeAnalytics();
    const series = active.rows;
    const complete = series.filter((row) => +row.coverage_complete === 1).length;
    const partial = series.filter(
      (row) => row.coverage_complete != null && !+row.coverage_complete,
    ).length;
    const missing = series.length - complete - partial;
    $("#coverage-description").textContent =
      `${complete} recorded the whole time, ${partial} partly recorded, ${missing} not recorded (${series.length} ${active.unit}${series.length === 1 ? "" : "s"}).`;
    $("#coverage-chart").innerHTML = series
      .map((row) => {
        const status =
          row.coverage_complete == null
            ? "missing"
            : +row.coverage_complete
              ? "complete"
              : "partial";
        return `<div class="coverage-day ${status === "complete" ? "" : status}"><strong>${esc(periodLabel(row, active.hourly))}</strong><span>${{ complete: "Complete", partial: "Partly", missing: "Not recorded" }[status]}</span></div>`;
      })
      .join("");
  }
  function renderAnalytics() {
    if (!state.analytics) return;
    drawChart(state.analytics);
    renderComparisons(state.analytics);
    renderCoverage(state.analytics);
  }
  async function loadAnalytics() {
    notice();
    const range = { from: $("#analytics-from").value, to: $("#analytics-to").value };
    const [data, hourly] = await Promise.all([
      api({ action: "analytics", ...range }),
      api({ action: "hourly", ...range }),
    ]);
    state.analytics = data;
    state.hourly = hourly;
    updateAnalyticsSummary();
    renderAnalytics();
  }
  function updateAnalyticsSummary() {
    const active = activeAnalytics();
    const reported = active.rows.filter((row) => row.keyups != null);
    const totals = reported.reduce(
      (sum, row) => {
        sum.keyups += +row.keyups || 0;
        sum.airtime += +row.airtime_seconds || 0;
        sum.connected += +row.connected_seconds || 0;
        sum.connections += +row.unique_connections || 0;
        return sum;
      },
      { keyups: 0, airtime: 0, connected: 0, connections: 0 },
    );
    $("#analytics-summary").innerHTML =
      card(`${active.unit[0].toUpperCase() + active.unit.slice(1)}s recorded`, num(reported.length)) +
      card(active.hourly ? "Station-hours" : "Station-days", num(totals.connections)) +
      card("Connected time", duration(totals.connected)) +
      card("Key-ups", num(totals.keyups)) +
      card("Talk time", duration(totals.airtime));
  }
  function download(name, type, data) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([data], { type }));
    a.download = name;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  function svgChart() {
    const metric = $("#analytics-metric").value;
    const config = NETWORK_METRICS[metric];
    const active = activeAnalytics();
    const reported = active.rows.filter((row) => row[metric] != null);
    if (!reported.length) return;
    const series = active.rows;
    const W = 1200;
    const H = 430;
    const max = Math.max(1, ...reported.map((row) => +row[metric] || 0));
    const style = $("#analytics-style").value;
    const x = (index) =>
      style === "bar"
        ? 70 + 1105 * ((index + 0.5) / Math.max(1, series.length))
        : 70 + 1105 * (series.length < 2 ? 0.5 : index / (series.length - 1));
    const y = (value) => 375 - (+value / max) * 330;
    let marks = "";
    if (style === "bar") {
      const width = Math.min(52, (1105 / Math.max(1, series.length)) * 0.68);
      marks = series
        .map((row, index) =>
          row[metric] == null
            ? ""
            : `<rect x="${x(index) - width / 2}" y="${y(row[metric])}" width="${width}" height="${375 - y(row[metric])}" fill="${+row.coverage_complete ? "#46c3ff" : "#d9bb83"}"/>`,
        )
        .join("");
    } else {
      const segments = [];
      let segment = [];
      series.forEach((row, index) => {
        if (row[metric] == null) {
          if (segment.length) segments.push(segment);
          segment = [];
          return;
        }
        segment.push(`${x(index)},${y(row[metric])}`);
      });
      if (segment.length) segments.push(segment);
      marks =
        segments
          .map(
            (points) =>
              `<polyline fill="none" stroke="#46c3ff" stroke-width="3" points="${points.join(" ")}"/>`,
          )
          .join("") +
        series
          .map((row, index) =>
            row[metric] == null
              ? ""
              : `<circle cx="${x(index)}" cy="${y(row[metric])}" r="5" fill="${+row.coverage_complete ? "#87c7a4" : "#d9bb83"}"/>`,
          )
          .join("");
    }
    const resolution = active.hourly ? "hourly" : "daily";
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><title>${resolution[0].toUpperCase() + resolution.slice(1)} ${esc(config.label.toLowerCase())}</title><rect width="100%" height="100%" fill="#090d12"/><text x="35" y="25" fill="#e8eff7" font-family="sans-serif" font-size="18">${esc(networkName)}: ${resolution} ${esc(config.label.toLowerCase())}</text>${marks}</svg>`;
    download(`${fileStem}-graph.svg`, "image/svg+xml", svg);
  }
  async function stationSearch() {
    notice();
    const data = await api({
      action: "station",
      q: $("#station-query").value,
      from: $("#station-from").value,
      to: $("#station-to").value,
    });
    $("#station-results").innerHTML = data.rows.length
      ? `<div class="hub"><h2>Station history</h2>${stationTable(data.rows, "station-table", true)}</div>`
      : `<div class="panel empty">${esc(data.message || "No matching activity in this date range.")}</div>`;
    bindTables($("#station-results"));
  }
  const OUTCOMES = {
    done: ["Done", "ok"],
    queued: ["Sent", "ok"],
    uncertain: ["No answer", "warn"],
    refused: ["Refused", "bad"],
    failed: ["Failed", "bad"],
  };
  const PAGES = {
    dashboard: "Dashboard",
    bans: "Bans",
    updates: "Updates",
    rules: "Rules",
    alerts: "Alerts & email",
    branding: "Logo & name",
    assist: "ASR Assist",
  };
  function activityRows(rows) {
    return rows
      .map((r, i) => {
        const [label, tone] = OUTCOMES[r.outcome] || ["Failed", "bad"];
        const when = new Date(r.utc);
        const where = r.hub ? `${r.hub}${r.node ? ` (${r.node})` : ""}` : "Whole network";
        return `<tr data-default="${i}"><td data-value="${when.getTime() || 0}">${esc(when.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" }))}</td><td>${esc(r.account || "Unknown account")}</td><td>${esc(r.summary || r.action)}</td><td>${esc(where)}</td><td>${esc(PAGES[r.page] || r.page || "—")}</td><td class="outcome-${tone}">${esc(label)}</td><td class="location">${esc(r.detail || "—")}</td></tr>`;
      })
      .join("");
  }
  function activityTable(rows) {
    const headers = ["When", "Account", "What", "Where", "Page", "Result", "Details"];
    return `<div class="table-tools"><input type="search" placeholder="Search these results" aria-label="Search these results"><button class="reset-sort" type="button">Reset sorting</button></div><div class="table-wrap"><table id="activity-table"><thead><tr>${headers.map((h, i) => `<th><button type="button" data-col="${i}">${h}</button></th>`).join("")}</tr></thead><tbody>${activityRows(rows)}</tbody></table></div>`;
  }
  async function activitySearch() {
    notice();
    if (!$("#activity-to").value) $("#activity-to").value = nodeToday();
    if (!$("#activity-from").value) $("#activity-from").value = addDays($("#activity-to").value, -6);
    const data = await api({
      action: "activity",
      from: $("#activity-from").value,
      to: $("#activity-to").value,
      q: $("#activity-query").value.trim(),
    });
    const more = data.more ? `<p class="muted">Showing the newest ${data.rows.length.toLocaleString()}. Pick a shorter date range to see the rest.</p>` : "";
    $("#activity-results").innerHTML = data.rows.length
      ? `<div class="hub"><h2>Activity log</h2>${more}${activityTable(data.rows)}</div>`
      : `<div class="panel empty">${esc(data.message || "Nothing was pressed in this date range.")}</div>`;
    bindTables($("#activity-results"));
  }
  document.addEventListener("DOMContentLoaded", async () => {
    for (const node of document.querySelectorAll("[data-local-zone]")) {
      const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      if (zone) node.textContent = zone.replaceAll("_", " ");
    }
    try {
      const info = await api({ action: "dates" });
      state.dates = info.dates;
      state.zone = info.timezone || "";
      state.today = info.today || "";
      state.message = info.message || "";
      $("#node-zone").textContent = zoneLabel(state.zone);
      const today = nodeToday(),
        newest = state.dates[0]?.day || addDays(today, -1),
        oldest = state.dates.at(-1)?.day || addDays(today, -6),
        requested = new URLSearchParams(location.search).get("date"),
        historical = state.dates.some((x) => x.day === requested);
      renderDates();
      if (!state.dates.length) {
        const empty = `<div class="panel empty">${esc(state.message)}</div>`;
        $("#report-calendar").innerHTML = empty;
        $("#export-dates").innerHTML = empty;
      }
      for (const id of ["daily-date", "station-from", "station-to"]) {
        $("#" + id).min = oldest;
        $("#" + id).max = newest;
      }
      for (const id of ["analytics-from", "analytics-to"]) {
        $("#" + id).min = oldest;
        $("#" + id).max = today;
      }
      $("#analytics-to").value = today;
      $("#analytics-from").value = oldest;
      $("#station-to").value = newest;
      $("#station-from").value = oldest;
      $("#daily-date").value = historical ? requested : newest;
      // The activity log does not wait for the first daily report.
      $("#activity-to").value = today;
      $("#activity-from").value = addDays(today, -6);
      $("#activity-to").max = today;
      $("#activity-from").max = today;
      const wanted = location.hash.slice(1);
      if (historical) await loadReport(requested, "daily");
      else openView(VIEWS.includes(wanted) ? wanted : "latest");
      loadAnalytics().catch((e) => notice(e.message));
    } catch (e) {
      notice(e.message);
    }
    // Chips and menu items are links to #view on this page; a click on
    // the view already named in the address still opens it.
    document.addEventListener("click", (e) => {
      const link = e.target.closest("a[href]");
      if (!link || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey) return;
      const url = new URL(link.href);
      const view = url.hash.slice(1);
      if (url.pathname !== location.pathname || !VIEWS.includes(view)) return;
      e.preventDefault();
      openView(view);
    });
    addEventListener("hashchange", () => {
      const view = location.hash.slice(1);
      if (VIEWS.includes(view) && view !== state.active) openView(view);
    });
    setInterval(() => { if (state.active === "latest" && !document.hidden) void loadLive(); }, 15000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden && state.active === "latest") void loadLive(); });
    $("#daily-open").addEventListener("click", () =>
      loadReport($("#daily-date").value, "daily").catch((e) =>
        notice(e.message),
      ),
    );
    $("#analytics-load").addEventListener("click", () =>
      loadAnalytics().catch((e) => notice(e.message)),
    );
    for (const id of [
      "analytics-resolution",
      "analytics-metric",
      "analytics-style",
      "hub-metric",
      "bridge-metric",
      "station-metric",
    ]) {
      $("#" + id).addEventListener("change", () => {
        if (id === "analytics-resolution") updateAnalyticsSummary();
        renderAnalytics();
      });
    }
    $("#station-load").addEventListener("click", () =>
      stationSearch().catch((e) => notice(e.message)),
    );
    $("#activity-load").addEventListener("click", () =>
      activitySearch().catch((e) => notice(e.message)),
    );
    $("#activity-query").addEventListener("keydown", (e) => {
      if (e.key === "Enter") activitySearch().catch((err) => notice(err.message));
    });
    $("#analytics-svg").addEventListener("click", svgChart);
    $("#analytics-png").addEventListener("click", () => {
      const a = document.createElement("a");
      a.download = `${fileStem}-graph.png`;
      a.href = $("#analytics-chart").toDataURL("image/png");
      document.body.append(a);
      a.click();
      a.remove();
    });
    $$(".export-actions [data-kind]").forEach((b) =>
      b.addEventListener("click", () => {
        const days = $$("#export-dates input:checked").map((x) => x.value);
        if (!days.length)
          return notice("Tick at least one date to download.");
        location.href =
          "export.php?" +
          new URLSearchParams({
            kind: b.dataset.kind,
            dates: days.join(","),
          });
      }),
    );
  });
})();
