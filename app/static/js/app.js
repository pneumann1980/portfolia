/* Portfolia – UI-Logik ohne Build-Schritt (HTMX + Vanilla JS, CSP-konform ohne Inline-Skripte). */
(function () {
  "use strict";

  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

  // --- Installation als App (Chrome/Firefox auf Android; nur über HTTPS bzw. localhost möglich) -------------
  if ("serviceWorker" in navigator && window.isSecureContext) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js", {scope: "/"}).catch(function () { /* ohne Worker weiter */ });
    });
  }

  // --- Vorschaubilder: nicht ladbare Bilder (z. B. YouTube, gesperrter Host) zeigen den Platzhalter statt eines
  // Fehlersymbols (0.122.3). „error“ steigt nicht auf – daher in der Capture-Phase am Dokument.
  var PLACEHOLDER = "/static/img/news-placeholder.svg";
  document.addEventListener("error", function (e) {
    var img = e.target;
    if (!img || img.tagName !== "IMG" || img.getAttribute("data-ph")) return;
    if (!img.closest(".vthumb") && !img.classList.contains("reader-img")) return;
    img.setAttribute("data-ph", "1");
    img.src = PLACEHOLDER;
  }, true);

  // --- HTMX: CSRF-Header an alle Anfragen ---------------------------------------------------
  document.addEventListener("htmx:configRequest", function (e) {
    e.detail.headers["X-CSRF-Token"] = csrf;
  });
  document.addEventListener("htmx:afterSettle", function (e) {
    if (window.PortfoliaCharts) window.PortfoliaCharts.initAll(e.target);
    applyDotColors(e.target);
  });
  document.addEventListener("htmx:responseError", function (e) {
    toast("Anfrage fehlgeschlagen (" + (e.detail.xhr ? e.detail.xhr.status : "?") + ")", "crit");
  });

  // --- Theme ------------------------------------------------------------------------------------
  function effectiveTheme() {
    var t = document.documentElement.getAttribute("data-theme");
    if (t === "light" || t === "dark") return t;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  window.PortfoliaTheme = { effective: effectiveTheme };

  function applyDotColors(root) {
    var mode = effectiveTheme();
    (root || document).querySelectorAll("[data-color-light]").forEach(function (el) {
      el.style.background = el.getAttribute(mode === "dark" ? "data-color-dark" : "data-color-light");
    });
  }

  function setTheme(t) {
    document.documentElement.setAttribute("data-theme", t);
    try { localStorage.setItem("portfolia-theme", t); } catch (e) { /* ignorieren */ }
    applyDotColors(document);
    document.dispatchEvent(new CustomEvent("portfolia:theme", { detail: { theme: t } }));
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-theme-toggle]");
    if (!b) return;
    setTheme(effectiveTheme() === "dark" ? "light" : "dark");
  });
  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
      applyDotColors(document);
      document.dispatchEvent(new CustomEvent("portfolia:theme", { detail: { theme: effectiveTheme() } }));
    });
  }

  // --- Kopieren (öffentliche Adressen) -------------------------------------------------------------------
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-copy]");
    if (!b) return;
    var text = b.getAttribute("data-copy") || "";
    var done = function () { toast("Adresse kopiert", "good"); };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text, done); });
    } else {
      fallbackCopy(text, done);
    }
  });
  function fallbackCopy(text, done) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); done(); } catch (err) { toast("Kopieren nicht möglich", "crit"); }
    document.body.removeChild(ta);
  }

  // --- Mehr-Menü (mobil) ------------------------------------------------------------------------------
  document.addEventListener("click", function (e) {
    var menu = document.getElementById("more-menu");
    var btn = e.target.closest("[data-more-toggle]");
    if (btn) {
      var open = !menu.classList.contains("open");
      menu.classList.toggle("open", open);
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      return;
    }
    if (menu && menu.classList.contains("open") && !e.target.closest("#more-menu")) menu.classList.remove("open");
  });

  // --- Detail-Panel (Desktop: Seitenpanel, Mobil: Vollbild-Sheet) ---------------------------------------
  var panel = document.getElementById("panel");
  var panelBody = document.getElementById("panel-body");
  var panelTitle = document.getElementById("panel-title");
  var panelFull = document.getElementById("panel-open-full");
  var panelOpen = false;

  function openPanel(url, title, fullHref) {
    if (!panel) { window.location.href = fullHref || url; return; }
    panelTitle.textContent = title || "Detail";
    panelFull.setAttribute("href", fullHref || url.replace("/panel/", "/"));
    panelBody.innerHTML = '<div class="row"><span class="spinner"></span> Lädt …</div>';
    document.body.classList.add("panel-open");
    panel.setAttribute("aria-hidden", "false");
    if (!panelOpen) {
      try { history.pushState({ panel: true }, "", "#detail"); } catch (e) { /* ignorieren */ }
    }
    panelOpen = true;
    htmx.ajax("GET", url, { target: "#panel-body", swap: "innerHTML" }).then(function () {
      panelBody.scrollTop = 0;
      var h = panel.querySelector(".panel-body h1");
      if (h) h.setAttribute("tabindex", "-1");
    });
  }
  function closePanel(fromHistory) {
    if (!panelOpen) return;
    panelOpen = false;
    document.body.classList.remove("panel-open");
    panel.setAttribute("aria-hidden", "true");
    if (window.PortfoliaCharts) window.PortfoliaCharts.disposeIn(panelBody);
    setTimeout(function () { if (!panelOpen) panelBody.innerHTML = ""; }, 250);
    if (!fromHistory && location.hash === "#detail") {
      try { history.back(); } catch (e) { /* ignorieren */ }
    }
  }
  window.PortfoliaPanel = { open: openPanel, close: closePanel };
  window.addEventListener("popstate", function () { if (panelOpen) closePanel(true); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closePanel(false); });
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-panel-close]")) { e.preventDefault(); closePanel(false); return; }
    var trg = e.target.closest("[data-panel]");
    if (!trg || e.target.closest("a[href]:not([data-panel])")) return;
    // 0.115: Knöpfe und Formulare in einer klickbaren Tabellenzeile behalten ihre eigene Wirkung
    if (trg.tagName === "TR" && e.target.closest("button, input, select, label, form")) return;
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button === 1) {
      var href = trg.getAttribute("href") || trg.getAttribute("data-href");
      if (href && trg.tagName !== "A") window.open(href, "_blank");
      return;
    }
    e.preventDefault();
    openPanel(trg.getAttribute("data-panel"), trg.getAttribute("data-title"),
      trg.getAttribute("href") || trg.getAttribute("data-href"));
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Enter") return;
    var trg = e.target.closest && e.target.closest("tr[data-panel]");
    if (trg) { e.preventDefault(); trg.click(); }
  });

  // --- Depotwert verbergen (Augen-Symbol auf der Übersicht; gilt je Gerät, gesetzt schon in theme.js) ----------
  function syncHideTotal() {
    var hidden = document.documentElement.classList.contains("hide-total");
    document.querySelectorAll("[data-hide-total]").forEach(function (b) {
      b.setAttribute("aria-pressed", hidden ? "true" : "false");
      var label = hidden ? "Beträge anzeigen" : "Beträge verbergen";
      b.setAttribute("aria-label", label);
      b.setAttribute("title", label);
    });
  }
  document.addEventListener("click", function (e) {
    if (!e.target.closest("[data-hide-total]")) return;
    var hidden = document.documentElement.classList.toggle("hide-total");
    try { localStorage.setItem("portfolia-hide-total", hidden ? "1" : "0"); } catch (err) { /* nur für diese Seite */ }
    syncHideTotal();
    document.dispatchEvent(new CustomEvent("portfolia:privacy"));  // Diagramme des Dashboards neu beschriften
  });
  document.body.addEventListener("htmx:afterSwap", syncHideTotal);
  syncHideTotal();

  // --- Startseite: News-Ansicht „KI-Auswertung“ / „Original“ (Auswahl bleibt im Browser erhalten) ---------
  (function () {
    var sw = document.querySelector("[data-news-switch]");
    if (!sw) return;
    var card = sw.closest("section");
    function apply(v) {
      card.classList.toggle("show-orig", v === "orig");
      sw.querySelectorAll("[data-news-view]").forEach(function (b) {
        b.setAttribute("aria-pressed", b.getAttribute("data-news-view") === v ? "true" : "false");
      });
    }
    var saved = null;
    try { saved = localStorage.getItem("portfolia-news-view"); } catch (e) { /* privat/gesperrt – ignorieren */ }
    apply(saved === "orig" ? "orig" : "ki");
    sw.addEventListener("click", function (e) {
      var b = e.target.closest("[data-news-view]");
      if (!b) return;
      var v = b.getAttribute("data-news-view");
      apply(v);
      try { localStorage.setItem("portfolia-news-view", v); } catch (err) { /* nur für diese Seite */ }
    });
  })();

  // --- Reiter: aktiven Reiter in horizontal scrollenden Leisten sichtbar machen ---------------------------
  document.querySelectorAll(".tabs a.active").forEach(function (a) {
    var bar = a.parentElement;
    if (bar && bar.scrollWidth > bar.clientWidth) bar.scrollLeft = a.offsetLeft - (bar.clientWidth - a.clientWidth) / 2;
  });

  // --- Formulare: automatisch absenden, Rückfrage vor dem Absenden ------------------------------------
  document.addEventListener("change", function (e) {
    var el = e.target.closest("[data-autosubmit]");
    if (el && el.form) el.form.submit();
  });
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute && e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { e.preventDefault(); return; }
    // Doppelklick-Schutz: Knopf nach dem Absenden sperren (der Server führt dieselbe Vorschau ohnehin nur einmal aus)
    var once = e.target.querySelector && e.target.querySelector("[data-once]");
    if (once) window.setTimeout(function () { once.disabled = true; once.textContent = "Wird übernommen …"; }, 0);
  });

  // --- Auswahlfelder, die sich gegenseitig ausschließen (data-peer = Kennung des anderen Feldes) -------------
  document.querySelectorAll("select[data-peer]").forEach(function (sel) {
    var peer = document.getElementById(sel.getAttribute("data-peer"));
    if (!peer) return;
    function sync() {
      Array.prototype.forEach.call(peer.options, function (o) {
        var same = !!o.value && o.value === sel.value;
        o.hidden = same;
        o.disabled = same;
        if (same && peer.value === o.value) peer.value = "";
      });
    }
    sel.addEventListener("change", sync);
    sync();
  });

  // --- Mehrfachauswahl: „alle“-Kästchen und Zähler (data-check-all / data-check-count = Feldname) -------
  function syncChecks(form, name) {
    var boxes = form.querySelectorAll('input[type="checkbox"][name="' + name + '"]');
    var n = 0;
    boxes.forEach(function (b) { if (b.checked) n++; });
    form.querySelectorAll('[data-check-count="' + name + '"]').forEach(function (el) { el.textContent = String(n); });
    var all = form.querySelector('[data-check-all="' + name + '"]');
    if (all) { all.checked = n > 0 && n === boxes.length; all.indeterminate = n > 0 && n < boxes.length; }
  }
  document.addEventListener("change", function (e) {
    var t = e.target;
    if (!t || !t.form || t.type !== "checkbox") return;
    var name = t.getAttribute("data-check-all");
    if (name) {
      t.form.querySelectorAll('input[type="checkbox"][name="' + name + '"]').forEach(function (b) { b.checked = t.checked; });
      syncChecks(t.form, name);
    } else if (t.name && t.form.querySelector('[data-check-all="' + t.name + '"]')) {
      syncChecks(t.form, t.name);
    }
  });
  document.querySelectorAll("[data-check-all]").forEach(function (el) {
    if (el.form) syncChecks(el.form, el.getAttribute("data-check-all"));
  });

  // --- Prüf-Stapel: Auswahl einzelner Zeilen (serverseitig gespeichert, gilt über Seiten hinweg) ----------
  document.addEventListener("change", function (e) {
    var t = e.target;
    if (!t || !t.matches || !t.matches("input[data-select-url]")) return;
    var body = new URLSearchParams();
    body.set("op", "toggle");
    body.set("idx", t.value);
    body.set("on", t.checked ? "1" : "0");
    fetch(t.getAttribute("data-select-url"), {
      method: "POST", credentials: "same-origin", body: body.toString(),
      headers: { "X-CSRF-Token": csrf, "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json" }
    }).then(function (r) {
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    }).then(function (d) {
      document.querySelectorAll(".sel-count").forEach(function (el) { el.textContent = String(d.selected); });
    }).catch(function () {
      t.checked = !t.checked;
      toast("Auswahl nicht gespeichert", "crit");
    });
  });

  // --- Segment-Schalter (Zeitraum, Darstellung, Allokation) -------------------------------------------
  function pressIn(group, btn) {
    group.querySelectorAll("button").forEach(function (b) { b.setAttribute("aria-pressed", b === btn ? "true" : "false"); });
  }
  document.addEventListener("click", function (e) {
    var btn = e.target.closest(".seg button");
    if (!btn) return;
    var group = btn.parentElement;
    var target;
    if (group.hasAttribute("data-range-group")) {
      target = document.getElementById(group.getAttribute("data-range-group"));
      if (target) { target.dataset.range = btn.dataset.range; pressIn(group, btn); window.PortfoliaCharts.reload(target); }
    } else if (group.hasAttribute("data-kind-group")) {
      target = document.getElementById(group.getAttribute("data-kind-group"));
      if (target) { target.dataset.kind = btn.dataset.kind; pressIn(group, btn); window.PortfoliaCharts.reload(target); }
    } else if (group.hasAttribute("data-alloc-toggle")) {
      target = document.getElementById("alloc-chart");
      setAllocMode(target, btn.dataset.mode);
      pressIn(group, btn);
      store("portfolia.alloc", btn.dataset.mode);
      window.PortfoliaCharts.reload(target);
    } else if (group.hasAttribute("data-tm-color")) {
      target = document.getElementById("alloc-chart");
      target.dataset.color = btn.dataset.color;
      pressIn(group, btn);
      store("portfolia.tmcolor", btn.dataset.color);
      window.PortfoliaCharts.reload(target);
    } else if (group.hasAttribute("data-tm-split")) {
      target = document.getElementById("alloc-chart");
      target.dataset.split = btn.dataset.split;
      target.dataset.expand = "";
      pressIn(group, btn);
      store("portfolia.tmsplit", btn.dataset.split ? "1" : "0");
      window.PortfoliaCharts.reload(target);
    } else if (group.hasAttribute("data-movers-toggle")) {
      setMovers(btn.dataset.unit);
      store("portfolia.movers", btn.dataset.unit);
    } else if (group.hasAttribute("data-alloc-level")) {
      target = document.getElementById("alloc-chart");
      target.dataset.level = btn.dataset.level;
      target.dataset.expand = "";
      pressIn(group, btn);
      window.PortfoliaCharts.reload(target);
    }
  });

  // Allokation: Sunburst | Donut | Treemap (Treemap: eigene Daten, Farbe Heute bzw. G/V gesamt)
  function setAllocMode(target, mode) {
    if (!target) return;
    var tm = mode === "treemap";
    target.dataset.mode = mode;
    target.dataset.expand = "";
    target.dataset.chart = tm ? "treemap" : "allocation";
    target.dataset.src = tm ? "/api/treemap" : "/api/allocation";
    var lv = document.querySelector("[data-alloc-level]");
    if (lv) lv.style.display = mode === "donut" ? "" : "none";
    var tc = document.querySelector("[data-tm-controls]");
    if (tc) tc.style.display = tm ? "" : "none";
    if (!tm) target.style.height = "";  // getrennte Treemap setzt eine eigene Höhe
  }
  // Top-Bewegungen: Prozent | Euro (Auswahl bleibt im Browser gespeichert)
  function setMovers(unit) {
    document.querySelectorAll("[data-movers]").forEach(function (el) { el.hidden = el.getAttribute("data-movers") !== unit; });
    document.querySelectorAll("[data-movers-toggle] button").forEach(function (b) {
      b.setAttribute("aria-pressed", b.dataset.unit === unit ? "true" : "false");
    });
  }
  function store(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* privat/gesperrt – ignorieren */ } }
  function stored(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function restoreChoices() {
    var unit = stored("portfolia.movers");
    if (unit === "eur" || unit === "pct") setMovers(unit);
    var alloc = document.getElementById("alloc-chart");
    var mode = stored("portfolia.alloc");
    if (alloc && (mode === "treemap" || mode === "donut" || mode === "sunburst")) {
      setAllocMode(alloc, mode);
      document.querySelectorAll("[data-alloc-toggle] button").forEach(function (b) {
        b.setAttribute("aria-pressed", b.dataset.mode === mode ? "true" : "false");
      });
      var color = stored("portfolia.tmcolor");
      if (color === "day" || color === "total") {
        alloc.dataset.color = color;
        document.querySelectorAll("[data-tm-color] button").forEach(function (b) {
          b.setAttribute("aria-pressed", b.dataset.color === color ? "true" : "false");
        });
      }
      if (stored("portfolia.tmsplit") === "1") {
        alloc.dataset.split = "1";
        document.querySelectorAll("[data-tm-split] button").forEach(function (b) {
          b.setAttribute("aria-pressed", b.dataset.split ? "true" : "false");
        });
      }
    }
  }
  restoreChoices();  // vor dem ersten Laden der Diagramme (charts.js initialisiert bei DOMContentLoaded)

  // --- Hinweise ---------------------------------------------------------------------------------------
  function toast(text, level) {
    var d = document.createElement("div");
    d.className = "alert " + (level || "");
    d.setAttribute("role", "status");
    d.style.cssText = "position:fixed;left:50%;transform:translateX(-50%);bottom:76px;z-index:90;box-shadow:var(--shadow);max-width:92vw";
    d.textContent = text;
    document.body.appendChild(d);
    setTimeout(function () { d.remove(); }, 5000);
  }
  window.PortfoliaToast = toast;

  // --- Aktualisierung erkennen (neue Kurse/Importe) --------------------------------------------------
  var lastStatus = null;
  function pollStatus() {
    if (document.hidden) return;
    fetch("/api/status", { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (s) {
      if (!s) return;
      var key = s.price_version + ":" + s.data_version + ":" + s.history_version;
      if (lastStatus !== null && key !== lastStatus && !panelOpen) {
        var page = document.body.getAttribute("data-page");
        if (page === "dashboard" || page === "positions") {
          document.querySelectorAll("[data-chart]").forEach(function (el) { window.PortfoliaCharts.reload(el, true); });
          htmx.ajax("GET", location.pathname + location.search, { target: "#content", select: "#content", swap: "outerHTML" });
        }
      }
      lastStatus = key;
    }).catch(function () { /* offline – ignorieren */ });
  }
  setInterval(pollStatus, 60000);

  // --- Konto/Asset wählen: Eingabefeld mit sichtbarer, filterbarer Liste (ohne JS bleibt das Textfeld) -------------
  function initCombos(root) {
    (root || document).querySelectorAll("input[data-combo]").forEach(function (input) {
      if (input.dataset.comboReady) return;
      var dl = document.getElementById(input.getAttribute("list") || "");
      if (!dl) return;
      input.dataset.comboReady = "1";
      input.removeAttribute("list"); // sonst öffnet der Browser zusätzlich seine eigene, schwer auffindbare Liste
      var kind = input.dataset.combo, canCreate = input.dataset["new"] === "1";
      var options = Array.prototype.map.call(dl.options, function (o) {
        return { v: o.value, t: (o.textContent || "").trim() };
      });
      var wrap = document.createElement("div");
      wrap.className = "combo";
      input.parentNode.insertBefore(wrap, input);
      wrap.appendChild(input);
      var btn = document.createElement("button");
      btn.type = "button"; btn.className = "combo-btn"; btn.textContent = "\u25BE";
      btn.setAttribute("aria-label", kind === "asset" ? "Assets anzeigen" : "Konten anzeigen");
      wrap.appendChild(btn);
      var list = document.createElement("ul");
      list.className = "combo-list"; list.setAttribute("role", "listbox"); list.hidden = true;
      wrap.appendChild(list);
      input.setAttribute("autocomplete", "off");
      input.setAttribute("role", "combobox"); input.setAttribute("aria-expanded", "false");
      var active = -1;

      function close() { list.hidden = true; input.setAttribute("aria-expanded", "false"); active = -1; }
      function pick(v) { input.value = v; close(); input.dispatchEvent(new Event("change", { bubbles: true })); }
      function newAsset() {
        var p = new URLSearchParams();
        new FormData(input.form).forEach(function (v, k) {
          if (k !== "csrf_token" && typeof v === "string" && v) p.append(k, v);
        });
        p.set("pickfor", input.name);
        location.href = "/journal/asset?next=" + encodeURIComponent("/journal/new?" + p.toString());
      }
      function item(html, cls, fn) {
        var li = document.createElement("li");
        li.className = cls; li.setAttribute("role", "option"); li.tabIndex = -1; li.innerHTML = html;
        if (fn) li.addEventListener("click", function (e) { e.preventDefault(); fn(e); });
        list.appendChild(li);
        return li;
      }
      function esc(t) { return String(t).replace(/[&<>"]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]; }); }
      function render(filter) {
        var q = (filter || "").trim().toLowerCase(), cur = input.value.trim().toLowerCase(), selected = null;
        list.innerHTML = "";
        options.filter(function (o) { return !q || o.v.toLowerCase().indexOf(q) >= 0 || o.t.toLowerCase().indexOf(q) >= 0; })
          .slice(0, 120).forEach(function (o) {
            var li = item("<b>" + esc(o.v) + "</b>" + (o.t && o.t !== o.v ? " <span class=\"hint\">" + esc(o.t) + "</span>" : ""),
                          "combo-item" + (o.v.toLowerCase() === cur ? " sel" : ""), function () { pick(o.v); });
            if (o.v.toLowerCase() === cur) selected = li;
          });
        if (kind === "asset") {
          if (canCreate) item("\uFF0B Neues Asset anlegen \u2026", "combo-item combo-new", newAsset);
          else item("Fehlt das Asset? Unten \u201ENeues Asset anlegen\u201C verwenden.", "combo-hint");
        } else if (input.value.trim() && !options.some(function (o) { return o.v.toLowerCase() === cur; })) {
          item("\uFF0B \u201E" + esc(input.value.trim()) + "\u201C als neues Konto verwenden", "combo-item combo-new", close);
        } else if (!list.children.length) {
          item("Kein Konto vorhanden \u2013 den Namen einfach eintippen.", "combo-hint");
        }
        list.hidden = false; input.setAttribute("aria-expanded", "true"); active = -1;
        if (selected) list.scrollTop = Math.max(0, selected.offsetTop - 40);
      }
      // Das Feld liegt in einem <label>: Klicks in die Liste dürfen nicht als Klick ins Feld weitergereicht werden
      list.addEventListener("click", function (e) { e.preventDefault(); });
      input.addEventListener("focus", function () { render(""); });
      input.addEventListener("click", function () { if (list.hidden) render(""); });
      input.addEventListener("input", function () { render(input.value); });
      btn.addEventListener("click", function () { if (list.hidden) { input.focus(); render(""); } else close(); });
      input.addEventListener("keydown", function (e) {
        var items = Array.prototype.slice.call(list.querySelectorAll(".combo-item"));
        if (e.key === "Escape") { close(); return; }
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          if (list.hidden) render(input.value);
          items = Array.prototype.slice.call(list.querySelectorAll(".combo-item"));
          if (!items.length) return;
          active = (active + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
          items.forEach(function (li, i) { li.classList.toggle("act", i === active); });
          items[active].scrollIntoView({ block: "nearest" });
          e.preventDefault();
        } else if (e.key === "Enter" && !list.hidden && active >= 0 && items[active]) {
          e.preventDefault(); items[active].click();
        }
      });
      document.addEventListener("pointerdown", function (e) { if (!wrap.contains(e.target)) close(); });
    });
  }
  document.addEventListener("DOMContentLoaded", function () { initCombos(document); });
  document.addEventListener("htmx:afterSettle", function (e) { initCombos(e.target); });
  document.addEventListener("DOMContentLoaded", function () {
    applyDotColors(document);
    pollStatus();
  });
})();

/* Warte-Balken: Seiten der Datenqualität rechnen teils mehrere Sekunden – dann zeigt ein Balken, dass es weitergeht. */
(function () {
  var bar = null;
  function show(msg) {
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "wait-bar";
      bar.setAttribute("role", "status");
      bar.setAttribute("aria-live", "polite");
      bar.innerHTML = '<div class="progress indeterminate" role="progressbar" aria-label="Wird berechnet"><div></div></div><span></span>';
      document.body.appendChild(bar);
    }
    bar.querySelector("span").textContent = msg || "Wird berechnet …";
    bar.hidden = false;
  }
  function hide() { if (bar) bar.hidden = true; }
  var SCOPE = /^\/(quality|journal\/pruefung)/;
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || a.target === "_blank" || a.hasAttribute("download") || a.hasAttribute("hx-get")) return;
    var h = a.getAttribute("href") || "";
    if (!SCOPE.test(h)) return;
    if (h.indexOf("#") > -1 && h.split("#")[0] === location.pathname + location.search) return;  // nur Anker
    show("Wird berechnet …");
  });
  document.addEventListener("submit", function (e) {
    var f = e.target;
    if (!f.matches || f.hasAttribute("hx-post")) return;
    var act = f.getAttribute("action") || "";
    if ((f.method || "").toLowerCase() === "post" && (SCOPE.test(act) || f.hasAttribute("data-wait"))) {
      show(act.indexOf("/quality/pruefen") === 0 ? "Prüflauf wird gestartet …" : "Wird ausgeführt …");
    }
  });
  window.addEventListener("pageshow", hide);
})();

