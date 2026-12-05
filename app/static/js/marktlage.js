/* Portfolia – Marktlage: Mini-Charts (gekoppeltes Zoomen), Regenbogen-Trendkanal und Vergleichsansicht.
   CSP-konform (keine Inline-Skripte), echarts aus /static/vendor über PortfoliaCharts.ready(). */
(function () {
  "use strict";
  var PC = window.PortfoliaCharts;
  if (!PC) return;
  var U = PC.util;
  var charts = [];  // {inst, xmin, xmax} – gekoppelt nach Datum (0.124.1), nicht nach Prozent wie echarts.connect
  var syncing = false;
  var NF = function (dec) { return new Intl.NumberFormat("de-DE", { minimumFractionDigits: dec, maximumFractionDigits: dec }); };
  var narrow = function (el) { return el.clientWidth < 480; };

  function fmt(v, dec) {
    if (v === null || v === undefined || isNaN(v)) return "–";
    var s = NF(dec === undefined ? (Math.abs(v) >= 100 ? 0 : 2) : dec).format(v);
    return s.replace("-", "−");
  }
  function compact(v) {
    var a = Math.abs(v);
    if (a >= 1e12) return fmt(v / 1e12, 1) + " Bio.";
    if (a >= 1e9) return fmt(v / 1e9, 1) + " Mrd.";
    if (a >= 1e6) return fmt(v / 1e6, 1) + " Mio.";
    if (a >= 1e4) return fmt(v / 1e3, 0) + " Tsd.";
    return fmt(v, a >= 100 ? 0 : 2);
  }
  function colors(t) { return [t.s1, t.s2, t.s3, t.s4]; }
  function firstDate(series) {
    var m = Infinity;
    series.forEach(function (s) { var d = s.data && s.data.length ? Date.parse(s.data[0][0]) : Infinity; if (d < m) m = d; });
    return m;
  }
  // Sichtbaren Zeitraum eines Charts in Datumswerten (x-Achse ist auf den Datenbereich festgelegt → Prozent exakt).
  function visible(c) {
    var dz = (c.inst.getOption().dataZoom || [])[0] || {};
    if (dz.startValue !== undefined && dz.startValue !== null && dz.endValue !== undefined && dz.endValue !== null) {
      return [+dz.startValue, +dz.endValue];
    }
    var span = c.xmax - c.xmin;
    return [c.xmin + span * (dz.start || 0) / 100, c.xmin + span * (dz.end === undefined ? 100 : dz.end) / 100];
  }
  function applyRange(c, from, to) {
    var a = Math.max(from, c.xmin), b = Math.min(to, c.xmax);
    if (a >= b) { a = c.xmin; b = c.xmax; }  // Zeitraum liegt außerhalb dieser Reihe: ganz zeigen
    c.inst.dispatchAction({ type: "dataZoom", startValue: a, endValue: b });
  }
  function syncFrom(src) {
    if (syncing) return;
    var r = visible(src);
    syncing = true;
    try { charts.forEach(function (c) { if (c !== src && !c.inst.isDisposed()) applyRange(c, r[0], r[1]); }); }
    finally { syncing = false; }
  }
  function register(inst, xmin, xmax) {
    charts = charts.filter(function (c) { return !c.inst.isDisposed() && c.inst !== inst; });
    var entry = { inst: inst, xmin: xmin, xmax: xmax };
    charts.push(entry);
    inst.off("datazoom");
    inst.on("datazoom", function () { syncFrom(entry); });
  }
  // Zoomen und Verschieben direkt im Graphen (0.124.2): Mausrad bzw. zwei Finger zoomen, Ziehen bzw. waagerechtes Wischen
  // verschiebt den Zeitraum – keine Leiste unter dem Chart. Senkrechtes Wischen scrollt die Seite (CSS touch-action).
  function zoom() {
    return [{ type: "inside", filterMode: "none", zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false }];
  }
  function lastDate(series) {
    var m = 0;
    series.forEach(function (s) { var d = s.data && s.data.length ? Date.parse(s.data[s.data.length - 1][0]) : 0; if (d > m) m = d; });
    return m;
  }

  // -- Linien- und Flächenchart ------------------------------------------------------------------
  function ml(el, d) {
    var t = U.tok();
    var inst = U.getInstance(el);
    var cols = colors(t);
    var unit = d.unit || "";
    var series = (d.series || []).map(function (s, i) {
      var o = { name: s.name, type: "line", showSymbol: false, data: s.data, sampling: "lttb",
                lineStyle: { width: 2, type: s.dash ? "dashed" : "solid", color: cols[i % cols.length] },
                itemStyle: { color: cols[i % cols.length] } };
      if (d.kind === "area") o.areaStyle = { color: cols[i % cols.length], opacity: 0.25 };
      return o;
    });
    if (d.marks && d.marks.length && series.length) {
      series[0].markLine = { silent: true, symbol: "none", label: { show: false },
        lineStyle: { color: t.axis, type: "dotted", width: 1 }, data: d.marks.map(function (m) { return { yAxis: m }; }) };
    }
    if (!series.length || !series[0].data.length) return U.empty(el, "Keine Daten.");
    inst.setOption({
      animation: false,
      legend: series.length > 1 ? { top: 0, left: 0, itemWidth: 12, itemHeight: 8, textStyle: { color: t.ink2, fontSize: 11 } } : undefined,
      grid: { left: 8, right: 12, top: series.length > 1 ? 28 : 10, bottom: 8, containLabel: true },
      xAxis: Object.assign({ type: "time", min: firstDate(d.series), max: lastDate(d.series) }, U.axisCommon(t),
        { splitLine: { show: false } }),
      yAxis: Object.assign({ type: d.log ? "log" : "value", scale: true, min: d.min, max: d.max }, U.axisCommon(t),
        { axisLabel: { color: t.muted, fontSize: 11, formatter: function (v) { return compact(v); } } }),
      tooltip: Object.assign(U.tooltipBase(t), { trigger: "axis", triggerOn: narrow(el) ? "click" : "mousemove|click",
        valueFormatter: function (v) { return fmt(v) + unit; } }),
      dataZoom: zoom(),
      series: series,
    }, true);
    register(inst, firstDate(d.series), lastDate(d.series));
  }

  // -- Regenbogen (Trendkanal) -------------------------------------------------------------------
  // Logarithmische Darstellung über log10-Werte auf linearer Achse – so lassen sich die Bänder stapeln.
  var BAND = ["#1d3f8f", "#3d7fd9", "#4caf6a", "#e6c229", "#f08a24", "#d63b2f"];
  function rainbow(el, d) {
    var t = U.tok();
    var inst = U.getInstance(el);
    var L = function (v) { return Math.log10(v); };
    var b = d.bands;  // [-2σ, -1σ, Trend, +1σ, +2σ]
    if (!b || !b.length || !b[0].length) return U.empty(el, "Keine Daten.");
    var pad = 0.35;
    var base = b[0].map(function (p) { return [p[0], L(p[1]) - pad]; });
    var diff = function (hi, lo) { return b[hi].map(function (p, i) { return [p[0], L(p[1]) - L(b[lo][i][1])]; }); };
    var layers = [b[0].map(function (p) { return [p[0], pad]; }), diff(1, 0), diff(2, 1), diff(3, 2), diff(4, 3),
                  b[4].map(function (p) { return [p[0], pad]; })];
    var series = [{ name: "_basis", type: "line", stack: "k", data: base, showSymbol: false, lineStyle: { opacity: 0 },
                    silent: true, tooltip: { show: false } }];
    layers.forEach(function (data, i) {
      series.push({ name: d.labels[i], type: "line", stack: "k", data: data, showSymbol: false, silent: true,
                    itemStyle: { color: BAND[i] }, lineStyle: { opacity: 0 },
                    areaStyle: { color: BAND[i], opacity: t.mode === "dark" ? 0.45 : 0.55 } });
    });
    series.push({ name: "Kurs", type: "line", data: d.price.map(function (p) { return [p[0], L(p[1])]; }), showSymbol: false,
                  lineStyle: { width: 2, color: t.ink }, itemStyle: { color: t.ink }, z: 5 });
    inst.setOption({
      animation: false,
      legend: { top: 0, left: 0, itemWidth: 12, itemHeight: 8, textStyle: { color: t.ink2, fontSize: 10 },
                data: d.labels.concat(["Kurs"]) },
      grid: { left: 8, right: 12, top: narrow(el) ? 48 : 28, bottom: 8, containLabel: true },
      xAxis: Object.assign({ type: "time", min: Date.parse(d.price[0][0]), max: Date.parse(d.price[d.price.length - 1][0]) },
        U.axisCommon(t), { splitLine: { show: false } }),
      yAxis: Object.assign({ type: "value", interval: 1, min: function (v) { return Math.floor(v.min); },
                             max: function (v) { return Math.ceil(v.max); } }, U.axisCommon(t),
        { axisLabel: { color: t.muted, fontSize: 11, formatter: function (v) { return compact(Math.pow(10, v)); } } }),
      tooltip: Object.assign(U.tooltipBase(t), { trigger: "axis", triggerOn: narrow(el) ? "click" : "mousemove|click",
        formatter: function (ps) {
          var p = ps.filter(function (x) { return x.seriesName === "Kurs"; })[0];
          if (!p) return "";
          return U.fdate(p.value[0]) + "<br><b>" + compact(Math.pow(10, p.value[1])) + "</b>";
        } }),
      dataZoom: zoom(),
      series: series,
    }, true);
    register(inst, Date.parse(d.price[0][0]), Date.parse(d.price[d.price.length - 1][0]));
  }

  // -- Tacho (Angst & Gier) -----------------------------------------------------------------------
  var ZONE = ["#d63b2f", "#f08a24", "#b9a43a", "#7cb342", "#2e9d4f"];  // extreme Angst … extreme Gier
  function gauge(el, d) {
    var t = U.tok();
    var inst = U.getInstance(el);
    var stops = d.zones.map(function (z, i) { return [z[0] / 100, ZONE[i]]; });
    inst.setOption({
      animation: false,
      series: [{
        type: "gauge", min: 0, max: 100, startAngle: 200, endAngle: -20, radius: "100%", center: ["50%", "62%"],
        splitNumber: 4, axisLine: { lineStyle: { width: 14, color: stops } },
        pointer: { length: "62%", width: 5, itemStyle: { color: t.ink } },
        anchor: { show: true, size: 10, itemStyle: { color: t.ink } },
        axisTick: { show: false }, splitLine: { length: 6, distance: 2, lineStyle: { color: t.surface, width: 2 } },
        axisLabel: { distance: 16, color: t.muted, fontSize: 9 },
        title: { show: false },
        detail: { valueAnimation: false, offsetCenter: [0, "28%"], fontSize: 20, fontWeight: 700, color: t.ink,
                  formatter: function (v) { return Math.round(v); } },
        data: [{ value: d.value }],
      }],
    }, true);
  }

  PC.register("ml", ml);
  PC.register("mlrainbow", rainbow);
  PC.register("mlgauge", gauge);

  // -- Erst zeichnen, wenn sichtbar (viele Graphen auf einer Seite – flüssig auch auf dem Handy) ---------------------
  var io = ("IntersectionObserver" in window) ? new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (!e.isIntersecting) return;
      io.unobserve(e.target);
      start(e.target);
    });
  }, { rootMargin: "300px 0px" }) : null;
  function start(el) {
    if (el.dataset.chart) return;
    el.dataset.chart = el.dataset.mlChart;
    el._inited = true;  // charts.js initAll (nach htmx) soll ihn nicht ein zweites Mal laden
    PC.reload(el);
  }
  function watch(root) {
    (root || document).querySelectorAll("[data-ml-chart]").forEach(function (el) {
      if (el.dataset.chart || el._mlWatched) return;
      el._mlWatched = true;
      if (io) io.observe(el); else start(el);
    });
  }
  document.addEventListener("DOMContentLoaded", function () { watch(document); });
  document.addEventListener("htmx:afterSettle", function (e) { watch(e.target); });

  // -- Zeitraum-Schnellwahl (gilt für alle gekoppelten Charts) -------------------------------------
  function years(r) { return { "1J": 1, "3J": 3, "5J": 5, "10J": 10 }[r] || null; }
  document.addEventListener("click", function (e) {
    var btn = e.target.closest && e.target.closest("[data-ml-range]");
    if (!btn) return;
    var y = years(btn.dataset.mlRange);
    document.querySelectorAll("[data-ml-range]").forEach(function (b) { b.setAttribute("aria-pressed", b === btn ? "true" : "false"); });
    var end = Math.max.apply(null, charts.map(function (c) { return c.xmax; }).concat([0]));
    syncing = true;
    try {
      charts.forEach(function (c) {
        if (c.inst.isDisposed()) return;
        if (!y) { c.inst.dispatchAction({ type: "dataZoom", start: 0, end: 100 }); return; }
        applyRange(c, end - y * 365.25 * 864e5, end);
      });
    } finally { syncing = false; }
    if (compare.inst && !compare.inst.isDisposed()) {
      if (!y) compare.inst.dispatchAction({ type: "dataZoom", start: 0, end: 100 });
      else compare.inst.dispatchAction({ type: "dataZoom", startValue: compare.xmax - y * 365.25 * 864e5, endValue: compare.xmax });
    }
  });

  // -- Vergleichsansicht ---------------------------------------------------------------------------
  var compare = { inst: null, xmax: 0 };
  var WEEK = 7 * 864e5;
  function toMap(data) { var m = new Map(); data.forEach(function (p) { m.set(p[0], p[1]); }); return m; }
  function addDays(iso, days) { var d = new Date(iso + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + days); return d.toISOString().slice(0, 10); }
  function yoy(series) {  // wie calc.weekly_yoy / weekly_diff_yoy: Wert gegen Wert 52 Wochen früher
    var m = toMap(series.data);
    var out = [];
    series.data.forEach(function (p) {
      var prev = m.get(addDays(p[0], -364));
      if (prev === undefined) return;
      if (series.yoy === "pct" && prev > 0 && p[1] > 0) out.push([p[0], (p[1] / prev - 1) * 100]);
      else out.push([p[0], p[1] - prev]);
    });
    return out;
  }
  function shift(data, weeks) { return data.map(function (p) { return [addDays(p[0], weeks * 7), p[1]]; }); }
  function corr(a, b) {
    var mb = toMap(b), xs = [], ys = [];
    a.forEach(function (p) { var w = mb.get(p[0]); if (w !== undefined) { xs.push(p[1]); ys.push(w); } });
    var n = xs.length;
    if (n < 3) return { r: null, n: n };
    var mx = xs.reduce(function (s, v) { return s + v; }, 0) / n, my = ys.reduce(function (s, v) { return s + v; }, 0) / n;
    var sxy = 0, sxx = 0, syy = 0;
    for (var i = 0; i < n; i++) { var dx = xs[i] - mx, dy = ys[i] - my; sxy += dx * dy; sxx += dx * dx; syy += dy * dy; }
    return { r: sxx && syy ? sxy / Math.sqrt(sxx * syy) : null, n: n };
  }
  function corrWord(r) {
    if (r === null) return "nicht berechenbar";
    return r > 0.5 ? "läuft stark mit" : r >= 0.2 ? "läuft eher mit" : r >= -0.2 ? "eigenständig" : "läuft eher gegenläufig";
  }
  function weeksText(w) {
    if (!w) return "Reihe 2 nicht verschoben.";
    var months = Math.round(Math.abs(w) / 4.345);
    var span = months >= 1 ? (months + (months === 1 ? " Monat" : " Monate")) : (Math.abs(w) + (Math.abs(w) === 1 ? " Woche" : " Wochen"));
    return w > 0 ? "Reihe 2 um " + span + " nach vorn geschoben – prüft, ob sie Reihe 1 vorausläuft."
                 : "Reihe 2 um " + span + " zurück geschoben – prüft, ob sie Reihe 1 hinterherläuft.";
  }
  function initCompare(root) {
    var all = null, mode = "werte", w = 0, drag = null, pending = false, MAXW = 52;
    var selA = root.querySelector("#mlc-a"), selB = root.querySelector("#mlc-b");
    var out = root.querySelector("#mlc-shift-out");
    var logBox = root.querySelector("#mlc-log"), corrEl = root.querySelector("#mlc-corr");
    var el = root.querySelector("#mlc-chart"), best = document.getElementById("mlc-best");
    var cur = null;  // zuletzt gezeichnete Daten (für schnelles Nachzeichnen beim Ziehen)
    function byKey(k) { return all.filter(function (s) { return s.key === k; })[0]; }
    function normalize(data) {
      if (!data.length) return data;
      var base = data[0][1];
      return base ? data.map(function (p) { return [p[0], p[1] / base * 100]; }) : data;
    }
    function frame() {  // Reihe 2 mit Versatz w, Korrelation, Beschriftung
      var a = byKey(selA.value), b = byKey(selB.value);
      var ya = yoy(a), yb = shift(yoy(b), w);
      var c = corr(ya, yb);
      var da, db;
      if (mode === "yoy") { da = ya; db = yb; }
      else { da = a.data; db = shift(b.data, w); }
      if (mode === "100") { da = normalize(da); db = normalize(db); }
      out.textContent = (w > 0 ? "+" : "") + w + (Math.abs(w) === 1 ? " Woche" : " Wochen");
      root.querySelector("#mlc-shift-txt").textContent = weeksText(w);
      corrEl.innerHTML = "<b>Korrelation " + (c.r === null ? "–" : fmt(c.r, 2)) + "</b> – " + corrWord(c.r) +
        " <span class='hint'>(Vorjahresveränderung, " + c.n + " Wochen)</span>";
      return { a: a, b: b, da: da, db: db, name2: "2: " + b.label + (w ? " (" + (w > 0 ? "+" : "") + w + " Wo.)" : "") };
    }
    function visibleRange(inst) {
      try {
        var dz = inst.getOption().dataZoom[0], ax = inst.getModel().getComponent("xAxis", 0).axis.scale.getExtent();
        if (dz.startValue != null && dz.endValue != null) return [dz.startValue, dz.endValue];
        return [ax[0] + (ax[1] - ax[0]) * dz.start / 100, ax[0] + (ax[1] - ax[0]) * dz.end / 100];
      } catch (e) { return null; }
    }
    function draw() {
      if (!all) return;
      var f = frame();
      var t = U.tok();
      var logA = logBox.checked && f.a.price && mode !== "yoy", logB = logBox.checked && f.b.price && mode !== "yoy";
      var two = mode === "werte";
      PC.ready().then(function () {
        var inst = compare.inst && !compare.inst.isDisposed() ? compare.inst : U.getInstance(el);
        var keep = compare.inst === inst ? visibleRange(inst) : null;  // Zoom beim Umschalten behalten
        compare.inst = inst;
        compare.xmax = Math.max(lastDate([{ data: f.da }]), lastDate([{ data: f.db }]));
        var xmin = Math.max(f.da.length ? Date.parse(f.da[0][0]) : 0, f.db.length ? Date.parse(f.db[0][0]) : 0);
        var dz = zoom();
        dz[0].moveOnMouseMove = false;  // Ziehen verschiebt hier Reihe 2; Zoomen per Mausrad bzw. zwei Fingern
        if (keep) { dz[0].startValue = keep[0]; dz[0].endValue = keep[1]; }
        else { dz[0].startValue = Math.max(xmin, compare.xmax - 5 * 365.25 * 864e5); dz[0].endValue = compare.xmax; }  // Start: 5 Jahre
        inst.setOption({
          animation: false,
          legend: { top: 0, left: 0, textStyle: { color: t.ink2, fontSize: 11 } },
          grid: { left: 8, right: 8, top: 30, bottom: 8, containLabel: true },
          xAxis: Object.assign({ type: "time", min: xmin || null }, U.axisCommon(t), { splitLine: { show: false } }),
          yAxis: [Object.assign({ type: logA || (logB && !two) ? "log" : "value", scale: true }, U.axisCommon(t),
                    { axisLabel: { color: t.s1, fontSize: 11, formatter: compact } }),
                  Object.assign({ type: logB ? "log" : "value", scale: true, show: two }, U.axisCommon(t),
                    { splitLine: { show: false }, axisLabel: { color: t.s2, fontSize: 11, formatter: compact } })],
          tooltip: Object.assign(U.tooltipBase(t), { trigger: "axis", triggerOn: narrow(el) ? "click" : "mousemove|click",
            valueFormatter: function (v) { return fmt(v); } }),
          dataZoom: dz,
          series: [{ name: "1: " + f.a.label, type: "line", data: f.da, showSymbol: false, yAxisIndex: 0, lineStyle: { width: 2, color: t.s1 }, itemStyle: { color: t.s1 } },
                   { name: f.name2, type: "line", data: f.db, showSymbol: false,
                     yAxisIndex: two ? 1 : 0, lineStyle: { width: 3, color: t.s2 }, itemStyle: { color: t.s2 } }],
        }, true);
        cur = f;
        bindDrag(inst);
      });
    }
    function redrawShift() {  // beim Ziehen: nur Reihe 2 und Texte (Zoom und Achsen bleiben)
      pending = false;
      if (!compare.inst || compare.inst.isDisposed()) return;
      var f = frame();
      compare.inst.setOption({ series: [{}, { name: f.name2, data: f.db }] });
      cur = f;
    }
    function setShift(nw) {
      nw = Math.max(-MAXW, Math.min(MAXW, nw));
      if (nw === w) return;
      w = nw;
      if (!pending) { pending = true; requestAnimationFrame(redrawShift); }
    }
    function bindDrag(inst) {
      if (inst._mlDrag) return;
      inst._mlDrag = true;
      var zr = inst.getZr();
      var at = function (e) {  // Pixel → Datum (ms); bei reiner x-Achse liefert echarts eine Zahl
        var v = inst.convertFromPixel({ xAxisIndex: 0 }, e.offsetX);
        return Array.isArray(v) ? v[0] : +v;
      };
      zr.on("mousedown", function (e) {
        if (!inst.containPixel("grid", [e.offsetX, e.offsetY])) return;
        drag = { t0: at(e), w0: w };
        el.classList.add("dragging");
      });
      zr.on("mousemove", function (e) {
        if (!drag) return;
        var t = at(e);
        if (t == null || isNaN(t)) return;
        setShift(drag.w0 + Math.round((t - drag.t0) / WEEK));
      });
      var end = function () { if (drag) { drag = null; el.classList.remove("dragging"); } };
      zr.on("mouseup", end);
      zr.on("globalout", end);
    }
    root.querySelectorAll("[data-shift]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var v = btn.dataset.shift;
        setShift(v === "0" ? 0 : w + parseInt(v, 10));
      });
    });
    function loadBest() {
      best.innerHTML = "<p class='hint'>Wird berechnet …</p>";
      fetch("/marktlage/vergleich/versatz?a=" + encodeURIComponent(selA.value) + "&b=" + encodeURIComponent(selB.value),
            { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (res) {
        if (!res.total) { best.innerHTML = "<p class='hint'>Zu wenig gemeinsame Historie.</p>"; return; }
        var lag = res.total.lag, wk = Math.abs(lag) + " Wochen";
        var lead = lag > 0 ? "Reihe 2 läuft Reihe 1 um " + wk + " voraus." : lag < 0 ? "Reihe 1 läuft Reihe 2 um " + wk + " voraus." : "Kein Vorlauf.";
        var h = "<p><b>Bester Versatz über die gesamte Historie: " + (lag > 0 ? "+" : "") + lag + " Wochen</b> (Korrelation " +
          fmt(res.total.corr, 2) + ") – " + lead + " " + (res.stable === null ? "Für die Stabilitätsprüfung reicht die Historie nicht." :
          res.stable ? "<span class='badge good'>stabil</span> Die 3-Jahres-Fenster weichen höchstens ±2 Monate ab." :
          "<span class='badge warn'>schwankt stark</span> Der Zusammenhang ist unzuverlässig.") + "</p>";
        if (res.windows && res.windows.length) {
          h += "<div class='table-wrap'><table class='compact'><thead><tr><th>Fenster</th><th class='num'>bester Versatz</th><th class='num'>Korrelation</th></tr></thead><tbody>";
          res.windows.forEach(function (w) {
            h += "<tr><td>" + w.start.slice(0, 4) + "–" + w.end.slice(0, 4) + "</td><td class='num'>" + (w.lag > 0 ? "+" : "") + w.lag +
                 " Wo.</td><td class='num'>" + fmt(w.corr, 2) + "</td></tr>";
          });
          h += "</tbody></table></div>";
        }
        best.innerHTML = h;
      }).catch(function () { best.innerHTML = "<p class='hint'>Berechnung fehlgeschlagen.</p>"; });
    }
    root.querySelectorAll("[data-mode]").forEach(function (b) {
      b.addEventListener("click", function () {
        mode = b.dataset.mode;
        root.querySelectorAll("[data-mode]").forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
        draw();
      });
    });
    logBox.addEventListener("change", draw);
    [selA, selB].forEach(function (s) { s.addEventListener("change", function () { draw(); loadBest(); }); });
    fetch("/marktlage/vergleich/daten.json", { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (res) {
      all = res.series || [];
      draw();
      loadBest();
    }).catch(function () { corrEl.textContent = "Daten konnten nicht geladen werden."; });
  }
  document.addEventListener("DOMContentLoaded", function () {
    var root = document.getElementById("ml-compare");
    if (root) initCompare(root);
  });
})();
