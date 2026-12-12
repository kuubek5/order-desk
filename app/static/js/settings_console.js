/* Settings «Консоль» — client behaviour for /settings only.
 *
 * Loaded solely on the settings page (see settings.html). The rail sub-nav is
 * shared with materials/recognition/account, but those pages don't load this
 * file — their sub-nav links just navigate. Here we intercept the same-page
 * ones and switch sections without a reload.
 *
 *  - section switching (rail sub-nav + #hash + palette)
 *  - Ctrl+K command palette built from the rail sub-nav (respects role gates)
 *  - Стан системи self-check → POST /settings/selfcheck (real backend)
 */
(function () {
  "use strict";

  var main = document.querySelector("[data-scon]");
  if (!main) return;

  var sections = Array.prototype.slice.call(main.querySelectorAll(".scon-sec"));
  var railItems = Array.prototype.slice.call(document.querySelectorAll(".rail-sset"));

  function sectionKeys() {
    return sections.map(function (s) { return s.dataset.sec; });
  }

  // ── вкладки всередині розділу ────────────────────────────
  // Частина розділів злилась у вкладки («Копії таблиці» всередині Google
  // Таблиці, «Скачування вкладень» усередині Пошти). Меню й Ctrl+K і далі
  // знають їх окремими ключами, тому тут карта «ключ вкладки → її розділ»:
  // адреса /settings#sheet-backup відкриває Google Таблицю на другій вкладці.
  var tabHost = {};
  sections.forEach(function (sec) {
    Array.prototype.forEach.call(sec.querySelectorAll("[data-tab]"), function (pane) {
      tabHost[pane.dataset.tab] = sec.dataset.sec;
    });
  });

  function showTab(sec, tabKey) {
    var panes = Array.prototype.slice.call(sec.querySelectorAll("[data-tab]"));
    if (!panes.length) return;
    if (!tabKey || !panes.some(function (p) { return p.dataset.tab === tabKey; })) {
      tabKey = panes[0].dataset.tab;
    }
    panes.forEach(function (p) { p.classList.toggle("is-on", p.dataset.tab === tabKey); });
    Array.prototype.forEach.call(sec.querySelectorAll(".stand-tab"), function (b) {
      var on = b.dataset.tabgo === tabKey;
      b.classList.toggle("is-on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  // ── група пульта: смуга вкладок над розділом і розгорнута група в рейці ─
  // Група розділу — та смуга, де є вкладка з його ключем (ключ вкладки
  // всередині розділу вже переведено на господаря). Пульт не належить
  // жодній групі: смуги ховаються, рейка згортається до семи рядків.
  var strips = Array.prototype.slice.call(document.querySelectorAll("[data-tabs-of]"));
  var railGroups = Array.prototype.slice.call(document.querySelectorAll(".rail-grp[data-grp]"));

  function showGroup(key) {
    var group = "";
    strips.forEach(function (strip) {
      var hit = strip.querySelector('[data-tab-key="' + key + '"]');
      if (hit && !group) group = strip.dataset.tabsOf;
    });
    strips.forEach(function (strip) {
      var on = strip.dataset.tabsOf === group;
      strip.hidden = !on;
      Array.prototype.forEach.call(strip.querySelectorAll("[data-tab-key]"), function (a) {
        var cur = on && a.dataset.tabKey === key;
        a.classList.toggle("is-on", cur);
        if (cur) a.setAttribute("aria-current", "page");
        else a.removeAttribute("aria-current");
      });
    });
    railGroups.forEach(function (g) {
      g.classList.toggle("is-open", g.dataset.grp === group);
    });
  }

  // ── show one section ─────────────────────────────────────
  function show(key, focusSel) {
    var keys = sectionKeys();
    var tab = null;
    if (keys.indexOf(key) === -1 && tabHost[key]) {
      tab = key;
      key = tabHost[key];
    }
    if (keys.indexOf(key) === -1) key = keys.indexOf("hub") !== -1 ? "hub" : keys[0];
    sections.forEach(function (s) {
      var on = s.dataset.sec === key;
      s.classList.toggle("is-shown", on);
      if (on) showTab(s, tab);
    });
    railItems.forEach(function (a) {
      var on = a.dataset.sec === (tab || key);
      a.classList.toggle("is-active", on);
      if (on) a.setAttribute("aria-current", "true");
      else a.removeAttribute("aria-current");
    });
    if (window.railSubsReveal) window.railSubsReveal(tab || key);
    showGroup(key);
    if (history.replaceState) history.replaceState(null, "", "#" + (tab || key));
    if (focusSel) {
      window.setTimeout(function () {
        var f = main.querySelector(focusSel);
        if (f) {
          f.focus({ preventScroll: false });
          f.classList.add("scon-flash");
          window.setTimeout(function () { f.classList.remove("scon-flash"); }, 1700);
        }
      }, 90);
    }
    main.scrollIntoView({ block: "start", behavior: "smooth" });
  }

  // ── rail sub-nav: intercept same-page section links ──────
  railItems.forEach(function (a) {
    a.addEventListener("click", function (e) {
      var key = a.dataset.sec;
      // Ключ вкладки теж наш: він веде в розділ-господар, а не на іншу сторінку.
      if (sectionKeys().indexOf(key) === -1 && !tabHost[key]) return;
      e.preventDefault();
      show(key);
    });
  });

  // ── пульт, смуга групи й рядок групи в рейці ─────────────
  // Плитки й вкладки групи несуть `data-sec-go`; рядок групи в рейці —
  // `data-first-sec` (перший розділ групи). Окремі сторінки цих атрибутів
  // не мають і відкриваються звичайним переходом.
  document.addEventListener("click", function (e) {
    var go = e.target.closest ? e.target.closest("[data-sec-go], [data-first-sec]") : null;
    if (!go || e.ctrlKey || e.metaKey || e.shiftKey || e.button === 1) return;
    var key = go.dataset.secGo || go.dataset.firstSec;
    if (sectionKeys().indexOf(key) === -1 && !tabHost[key]) return;
    e.preventDefault();
    show(key);
  });

  // ── клік по вкладці всередині розділу ────────────────────
  main.addEventListener("click", function (e) {
    var btn = e.target.closest ? e.target.closest(".stand-tab") : null;
    if (!btn) return;
    var sec = btn.closest(".scon-sec");
    if (!sec) return;
    e.preventDefault();
    showTab(sec, btn.dataset.tabgo);
    // Адреса рядка називає саме вкладку — посилання можна скинути колезі.
    if (history.replaceState) history.replaceState(null, "", "#" + btn.dataset.tabgo);
    railItems.forEach(function (a) {
      a.classList.toggle("is-active", a.dataset.sec === btn.dataset.tabgo);
    });
    if (window.railSubsReveal) window.railSubsReveal(btn.dataset.tabgo);
  });

  // ── command palette ──────────────────────────────────────
  var pal = buildPalette();
  document.body.appendChild(pal.root);

  function navEntries() {
    // Головне джерело — реєстр меню з сервера (app/services/settings_nav.py):
    // ті самі пункти, що в рейці, плюс синоніми пошуку («export», «пароль»),
    // яких у підписах немає — а скрейп DOM їх узяти нізвідки.
    var data = document.getElementById("nav-data");
    if (data) {
      try {
        var rows = JSON.parse(data.textContent || "[]");
        if (rows.length) {
          return rows.map(function (r) {
            return {
              label: r.label,
              href: r.href,
              sec: r.sec || "",
              group: r.group || "",
              keywords: (r.keywords || []).join(" "),
            };
          });
        }
      } catch (e) {
        /* зіпсований JSON не має гасити палітру — падаємо у скрейп нижче */
      }
    }
    // Запасний варіант: рейка в DOM. Лишається для сторінок без #nav-data.
    var links = Array.prototype.slice.call(document.querySelectorAll(".rail-settings a[href]"));
    return links
      .filter(function (a) { return !a.classList.contains("rail-settings-back"); })
      .map(function (a) {
        var label = (a.querySelector(".rail-label") || a).textContent.trim();
        var sec = a.dataset.sec || "";
        var group = "";
        var prev = a.closest(".rail-nav-group");
        var lbl = prev && prev.previousElementSibling;
        if (lbl && lbl.classList.contains("rail-settings-group")) group = lbl.textContent.trim();
        return { label: label, href: a.getAttribute("href"), sec: sec, group: group, keywords: "" };
      });
  }

  function buildPalette() {
    var entries = navEntries();

    var root = document.createElement("div");
    root.className = "scon-pal";
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-modal", "true");
    root.setAttribute("aria-label", "Пошук налаштування");
    root.innerHTML =
      '<div class="scon-pal-box">' +
      '  <div class="scon-pal-top">' +
      '    <svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>' +
      '    <input type="search" placeholder="Що налаштувати? напр. «пошта», «export», «оновлення»" autocomplete="off">' +
      "  </div>" +
      '  <ul class="scon-pal-list"></ul>' +
      '  <div class="scon-pal-foot"><span>↑ ↓ вибір</span><span>Enter відкрити</span><span>Esc закрити</span></div>' +
      "</div>";

    var input = root.querySelector("input");
    var list = root.querySelector(".scon-pal-list");
    var rows = [];
    var sel = 0;

    function render(q) {
      q = (q || "").trim().toLowerCase();
      rows = entries.filter(function (en) {
        var hay = en.label + " " + en.group + " " + (en.keywords || "");
        return !q || hay.toLowerCase().indexOf(q) !== -1;
      });
      sel = 0;
      if (!rows.length) {
        list.innerHTML = '<li class="scon-pal-empty">Нічого не знайдено</li>';
        return;
      }
      list.innerHTML = rows
        .map(function (en, i) {
          return (
            "<li" + (i === 0 ? ' aria-selected="true"' : "") + '><button type="button" data-i="' + i + '">' +
            "<span>" + escapeHtml(en.label) + "</span>" +
            (en.group ? '<span class="g">' + escapeHtml(en.group) + "</span>" : "") +
            "</button></li>"
          );
        })
        .join("");
      Array.prototype.forEach.call(list.querySelectorAll("button"), function (b) {
        b.addEventListener("click", function () { pick(+b.dataset.i); });
      });
    }
    function mark() {
      Array.prototype.forEach.call(list.children, function (li, i) {
        if (i === sel) { li.setAttribute("aria-selected", "true"); li.scrollIntoView({ block: "nearest" }); }
        else li.removeAttribute("aria-selected");
      });
    }
    function pick(i) {
      var en = rows[i];
      if (!en) return;
      close();
      if (en.sec && knownKey(en.sec)) show(en.sec);
      else window.location.href = en.href;
    }
    function open() {
      root.classList.add("is-open");
      input.value = "";
      render("");
      window.setTimeout(function () { input.focus(); }, 20);
    }
    function close() { root.classList.remove("is-open"); }

    input.addEventListener("input", function () { render(input.value); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(sel + 1, rows.length - 1); mark(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(sel - 1, 0); mark(); }
      else if (e.key === "Enter") { e.preventDefault(); pick(sel); }
    });
    root.addEventListener("click", function (e) { if (e.target === root) close(); });

    return { root: root, open: open, close: close, isOpen: function () { return root.classList.contains("is-open"); } };
  }

  document.querySelectorAll("[data-scon-palette]").forEach(function (b) {
    b.addEventListener("click", function () { pal.open(); });
  });
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); pal.open(); }
    if (e.key === "Escape" && pal.isOpen()) pal.close();
  });

  // Розділ «Спливаючі сповіщення» тут більше не обслуговується: він живе
  // в кабінеті (/account, вкладка «Сповіщення»), який цього файлу не
  // вантажить, — обробник лежав тут мертвим. Тепер він у notify_prefs.js.

  // ── copy-to-clipboard (service-account address) ──────────
  document.querySelectorAll("[data-copy-target]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var el = document.querySelector(btn.dataset.copyTarget);
      if (!el) return;
      var text = el.textContent.trim();
      var done = function () {
        var was = btn.textContent;
        btn.textContent = "Скопійовано";
        window.setTimeout(function () { btn.textContent = was; }, 1600);
        if (window.showToast) window.showToast("Адресу скопійовано", "success");
      };
      if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, done);
      else done();
    });
  });

  // ── self-check (Стан системи) ────────────────────────────
  var diag = main.querySelector("[data-selfcheck]");
  if (diag) initSelfCheck(diag);

  function initSelfCheck(root) {
    var runBtn = root.querySelector("[data-diag-run]");
    var copyBtn = root.querySelector("[data-diag-copy]");
    var listEl = root.querySelector("[data-diag-list]");
    var sumEl = root.querySelector("[data-diag-sum]");
    var mapLinks = Array.prototype.slice.call(main.querySelectorAll(".scon-map .scon-link"));
    var mapNodes = Array.prototype.slice.call(main.querySelectorAll(".scon-map .scon-node"));
    var report = [];

    function svgFor(c) {
      if (!c.ok) return '<svg class="cross" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>';
      if (c.warn) return '<svg class="bang" viewBox="0 0 24 24"><path d="M12 7v6M12 17h.01"/></svg>';
      return '<svg class="tick" viewBox="0 0 24 24"><path d="m4 12.5 5 5L20 7"/></svg>';
    }

    // The endpoint streams NDJSON — one line per probe, emitted the moment
    // that probe returns, then a final {done,...}. So a row's spinner means
    // "this check is running right now", not a staged replay of a finished run.
    runBtn.addEventListener("click", function () {
      runBtn.disabled = true;
      runBtn.textContent = "Перевіряю…";
      copyBtn.hidden = true;
      sumEl.textContent = "виконується…";
      report = [];
      listEl.hidden = false;
      listEl.innerHTML = "";
      mapLinks.forEach(function (l) { l.classList.remove("is-run"); });
      mapNodes.forEach(function (n) { n.classList.remove("is-hot"); });

      var index = 0;
      var rows = [];

      fetch("/settings/selfcheck", {
        method: "POST",
        headers: { "X-Requested-With": "fetch" },
      })
        .then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          if (!r.body || !r.body.getReader) throw new Error("no stream");
          return pump(r.body.getReader());
        })
        .catch(fail);

      function pump(reader) {
        var decoder = new TextDecoder();
        var buf = "";
        return reader.read().then(function step(res) {
          if (res.done) {
            if (buf.trim()) handle(JSON.parse(buf));
            return;
          }
          buf += decoder.decode(res.value, { stream: true });
          var lines = buf.split("\n");
          buf = lines.pop();
          lines.forEach(function (line) {
            if (line.trim()) handle(JSON.parse(line));
          });
          return reader.read().then(step);
        });
      }

      function handle(msg) {
        if (msg.steps) { render(msg.steps); markRunning(0); return; }
        if (msg.done) { finish(msg); return; }
        settleRow(index, msg);
        index += 1;
        markRunning(index);
      }

      function render(steps) {
        listEl.innerHTML = steps
          .map(function (s) {
            return '<li data-key="' + escapeHtml(s.key) + '"><span class="st"></span>' +
              '<span class="nm">' + escapeHtml(s.name) + "</span>" +
              '<span class="dt"></span><span class="ms"></span></li>';
          })
          .join("");
        rows = Array.prototype.slice.call(listEl.children);
      }

      function markRunning(i) {
        var li = rows[i];
        if (!li) return;
        li.className = "is-run";
        li.querySelector(".st").innerHTML = '<span class="spin"></span>';
        if (mapLinks[i]) mapLinks[i].classList.add("is-run");
        if (mapNodes[i]) mapNodes[i].classList.add("is-hot");
      }

      function settleRow(i, c) {
        var li = rows[i];
        if (!li) return;
        li.className = c.ok ? (c.warn ? "is-done warn" : "is-done ok") : "is-done bad";
        li.querySelector(".st").innerHTML = svgFor(c);
        li.querySelector(".nm").textContent = c.name;
        li.querySelector(".dt").textContent = c.detail || "";
        li.querySelector(".ms").textContent = c.ms + " мс";
        if (mapNodes[i + 1]) mapNodes[i + 1].classList.add("is-hot");
        report.push(
          (c.ok ? (c.warn ? "[WARN] " : "[ OK ] ") : "[FAIL] ") +
          c.name + " — " + (c.detail || "") + " (" + c.ms + " мс)"
        );
      }

      function fail() {
        runBtn.disabled = false;
        runBtn.textContent = "Запустити самоперевірку";
        sumEl.textContent = "не вдалося виконати";
        if (window.showToast) window.showToast("Самоперевірка не виконалась", "error");
      }
    });

    function finish(data) {
      runBtn.disabled = false;
      runBtn.textContent = "Перезапустити";
      copyBtn.hidden = false;
      sumEl.textContent = data.passed + "/" + data.total + " пройдено";
      var failed = data.total - data.passed;
      if (window.showToast) {
        window.showToast(
          failed ? failed + " перевірка не пройшла" : "Самоперевірка пройдена",
          failed ? "error" : "success"
        );
      }
    }

    copyBtn.addEventListener("click", function () {
      var text = "KuubMill · самоперевірка " + new Date().toLocaleString("uk-UA") + "\n" + report.join("\n");
      if (navigator.clipboard) navigator.clipboard.writeText(text);
      if (window.showToast) window.showToast("Звіт скопійовано", "success");
    });
  }

  // ── helpers ──────────────────────────────────────────────
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  // ── Стан системи: числа набігають з нуля («Кування») ─────
  // Разова анімація на завантаженні. Тільки цілі значення — інше (напр.
  // непорожні нечислові) лишаємо як є. Reduced-motion → без анімації.
  function animateCounters() {
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    var nums = main.querySelectorAll(".scon-n");
    Array.prototype.forEach.call(nums, function (el) {
      var raw = (el.textContent || "").trim();
      if (!/^\d+$/.test(raw)) return;
      var to = parseInt(raw, 10), dur = 1100, t0 = null;
      el.textContent = "0";
      function step(ts) {
        if (!t0) t0 = ts;
        var p = Math.min(1, (ts - t0) / dur);
        var e = 1 - Math.pow(1 - p, 3); // ease-out cubic
        el.textContent = String(Math.round(to * e));
        if (p < 1) requestAnimationFrame(step);
        else el.textContent = String(to);
      }
      requestAnimationFrame(step);
    });
  }

  // ── stepper періоду знімання копій (#sheet-backup) ───────
  // Кнопки − / + міняють значення поля годин у своїх межах min/max.
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-sbk-step]");
    if (!btn) return;
    var wrap = btn.closest(".sbk-stepper");
    var input = wrap && wrap.querySelector("input");
    if (!input) return;
    var step = parseInt(btn.getAttribute("data-sbk-step"), 10) || 0;
    var min = parseInt(input.min, 10);
    var max = parseInt(input.max, 10);
    var val = parseInt(input.value, 10);
    if (isNaN(val)) val = isNaN(min) ? 0 : min;
    val += step;
    if (!isNaN(min)) val = Math.max(min, val);
    if (!isNaN(max)) val = Math.min(max, val);
    input.value = String(val);
  });

  // ── boot ─────────────────────────────────────────────────
  // Ключ вкладки («#sheet-backup») теж валідний старт: show() сам знайде
  // розділ-господар і відкриє потрібну вкладку.
  function knownKey(k) {
    return sectionKeys().indexOf(k) !== -1 || Object.prototype.hasOwnProperty.call(tabHost, k);
  }
  // Форми розділів шлють на /settings без якоря, і після «Зберегти» людина
  // губила свій розділ (рев'ю 12.12.26). Запам'ятовуємо його на відправці й
  // повертаємо, коли редирект прийшов без якоря.
  var LAST_KEY = "kmSettingsLastSec";
  main.addEventListener("submit", function (e) {
    var sec = e.target.closest ? e.target.closest(".scon-sec") : null;
    if (!sec || sec.dataset.sec === "hub") return;
    var key = (location.hash || "").replace("#", "");
    try { sessionStorage.setItem(LAST_KEY, knownKey(key) ? key : sec.dataset.sec); } catch (err) { /* приватний режим */ }
  });
  var start = (location.hash || "").replace("#", "");
  if (!start) {
    try {
      var last = sessionStorage.getItem(LAST_KEY);
      if (last && /[?&](saved|error)=/.test(location.search)) start = last;
    } catch (err) { /* приватний режим */ }
  }
  try { sessionStorage.removeItem(LAST_KEY); } catch (err) { /* приватний режим */ }
  show(knownKey(start) ? start : "hub");
  animateCounters();
  window.addEventListener("hashchange", function () {
    var k = (location.hash || "").replace("#", "");
    if (knownKey(k)) show(k);
  });
})();