/* Anker innerhalb eingeklappter Bereiche (details): Bereich beim Ansteuern öffnen */
(function () {
  function openTarget() {
    var id = decodeURIComponent((location.hash || "").slice(1));
    var el = id ? document.getElementById(id) : null;
    while (el) {
      if (el.tagName === "DETAILS") el.open = true;
      el = el.parentElement;
    }
  }
  window.addEventListener("hashchange", openTarget);
  document.addEventListener("DOMContentLoaded", openTarget);
})();

/* Neustart nach „Sicherung wiederherstellen“: warten, bis Portfolia weg und wieder da ist, dann weiterleiten */
(function () {
  var el = document.querySelector("[data-restart-wait]");
  if (!el) return;
  var target = el.getAttribute("data-restart-wait"), down = false, tries = 0;
  function poll() {
    tries += 1;
    if (tries > 150) { location.href = target; return; }
    fetch("/healthz", {cache: "no-store"}).then(function (r) {
      if (r.ok && down) { location.href = target; return; }
      if (!r.ok) down = true;
      setTimeout(poll, 2000);
    }).catch(function () { down = true; setTimeout(poll, 2000); });
  }
  setTimeout(poll, 2500);
})();

/* „Buchungen prüfen“: Eingaben gelten nur für die gewählte Antwort – die Felder der anderen Antworten werden
   abgeblendet und beim Absenden nicht mitgeschickt (der Server liest ohnehin nur den Namensraum der gewählten
   Antwort). Erst beim Absenden deaktivieren: deaktivierte Felder ließen sich sonst nicht anklicken. */
