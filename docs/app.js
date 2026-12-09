/* Tradingboten – dashboard. Reads data/dashboard.json (built by bot/export.py). */
(() => {
  "use strict";

  const DATA_URL = "data/dashboard.json";
  const BACKTEST_URL = "data/backtest.json";
  const REFRESH_MS = 5 * 60 * 1000;
  const TZ = "Europe/Stockholm";
  const PERIOD_KEYS = ["today", "week", "month", "total"];
  const PERIOD_TEXT = { today: "idag", week: "denna vecka", month: "denna månad", total: "totalt" };
  const SERIES_VARS = ["--s1", "--s2", "--s3", "--s4"];
  const REGION_VARS = { Norden: "--s1", Europa: "--s2", USA: "--s3", Valuta: "--s4", "Råvaror": "--s5" };
  const CLASS_LABEL = { stock: "Aktie", lev: "Hävstång", fx: "Valuta", cmd: "Råvara" };
  const EXIT_LABEL = { stop: ["Stop loss", "neg"], trail: ["Trailing stop", "warn"], signal: ["Signal", "long"], other: ["Övrigt", "neu"] };
  const NEWS_STALE_H = 8;

  let data = null;
  let bt = null;
  let period = "total";
  try { period = localStorage.getItem("period") || "total"; } catch (e) { /* ignore */ }
  if (!PERIOD_KEYS.includes(period)) period = "total";
  const charts = {};
  const shown = { trades: 25, news: 12, closed: 10 };

  // ------------------------------------------------------------ formatting
  const nf0 = new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 0 });
  const nfq = new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 2 });
  const nf2 = new Intl.NumberFormat("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const nfp = new Intl.NumberFormat("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: "exceptZero" });
  const nfs0 = new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 0, signDisplay: "exceptZero" });
  const nfPrice = new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 2, minimumFractionDigits: 2 });
  const NBSP = " ";
  const isNum = (v) => typeof v === "number" && isFinite(v);
  const kr = (v) => (isNum(v) ? nf0.format(v) + NBSP + "kr" : "–");
  const krS = (v) => (isNum(v) ? nfs0.format(Math.round(v)) + NBSP + "kr" : "–");
  const pct = (v) => (isNum(v) ? nfp.format(v) + NBSP + "%" : "–");
  const pctU = (v, d = 0) => (isNum(v) ? new Intl.NumberFormat("sv-SE", { maximumFractionDigits: d }).format(v) + NBSP + "%" : "–");
  const cls = (v) => (!isNum(v) || Math.abs(v) < 1e-9 ? "" : v > 0 ? "up" : "down");
  const nfPrice4 = new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 4, minimumFractionDigits: 4 });
  const price = (v, cur, fx) => (isNum(v) ? (fx || Math.abs(v) < 1 ? nfPrice4 : nfPrice).format(v) + NBSP + (cur || "") : "–");

  const dtf = (opts) => new Intl.DateTimeFormat("sv-SE", { timeZone: TZ, ...opts });
  const fTime = dtf({ hour: "2-digit", minute: "2-digit" });
  const fDay = dtf({ day: "numeric", month: "short" });
  const fDayTime = dtf({ day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const fWeekday = dtf({ weekday: "short", day: "numeric", month: "short" });
  const fDayKey = dtf({ year: "numeric", month: "2-digit", day: "2-digit" });
  const toDate = (v) => (v == null ? null : new Date(typeof v === "number" ? v * 1000 : v));
  function when(v) {
    const d = toDate(v);
    if (!d || isNaN(d)) return "";
    const today = fDayKey.format(new Date());
    return fDayKey.format(d) === today ? "idag " + fTime.format(d) : fDayTime.format(d);
  }
  // holding time from hours: "45 min", "5 h", "2 d 4 h"
  function dur(hours) {
    if (!isNum(hours)) return "–";
    if (hours < 1) return `${Math.max(1, Math.round(hours * 60))} min`;
    if (hours < 24) return `${Math.round(hours)} h`;
    const d = Math.floor(hours / 24), r = Math.round(hours - d * 24);
    return r ? `${d} d ${r} h` : `${d} d`;
  }
  // accepts ISO string, epoch seconds/ms or an object with a time-ish key
  function pickTime(v) {
    if (v == null || v === "") return null;
    if (typeof v === "object" && !Array.isArray(v)) {
      for (const k of ["time", "at", "timestamp", "ts", "last", "finished", "started", "when"]) if (v[k] != null) return pickTime(v[k]);
      return null;
    }
    const d = typeof v === "number" ? new Date(v > 1e12 ? v : v * 1000) : new Date(v);
    return isNaN(d) ? null : d;
  }
  function ago(v) {
    const d = toDate(v);
    if (!d) return "";
    const m = Math.round((Date.now() - d.getTime()) / 60000);
    if (m < 1) return "nyss";
    if (m < 60) return `för ${m} min sedan`;
    const h = Math.round(m / 60);
    if (h < 24) return `för ${h} tim sedan`;
    const days = Math.round(h / 24);
    return `för ${days} ${days === 1 ? "dag" : "dagar"} sedan`;
  }

  // ------------------------------------------------------------ dom helpers
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    if (attrs) for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "style") el.style.cssText = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) {
      if (kid == null || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const $ = (id) => document.getElementById(id);
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const empty = (title, text) => h("div", { class: "empty" }, h("strong", null, title), text ? h("span", null, text) : null);
  const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : null);

  // shared HTML tooltip for non-canvas marks
  const tip = $("tip");
  function showTip(ev, nodes) {
    tip.replaceChildren(...nodes);
    tip.hidden = false;
    const r = tip.getBoundingClientRect();
    let x = ev.clientX + 14, y = ev.clientY + 14;
    if (x + r.width > innerWidth - 8) x = ev.clientX - r.width - 14;
    if (y + r.height > innerHeight - 8) y = ev.clientY - r.height - 14;
    tip.style.left = Math.max(8, x) + "px";
    tip.style.top = Math.max(8, y) + "px";
  }
  const hideTip = () => { tip.hidden = true; };
  function hoverTip(el, build) {
    el.addEventListener("pointermove", (e) => showTip(e, build()));
    el.addEventListener("pointerleave", hideTip);
    el.addEventListener("focus", () => {
      const r = el.getBoundingClientRect();
      showTip({ clientX: r.left + r.width / 2, clientY: r.bottom }, build());
    });
    el.addEventListener("blur", hideTip);
    el.tabIndex = 0;
  }

  // ------------------------------------------------------------ header
  function renderHeader() {
    const k = data.kpi, today = data.periods.today;
    $("hero-value").textContent = kr(k.equity);
    const sub = $("hero-sub");
    if (!data.last_update) {
      sub.replaceChildren(h("span", null, `Startkapital ${kr(data.starting_capital)} · boten har inte handlat än`));
    } else {
      sub.replaceChildren(
        h("span", { class: "chg " + cls(today.pnl_sek) }, `${krS(today.pnl_sek)} (${pct(today.pct)})`),
        h("span", null, "idag"),
        h("span", { class: "muted" }, "·"),
        h("span", null, "totalt ", h("b", { class: cls(k.total_return_pct) }, pct(k.total_return_pct))),
      );
    }

    const status = $("status");
    const last = toDate(data.last_update);
    const anyOpen = (data.markets || []).some((m) => m.open);
    const stale = last && anyOpen && Date.now() - last.getTime() > 75 * 60000;
    status.replaceChildren(
      h("span", { class: "dot " + (stale ? "stale" : anyOpen && last ? "live" : "") , "aria-hidden": "true" }),
      h("span", { class: "updated", title: last ? fDayTime.format(last) : "" },
        last ? [h("span", { class: "wide-only" }, "Senast "), `uppdaterad ${when(last)}`] : "Ingen körning än",
        stale ? " · fördröjd" : ""),
    );

    const mk = $("markets");
    mk.replaceChildren(...(data.markets || []).map((m) =>
      h("span", { class: "mkt" + (m.open ? " open" : ""), title: `${m.name} ${m.hours} lokal tid – ${m.open ? "öppen" : "stängd"}` },
        h("span", { class: "dot", "aria-hidden": "true" }), m.name,
        h("span", { class: "sr-only", style: "position:absolute;left:-9999px" }, m.open ? " (öppen)" : " (stängd)"))));
  }


  // ------------------------------------------------------------ health strip
  const fWdEn = new Intl.DateTimeFormat("en-US", { timeZone: TZ, weekday: "short" });
  const isWeekday = (d) => !["Sat", "Sun"].includes(fWdEn.format(d));
  function failureList(f) {
    if (f == null || f === false || f === 0) return [];
    if (typeof f === "number") return f > 0 ? Array(f).fill("") : [];
    if (typeof f === "string") return f ? [f] : [];
    if (Array.isArray(f)) return f.map((x) => (typeof x === "string" ? x : x && (x.message || x.error || x.msg || x.name || JSON.stringify(x))) || "");
    if (typeof f === "object") {
      return Object.entries(f).filter(([, v]) => v && v !== 0)
        .map(([k, v]) => (typeof v === "string" ? `${k}: ${v}` : typeof v === "number" ? `${k} (${v})` : k));
    }
    return [];
  }
  function chip(state, label, value, title) {
    return h("span", { class: "hchip " + (state || ""), title: title || null },
      h("span", { class: "dot", "aria-hidden": "true" }),
      Array.isArray(label) ? [h("span", { class: "hl wide-only" }, label[0]), h("span", { class: "hl narrow-only" }, label[1])]
        : h("span", { class: "hl" }, label), value != null ? h("b", null, value) : null);
  }
  function renderHealth() {
    const box = $("health"), hl = data.health || {}, n = data.news || {};
    const now = new Date();
    const chips = [];
    const cycle = pickTime(hl.last_cycle) || toDate(data.last_update);
    const anyOpen = (data.markets || []).some((m) => m.open);
    if (cycle) {
      const late = anyOpen && now - cycle > 75 * 60000;
      chips.push(chip(late ? "warn" : "ok", ["Senaste körning", "Körd"], ago(cycle), fDayTime.format(cycle)));
    } else {
      chips.push(chip("", ["Senaste körning", "Körd"], "ingen än"));
    }
    const na = pickTime(hl.last_news_analysis) || toDate(n.last_analysis);
    if (na) {
      const hrs = (now - na) / 3600000;
      const stale = hrs > NEWS_STALE_H && isWeekday(now);
      chips.push(chip(stale ? "warn" : "ok", ["Nyhetsanalys", "Nyheter"], ago(na) + (stale ? " – försenad" : ""), fDayTime.format(na)));
    } else {
      chips.push(chip(isWeekday(now) && data.last_update ? "warn" : "", "Nyhetsanalys", "ingen än"));
    }
    const pend = isNum(hl.pending_news) ? hl.pending_news : Array.isArray(hl.pending_news) ? hl.pending_news.length : null;
    if (isNum(pend) && pend > 0) chips.push(chip(pend > 100 ? "warn" : "", ["Väntar på analys", "Väntar"], `${nf0.format(pend)} nyheter`));
    // failures / issues from bot/health.py (status ok|warning|error, issues [sv], last_error {time,message})
    const fails = failureList(hl.failures);
    const errMsg = hl.last_error && (typeof hl.last_error === "string" ? hl.last_error : hl.last_error.message);
    const covered = (t) => (/nyhetsanalys/i.test(t) && chips[1].classList.contains("warn")) ||
      (/körning/i.test(t) && !/misslyckades/i.test(t) && chips[0].classList.contains("warn"));
    const issues = [...failureList(hl.issues).filter((t) => t && !covered(t)), ...fails.filter(Boolean)];
    const status = String(hl.status || "").toLowerCase();
    const isErr = status === "error" || hl.ok === false || !!errMsg || fails.length > 0;
    const notes = failureList(hl.data_notes).filter(Boolean);
    const detail = [...(errMsg ? [errMsg] : []), ...issues, ...notes].join("\n") || null;
    if (isErr) {
      chips.push(chip("bad", "Fel", String(errMsg || issues[0] || "se loggen").slice(0, 90), detail));
    } else if (issues.length) {
      chips.push(chip("warn", issues.length > 1 ? `${issues.length} varningar` : "Varning", issues[0].slice(0, 90), detail));
    } else if (hl.available && (!status || status === "ok" || status === "warning")) {
      chips.push(chip("ok", "Status", notes.length ? `ok · ${notes.length} datanotering${notes.length > 1 ? "ar" : ""}` : "inga fel", detail));
    }
    const m = n.macro || {};
    if (m.summary || isNum(m.score)) {
      const s = isNum(m.score) ? m.score : 0;
      const word = s >= 0.15 ? "positivt" : s <= -0.15 ? "negativt" : "neutralt";
      const f1 = new Intl.NumberFormat("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: "exceptZero" });
      const a = h("a", { class: "hchip macro-chip " + (s >= 0.15 ? "pos" : s <= -0.15 ? "neg" : ""), href: "#h-news", title: m.summary || null },
        h("span", { class: "hl" }, "Makro"), h("b", null, `${word} ${isNum(m.score) ? f1.format(m.score) : ""}`.trim()));
      chips.push(a);
    }
    box.replaceChildren(...chips);
  }

  // ------------------------------------------------------------ period + tiles
  function renderPeriodButtons() {
    for (const b of $("periods").querySelectorAll("button")) {
      b.setAttribute("aria-selected", String(b.dataset.p === period));
    }
    const p = data && data.periods[period];
    const s = p && toDate(p.start);
    $("period-note").textContent = s ? `Sedan ${period === "today" ? "midnatt" : fWeekday.format(s)}` : "";
  }

  function tile(label, value, valueCls, foot, extra) {
    return h("div", { class: "tile" },
      h("div", { class: "label" }, label),
      h("div", { class: "value " + (valueCls || "") }, value),
      foot ? h("div", { class: "foot" }, foot) : null,
      extra || null);
  }

  function renderTiles() {
    const k = data.kpi, p = data.periods[period];
    const benchNames = data.benchmarks || [];
    const benchList = h("ul", { class: "bench-list" }, benchNames.map((b, i) =>
      h("li", null,
        h("span", { class: "key" }, h("span", { class: "linekey", style: `background:${css(SERIES_VARS[i + 1] || "--muted")}` }), b),
        h("span", { class: "tabular " + cls(p.bench[b]) }, pct(p.bench[b])))));
    const best = benchNames.map((b) => p.bench[b]).filter(isNum);
    const beat = best.length && isNum(p.pct) ? best.filter((v) => p.pct > v).length : null;

    const winFoot = k.n_closed ? `${k.n_wins} av ${k.n_closed} stängda affärer` : "Inga stängda affärer än";
    $("tiles").replaceChildren(
      tile(`Avkastning ${PERIOD_TEXT[period]}`, pct(p.pct), cls(p.pct),
        h("span", null, h("b", { class: cls(p.pnl_sek) }, krS(p.pnl_sek)), ` · ${p.n_trades} affärer`)),
      tile("Jämfört med index", beat == null ? "–" : `Slår ${beat} av ${best.length}`, "",
        null, benchList),
      tile("Max drawdown", pct(k.max_drawdown_pct), k.max_drawdown_pct < 0 ? "down" : "",
        "Största fall från en topp"),
      tile("Träffsäkerhet", pctU(k.win_rate_pct), "", winFoot),
      tile("Kassa", kr(k.cash), "", `${pctU(k.cash / k.equity * 100)} av portföljen`),
      tile("Exponering", pctU(k.gross_pct), "",
        h("span", null, `Lång ${pctU(k.long_pct)} · kort ${pctU(k.short_pct)}`)),
      tile("Antal affärer", nf0.format(k.n_trades), "",
        `Realiserat ${krS(k.realized_sek)}`),
      tile("Avgifter", kr((k.fees_paid_sek || 0) + (k.borrow_fees_sek || 0)), "",
        `Courtage & valuta ${kr(k.fees_paid_sek)} · lån ${kr(k.borrow_fees_sek)}`),
    );
  }

  // ------------------------------------------------------------ charts (shared)
  function baseOptions() {
    const grid = css("--grid"), muted = css("--muted");
    return {
      responsive: true, maintainAspectRatio: false, animation: { duration: 250 },
      interaction: { mode: "index", intersect: false },
      layout: { padding: { top: 4, right: 4 } },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: css("--surface"), titleColor: css("--ink-2"), bodyColor: css("--ink"),
          borderColor: css("--axis"), borderWidth: 1, padding: 10, cornerRadius: 10,
          titleFont: { weight: "500", size: 12 }, bodyFont: { size: 13 }, boxWidth: 12, boxHeight: 2,
          usePointStyle: false, caretSize: 0, displayColors: true,
        },
      },
      scales: {
        x: { grid: { display: false }, border: { color: css("--axis") },
             ticks: { color: muted, font: { size: 11.5 }, maxRotation: 0, autoSkip: true, autoSkipPadding: 18 } },
        y: { grid: { color: grid, drawTicks: false }, border: { display: false },
             ticks: { color: muted, font: { size: 11.5 }, padding: 8, maxTicksLimit: 6 } },
      },
    };
  }

  // y tick labels in % with as many decimals as the tick step needs (avoids "0 %, 0 %, 0 %")
  function pctTicks(signed = true) {
    return function (v, i, ticks) {
      const step = ticks.length > 1 ? Math.abs(ticks[1].value - ticks[0].value) : 1;
      const d = Math.min(3, Math.max(0, Math.ceil(-Math.log10(step) + 1e-9)));
      if (Math.abs(v) < step / 1000) return "0 %";
      return new Intl.NumberFormat("sv-SE", { minimumFractionDigits: d, maximumFractionDigits: d, signDisplay: signed ? "exceptZero" : "auto" }).format(v) + NBSP + "%";
    };
  }

  const crosshair = {
    id: "crosshair",
    afterDatasetsDraw(chart) {
      const a = chart.tooltip && chart.tooltip.getActiveElements();
      if (!a || !a.length) return;
      const x = a[0].element.x, { top, bottom } = chart.chartArea, ctx = chart.ctx;
      ctx.save();
      ctx.strokeStyle = css("--axis");
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, top); ctx.lineTo(Math.round(x) + 0.5, bottom); ctx.stroke();
      ctx.restore();
    },
  };

  function putChart(key, boxId, config, emptyNode) {
    const box = $(boxId);
    if (charts[key]) { charts[key].destroy(); delete charts[key]; }
    if (!config) { box.replaceChildren(emptyNode); return; }
    if (!window.Chart) { box.replaceChildren(empty("Diagrammet kunde inte laddas", "Kontrollera internetanslutningen.")); return; }
    const canvas = h("canvas", { "aria-label": box.querySelector("canvas")?.getAttribute("aria-label") || "" , role: "img"});
    box.replaceChildren(canvas);
    charts[key] = new Chart(canvas, config);
  }

  // ------------------------------------------------------------ equity chart
  function windowIndices() {
    const t = data.series.t;
    if (!t.length) return null;
    const p = data.periods[period];
    const start = period === "total" ? -Infinity : toDate(p.start).getTime() / 1000;
    let i0 = t.findIndex((x) => x >= start);
    let note = "";
    if (i0 === -1 || t.length - i0 < 1) {
      // nothing in this period yet (weekend / before first run): show the latest trading day
      const lastDay = fDayKey.format(toDate(t[t.length - 1]));
      i0 = t.findIndex((x) => fDayKey.format(toDate(x)) === lastDay);
      note = `Inga körningar ${PERIOD_TEXT[period]} än – visar ${fWeekday.format(toDate(t[i0]))}`;
      return { from: Math.max(0, i0 - 1), to: t.length - 1, note };
    }
    return { from: Math.max(0, i0 - 1), to: t.length - 1, note };
  }

  function renderEquity() {
    const legend = $("equity-legend");
    const w = windowIndices();
    if (!w || w.to - w.from < 1) {
      legend.replaceChildren();
      $("marker-legend").replaceChildren();
      $("dd-head").hidden = true; $("dd-box").hidden = true;
      if (charts.dd) { charts.dd.destroy(); delete charts.dd; }
      $("equity-sub").textContent = "Förändring i procent sedan periodens start";
      putChart("equity", "equity-box", null,
        empty("Boten har inte handlat än", "Grafen fylls på efter de första körningarna."));
      return;
    }
    const s = data.series, idx = [];
    for (let i = w.from; i <= w.to; i++) idx.push(i);
    const rebase = (arr) => {
      const b = arr[w.from];
      return idx.map((i) => (isNum(arr[i]) && isNum(b) && b ? (arr[i] / b - 1) * 100 : null));
    };
    const intraday = period === "today" || w.note ||
      (s.t[w.to] - s.t[w.from]) < 2 * 86400;
    const labels = idx.map((i) => (intraday ? fTime : fDay).format(toDate(s.t[i])));
    // tick at the first point of each day (or each hour intraday), thinned to fit the width
    const bucket = (i) => (intraday ? Math.floor(s.t[i] / 3600) : fDayKey.format(toDate(s.t[i])));
    let cand = idx.map((i, j) => j).filter((j) => (j === 0 ? period === "total" && !w.note : bucket(idx[j]) !== bucket(idx[j - 1])));
    const maxTicks = Math.max(3, Math.floor(($("equity-box").clientWidth || 600) / 90));
    const minGap = Math.max(1, idx.length / maxTicks);
    const tickSet = new Set();
    let lastTick = -Infinity;
    for (const j of cand) if (j - lastTick >= minGap) { tickSet.add(j); lastTick = j; }
    // an index line needs at least two points in the window, otherwise it is hidden
    const benches = data.benchmarks.filter((b) => idx.filter((i) => isNum((s.bench[b] || [])[i])).length >= 2);
    const names = ["Portfölj", ...benches];
    const raw = [s.equity, ...benches.map((b) => s.bench[b] || [])];
    const values = raw.map(rebase);
    // the portfolio is measured from the period's base (starting capital for "Totalt"), like the tiles
    const pb = data.periods[period] && data.periods[period].base_equity;
    if (!w.note && isNum(pb) && pb > 0) values[0] = idx.map((i) => (isNum(s.equity[i]) ? (s.equity[i] / pb - 1) * 100 : null));
    const colors = names.map((n, i) => css(i === 0 ? "--s1" : SERIES_VARS[data.benchmarks.indexOf(n) + 1] || "--muted"));
    const surface = css("--surface");

    const datasets = names.map((n, i) => ({
      label: n, data: values[i], borderColor: colors[i], backgroundColor: colors[i],
      borderWidth: i === 0 ? 2.5 : 1.5, pointRadius: 0, pointHoverRadius: i === 0 ? 5 : 4,
      pointHoverBorderWidth: 2, pointHoverBorderColor: surface, pointHoverBackgroundColor: colors[i],
      tension: 0, borderJoinStyle: "round", borderCapStyle: "round", spanGaps: true, order: i === 0 ? 1 : 2,
      fill: i === 0 ? { target: "origin", above: hexA(colors[0], 0.10), below: hexA(colors[0], 0.10) } : false,
    }));

    // trade markers on the portfolio line: each trade snaps to the nearest run in the window
    const tStart = s.t[idx[0]], tEnd = s.t[idx[idx.length - 1]];
    const byIdx = new Map();
    for (const t of data.trades || []) {
      const ts = toDate(t.time); if (!ts) continue;
      const x = ts.getTime() / 1000;
      if (x < tStart - 1800 || x > tEnd + 1800) continue;
      let best = 0, bd = Infinity;
      for (let j = 0; j < idx.length; j++) { const d = Math.abs(s.t[idx[j]] - x); if (d < bd) { bd = d; best = j; } }
      if (!byIdx.has(best)) byIdx.set(best, []);
      byIdx.get(best).push(t);
    }
    const MK = [
      { key: "BUY", label: "Köp", sides: ["BUY"], color: css("--pos"), style: "triangle", rot: 0 },
      { key: "SHORT", label: "Blankning", sides: ["SHORT"], color: css("--neg"), style: "triangle", rot: 180 },
      { key: "EXIT", label: "Stängning", sides: ["SELL", "COVER"], color: css("--ink-2"), style: "circle", rot: 0 },
    ];
    const mkTrades = MK.map(() => new Map());
    MK.forEach((m, mi) => {
      for (const [j, list] of byIdx) {
        const l = list.filter((t) => m.sides.includes(t.side));
        if (l.length) mkTrades[mi].set(j, l);
      }
    });
    const markerCounts = MK.map((m, mi) => [...mkTrades[mi].values()].reduce((a, l) => a + l.length, 0));
    MK.forEach((m, mi) => {
      if (!markerCounts[mi]) return;
      datasets.push({
        label: m.label, _marker: mi, showLine: false, data: values[0].map((v, j) => (mkTrades[mi].has(j) ? v : null)),
        pointStyle: m.style, rotation: m.rot, pointRadius: m.style === "circle" ? 4 : 5, pointHoverRadius: 6,
        backgroundColor: m.color, borderColor: surface, borderWidth: 1.5, pointHoverBorderColor: surface,
        pointHoverBackgroundColor: m.color, order: 0,
      });
    });
    $("marker-legend").replaceChildren(...MK.filter((m, mi) => markerCounts[mi]).map((m) =>
      h("li", null, markerIcon(m), `${m.label} (${markerCounts[MK.indexOf(m)]})`)));

    legend.replaceChildren(...names.map((n, i) => {
      const last = values[i][values[i].length - 1];
      return h("li", { class: i === 0 ? "main" : "" },
        h("span", { class: "linekey", style: `background:${colors[i]}` }), n, h("b", { class: "" }, pct(last)));
    }));
    $("equity-sub").textContent = w.note || `Förändring i procent ${period === "total" ? "sedan start" : "sedan periodens start"}`;

    const opts = baseOptions();
    opts.scales.x.ticks.autoSkip = false;
    opts.scales.x.ticks.callback = (v, j) => (tickSet.has(j) ? labels[j] : null);
    const yfmt = pctTicks();
    opts.scales.y.ticks.callback = yfmt;
    opts.scales.y.grid.color = (c) => (c.tick && c.tick.value === 0 ? css("--axis") : css("--grid"));
    opts.plugins.tooltip.callbacks = {
      title: (items) => fDayTime.format(toDate(s.t[idx[items[0].dataIndex]])),
      label: (c) => {
        const v = c.parsed.y;
        if (c.dataset._marker != null) {
          return (mkTrades[c.dataset._marker].get(c.dataIndex) || []).map((t) =>
            ` ${(SIDE[t.side] || [t.side])[0]} ${t.name}` + (t.pnl_sek != null ? ` (${krS(t.pnl_sek)})` : ""));
        }
        if (c.datasetIndex === 0) return ` ${pct(v)}  Portfölj (${kr(s.equity[idx[c.dataIndex]])})`;
        return ` ${pct(v)}  ${c.dataset.label}`;
      },
      labelColor: (c) => ({ borderColor: "transparent", backgroundColor: c.dataset._marker != null ? MK[c.dataset._marker].color : c.dataset.borderColor, borderWidth: 0 }),
    };
    opts.plugins.tooltip.itemSort = (a, b) => (a.dataset.order ?? 0) - (b.dataset.order ?? 0) || a.datasetIndex - b.datasetIndex;
    putChart("equity", "equity-box", { type: "line", data: { labels, datasets }, options: opts, plugins: [crosshair] });

    // ---- underwater (drawdown from running peak since start, shown for the window)
    let peak = data.starting_capital || s.equity.find(isNum) || 0;
    const ddAll = s.equity.map((v) => { if (!isNum(v)) return null; peak = Math.max(peak, v); return peak ? (v / peak - 1) * 100 : 0; });
    const dd = idx.map((i) => ddAll[i]);
    const ddNow = dd[dd.length - 1], ddMin = Math.min(0, ...dd.filter(isNum));
    $("dd-head").hidden = false; $("dd-box").hidden = false;
    $("dd-now").textContent = isNum(ddNow) && ddNow < -0.005 ? `${pct(ddNow)} nu · värst ${pct(ddMin)}` : `På toppen · värst ${pct(ddMin)}`;
    const neg = css("--neg");
    const o2 = baseOptions();
    o2.scales.x.display = false;
    o2.scales.y.max = 0;
    o2.scales.y.suggestedMin = Math.min(-0.5, ddMin * 1.15);
    o2.scales.y.ticks.maxTicksLimit = 3;
    o2.scales.y.ticks.callback = yfmt;
    o2.layout.padding = { top: 2, right: 4, bottom: 0 };
    o2.plugins.tooltip.displayColors = false;
    o2.plugins.tooltip.callbacks = {
      title: (items) => fDayTime.format(toDate(s.t[idx[items[0].dataIndex]])),
      label: (c) => ` Drawdown ${pct(c.parsed.y)}`,
    };
    putChart("dd", "dd-box", {
      type: "line",
      data: { labels, datasets: [{ data: dd, borderColor: neg, borderWidth: 1.5, pointRadius: 0, pointHoverRadius: 4,
        pointHoverBorderColor: surface, pointHoverBorderWidth: 2, pointHoverBackgroundColor: neg, tension: 0, spanGaps: true,
        fill: { target: "origin", below: hexA(neg, 0.16), above: "transparent" } }] },
      options: o2, plugins: [crosshair],
    });
  }

  function markerIcon(m) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 12 12"); svg.setAttribute("width", "12"); svg.setAttribute("height", "12");
    svg.setAttribute("aria-hidden", "true");
    const el = document.createElementNS(ns, m.style === "circle" ? "circle" : "path");
    if (m.style === "circle") { el.setAttribute("cx", "6"); el.setAttribute("cy", "6"); el.setAttribute("r", "4.5"); }
    else el.setAttribute("d", m.rot ? "M1 2h10L6 11z" : "M6 1l5 9H1z");
    el.setAttribute("fill", m.color);
    svg.append(el);
    return svg;
  }

  function hexA(color, a) {
    const m = /^#?([0-9a-f]{6})$/i.exec(color.trim());
    if (!m) return color;
    const n = parseInt(m[1], 16);
    return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
  }

  // ------------------------------------------------------------ daily bars
  function renderDaily() {
    let days = data.daily || [];
    if (period === "week" || period === "month") {
      const start = fDayKey.format(toDate(data.periods[period].start));
      const f = days.filter((d) => d.date >= start);
      if (f.length) days = f;
    }
    days = days.slice(-30);
    if (!days.length) {
      $("daily-sub").textContent = "Procent per handelsdag";
      putChart("daily", "daily-box", null, empty("Ingen historik än", "Staplarna visas efter första handelsdagen."));
      return;
    }
    const pos = css("--pos"), neg = css("--neg");
    const up = days.filter((d) => d.pnl_sek > 0).length;
    $("daily-sub").textContent = `${up} av ${days.length} dagar positiva · senaste ${days.length} dagarna`;
    const opts = baseOptions();
    opts.interaction = { mode: "index", intersect: false };
    opts.scales.y.ticks.callback = pctTicks();
    opts.scales.y.grid.color = (c) => (c.tick && c.tick.value === 0 ? css("--axis") : css("--grid"));
    opts.plugins.tooltip.displayColors = false;
    opts.plugins.tooltip.callbacks = {
      title: (items) => fWeekday.format(new Date(days[items[0].dataIndex].date + "T12:00:00")),
      label: (c) => {
        const d = days[c.dataIndex];
        return [`${pct(d.pct)}  (${krS(d.pnl_sek)})`, `Portfölj ${kr(d.equity)}`];
      },
    };
    const colors = days.map((d) => (d.pct >= 0 ? pos : neg));
    putChart("daily", "daily-box", {
      type: "bar",
      data: {
        labels: days.map((d) => fDay.format(new Date(d.date + "T12:00:00"))),
        datasets: [{
          data: days.map((d) => d.pct), backgroundColor: colors, hoverBackgroundColor: colors.map((c) => hexA(c, 0.8)),
          borderRadius: 4, borderSkipped: "start", maxBarThickness: 24, categoryPercentage: 0.8, barPercentage: 0.9,
        }],
      },
      options: opts,
    });
  }

  // ------------------------------------------------------------ allocation
  function segBar(title, total, parts) {
    const totalPct = parts.reduce((a, p) => a + (p.pct || 0), 0);
    const scale = Math.max(100, totalPct);
    const bar = h("div", { class: "segbar", role: "img",
      "aria-label": `${title}: ` + parts.map((p) => `${p.name} ${pctU(p.pct)}`).join(", ") });
    for (const p of parts) {
      if (!(p.pct > 0)) continue;
      const w = (p.pct / scale) * 100;
      const label = pctU(p.pct);
      const seg = h("div", { class: "seg" + (p.darkText ? " dark-text" : ""), style: `flex:0 0 ${w}%;background:${p.color}` });
      if (w > 9) seg.textContent = label;     // only when it fits comfortably
      hoverTip(seg, () => [h("div", null, h("b", null, label), " " + p.name), h("div", { class: "muted" }, kr(p.value_sek))]);
      bar.append(seg);
    }
    if (totalPct < 100) bar.append(h("div", { class: "rest", title: "Ej investerat" }));
    return h("div", { class: "alloc-group" },
      h("div", { class: "alloc-title" }, h("span", null, title), h("span", { class: "tabular" }, total)),
      bar,
      h("ul", { class: "seg-legend" }, parts.map((p) =>
        h("li", null, h("span", { class: "swatch", style: `background:${p.color}` }), p.name, " ", h("b", null, pctU(p.pct))))));
  }

  function renderAllocation() {
    const box = $("alloc"), k = data.kpi, a = data.allocation;
    if (!k.n_positions) {
      box.replaceChildren(empty("Inga öppna positioner", `Hela portföljen (${kr(k.cash)}) ligger i kassan.`));
      return;
    }
    const regionCol = (n, i) => css(REGION_VARS[n] || SERIES_VARS[Math.min(i, 3)]);
    box.replaceChildren(
      segBar("Per region", `${pctU(k.gross_pct)} totalt (lång + kort)`, a.region.map((r, i) => ({ ...r, color: regionCol(r.name, i) }))),
      segBar("Lång / kort", `${pctU(k.net_pct)} netto`, a.side.map((s) => ({ ...s, color: s.name === "Kort" ? css("--neg") : css("--pos") }))),
      h("div", { class: "expo" },
        h("div", null, "Lång", h("b", null, pctU(k.long_pct))),
        h("div", null, "Kort", h("b", null, pctU(k.short_pct))),
        h("div", null, "Brutto", h("b", null, pctU(k.gross_pct))),
        h("div", null, "Kassa", h("b", null, pctU(k.cash / k.equity * 100)))),
    );
  }

  // ------------------------------------------------------------ positions
  const sideLabel = (s) => (s === "short" ? "Kort" : "Lång");
  function renderPositions() {
    const box = $("positions"), ps = data.positions || [];
    const totalPnl = ps.reduce((a, p) => a + (p.pnl_sek || 0), 0);
    $("pos-sub").replaceChildren(ps.length
      ? h("span", null, `${ps.length} innehav · orealiserat `, h("b", { class: cls(totalPnl) }, krS(totalPnl)))
      : "");
    if (!ps.length) {
      box.replaceChildren(empty(data.kpi.n_trades ? "Inga öppna positioner just nu" : "Boten har inte handlat än",
        "Positioner dyker upp här när boten köper eller blankar."));
      return;
    }
    const rows = ps.map((p) => {
      const near = isNum(p.stop_dist_pct) && p.stop_dist_pct < 2;
      return h("tr", null,
        h("td", { class: "c-inst" },
          h("div", { class: "inst-name" }, p.name, " ", classBadge(p.class || (p.type === "lev_etf" ? "lev" : "stock"))),
          h("div", { class: "inst-meta" },
            h("span", { class: "pill " + (p.side === "short" ? "short" : "long"), style: "margin-right:6px" }, sideLabel(p.side)),
            `${p.ticker} · ${nfq.format(Math.abs(p.qty))} st · ägd ${dur(p.hold_hours)}` +
              (isNum(p.fee_sek) ? ` · avgift ${nf0.format(p.fee_sek)} kr` : "")),
          p.reason ? h("div", { class: "reason" }, p.reason) : null),
        h("td", { class: "c-spark" }, sparkline(p)),
        h("td", { class: "c-px num r" }, h("div", null, price(p.last_price, p.currency, p.class === "fx")),
          h("div", { class: "inst-meta" }, "in ", price(p.entry_price, "", p.class === "fx"))),
        h("td", { class: "c-stop num r" },
          h("div", { class: near ? "down" : "" }, isNum(p.stop_dist_pct) ? `${pctU(p.stop_dist_pct, 1)} kvar` : "–"),
          h("div", { class: "inst-meta" }, isNum(p.stop_price)
            ? `${p.stop_kind === "trail" ? "trailing " : "stopp "}${price(p.stop_price, "", p.class === "fx")}` : "")),
        h("td", { class: "c-val num r" }, kr(p.value_sek)),
        h("td", { class: "c-w num r" }, h("div", { class: "weight" },
          h("span", null, pctU(p.weight_pct, 1)),
          h("span", { class: "bar", "aria-hidden": "true" }, h("i", { style: `width:${Math.min(100, (p.weight_pct || 0) / 30 * 100)}%` })))),
        h("td", { class: "c-pnl num r" }, h("div", { class: cls(p.pnl_sek), style: "font-weight:600" }, krS(p.pnl_sek)),
          h("div", { class: "pnl-sub " + cls(p.pnl_pct) }, pct(p.pnl_pct))),
      );
    });
    box.replaceChildren(h("div", { class: "table-wrap" }, h("table", { class: "pos" },
      h("thead", null, h("tr", null,
        h("th", null, "Innehav"), h("th", null, "Sedan köp"), h("th", { class: "r" }, "Kurs"),
        h("th", { class: "r", title: "Avstånd till närmaste stopp (stop loss eller trailing stop)" }, "Till stopp"),
        h("th", { class: "r" }, "Värde"), h("th", { class: "r" }, "Vikt"), h("th", { class: "r" }, "Resultat"))),
      h("tbody", null, rows))));
  }

  function classBadge(c) {
    return h("span", { class: "badge b-" + (c || "stock") }, CLASS_LABEL[c] || "Aktie");
  }

  // price since entry with the stop level dashed; y-range includes the stop
  function sparkline(p) {
    const pts = (p.spark || []).filter((x) => Array.isArray(x) && isNum(x[1]));
    const W = 96, H = 30, pad = 3;
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("width", W); svg.setAttribute("height", H);
    svg.setAttribute("class", "spark");
    svg.setAttribute("role", "img");
    if (pts.length < 2) {
      svg.setAttribute("aria-label", "För lite kurshistorik än");
      const t = document.createElementNS(ns, "line");
      t.setAttribute("x1", pad); t.setAttribute("x2", W - pad); t.setAttribute("y1", H / 2); t.setAttribute("y2", H / 2);
      t.setAttribute("class", "spark-empty");
      svg.append(t);
      return svg;
    }
    const ys = pts.map((x) => x[1]);
    const stop = isNum(p.stop_price) ? p.stop_price : null;
    let lo = Math.min(...ys, stop ?? Infinity), hi = Math.max(...ys, stop ?? -Infinity);
    if (hi - lo < 1e-9) { hi += 1; lo -= 1; }
    const t0 = pts[0][0], t1 = pts[pts.length - 1][0] || t0 + 1;
    const X = (t) => pad + ((t - t0) / Math.max(1, t1 - t0)) * (W - 2 * pad);
    const Y = (v) => pad + (1 - (v - lo) / (hi - lo)) * (H - 2 * pad);
    const up = (p.side === "short" ? -1 : 1) * (ys[ys.length - 1] - ys[0]) >= 0;
    if (stop != null) {
      const l = document.createElementNS(ns, "line");
      l.setAttribute("x1", pad); l.setAttribute("x2", W - pad); l.setAttribute("y1", Y(stop)); l.setAttribute("y2", Y(stop));
      l.setAttribute("class", "spark-stop");
      svg.append(l);
    }
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", pts.map((x, i) => `${i ? "L" : "M"}${X(x[0]).toFixed(1)} ${Y(x[1]).toFixed(1)}`).join(""));
    path.setAttribute("class", "spark-line");
    const dot = document.createElementNS(ns, "circle");
    const lp = pts[pts.length - 1];
    dot.setAttribute("cx", X(lp[0])); dot.setAttribute("cy", Y(lp[1])); dot.setAttribute("r", 2.5);
    dot.setAttribute("class", "spark-dot " + (up ? "up" : "down"));
    svg.append(path, dot);
    svg.setAttribute("aria-label", `Kurs sedan köp: ${price(ys[0], "")} till ${price(ys[ys.length - 1], p.currency)}` +
      (stop != null ? `, stopp ${price(stop, "")}` : ""));
    return svg;
  }

  // ------------------------------------------------------------ closed trades
  function renderClosed() {
    const box = $("closed"), list = data.closed || [], more = $("closed-more");
    const kinds = $("closed-kinds");
    if (!list.length) {
      $("closed-sub").textContent = "Resultat per avslutad affär, inklusive avgifter";
      kinds.replaceChildren();
      box.replaceChildren(empty("Inga stängda affärer än", "När boten säljer eller köper tillbaka visas resultatet här."));
      more.hidden = true;
      return;
    }
    const net = list.reduce((a, c) => a + (c.pnl_sek || 0), 0), w = list.filter((c) => c.pnl_sek > 0).length;
    $("closed-sub").replaceChildren(h("span", null,
      `${list.length} stängda · ${w} med vinst · netto `, h("b", { class: cls(net) }, krS(net)), " efter avgifter"));
    const counts = {};
    for (const c of list) counts[c.exit_kind] = (counts[c.exit_kind] || 0) + 1;
    kinds.replaceChildren(...Object.keys(EXIT_LABEL).filter((k) => counts[k]).map((k) =>
      h("li", null, h("span", { class: "pill " + EXIT_LABEL[k][1] }, EXIT_LABEL[k][0]), h("b", null, String(counts[k])))));
    const rows = list.slice(0, shown.closed).map((c) => {
      const [lbl, pc] = EXIT_LABEL[c.exit_kind] || EXIT_LABEL.other;
      return h("tr", null,
        h("td", { class: "c-inst" },
          h("div", { class: "inst-name" }, c.name, " ", classBadge(c.class)),
          h("div", { class: "inst-meta" },
            h("span", { class: "pill " + (c.side === "short" ? "short" : "long"), style: "margin-right:6px" }, sideLabel(c.side)),
            [c.entry_time ? when(c.entry_time) : null, when(c.exit_time)].filter(Boolean).join(" → ")),
          c.reason ? h("div", { class: "reason" }, c.reason) : null),
        h("td", { class: "c-why" }, h("span", { class: "pill " + pc, title: c.reason || null }, lbl),
          h("div", { class: "inst-meta mobile-only" }, dur(c.hold_hours))),
        h("td", { class: "c-hold num r" }, dur(c.hold_hours)),
        h("td", { class: "c-fee num r" }, `${nf2.format(c.fees_sek || 0)}${NBSP}kr`),
        h("td", { class: "c-pnl num r" }, h("div", { class: cls(c.pnl_sek), style: "font-weight:600" }, krS(c.pnl_sek)),
          h("div", { class: "pnl-sub " + cls(c.return_pct) }, pct(c.return_pct))));
    });
    box.replaceChildren(h("div", { class: "table-wrap" }, h("table", { class: "closed" },
      h("thead", null, h("tr", null, h("th", null, "Affär"), h("th", null, "Orsak"), h("th", { class: "r" }, "Innehav"),
        h("th", { class: "r" }, "Avgifter"), h("th", { class: "r" }, "Resultat"))),
      h("tbody", null, rows))));
    more.hidden = list.length <= shown.closed;
  }

  // ------------------------------------------------------------ nyckeltal
  function stat(label, value, valueCls, hint, title) {
    return h("div", { class: "stat", title: title || null },
      h("dt", null, label), h("dd", { class: valueCls || "" }, value), hint ? h("div", { class: "hint" }, hint) : null);
  }
  function renderStats() {
    const st = data.stats, box = $("stats");
    if (!st) { box.replaceChildren(empty("Inga nyckeltal", "Kräver en nyare export.")); return; }
    const f2 = new Intl.NumberFormat("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const r2 = (v) => (isNum(v) ? f2.format(v) : "–");
    const needDays = st.n_days < 5 ? `Kräver 5 handelsdagar (${st.n_days} hittills)` : null;
    const dayStr = (d) => (d ? fWeekday.format(new Date(d.date + "T12:00:00")) + " · " + krS(d.pnl_sek) : null);
    const tradeStr = (t) => (t ? `${t.name} · ${pct(t.return_pct)}` : null);
    const noTrades = st.n_round_trips ? null : "Inga stängda affärer än";
    const c = st.costs || {};
    const sumCost = c.total_sek;
    const realU = (st.realized_sek || 0) + (st.unrealized_sek || 0);
    const oneDay = st.n_days < 2;
    box.replaceChildren(h("div", { class: "stat-groups" },
      h("section", { class: "stat-group" }, h("h3", null, "Risk & avkastning"), h("dl", null,
        stat("Sharpe", r2(st.sharpe), "", needDays || "Avkastning per risk, årstakt", "Medel / standardavvikelse av dagliga avkastningar × √252 (riskfri ränta 0)"),
        stat("Sortino", r2(st.sortino), "", needDays || "Som Sharpe men bara nedsidan", "Medel / nedsidesavvikelse av dagliga avkastningar × √252"),
        stat("Volatilitet", pctU(st.volatility_pct, 1), "", needDays || "Årstakt"),
        stat("Bästa dag", st.best_day && !oneDay ? pct(st.best_day.pct) : "–", st.best_day && !oneDay ? cls(st.best_day.pct) : "", oneDay ? "Kräver 2 handelsdagar" : dayStr(st.best_day)),
        stat("Sämsta dag", st.worst_day && !oneDay ? pct(st.worst_day.pct) : "–", st.worst_day && !oneDay ? cls(st.worst_day.pct) : "", oneDay ? "Kräver 2 handelsdagar" : dayStr(st.worst_day)),
        stat("Max drawdown", pct(data.kpi.max_drawdown_pct), data.kpi.max_drawdown_pct < 0 ? "down" : "", "Största fall från en topp"),
      )),
      h("section", { class: "stat-group" }, h("h3", null, `Affärer${st.n_round_trips ? ` (${st.n_round_trips} stängda)` : ""}`), h("dl", null,
        stat("Profit factor", r2(st.profit_factor), "", noTrades || (st.profit_factor == null ? "Inga förluster än" : "Vinster / förluster i kronor")),
        stat("Förväntat per affär", krS(st.expectancy_sek), cls(st.expectancy_sek), noTrades || "Snittresultat efter avgifter"),
        stat("Snittvinst", krS(st.avg_win_sek), cls(st.avg_win_sek), noTrades),
        stat("Snittförlust", krS(st.avg_loss_sek), cls(st.avg_loss_sek), noTrades),
        stat("Snitt innehavstid", dur(st.avg_hold_hours), "", noTrades),
        stat("Bästa affär", krS(st.best_trade && st.best_trade.pnl_sek), cls(st.best_trade && st.best_trade.pnl_sek), tradeStr(st.best_trade) || noTrades),
        stat("Sämsta affär", krS(st.worst_trade && st.worst_trade.pnl_sek), cls(st.worst_trade && st.worst_trade.pnl_sek), tradeStr(st.worst_trade) || noTrades),
      )),
      h("section", { class: "stat-group" }, h("h3", null, "Resultat & kostnader"), h("dl", null,
        stat("Realiserat", krS(st.realized_sek), cls(st.realized_sek), "Stängda affärer, efter avgifter"),
        stat("Orealiserat", krS(st.unrealized_sek), cls(st.unrealized_sek), "Öppna positioner, kursrörelse"),
        stat("Courtage", kr(c.courtage_sek), "", "Aktier och ETF:er"),
        stat("Valutaväxling", kr(c.fx_sek), "", "Avgift vid handel i utländsk valuta"),
        stat("Spread", kr(c.spread_sek), "", "Valuta och råvaror (CFD)"),
        stat("Låneavgift", kr(c.borrow_sek), "", "Blankningar, per dag"),
      )),
    ),
    h("p", { class: "stat-foot" }, `Totala kostnader ${kr(sumCost)}`,
      isNum(c.slippage_est_sek) ? ` · uppskattad slippage ${kr(c.slippage_est_sek)} (redan i kurserna)` : "",
      ` · realiserat + orealiserat ${krS(realU)}`));
  }

  // ------------------------------------------------------------ backtest
  const BT_LABELS = {
    total_return_pct: ["Total avkastning", "pct"], cagr_pct: ["Årlig avkastning", "pct"], annual_return_pct: ["Årlig avkastning", "pct"],
    max_drawdown_pct: ["Max drawdown", "pct"], volatility_pct: ["Volatilitet", "pctu"], sharpe: ["Sharpe", "n2"],
    sortino: ["Sortino", "n2"], calmar: ["Calmar", "n2"],
    round_trips: ["Stängda affärer", "n0"], n_trades: ["Antal affärer", "n0"], win_rate_pct: ["Träffsäkerhet", "pctu"],
    profit_factor: ["Profit factor", "n2"], avg_win_sek: ["Snittvinst", "krs"], avg_loss_sek: ["Snittförlust", "krs"],
    avg_hold_days: ["Snitt innehavstid", "days"], turnover_x_per_year: ["Omsättning per år", "x"], fees_sek: ["Avgifter", "kr"],
    avg_gross_exposure_pct: ["Snitt bruttoexponering", "pctu"], avg_net_exposure_pct: ["Snitt nettoexponering", "pctu"],
    time_in_market_pct: ["Tid i marknaden", "pctu"], avg_positions: ["Snitt antal innehav", "n1"],
  };
  const BT_SETS = [["stats", "Hela perioden"], ["stats_in_sample", "Träning"], ["stats_out_of_sample", "Test"]];
  let btSet = "stats";
  function btFmt(key, v) {
    if (v == null || v === "") return "–";
    if (typeof v !== "number") return String(v);
    const kind = (BT_LABELS[key] || [])[1] || (/_pct$/.test(key) ? "pct" : Number.isInteger(v) ? "n0" : "n2");
    if (kind === "pct") return pct(v);
    if (kind === "pctu") return pctU(v, 1);
    if (kind === "kr") return kr(v);
    if (kind === "krs") return krS(v);
    if (kind === "x") return `${new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 1 }).format(v)}×`;
    if (kind === "n1") return new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 1 }).format(v);
    if (kind === "n0") return nf0.format(v);
    if (kind === "days") return `${new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 1 }).format(v)} d`;
    return new Intl.NumberFormat("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v);
  }
  const btLabel = (k) => (BT_LABELS[k] ? BT_LABELS[k][0] : k.replace(/_pct$/, " %").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()));
  function flatStats(o, pre = "") {
    const out = {};
    for (const [k, v] of Object.entries(o || {})) {
      if (v && typeof v === "object" && !Array.isArray(v)) Object.assign(out, flatStats(v, pre + k + "."));
      else out[pre + k] = v;
    }
    return out;
  }

  const splitShade = {
    id: "splitShade",
    beforeDatasetsDraw(chart, args, o) {
      if (o.split == null || o.split < 0) return;
      const { ctx, chartArea: a, scales: { x } } = chart;
      const xs = x.getPixelForValue(o.split);
      ctx.save();
      ctx.fillStyle = o.fill;
      ctx.fillRect(a.left, a.top, Math.max(0, xs - a.left), a.bottom - a.top);
      ctx.strokeStyle = o.line; ctx.setLineDash([4, 4]); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(Math.round(xs) + 0.5, a.top); ctx.lineTo(Math.round(xs) + 0.5, a.bottom); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = o.text; ctx.font = "500 11.5px system-ui, -apple-system, sans-serif"; ctx.textBaseline = "top";
      if (xs - a.left > 70) { ctx.textAlign = "left"; ctx.fillText("Träningsperiod", a.left + 6, a.top + 4); }
      if (a.right - xs > 70) { ctx.textAlign = "left"; ctx.fillText("Testperiod", xs + 6, a.top + 4); }
      ctx.restore();
    },
  };

  function renderBacktest() {
    const card = $("bt-card");
    const eq = bt && Array.isArray(bt.equity) ? bt.equity.filter((r) => r && r.date) : [];
    if (!bt || eq.length < 2) { card.hidden = true; if (charts.bt) { charts.bt.destroy(); delete charts.bt; } return; }
    card.hidden = false;
    const keys = [];
    for (const r of eq) for (const k of Object.keys(r)) if (k !== "date" && !keys.includes(k) && isNum(r[k])) keys.push(k);
    keys.sort((a, b) => (a === "strategy" ? -1 : b === "strategy" ? 1 : 0));
    const benchOrder = (data && data.benchmarks) || ["OMXS30", "S&P 500", "Euro Stoxx 50"];
    const colorOf = (k) => css(k === "strategy" ? "--s1" : SERIES_VARS[benchOrder.indexOf(k) + 1] || "--s5");
    const nameOf = (k) => (k === "strategy" ? "Strategin" : k);
    const series = keys.map((k) => {
      const first = eq.map((r) => r[k]).find((v) => isNum(v) && v);
      return eq.map((r) => (isNum(r[k]) && first ? (r[k] / first - 1) * 100 : null));
    });
    const dates = eq.map((r) => new Date(String(r.date).slice(0, 10) + "T12:00:00"));
    const fMon = dtf({ month: "short", year: "2-digit" });
    const labels = dates.map((d) => fDay.format(d));
    const split = bt.in_sample_end ? eq.findIndex((r) => String(r.date).slice(0, 10) > String(bt.in_sample_end).slice(0, 10)) : -1;
    const surface = css("--surface");
    const datasets = keys.map((k, i) => ({
      label: nameOf(k), data: series[i], borderColor: colorOf(k), backgroundColor: colorOf(k),
      borderWidth: k === "strategy" ? 2.5 : 1.5, pointRadius: 0, pointHoverRadius: 4, pointHoverBorderWidth: 2,
      pointHoverBorderColor: surface, tension: 0, spanGaps: true, order: k === "strategy" ? 0 : 1,
    }));
    $("bt-legend").replaceChildren(...keys.map((k, i) => h("li", { class: k === "strategy" ? "main" : "" },
      h("span", { class: "linekey", style: `background:${colorOf(k)}` }), nameOf(k), h("b", null, pct(series[i][series[i].length - 1])))));
    const p = bt.period || {};
    const d0 = p.start || eq[0].date, d1 = p.end || eq[eq.length - 1].date;
    $("bt-sub").textContent = `${fDay.format(new Date(String(d0).slice(0, 10) + "T12:00:00"))} ${String(d0).slice(0, 4)} – ` +
      `${fDay.format(new Date(String(d1).slice(0, 10) + "T12:00:00"))} ${String(d1).slice(0, 4)} · förändring i procent`;
    const params = bt.params && typeof bt.params === "object"
      ? Object.entries(bt.params).filter(([, v]) => v == null || typeof v !== "object").slice(0, 10).map(([k, v]) => `${k} ${v}`).join(" · ") : "";
    $("bt-note").replaceChildren(
      h("b", null, "Simulering utan nyheter. "),
      "Strategin körd på historiska dagskurser med trend och momentum, men utan nyhetssignaler (de finns inte bakåt i tiden) – inte verkliga affärer. ",
      split > 0 ? `Parametrarna valdes på träningsperioden fram till ${fDay.format(new Date(String(bt.in_sample_end).slice(0, 10) + "T12:00:00"))} ${String(bt.in_sample_end).slice(0, 4)} (skuggad, \"in-sample\"); testperioden efter är data strategin inte anpassats till. ` : "",
      bt.generated ? h("span", { class: "muted" }, `Körd ${when(bt.generated)}.`) : null,
      bt.method || params ? h("details", null, h("summary", null, "Så gjordes testet"),
        bt.method ? h("p", null, String(bt.method)) : null,
        params ? h("p", { class: "muted" }, `Parametrar: ${params}`) : null) : null);

    const span = (dates[dates.length - 1] - dates[0]) / 86400000;
    const opts = baseOptions();
    opts.scales.x.ticks.autoSkip = false;
    const tick = new Set();
    const maxT = Math.max(3, Math.floor(($("bt-box").clientWidth || 600) / 80));
    const bucket = (d) => (span > 120 ? `${d.getFullYear()}-${d.getMonth()}` : fDayKey.format(d).slice(0, 10) + Math.floor(d.getDate() / 7));
    let last = -Infinity;
    const gap = Math.max(1, dates.length / maxT);
    dates.forEach((d, j) => { if ((j === 0 || bucket(d) !== bucket(dates[j - 1])) && j - last >= gap) { tick.add(j); last = j; } });
    opts.scales.x.ticks.callback = (v, j) => (tick.has(j) ? (span > 120 ? fMon.format(dates[j]) : labels[j]) : null);
    opts.scales.y.ticks.callback = (v) => new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 0, signDisplay: "exceptZero" }).format(v) + NBSP + "%";
    opts.scales.y.grid.color = (c) => (c.tick && c.tick.value === 0 ? css("--axis") : css("--grid"));
    opts.layout.padding = { top: 10, right: 4 };
    opts.plugins.splitShade = { split: split > 0 ? split - 0.5 : null, fill: css("--neutral-bg"), line: css("--axis"), text: css("--muted") };
    opts.plugins.tooltip.callbacks = {
      title: (items) => {
        const j = items[0].dataIndex;
        return `${fWeekday.format(dates[j])} ${dates[j].getFullYear()}` + (split > 0 ? (j < split ? " · träningsperiod" : " · testperiod") : "");
      },
      label: (c) => ` ${pct(c.parsed.y)}  ${c.dataset.label}`,
      labelColor: (c) => ({ borderColor: "transparent", backgroundColor: c.dataset.borderColor, borderWidth: 0 }),
    };
    putChart("bt", "bt-box", { type: "line", data: { labels, datasets }, options: opts, plugins: [crosshair, splitShade] });

    renderBtStats(colorOf, nameOf);
  }


  // ------------------------------------------------------------ month odds
  // Percentile tables from the backtest (bt.month_odds.quantiles[h] = 1st..99th percentile of
  // the h-trading-day return in %) combined with the live result so far.
  function qAt(q, p) { // value at percentile p (1..99), linear between table points
    const x = Math.min(99, Math.max(1, p)) - 1, i = Math.floor(x), f = x - i;
    return i >= 98 ? q[98] : q[i] + (q[i + 1] - q[i]) * f;
  }
  function cdf(q, v) { // share (0..100) of outcomes below v
    if (v <= q[0]) return 0.5;
    if (v >= q[98]) return 99.5;
    for (let i = 0; i < 98; i++) if (v < q[i + 1]) return i + 1 + (q[i + 1] - q[i] > 0 ? (v - q[i]) / (q[i + 1] - q[i]) : 0);
    return 99;
  }
  const p1 = (v) => (isNum(v) ? new Intl.NumberFormat("sv-SE", { minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: "exceptZero" }).format(v) : "–");
  const pctW = (v) => (isNum(v) ? `${Math.round(v)}${NBSP}%` : "–");

  function renderOdds() {
    const card = $("odds-card");
    const o = bt && bt.month_odds;
    const Q = o && Array.isArray(o.quantiles) ? o.quantiles : null;
    if (!data || !Q || Q.length < 2) { card.hidden = true; if (charts.odds) { charts.odds.destroy(); delete charts.odds; } return; }
    card.hidden = false;
    const H = Q.length - 1;
    const start = data.starting_capital || 100000;
    const daily = (data.daily || []).filter((r) => r && isNum(r.equity));
    const eqNow = data.kpi && isNum(data.kpi.equity) ? data.kpi.equity : (daily.length ? daily[daily.length - 1].equity : start);
    const d = Math.min(H, daily.length);
    const r = (eqNow / start - 1) * 100;
    const rem = H - d;
    const qr = Q[rem];
    const fin = (p) => ((1 + r / 100) * (1 + qAt(qr, p) / 100) - 1) * 100;
    const need = (1 / (1 + r / 100) - 1) * 100;          // return needed over the rest to finish at 0
    const pPos = rem ? 100 - cdf(qr, need) : (r > 0 ? 100 : 0);
    const rank = d ? cdf(Q[d], r) : null;                // where today's result sits among d-day periods

    const done = d >= H;
    $("odds-sub").textContent = done
      ? `Månaden (${H} handelsdagar) är slut · jämfört med strategins historik`
      : `Dag ${d} av ${H} handelsdagar · utifrån ${nf0.format(o.n_windows || 0)} historiska månader i testet`;
    const rankTxt = rank == null ? "–" : rank < 50 ? `Sämre än ${pctW(100 - rank)}` : `Bättre än ${pctW(rank)}`;
    $("odds-tiles").replaceChildren(
      tile(done ? "Slutade på plus" : "Chans att sluta på plus", done ? (r > 0 ? "Ja" : "Nej") : pctW(pPos),
        done ? cls(r) : (pPos >= 50 ? "up" : "down"),
        h("span", null, "Från start: ", h("b", null, pctW(o.p_positive)))),
      tile("Troligt slut för månaden", `${p1(fin(25))} till ${p1(fin(75))}${NBSP}%`, "",
        h("span", null, "Mittersta hälften av utfallen · mitten ", h("b", null, pct(fin(50))))),
      tile("Läget hittills", pct(r), cls(r),
        h("span", null, rank == null ? "Ingen handelsdag än" : `${rankTxt} av alla ${d}-dagarsperioder`)),
      tile("Slår OMXS30 på en månad", pctW(o.p_beat_bench), "",
        h("span", null, "Andel historiska månader")));

    // chart: live path (solid) up to day d, then the range of outcomes from today's level
    const labels = Array.from({ length: H + 1 }, (_, i) => (i === 0 ? "Start" : `Dag ${i}`));
    const live = labels.map((_, i) => (i === 0 ? 0 : i < d ? (daily[i - 1].equity / start - 1) * 100 : i === d ? r : null));
    const band = (p) => labels.map((_, i) => (i < d ? null : ((1 + r / 100) * (1 + qAt(Q[i - d], p) / 100) - 1) * 100));
    const c1 = css("--s1"), mute = css("--muted");
    const ds = [
      { label: "5 %", data: band(5), borderWidth: 0, pointRadius: 0, fill: false },
      { label: "95 %", data: band(95), borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: hexA(c1, 0.10) },
      { label: "25 %", data: band(25), borderWidth: 0, pointRadius: 0, fill: false },
      { label: "75 %", data: band(75), borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: hexA(c1, 0.20) },
      { label: "Mitten", data: band(50), borderColor: c1, borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0, fill: false },
      { label: "Portföljen", data: live, borderColor: c1, backgroundColor: c1, borderWidth: 2.5, pointRadius: (c) => (c.dataIndex === d ? 4 : 0), pointBackgroundColor: c1, fill: false, spanGaps: true },
    ];
    $("odds-legend").replaceChildren(
      h("li", { class: "main" }, h("span", { class: "linekey", style: `background:${c1}` }), "Portföljen"),
      h("li", null, h("span", { class: "linekey", style: `background:${hexA(c1, 0.35)};height:10px` }), "Hälften av utfallen"),
      h("li", null, h("span", { class: "linekey", style: `background:${hexA(c1, 0.14)};height:10px` }), "9 av 10 utfall"));
    const opts = baseOptions();
    opts.scales.y.ticks.callback = pctTicks();
    opts.scales.y.grid.color = (c) => (c.tick && c.tick.value === 0 ? css("--axis") : css("--grid"));
    opts.plugins.tooltip.filter = (it) => ["Portföljen", "Mitten", "25 %", "75 %", "5 %", "95 %"].includes(it.dataset.label) && it.parsed.y != null;
    opts.plugins.tooltip.itemSort = (a, b) => b.parsed.y - a.parsed.y;
    opts.plugins.tooltip.callbacks = {
      label: (c) => {
        const L = c.dataset.label;
        const name = L === "Portföljen" ? "Portföljen" : L === "Mitten" ? "Mitten av utfallen" : `${L === "5 %" || L === "25 %" ? "Sämre" : "Bättre"} än ${L === "5 %" ? "5" : L === "25 %" ? "25" : L === "75 %" ? "75" : "95"} %`;
        return ` ${pct(c.parsed.y)}  ${name}`;
      },
      labelColor: (c) => ({ borderColor: "transparent", backgroundColor: c.dataset.label === "Portföljen" ? c1 : hexA(c1, 0.4), borderWidth: 0 }),
    };
    putChart("odds", "odds-box", { type: "line", data: { labels, datasets: ds }, options: opts, plugins: [crosshair] });

    const pd = o.period || {};
    $("odds-note").replaceChildren(
      h("b", null, "Inte en prognos. "),
      `Spannet bygger på hur strategin rörde sig över ${H} handelsdagar i det historiska testet (${String(pd.start || "").slice(0, 4)}–${String(pd.end || "").slice(0, 4)}), räknat från dagens läge. ` +
      `Från start slutade ${pctW(o.p_positive)} av månaderna på plus (OMXS30: ${pctW(o.bench_p_positive)}), ` +
      `var tionde var sämre än ${pct(qAt(Q[H], 10))} och var tionde bättre än ${pct(qAt(Q[H], 90))}. ` +
      "Testet saknar nyheter och kan inte förutse händelser som historiken inte innehåller.");
  }

  // stats table: rows = metrics, columns = strategy + indices; toggle full / in-sample / out-of-sample
  function renderBtStats(colorOf, nameOf) {
    const sets = BT_SETS.filter(([k]) => bt[k] && typeof bt[k] === "object" && Object.keys(bt[k]).length);
    if (!sets.some(([k]) => k === btSet)) btSet = sets.length ? sets[0][0] : "stats";
    const st = bt[btSet] || {};
    const cols = Object.keys(st).sort((a, b) => (a === "strategy" ? -1 : b === "strategy" ? 1 : 0));
    const flat = Object.fromEntries(cols.map((c) => [c, flatStats(st[c])]));
    const metrics = [];
    for (const k of Object.keys(BT_LABELS)) if (cols.some((c) => k in flat[c])) metrics.push(k);
    for (const c of cols) for (const k of Object.keys(flat[c])) if (!metrics.includes(k)) metrics.push(k);
    if (!cols.length || !metrics.length) { $("bt-stats").replaceChildren(); return; }
    const seg = sets.length > 1 ? h("div", { class: "segmented small", role: "tablist", "aria-label": "Testperiod" },
      sets.map(([k, l]) => h("button", { role: "tab", "aria-selected": String(k === btSet),
        onclick: () => { btSet = k; renderBtStats(colorOf, nameOf); } }, l))) : null;
    const shared = metrics.filter((m) => cols.filter((c) => flat[c][m] != null).length > 1);
    const own = metrics.filter((m) => !shared.includes(m) && flat.strategy && flat.strategy[m] != null);
    $("bt-stats").replaceChildren(seg || "", h("div", { class: "table-wrap" }, h("table", { class: "bt" },
      h("thead", null, h("tr", null, h("th", null, "Mått"), cols.map((c) =>
        h("th", { class: "r" }, h("span", { class: "linekey", style: `background:${colorOf(c)};margin-right:6px;vertical-align:3px` }), nameOf(c))))),
      h("tbody", null, shared.map((m) => h("tr", null, h("td", null, btLabel(m)),
        cols.map((c) => h("td", { class: "num r" + (c === "strategy" ? " strong" : "") }, btFmt(m.split(".").pop(), flat[c][m])))))))),
      own.length ? h("div", { class: "bt-own" }, h("h3", null, "Strategins affärer"),
        h("dl", null, own.map((m) => h("div", { class: "stat" }, h("dt", null, btLabel(m)), h("dd", null, btFmt(m.split(".").pop(), flat.strategy[m])))))) : null);
  }

  async function loadBacktest() {
    try {
      const r = await fetch(`${BACKTEST_URL}?v=${Date.now()}`, { cache: "no-store" });
      bt = r.ok ? await r.json() : null;
    } catch (e) { bt = null; }
    renderBacktest();
    renderOdds();
  }

  // ------------------------------------------------------------ trades
  const SIDE = {
    BUY: ["Köp", "long"], SELL: ["Sälj", "neu"], SHORT: ["Blankning", "short"], COVER: ["Återköp", "neu"],
  };
  function renderTrades() {
    const list = $("trades"), tr = data.trades || [], more = $("trades-more");
    const k = data.kpi;
    $("trades-sub").textContent = tr.length
      ? `${k.n_trades} affärer totalt · ${k.n_closed} stängda · botens motivering`
      : "Senaste affärerna och botens motivering";
    if (!tr.length) {
      list.replaceChildren(h("li", null, empty("Boten har inte handlat än", "Affärer och motiveringar visas här.")));
      more.hidden = true;
      return;
    }
    list.replaceChildren(...tr.slice(0, shown.trades).map((t) => {
      const [lbl, c] = SIDE[t.side] || [t.side, "neu"];
      return h("li", null,
        h("div", { class: "feed-top" },
          h("span", { class: "pill " + c }, lbl),
          h("span", { class: "feed-title" }, t.name),
          t.pnl_sek != null
            ? h("span", { class: "feed-right " + cls(t.pnl_sek) }, krS(t.pnl_sek))
            : h("span", { class: "feed-right muted", style: "font-weight:500" }, kr(t.value_sek))),
        h("div", { class: "feed-meta" },
          `${when(t.time)} · ${nfq.format(Math.abs(t.qty || 0))} st à ${price(t.price, t.currency)}` +
          (t.pnl_sek != null ? ` · ${kr(t.value_sek)}` : "") + ` · avgift ${nf2.format(t.fee_sek || 0)}${NBSP}kr`),
        t.reason ? h("div", { class: "feed-text" }, t.reason) : null);
    }));
    more.hidden = tr.length <= shown.trades;
  }

  // ------------------------------------------------------------ news
  function sentiment(score) {
    if (!isNum(score)) return h("span", { class: "pill neu" }, "Neutral");
    const s = new Intl.NumberFormat("sv-SE", { minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: "exceptZero" }).format(score);
    if (score >= 0.15) return h("span", { class: "pill pos", title: `Sentiment ${s}` }, `Positiv ${s}`);
    if (score <= -0.15) return h("span", { class: "pill neg", title: `Sentiment ${s}` }, `Negativ ${s}`);
    return h("span", { class: "pill neu", title: `Sentiment ${s}` }, `Neutral ${s}`);
  }
  function renderNews() {
    const n = data.news || {}, items = n.items || [], list = $("news"), more = $("news-more");
    const m = n.macro || {};
    $("news-sub").textContent = n.last_analysis
      ? `Analyserade av AI ${ago(n.last_analysis)} · sammanfattade på svenska`
      : "Analyserade av AI, sammanfattade på svenska";
    $("macro").replaceChildren(m.summary
      ? h("div", { class: "macro" },
          h("div", { class: "feed-top" }, h("span", { class: "feed-title" }, "Makroläget"), sentiment(m.score)),
          h("div", { class: "feed-text" }, m.summary))
      : "");
    if (!items.length) {
      list.replaceChildren(h("li", null, empty("Inga nyheter analyserade än", "Nyhetsflödet fylls på under börsdagen.")));
      more.hidden = true;
      return;
    }
    list.replaceChildren(...items.slice(0, shown.news).map((it) => {
      const url = safeUrl(it.link);
      return h("li", null,
        h("div", { class: "feed-top" }, sentiment(it.score),
          h("span", { class: "feed-meta", style: "margin:0" },
            [it.name || (it.ticker ? it.ticker : "Makro"), it.publisher, when(it.published)].filter(Boolean).join(" · "))),
        h("div", { class: "feed-title", style: "margin-top:4px" },
          url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, it.title) : it.title),
        it.summary ? h("div", { class: "feed-text" }, it.summary) : null);
    }));
    more.hidden = items.length <= shown.news;
  }

  // ------------------------------------------------------------ signals
  function renderSignals() {
    const box = $("signals"), top = (data.signals && data.signals.top) || [];
    $("sig-sub").textContent = data.signals && data.signals.time
      ? `Botens samlade poäng från −1 (blanka) till +1 (köp) · ${when(data.signals.time)}`
      : "Botens samlade poäng från −1 (blanka) till +1 (köp)";
    if (!top.length) { box.replaceChildren(empty("Inga signaler än", "Signaler beräknas vid varje körning.")); return; }
    const f2 = new Intl.NumberFormat("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: "exceptZero" });
    box.replaceChildren(h("div", { class: "sig-grid" }, top.slice(0, 12).map((s) => {
      const w = Math.min(1, Math.abs(s.score || 0)) * 50;
      const bar = h("div", { class: "dbar", "aria-hidden": "true" },
        h("i", { class: s.score >= 0 ? "p" : "n", style: `width:calc(${w}% - 1px)` }));
      const row = h("div", { class: "sig" },
        h("div", { class: "nm" }, h("div", { class: "inst-name" }, s.name),
          h("div", { class: "inst-meta" }, `${s.ticker} · ${s.reason || ""}`)),
        bar,
        h("div", { class: "sc" }, f2.format(s.score || 0)));
      hoverTip(row, () => [
        h("div", null, h("b", null, f2.format(s.score || 0)), " " + s.name),
        ...["trend", "momentum", "news", "macro"].map((k) =>
          h("div", { class: "muted" }, `${{ trend: "Trend", momentum: "Momentum", news: "Nyheter", macro: "Makro" }[k]} ${f2.format(s[k] || 0)}`)),
      ]);
      return row;
    })));
  }

  // ------------------------------------------------------------ orchestration
  function renderPeriodDependent() {
    renderPeriodButtons();
    if (!data) return;
    renderTiles();
    renderEquity();
    renderDaily();
  }
  function renderAll() {
    if (!data) return;
    renderHeader();
    renderHealth();
    renderPeriodDependent();
    renderAllocation();
    renderPositions();
    renderClosed();
    renderStats();
    renderTrades();
    renderNews();
    renderSignals();
    if (bt) { renderBacktest(); renderOdds(); }
  }

  async function load() {
    for (const b of document.querySelectorAll(".chart-box")) b.classList.add("loading");
    try {
      const r = await fetch(`${DATA_URL}?v=${Date.now()}`, { cache: "no-store" });
      if (!r.ok) throw new Error(r.status);
      data = await r.json();
      renderAll();
    } catch (e) {
      if (!data) {
        $("updated").textContent = "Kunde inte läsa data";
        $("hero-value").textContent = "–";
        for (const id of ["equity-box", "daily-box"]) $(id).replaceChildren(empty("Ingen data ännu", "dashboard.json saknas eller kunde inte läsas."));
      }
      console.error("Kunde inte ladda dashboard.json", e);
    } finally {
      for (const b of document.querySelectorAll(".chart-box")) b.classList.remove("loading");
    }
  }

  $("periods").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-p]");
    if (!b || b.dataset.p === period) return;
    period = b.dataset.p;
    try { localStorage.setItem("period", period); } catch (err) { /* ignore */ }
    renderPeriodDependent();
  });
  $("trades-more").addEventListener("click", () => { shown.trades += 25; renderTrades(); });
  $("news-more").addEventListener("click", () => { shown.news += 15; renderNews(); });
  $("closed-more").addEventListener("click", () => { shown.closed += 20; renderClosed(); });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", renderAll);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && data && Date.now() - lastLoad > REFRESH_MS) refresh(); });

  let lastLoad = 0;
  const refresh = () => { lastLoad = Date.now(); load().then(loadBacktest); };
  renderPeriodButtons();
  refresh();
  setInterval(refresh, REFRESH_MS);
  setInterval(() => { if (data) { renderHeader(); renderHealth(); } }, 60 * 1000);
})();
