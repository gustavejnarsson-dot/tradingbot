/* Tradingboten – dashboard. Reads data/dashboard.json (built by bot/export.py). */
(() => {
  "use strict";

  const DATA_URL = "data/dashboard.json";
  const REFRESH_MS = 5 * 60 * 1000;
  const TZ = "Europe/Stockholm";
  const PERIOD_KEYS = ["today", "week", "month", "total"];
  const PERIOD_TEXT = { today: "idag", week: "denna vecka", month: "denna månad", total: "totalt" };
  const SERIES_VARS = ["--s1", "--s2", "--s3", "--s4"];
  const REGION_VARS = { Norden: "--s1", Europa: "--s2", USA: "--s3", Valuta: "--s4", "Råvaror": "--s5" };

  let data = null;
  let period = "total";
  try { period = localStorage.getItem("period") || "total"; } catch (e) { /* ignore */ }
  if (!PERIOD_KEYS.includes(period)) period = "total";
  const charts = {};
  const shown = { trades: 25, news: 12 };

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
  const price = (v, cur) => (isNum(v) ? nfPrice.format(v) + NBSP + (cur || "") : "–");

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
    const names = ["Portfölj", ...data.benchmarks];
    const raw = [s.equity, ...data.benchmarks.map((b) => s.bench[b] || [])];
    const values = raw.map(rebase);
    const colors = names.map((_, i) => css(SERIES_VARS[i] || "--muted"));
    const surface = css("--surface");

    const datasets = names.map((n, i) => ({
      label: n, data: values[i], borderColor: colors[i], backgroundColor: colors[i],
      borderWidth: i === 0 ? 2.5 : 1.5, pointRadius: 0, pointHoverRadius: i === 0 ? 5 : 4,
      pointHoverBorderWidth: 2, pointHoverBorderColor: surface, pointHoverBackgroundColor: colors[i],
      tension: 0, borderJoinStyle: "round", borderCapStyle: "round", spanGaps: true, order: i === 0 ? 0 : 1,
      fill: i === 0 ? { target: "origin", above: hexA(colors[0], 0.10), below: hexA(colors[0], 0.10) } : false,
    }));

    legend.replaceChildren(...names.map((n, i) => {
      const last = values[i][values[i].length - 1];
      return h("li", { class: i === 0 ? "main" : "" },
        h("span", { class: "linekey", style: `background:${colors[i]}` }), n, h("b", { class: "" }, pct(last)));
    }));
    $("equity-sub").textContent = w.note || `Förändring i procent ${period === "total" ? "sedan start" : "sedan periodens start"}`;

    const opts = baseOptions();
    opts.scales.x.ticks.autoSkip = false;
    opts.scales.x.ticks.callback = (v, j) => (tickSet.has(j) ? labels[j] : null);
    opts.scales.y.ticks.callback = (v) => nfs0.format(v) === "0" ? "0 %" : new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 1, signDisplay: "exceptZero" }).format(v) + NBSP + "%";
    opts.scales.y.grid.color = (c) => (c.tick && c.tick.value === 0 ? css("--axis") : css("--grid"));
    opts.plugins.tooltip.callbacks = {
      title: (items) => fDayTime.format(toDate(s.t[idx[items[0].dataIndex]])),
      label: (c) => {
        const v = c.parsed.y;
        if (c.datasetIndex === 0) return ` ${pct(v)}  Portfölj (${kr(s.equity[idx[c.dataIndex]])})`;
        return ` ${pct(v)}  ${c.dataset.label}`;
      },
      labelColor: (c) => ({ borderColor: "transparent", backgroundColor: c.dataset.borderColor, borderWidth: 0 }),
    };
    putChart("equity", "equity-box", { type: "line", data: { labels, datasets }, options: opts, plugins: [crosshair] });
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
    opts.scales.y.ticks.callback = (v) => new Intl.NumberFormat("sv-SE", { maximumFractionDigits: 1, signDisplay: "exceptZero" }).format(v) + NBSP + "%";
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
      segBar("Per region", `${pctU(k.gross_pct)} brutto`, a.region.map((r, i) => ({ ...r, color: regionCol(r.name, i) }))),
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
    const rows = ps.map((p) => h("tr", null,
      h("td", { class: "c-inst" },
        h("div", { class: "inst-name" }, p.name, " ",
          p.type === "lev_etf" ? h("span", { class: "pill lev" }, "Hävstång") : null),
        h("div", { class: "inst-meta" },
          h("span", { class: "pill " + (p.side === "short" ? "short" : "long"), style: "margin-right:6px" }, sideLabel(p.side)),
          `${p.ticker} · ${nfq.format(Math.abs(p.qty))} st · ${when(p.entry_time)}` +
            (isNum(p.fee_sek) ? ` · avgift ${nf0.format(p.fee_sek)} kr` : "")),
        p.reason ? h("div", { class: "reason" }, p.reason) : null),
      h("td", { class: "c-px num r" }, h("div", null, price(p.last_price, p.currency)),
        h("div", { class: "inst-meta" }, "in ", price(p.entry_price, ""))),
      h("td", { class: "c-val num r" }, kr(p.value_sek)),
      h("td", { class: "c-w num r" }, h("div", { class: "weight" },
        h("span", null, pctU(p.weight_pct, 1)),
        h("span", { class: "bar", "aria-hidden": "true" }, h("i", { style: `width:${Math.min(100, (p.weight_pct || 0) / 30 * 100)}%` })))),
      h("td", { class: "c-pnl num r" }, h("div", { class: cls(p.pnl_sek), style: "font-weight:600" }, krS(p.pnl_sek)),
        h("div", { class: "pnl-sub " + cls(p.pnl_pct) }, pct(p.pnl_pct))),
    ));
    box.replaceChildren(h("div", { class: "table-wrap" }, h("table", { class: "pos" },
      h("thead", null, h("tr", null,
        h("th", null, "Innehav"), h("th", { class: "r" }, "Kurs"), h("th", { class: "r" }, "Värde"),
        h("th", { class: "r" }, "Vikt"), h("th", { class: "r" }, "Resultat"))),
      h("tbody", null, rows))));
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
    renderPeriodDependent();
    renderAllocation();
    renderPositions();
    renderTrades();
    renderNews();
    renderSignals();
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
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", renderAll);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && data && Date.now() - lastLoad > REFRESH_MS) refresh(); });

  let lastLoad = 0;
  const refresh = () => { lastLoad = Date.now(); load(); };
  renderPeriodButtons();
  refresh();
  setInterval(refresh, REFRESH_MS);
  setInterval(() => { if (data) renderHeader(); }, 60 * 1000);
})();