(function () {
  document.querySelectorAll("form.guide-form").forEach(function (form) {
    function boxes(fn) {
      var pick = form.querySelector('input[name="a"]:checked');
      form.querySelectorAll(".guide-params[data-answer]").forEach(function (box) {
        fn(box, !pick || box.getAttribute("data-answer") !== pick.value);
      });
    }
    function mark() { boxes(function (box, off) { box.classList.toggle("is-off", off); }); }
    function fields(box, off) { box.querySelectorAll("input, select, textarea").forEach(function (el) { el.disabled = off; }); }
    form.addEventListener("change", function (e) { if (e.target && e.target.name === "a") mark(); });
    form.addEventListener("submit", function () { boxes(fields); });
    window.addEventListener("pageshow", function () { boxes(function (box) { fields(box, false); }); mark(); });
    mark();
  });
})();

/* Position halten (0.112): Seiten mit ``data-keep-scroll`` laden nach einem Formular-Knopf (POST → Weiterleitung
   auf dieselbe Seite) nicht mehr ganz oben. Gemerkt werden das nächstgelegene Element mit ID samt Abstand zum
   Fensterrand (robuster als die reine Scrollhöhe, falls oben Inhalt hinzukommt) und die geöffneten Klappbereiche.
   Die Erfolgs-/Fehlermeldung (``data-flash``) erscheint zusätzlich unten als Hinweis, damit sie sichtbar bleibt. */
(function () {
  var KEY = "pf-keep-scroll";
  function active() { return !!document.querySelector("[data-keep-scroll]"); }
  document.addEventListener("submit", function (e) {
    var f = e.target;
    if (!active() || !(f instanceof HTMLFormElement) || f.hasAttribute("hx-post") || f.hasAttribute("hx-get")) return;
    if ((f.getAttribute("method") || "get").toLowerCase() !== "post" || f.closest("[data-keep-scroll='0']")) return;
    var anchor = f.closest("[id]");
    var open = [];
    document.querySelectorAll("details[open][id]").forEach(function (d) { open.push(d.id); });
    try {
      sessionStorage.setItem(KEY, JSON.stringify({
        p: location.pathname, y: window.scrollY, t: Date.now(), open: open,
        a: anchor ? anchor.id : "", off: anchor ? anchor.getBoundingClientRect().top : 0}));
    } catch (_) { /* privater Modus: ohne Merken weiter */ }
  }, true);

  var s = null;
  try { s = JSON.parse(sessionStorage.getItem(KEY) || "null"); sessionStorage.removeItem(KEY); } catch (_) { s = null; }
  if (!s || s.p !== location.pathname || Date.now() - s.t > 60000 || location.hash) return;
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  function restore() {
    (s.open || []).forEach(function (id) { var d = document.getElementById(id); if (d && d.tagName === "DETAILS") d.open = true; });
    var el = s.a ? document.getElementById(s.a) : null;
    if (el) window.scrollTo(0, window.scrollY + el.getBoundingClientRect().top - s.off);
    else window.scrollTo(0, s.y);
  }
  function toast() {
    var src = document.querySelector("[data-flash]");
    if (!src || src.getBoundingClientRect().bottom > 0) return;  // Meldung ohnehin sichtbar
    var t = src.cloneNode(true);
    t.removeAttribute("data-flash");
    t.classList.add("flash-toast");
    t.setAttribute("role", "status");
    t.addEventListener("click", function () { t.remove(); });
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 7000);
  }
  // Später gezeichnete Teile (Diagramme, HTMX) verschieben den Inhalt: nachführen, solange sich die Höhe ändert –
  // höchstens 6 s und nur, bis der Nutzer selbst scrollt oder tippt.
  var until = Date.now() + 6000, moved = false;
  ["wheel", "touchstart", "keydown", "mousedown"].forEach(function (ev) {
    window.addEventListener(ev, function () { moved = true; }, { passive: true, once: true });
  });
  function follow() { if (!moved && Date.now() < until) restore(); }
  document.addEventListener("DOMContentLoaded", function () {
    restore();
    toast();
    if ("ResizeObserver" in window) {
      var ro = new ResizeObserver(follow);
      ro.observe(document.body);
      setTimeout(function () { ro.disconnect(); }, 6100);
    }
  });
  window.addEventListener("load", follow);
  document.addEventListener("htmx:afterSettle", follow);
})();

/* Discovery-Einstellungen (0.113): Ändert man unter „Erweitert“ einen Wert, wird das zugehörige Profil sofort als
   „Benutzerdefiniert“ markiert – der Server übernimmt dann genau diese Werte (nichts wird überschrieben). */
(function () {
  document.querySelectorAll("form[data-disc-settings]").forEach(function (form) {
    form.addEventListener("change", function (e) {
      var grp = e.target && e.target.getAttribute && e.target.getAttribute("data-group");
      if (!grp) return;
      var lab = form.querySelector('[data-choice="' + grp + '-custom"]');
      if (!lab) return;
      lab.hidden = false;
      var r = lab.querySelector("input[type=radio]");
      if (r) r.checked = true;
    });
  });
})();

/* KI & Modelle (0.113): Felder nur für den gewählten Anbieter bzw. die gewählte Modellstrategie anzeigen. Verborgene
   Felder werden deaktiviert und damit nicht gesendet – ihre gespeicherten Werte bleiben unverändert (Anbieter- oder
   Strategiewechsel löscht nichts). */
(function () {
  document.querySelectorAll("form[data-ai-form]").forEach(function (form) {
    var prov = form.querySelector("[data-ai-provider]");
    function strategy() {
      var r = form.querySelector("input[data-ai-strategy]:checked");
      return r ? r.value : "";
    }
    function show(el, on) {
      el.hidden = !on;
      el.querySelectorAll("input, select, textarea, button").forEach(function (x) {
        if (x.dataset.aiKeep === undefined) x.dataset.aiKeep = x.disabled ? "1" : "0";
        x.disabled = !on || x.dataset.aiKeep === "1";
      });
    }
    function update() {
      var p = prov ? prov.value : "";
      var st = strategy();
      form.querySelectorAll("[data-only-provider]").forEach(function (el) {
        show(el, el.getAttribute("data-only-provider") === p);
      });
      // Strategie-Blöcke nur innerhalb des sichtbaren Gemini-Teils freigeben
      form.querySelectorAll("[data-only-strategy]").forEach(function (el) {
        var inProv = !el.closest("[data-only-provider]") || !el.closest("[data-only-provider]").hidden;
        show(el, inProv && (" " + el.getAttribute("data-only-strategy") + " ").indexOf(" " + st + " ") >= 0);
      });
      // Übersicht zeigt den gespeicherten Stand: bei geändertem Anbieter ausblenden und darauf hinweisen
      var changed = false, stChanged = false;
      form.querySelectorAll("[data-saved-provider]").forEach(function (el) {
        var same = el.getAttribute("data-saved-provider") === p;
        changed = changed || !same;
        el.hidden = !same;
        var ss = el.getAttribute("data-saved-strategy");
        if (ss && same && p === "gemini" && st && ss !== st) stChanged = true;
      });
      form.querySelectorAll("[data-unsaved-provider]").forEach(function (el) { el.hidden = !changed; });
      form.querySelectorAll("[data-unsaved-strategy]").forEach(function (el) { el.hidden = !stChanged; });
    }
    form.addEventListener("change", function (e) {
      if (e.target === prov || (e.target && e.target.hasAttribute && e.target.hasAttribute("data-ai-strategy"))) update();
    });
    update();
  });
})();

/* Titel hinzufügen mit Vorschlägen (0.115): Name oder Symbol tippen → Trefferliste (Portfolio, CoinGecko-Katalog,
   Yahoo-Suche). Auswahl füllt Art und Kennung und sendet das Formular ab. Ohne JavaScript bleibt die Eingabe von Hand. */
(function () {
  document.querySelectorAll("form[data-suggest-form]").forEach(function (form) {
    var input = form.querySelector("[data-suggest-input]");
    var kind = form.querySelector("[data-suggest-kind]");
    var list = form.querySelector(".suggest-list");
    var note = (form.parentNode || document).querySelector("[data-suggest-note]");
    if (!input || !kind || !list) return;
    var labelField = form.querySelector("[data-suggest-label]");
    var timer = null, seq = 0, items = [], active = -1;

    function close() { list.hidden = true; input.setAttribute("aria-expanded", "false"); active = -1; }
    function mark() {
      Array.prototype.forEach.call(list.children, function (li, i) { li.setAttribute("aria-selected", i === active ? "true" : "false"); });
      if (active >= 0 && list.children[active]) list.children[active].scrollIntoView({ block: "nearest" });
    }
    function choose(it) {
      kind.value = it.kind;
      if (labelField) labelField.value = it.label || "";
      input.value = it.value;
      close();
      if (form.requestSubmit) form.requestSubmit(); else form.submit();
    }
    function render(data) {
      items = data.items || [];
      list.textContent = "";
      items.forEach(function (it, i) {
        var li = document.createElement("li");
        li.setAttribute("role", "option");
        li.id = "wl-suggest-" + i;
        var a = document.createElement("span"); a.className = "suggest-main";
        var b = document.createElement("b"); b.textContent = it.label;
        var s = document.createElement("span"); s.className = "badge"; s.textContent = it.symbol;
        a.appendChild(b); a.appendChild(document.createTextNode(" ")); a.appendChild(s);
        var sub = document.createElement("small"); sub.className = "hint"; sub.textContent = it.sub || "";
        li.appendChild(a); li.appendChild(sub);
        li.addEventListener("mousedown", function (e) { e.preventDefault(); choose(it); });
        list.appendChild(li);
      });
      if (!items.length) {
        var li = document.createElement("li"); li.className = "hint suggest-empty";
        li.textContent = "Keine Vorschläge – genaues Symbol eingeben und „Hinzufügen“ wählen.";
        list.appendChild(li);
      }
      if (note && data.note) note.textContent = data.note;
      list.hidden = false; input.setAttribute("aria-expanded", "true"); active = -1;
    }
    input.addEventListener("input", function () {
      kind.value = "auto";  // von Hand geändert: Art wieder automatisch bestimmen
      if (labelField) labelField.value = "";
      var q = input.value.trim();
      clearTimeout(timer);
      if (q.length < 2) { close(); return; }
      timer = setTimeout(function () {
        var mine = ++seq;
        fetch(input.getAttribute("data-suggest-src") + "?q=" + encodeURIComponent(q), { headers: { "Accept": "application/json" } })
          .then(function (r) { return r.ok ? r.json() : { items: [] }; })
          .then(function (d) { if (mine === seq) render(d); })
          .catch(function () { if (mine === seq) close(); });
      }, 250);
    });
    input.addEventListener("keydown", function (e) {
      if (list.hidden) return;
      if (e.key === "ArrowDown") { e.preventDefault(); active = Math.min(items.length - 1, active + 1); mark(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); active = Math.max(-1, active - 1); mark(); }
      else if (e.key === "Enter" && active >= 0) { e.preventDefault(); choose(items[active]); }
      else if (e.key === "Escape") { close(); }
    });
    input.addEventListener("blur", function () { setTimeout(close, 150); });
  });
})();

// 0.125: Entwicklungsszenario – Rechenart, Jahre, Sparrate und Renditen ändern die Abfrage des Diagramms
(function () {
  "use strict";
  var form = document.querySelector("[data-scenario]");
  if (!form) return;
  var chart = form.parentNode.querySelector('[data-chart="scenario"]');
  var mode = "fixed", timer = null;
  function apply() {
    var p = new URLSearchParams({ mode: mode, years: form.years.value, monthly: String(Math.max(0, parseFloat(form.monthly.value) || 0)),
      r1: form.r1.value || "3", r2: form.r2.value || "6", r3: form.r3.value || "9" });
    form.querySelector("[data-sc-fixed]").hidden = mode !== "fixed";
    chart.dataset.src = "/api/performance/scenario?" + p.toString();
    if (window.PortfoliaCharts) window.PortfoliaCharts.reload(chart, true);
  }
  form.addEventListener("submit", function (e) { e.preventDefault(); apply(); });
  form.addEventListener("click", function (e) {
    var b = e.target.closest("[data-sc-mode]");
    if (!b) return;
    mode = b.getAttribute("data-sc-mode");
    form.querySelectorAll("[data-sc-mode]").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
    apply();
  });
  form.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(apply, 350); });
})();
