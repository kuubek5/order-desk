// Оболонка застосунку: те, що є на КОЖНІЙ сторінці.
//
// Тости, спливаючі сповіщення, ліве меню, оверлей оновлення, копіювання в
// буфер і «Відкрити папку». Усі обробники делеговані на document, тому вони
// живі й після HTMX-підміни, і мовчазні на сторінках, де такої розмітки немає.
//
// Завантажується ПЕРШИМ (див. base.html): showToast і window.showToast
// оголошені тут, а решта екранних файлів на них розраховує.

// Restore scroll position across a full page reload triggered by a plain
// (non-htmx) form POST — e.g. the "+ Додати" manual-add form, whose
// /orders/new route redirects back to "/" on success. A fresh navigation
// always starts scrolled to top, so the submit handler stashes the current
// position in sessionStorage right before the browser navigates away; this
// consumes it once on the next load so a normal (non-restore) visit is
// unaffected.
(function restoreScrollAfterReload() {
  const saved = sessionStorage.getItem("od-scroll");
  const savedTable = sessionStorage.getItem("od-tablescroll");
  if (saved === null && savedTable === null) return;
  sessionStorage.removeItem("od-scroll");
  sessionStorage.removeItem("od-tablescroll");
  const y = parseInt(saved, 10);
  if (!Number.isNaN(y)) window.scrollTo(0, y);
  // The queue table scrolls INSIDE .tablewrap, not the window (see the poll
  // guard below), so the manual-add reload lands the operator at the top of
  // the list unless we restore the container's own scrollTop. Deferred to the
  // next frame so the table has laid out its full height first.
  const t = parseInt(savedTable, 10);
  if (!Number.isNaN(t) && t > 0) {
    // The table's full height isn't laid out the instant this deferred script
    // runs, so a single set can be clamped to 0. Re-apply across a few frames
    // and once more on window 'load' (fonts/layout settled), stopping as soon
    // as it sticks — cheap, and it survives a slow first paint.
    let tries = 0;
    const apply = function () {
      const wrap = document.querySelector(".tablewrap");
      if (wrap && wrap.scrollHeight > wrap.clientHeight) {
        wrap.scrollTop = t;
        if (Math.abs(wrap.scrollTop - t) < 2) return; // landed
      }
      if (tries++ < 20) requestAnimationFrame(apply);
    };
    requestAnimationFrame(apply);
    window.addEventListener("load", apply, { once: true });
  }
})();

// Копіювання в буфер з запасним `execCommand`: `navigator.clipboard` живе
// лише в захищеному контексті (https або localhost), а з іншого ПК цеху
// сторінка відкрита по http://192.168… — там лишається лише старий шлях.
window.copyTextToClipboard = async function copyTextToClipboard(value) {
  try {
    await navigator.clipboard.writeText(value);
    return true;
  } catch (_error) {
    const input = document.createElement("textarea");
    input.value = value;
    input.setAttribute("readonly", "");
    input.style.position = "fixed";
    input.style.opacity = "0";
    document.body.appendChild(input);
    input.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_e) {
      ok = false;
    }
    input.remove();
    return ok;
  }
};

// «Відкрити теку» з будь-якого екрана — один помічник на всі чотири кнопки
// (картка клієнта на видачі, подвійний клік у черзі, панель STL, лист).
// Сервер відкриває Провідник лише на ПК-сервері; з іншого ПК цеху він
// віддає {opened:false, path} — тоді шлях копіюється в буфер, і тост каже,
// куди його вставити. Повертає "opened" | "copied", кидає при відмові.
window.openFolderOrCopy = async function openFolderOrCopy(url, body) {
  const response = await fetch(url, { method: "POST", body, credentials: "same-origin" });
  if (!response.ok) {
    // Причина від сервера (`detail`) — для кнопок, що показують її самі
    // («Відкрити в Sum3D»: «проєкту немає в теці»). Решта кнопок її не бере.
    const error = new Error(String(response.status));
    try {
      error.detail = (await response.json()).detail || "";
    } catch (_error) {
      error.detail = "";
    }
    throw error;
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch (_error) {
    payload = null;
  }
  if (!payload || payload.opened || !payload.path) return "opened";
  // Помічник відкриття тек стоїть на ПК оператора (адмін увімкнув тумблер): сервер
  // дав протокол-посилання kmill-folder://<шлях> — навігація на нього запускає
  // обробник, який відкриває теку в Провіднику саме на цьому ПК. Протокол не
  // міняє документ, тож сторінка лишається. Без помічника браузер покаже своє
  // вікно «немає застосунку» — тому це лише коли адмін свідомо ввімкнув режим.
  if (payload.proto) {
    try { window.location.href = payload.proto; } catch (e) { /* немає помічника */ }
    if (window.showToast) window.showToast("Відкриваю теку на вашому ПК…", "success");
    return "handler";
  }
  const copied = await window.copyTextToClipboard(payload.path);
  if (copied) {
    if (window.showToast) {
      window.showToast(
        "Провідник сервера звідси не відкрити. Шлях скопійовано, встав його в адресний рядок Провідника: " +
          payload.path,
        "success"
      );
    }
    return "copied";
  }
  window.showFolderPathPanel(payload.path);
  return "shown";
};

// Чіп верстата з ID RustDesk (власник 30.09.26). Посилання `rustdesk://` з
// браузера відкриває з'єднання, але вікно лишається ЗА браузером — Windows не
// дає йому забрати передній план. Тому спершу просимо сервер: на ПК, де стоїть
// CRM, він сам запускає RustDesk і виносить вікно наперед, як із Провідником.
// З іншого ПК сервер відповідає {opened:false} — тоді йдемо за посиланням, як
// і раніше. Режим впорядкування чіпів клік глушить раніше (widgetedit.js,
// фаза захоплення), тож сюди він не доходить.
//
// Дві межі (рецензія 01.10.26). Браузер запускає зовнішній протокол лише
// «свіжим» кліком — після довгого `await fetch` перехід за посиланням може
// мовчки не відбутись. Тому: (1) на іншому ПК сервер однаково відповідає
// {opened:false}, і питати його нема сенсу — посилання відкривається одразу,
// як до 0.21.29; (2) на ПК із CRM чекаємо сервер не довше RUSTDESK_ASK_MS, а
// далі йдемо за посиланням, поки клік ще «свіжий».
const RUSTDESK_ASK_MS = 2000;

function isLoopbackPage() {
  const host = window.location.hostname;
  return host === "127.0.0.1" || host === "localhost" || host === "[::1]" || host === "::1";
}

document.addEventListener("click", async (event) => {
  const link = event.target.closest('a[href^="rustdesk://"][data-mid]');
  if (!link || event.defaultPrevented || event.button !== 0) return;
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  if (!isLoopbackPage()) return; // інший ПК — рідне посилання, як і було
  event.preventDefault();
  const href = link.getAttribute("href");
  const abort = new AbortController();
  const timer = window.setTimeout(() => abort.abort(), RUSTDESK_ASK_MS);
  try {
    const response = await fetch("/machines/" + encodeURIComponent(link.dataset.mid) + "/rustdesk", {
      method: "POST",
      credentials: "same-origin",
      signal: abort.signal,
    });
    const payload = response.ok ? await response.json() : null;
    if (payload && payload.opened) {
      if (window.showToast) window.showToast("Відкриваю RustDesk…", "success");
      return;
    }
  } catch (_error) {
    // Сервер недоступний або не встиг — посилання однаково відкриє RustDesk.
  } finally {
    window.clearTimeout(timer);
  }
  window.location.href = href;
});

// Шлях до теки, коли скопіювати НЕ вдалось.
//
// На мережевій адресі (http://192.168…) браузер вважає сторінку незахищеною
// і `navigator.clipboard` там просто НЕМАЄ — перевірено 14.09.26 у справжньому
// браузері на другому ПК. Лишається старий `execCommand("copy")`, а він
// вимагає «свіжого» кліку, і після відповіді сервера може вже не спрацювати.
// Тоді шлях треба ПОКАЗАТИ: виділеним, щоб вистачило Ctrl+C, і з кнопкою,
// чий власний клік і є той свіжий клік. Мовчазна обіцянка «скопійовано» при
// порожньому буфері — гірша за зайве вікно: оператор вставляє старе.
window.showFolderPathPanel = function showFolderPathPanel(path) {
  const old = document.getElementById("folder-path-panel");
  if (old) old.remove();

  const wrap = document.createElement("div");
  wrap.id = "folder-path-panel";
  wrap.className = "fpath";
  wrap.setAttribute("role", "dialog");
  wrap.setAttribute("aria-modal", "true");
  wrap.setAttribute("aria-label", "Шлях до теки");
  wrap.innerHTML =
    '<div class="fpath-card">' +
    '<div class="fpath-title">Провідник сервера звідси не відкрити</div>' +
    '<p class="fpath-note">Ти працюєш з іншого ПК. Скопіюй шлях і встав його в адресний рядок Провідника.</p>' +
    '<input class="fpath-input mono" readonly>' +
    '<div class="fpath-actions">' +
    '<button type="button" class="fpath-copy">Скопіювати</button>' +
    '<button type="button" class="fpath-close">Закрити</button>' +
    "</div>" +
    "</div>";

  const input = wrap.querySelector(".fpath-input");
  input.value = path;

  const onKey = (event) => {
    if (event.key === "Escape") close();
  };
  function close() {
    document.removeEventListener("keydown", onKey);
    wrap.remove();
  }
  wrap.querySelector(".fpath-close").addEventListener("click", close);
  wrap.addEventListener("click", (event) => {
    if (event.target === wrap) close();
  });
  document.addEventListener("keydown", onKey);

  const copyBtn = wrap.querySelector(".fpath-copy");
  copyBtn.addEventListener("click", async () => {
    input.focus();
    input.select();
    const ok = await window.copyTextToClipboard(path);
    copyBtn.textContent = ok ? "Скопійовано" : "Не вийшло — Ctrl+C";
    window.setTimeout(() => {
      copyBtn.textContent = "Скопіювати";
    }, 1800);
  });

  document.body.appendChild(wrap);
  input.focus();
  input.select();
};

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;

  const value = button.dataset.copy || "";
  if (!value) return;

  const originalTitle = button.title;
  await window.copyTextToClipboard(value);

  button.title = "Скопійовано";
  button.classList.add("copy-success");
  window.setTimeout(() => {
    button.title = originalTitle;
    button.classList.remove("copy-success");
  }, 1400);
});

// «Відкрити папку» на картці клієнта (видача). Кнопка лишається звичайним
// <a href="file://...">, але ЗВИЧАЙНИЙ клік по ньому браузер зі сторінки на
// http блокує мовчки — саме тому кнопка не робила нічого (бойовий випадок
// 28.08.26). Тому клік перехоплюємо й просимо відкрити Провідник сервер, як
// це вже роблять прев'ю STL і подвійний клік у черзі.
//
// Мовчазна кнопка — гірше за зламану: якщо не вийшло, оператор мусить це
// бачити, а не гадати, чи він узагалі влучив.
//
// Той самий обробник тягне й `[data-open-folder-url]` (кнопка листа в
// тріажі): там теки нема в токені, роут свій — `/mail/{id}/open-folder`.
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-open-folder-token], [data-open-folder-url]");
  if (!button) return;

  event.preventDefault();
  const token = button.dataset.openFolderToken || "";
  const url = button.dataset.openFolderUrl || (token ? "/open-folder" : "");
  if (!url) return;
  const body = token ? new URLSearchParams({ token: token }) : new URLSearchParams();

  // `data-open-kind="sum3d"` — та сама дорога, але відкривається файл проєкту
  // в Sum3D, а не тека: свої слова в тості й причина від сервера при відмові.
  const sum3d = button.dataset.openKind === "sum3d";
  button.classList.add("is-opening");
  window
    .openFolderOrCopy(url, body)
    .then((result) => {
      if (result === "opened" && button.dataset.openFolderUrl && window.showToast) {
        window.showToast(sum3d ? "Відкриваю проєкт у Sum3D" : "Відкрито папку у Провіднику", "success");
      }
    })
    .catch((error) => {
      if (window.showToast) {
        const fallback = sum3d
          ? "Не вдалося відкрити проєкт у Sum3D"
          : "Не вдалося відкрити папку — перевірте доступ до сховища";
        window.showToast((sum3d && error && error.detail) || fallback, "error");
      }
    })
    .finally(() => {
      button.classList.remove("is-opening");
    });
});

// Collapsible client card on the handout screen (Ранкова видача): the chevron
// in each card head folds the card body (works list + export folders) away so
// a long day's list stays scannable. Client-side only, starts expanded; the
// "Видати" button and progress in the head stay visible while collapsed.
document.addEventListener("click", (event) => {
  const toggle = event.target.closest(".card-collapse");
  if (!toggle) return;

  const card = toggle.closest(".ccard");
  if (!card) return;

  const collapsed = card.classList.toggle("is-collapsed");
  toggle.setAttribute("aria-expanded", String(!collapsed));
});

// Themed update overlay (app/templates/_update_overlay.html, styles
// .update-* in base.css). When an admin clicks "Встановити" on the rail
// update banner (form[action="/settings/update/install"]), instead of the
// plain POST→/settings flash we show a full-screen milling animation, fire
// the install request in the background, cycle mono status lines, and reload
// the page once the app has restarted and /health answers again. Without JS
// the form submits normally (graceful fallback to the flash text). The show
// function is also exposed for manual verification (window.showUpdateOverlay).
(function () {
  const STAGES = [
    "Завантаження оновлення…",
    "Перевірка контрольної суми…",
    "Розпакування пакета…",
    "Встановлення файлів…",
    "Перезапуск… за мить сторінка оновиться",
  ];
  const STAGE_MS = 2200;

  let stageTimer = null;
  let healthTimer = null;
  let shown = false;

  function showUpdateOverlay() {
    const overlay = document.getElementById("update-overlay");
    if (!overlay || shown) return;
    shown = true;

    const statusEl = document.getElementById("update-status");
    overlay.hidden = false;
    overlay.setAttribute("aria-hidden", "false");
    // Force reflow so the fade-in transition runs from the hidden state
    // (rAF is throttled if the tab isn't painting, so don't rely on it).
    void overlay.offsetWidth;
    overlay.classList.add("is-shown");

    // Вигадані стадії по таймеру — лише ПОКИ сервер не віддав справжній стан.
    // Через проксі лабораторії 45 МБ качаються хвилинами; таймер добігав до
    // «Перезапуск… за мить» за 9 с, і далі оператор дивився на нерухомий
    // напис («зависло»). Щойно /settings/update/status відповів — таймер
    // зупиняється, і напис каже, що відбувається насправді.
    let i = 0;
    if (statusEl) {
      statusEl.textContent = STAGES[0];
      stageTimer = window.setInterval(() => {
        if (i >= STAGES.length - 1) {
          window.clearInterval(stageTimer);
          stageTimer = null;
          return;
        }
        i += 1;
        statusEl.classList.add("is-fading");
        window.setTimeout(() => {
          statusEl.textContent = STAGES[i];
          statusEl.classList.remove("is-fading");
        }, 180);
      }, STAGE_MS);
    }

    startHealthReloadPoll();
    startInstallStatusPoll(overlay, statusEl);
  }

  function stopStageCycling() {
    if (stageTimer) {
      window.clearInterval(stageTimer);
      stageTimer = null;
    }
  }

  function megabytes(bytes) {
    return (bytes / 1048576).toFixed(bytes < 10485760 ? 1 : 0);
  }

  function describeInstallState(state) {
    switch (state.stage) {
      case "downloading":
        if (state.total > 0) {
          return "Завантаження… " + megabytes(state.done) + " з " + megabytes(state.total) + " МБ";
        }
        return "Завантаження… " + megabytes(state.done || 0) + " МБ";
      case "launching":
        return "Перевірено, запуск інсталятора…";
      case "launched":
        return "Перезапуск… за мить сторінка оновиться";
      case "failed":
        return "Не вдалося: " + (state.message || "невідома причина");
      default:
        return null;
    }
  }

  // Справжній стан з сервера раз на секунду. Коли сервер падає на перезапуск,
  // запити ламаються — це нормально, далі веде health-полл.
  let statusTimer = null;
  function startInstallStatusPoll(overlay, statusEl) {
    const track = overlay.querySelector(".update-track");
    const bar = track ? track.querySelector("i") : null;
    const closeBtn = document.getElementById("update-close");
    statusTimer = window.setInterval(() => {
      fetch("/settings/update/status", { cache: "no-store", credentials: "same-origin" })
        .then((r) => (r.ok ? r.json() : null))
        .then((state) => {
          if (!state || state.stage === "idle") return;
          const text = describeInstallState(state);
          if (!text) return;
          stopStageCycling();
          if (statusEl) statusEl.textContent = text;
          if (track && bar && state.stage === "downloading" && state.total > 0) {
            track.classList.add("is-real");
            bar.style.setProperty("--w", Math.round((state.done / state.total) * 100) + "%");
          }
          if (state.stage === "failed") {
            window.clearInterval(statusTimer);
            statusTimer = null;
            if (healthTimer) {
              window.clearInterval(healthTimer);
              healthTimer = null;
            }
            overlay.classList.add("is-failed");
            if (closeBtn) closeBtn.hidden = false;
          }
        })
        .catch(() => {});
    }, 1000);
  }

  function hideUpdateOverlay() {
    const overlay = document.getElementById("update-overlay");
    if (!overlay) return;
    if (statusTimer) {
      window.clearInterval(statusTimer);
      statusTimer = null;
    }
    stopStageCycling();
    overlay.classList.remove("is-shown", "is-failed");
    overlay.hidden = true;
    overlay.setAttribute("aria-hidden", "true");
    const closeBtn = document.getElementById("update-close");
    if (closeBtn) closeBtn.hidden = true;
    document
      .querySelectorAll('form[action="/settings/update/install"] button[type="submit"]')
      .forEach((b) => {
        b.disabled = false;
      });
    shown = false;
  }

  document.addEventListener("click", (event) => {
    if (event.target.closest("#update-close")) hideUpdateOverlay();
    if (event.target.closest("#update-failed-close")) {
      const notice = document.getElementById("update-failed");
      if (notice) {
        if (window.KMStore) window.KMStore.set("updateFailedSeen", notice.dataset.attempt);
        notice.remove();
      }
    }
  });
  const failedNotice = document.getElementById("update-failed");
  if (failedNotice && window.KMStore && window.KMStore.get("updateFailedSeen") === failedNotice.dataset.attempt) {
    failedNotice.remove();
  }

  // Poll /health. The app is about to restart, so /health will first start
  // failing (connection dropped) and then, once the new process is up, answer
  // 200 again — that transition (a failure THEN a success) is our signal to
  // reload into the freshly updated app. Reloading only after an observed
  // failure avoids reloading the still-old process before it has restarted.
  function startHealthReloadPoll() {
    let sawFailure = false;
    healthTimer = window.setInterval(() => {
      fetch("/health", { cache: "no-store" })
        .then((r) => {
          if (!r.ok) throw new Error("bad");
          if (sawFailure) {
            window.clearInterval(healthTimer);
            healthTimer = null;
            window.location.reload();
          }
        })
        .catch(() => {
          sawFailure = true;
        });
    }, 1500);
  }

  window.showUpdateOverlay = showUpdateOverlay;

  // Той самий оверлей для звичайного перезапуску (перемикач «Робота з інших
  // ПК»): без вигаданих стадій і без опитування стану інсталятора — лише
  // health-полл, який перезавантажить сторінку, коли застосунок підніметься.
  function showRestartOverlay(title) {
    const overlay = document.getElementById("update-overlay");
    if (!overlay || shown) return;
    shown = true;
    const titleEl = overlay.querySelector(".update-title");
    const statusEl = document.getElementById("update-status");
    if (titleEl) titleEl.textContent = title || "Перезапуск застосунку";
    if (statusEl) statusEl.textContent = "Перезапуск… за мить сторінка оновиться";
    overlay.hidden = false;
    overlay.setAttribute("aria-hidden", "false");
    void overlay.offsetWidth;
    overlay.classList.add("is-shown");
    startHealthReloadPoll();
  }
  window.showRestartOverlay = showRestartOverlay;

  document.addEventListener("submit", (event) => {
    const form = event.target.closest("form.network-toggle");
    if (!form) return;
    event.preventDefault();

    const enabling = !form.dataset.enabled;
    const busy = parseInt(form.dataset.busy || "0", 10) || 0;
    const who = busy > 1 ? ` Зараз працюють ще ${busy - 1} — їхню роботу обірве на ≈10 с.` : "";
    const question = enabling
      ? "Увімкнути доступ з інших ПК? Застосунок перезапуститься." + who
      : "Вимкнути доступ з інших ПК? Застосунок перезапуститься, і всі, хто зайшов з інших ПК, втратять доступ." + who;
    if (!window.confirm(question)) return;

    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;

    fetch(form.action, {
      method: "POST",
      headers: { "X-Requested-With": "fetch" },
      credentials: "same-origin",
    })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((state) => {
        if (state.restarting) {
          showRestartOverlay("Перезапуск застосунку");
          return;
        }
        if (button) button.disabled = false;
        if (window.showToast) window.showToast(state.message || "Збережено", "success");
        window.setTimeout(() => window.location.reload(), 1200);
      })
      .catch(() => {
        if (button) button.disabled = false;
        if (window.showToast) window.showToast("Не вдалося змінити доступ", "error");
      });
  });

  document.addEventListener("submit", (event) => {
    const form = event.target.closest('form[action="/settings/update/install"]');
    if (!form) return;
    event.preventDefault();

    // Один клік перезапускав застосунок посеред зміни на СПІЛЬНОМУ цеховому
    // ПК: колега міг саме приймати лист або вести видачу (аудит 05.09.26,
    // UX 1.10). Питаємо один раз, і кажемо, кого це зачепить. Число готує
    // сервер (data-busy) — це оператори, що щось робили за останні пів
    // години, а не «онлайн»: таблиці сесій у застосунку немає.
    const busy = parseInt(form.dataset.busy || "0", 10) || 0;
    const who = busy > 1
      ? `Зараз працюють ще ${busy - 1} — їхню роботу обірве.`
      : "";
    if (!window.confirm(
      "Встановити оновлення? Застосунок перезапуститься, і всі відкриті " +
      "екрани оновляться. " + who
    )) {
      return;
    }

    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;

    showUpdateOverlay();

    // Fire the real install request; the response never really arrives (the
    // app restarts mid-flight), so a rejected/aborted fetch is expected and
    // ignored — the health poll drives the reload.
    fetch("/settings/update/install", {
      method: "POST",
      headers: { "X-Requested-With": "fetch" },
      credentials: "same-origin",
    }).catch(() => {});
  });
})();

// Left-rail collapse toggle. Persists in localStorage; the anti-flash inline
// script in base.html applies the saved state before first paint, so this only
// handles the click and keeps the stored value in sync. No-op if the rail
// button isn't on the page (e.g. login/license screens have no rail).
document.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-rail-collapse]");
  if (!btn) return;
  const collapsed = document.body.classList.toggle("rail-collapsed");
  // На вузькому вікні (body.rail-auto) вибір НЕ запам'ятовується: там рейку
  // згорнуло вікно, а не людина, і запис затер би налаштування, зроблене на
  // великому моніторі. KMStore сам ковтає приватний режим і сам чіпляє
  // префікс kuubmill:v1:.
  if (!document.body.classList.contains("rail-auto")) {
    KMStore.set("railCollapsed", collapsed ? "1" : "0");
  }
  btn.setAttribute("aria-label", collapsed ? "Розгорнути меню" : "Згорнути меню");
  btn.setAttribute("title", collapsed ? "Розгорнути меню" : "Згорнути меню");
});

// Вузьке вікно — рейка згортається сама.
//
// Частина операторів тримає браузер на ПІВЕКРАНА (власник, 15.09.26). На
// моніторі 1920 це вікно 960px, з яких розгорнута рейка забирає 203 — і
// таблиці черги лишається 680 при потрібних ~1100. За краєм опинявся шлях-ID
// і поле Sum3D, тобто обидві дії, заради яких чергу й відкривають.
//
// Збережений вибір оператора НЕ перезаписується: у сховище тут не пишемо
// нічого. Поки вікно вузьке, рейка згорнута; щойно поширшало — повертаємо
// рівно те, що людина обрала руками. Інакше одна робота на півекрана назавжди
// стирала б налаштування, зроблене на великому моніторі.
(function () {
  // 1200, а не 1100: на 1150 рейка ще не згорталась, а таблиця вже їхала вбік
  // (власник, 17.09.26). Те саме число дублює анти-мигтючий скрипт у base.html
  // — міняти разом, інакше на вузькому вікні рейка перескочить після першого
  // ж кадру.
  const NARROW = 1200;
  const body = document.body;
  if (!document.querySelector("[data-rail-collapse]")) return; // вхід, ліцензія

  // Стан порівнюється з попереднім: інакше кожен піксель перетягування вікна
  // заново згортав би рейку, яку оператор щойно розгорнув руками.
  let narrow = null;

  function apply() {
    const now = window.innerWidth <= NARROW;
    if (now === narrow) return;
    narrow = now;
    body.classList.toggle("rail-auto", now);
    if (now) {
      body.classList.add("rail-collapsed");
    } else {
      body.classList.toggle("rail-collapsed", KMStore.get("railCollapsed") === "1");
    }
    // Підпис кнопки мусить називати ДІЮ, а не стан: після автоматичного
    // згортання він лишався «Згорнути меню» на кнопці, яка розгортає.
    const btn = document.querySelector("[data-rail-collapse]");
    if (btn) {
      const label = body.classList.contains("rail-collapsed")
        ? "Розгорнути меню"
        : "Згорнути меню";
      btn.setAttribute("aria-label", label);
      btn.setAttribute("title", label);
    }
  }

  apply();
  window.addEventListener("resize", apply);
})();

// Віджет 3D-друку над чергою: чіп розгортається в табло.
//
// Стан живе КЛАСОМ НА BODY, а не всередині віджета: сам віджет свапається
// поллом кожні 15 с (hx-swap="outerHTML"), і будь-який стан у ньому згортався
// б під рукою оператора. Той самий урок, що зі смугою печей.
//
// Делегований слухач — з тієї ж причини: після свапу кнопка в DOM уже інша,
// і прямий addEventListener на неї перестав би працювати мовчки.
document.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-sisma-toggle]");
  if (!btn) return;
  const open = document.body.classList.toggle("sisma-open");
  KMStore.set("sismaOpen", open ? "1" : "0");
  syncSismaToggles();
});

// aria-expanded мусить оновитись і після полла, і при відновленні стану з
// localStorage — тому це окрема функція, а не рядок усередині обробника.
function syncSismaToggles() {
  const open = document.body.classList.contains("sisma-open");
  document.querySelectorAll("[data-sisma-toggle]").forEach((btn) => {
    btn.setAttribute("aria-expanded", String(open));
    btn.setAttribute("title", open ? "Згорнути" : "Показати шари й час завершення");
  });
}

document.addEventListener("DOMContentLoaded", () => {
  if (KMStore.get("sismaOpen") === "1") document.body.classList.add("sisma-open");
  syncSismaToggles();
});
// Після полла кнопки в DOM нові — повертаємо їм правильний aria-стан.
document.body.addEventListener("htmx:afterSwap", (event) => {
  if (event.target && event.target.id === "sisma-strip") syncSismaToggles();
});

// ── Заморожені віджети верстатів ──────────────────────────────────────────
// Фонові полли мовчать про свої помилки свідомо (див. htmx:responseError
// нижче): інакше одна протухла сесія викидала б оператора зі сторінки посеред
// видачі. Ціна цього рішення — віджет, чий запит перестав удаватись, лишається
// на екрані ЖИВИМ на вигляд і показує стан годинної давнини. 09.09.26 так і
// вийшло: над верстатом, який фрезерував 50 %, висіло «готово» від попередньої,
// давно знятої роботи — сервер у ту саму хвилину читав кадр правильно.
//
// Тому не «показати помилку», а «позначити вік»: єдина ознака ловить будь-яку
// причину заморозки — 401, 500, обрив мережі, зупинений таймер, — бо дивиться
// не на причину, а на те, коли віджет востаннє ОНОВИВСЯ.
const WIDGET_FRESH_IDS = ["machine-strip", "machine-side"];
// Полл ходить кожні 10 с. 35 — три пропущені такти поспіль: одиничний промах
// (перезапуск застосунку, миттєвий 500) не має малювати тривогу.
const WIDGET_STALE_MS = 35000;
// Скільки не чіпаємо віджет після повернення на вкладку. У прихованій вкладці
// полл СВІДОМО не ходить (`[!document.hidden]`), тож без цієї відстрочки
// повернення до черги завжди починалось би зі спалаху «дані застаріли».
const WIDGET_GRACE_MS = 15000;
const widgetFreshAt = {};
let widgetGraceUntil = 0;
WIDGET_FRESH_IDS.forEach((id) => { widgetFreshAt[id] = Date.now(); });

// Мітку ставимо на УСПІШНІЙ відповіді, а не на свапі: outerHTML міняє сам
// елемент, і прив'язка часу до вузла губилась би разом з ним.
//
// Віджет упізнаємо за `detail.target`, а НЕ за `detail.elt`. Обидва віджети
// свапаються через outerHTML, тобто елемент, який зробив запит, на момент
// події вже вилучено з DOM — і htmx віддає в `elt` найближчого живого предка
// (`main.q2` для стрічки, `aside.side-panel` для секції). Перевірка по `elt.id`
// мовчки не спрацьовувала жодного разу: полли йшли, 200 приходили, а мітка
// свіжості стояла на місці й віджет через 35 с оголошував себе застарілим
// посеред здорової сторінки (спіймано наживо на дев-сервері).
document.body.addEventListener("htmx:afterRequest", (event) => {
  const detail = event.detail || {};
  const node = detail.target || detail.elt;
  const id = node && node.id;
  if (id && Object.prototype.hasOwnProperty.call(widgetFreshAt, id) && detail.successful) {
    widgetFreshAt[id] = Date.now();
  }
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) widgetGraceUntil = Date.now() + WIDGET_GRACE_MS;
});

setInterval(() => {
  if (document.hidden || Date.now() < widgetGraceUntil) return;
  WIDGET_FRESH_IDS.forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.toggle("is-stale", Date.now() - widgetFreshAt[id] > WIDGET_STALE_MS);
  });
}, 5000);

// ── Вкладки розділу в рейці налаштувань ───────────────────────────────────
// Частина розділів має всередині вкладки («Копії таблиці» в Google Таблиці,
// «Скачування вкладень» у Пошті, «Сповіщення» в кабінеті). У рейці вони
// стоять під своїм господарем і ЗГОРНУТІ: меню не повинно розповідати про
// внутрішній устрій розділу тому, хто його зараз не відкриває.
//
// Розкриває їх сам господар (клік по ньому і відкриває розділ, і показує
// вкладки) або каретка поруч — коли треба лише зазирнути, нікуди не йдучи.
// Стан памʼятається, тому оператор, який живе в «Копіях», не розкриває їх
// щоразу заново.
(function initRailSubs() {
  const groups = document.querySelectorAll("[data-subs-of]");
  if (!groups.length) return;

  function parentOf(key) {
    return document.querySelector('[data-subparent="' + CSS.escape(key) + '"]');
  }

  function setOpen(key, open) {
    const box = document.querySelector('[data-subs-of="' + CSS.escape(key) + '"]');
    if (!box) return;
    box.hidden = !open;
    const head = parentOf(key);
    if (head) {
      head.classList.toggle("is-subs-open", open);
      const caret = head.querySelector("[data-subtoggle]");
      if (caret) caret.setAttribute("aria-expanded", open ? "true" : "false");
    }
  }

  // Відкриваємо самі, коли активний пункт живе в цій групі — інакше людина
  // бачила б підсвічений розділ і жодного натяку, ЯКА саме вкладка відкрита.
  // Стан НЕ памʼятається між заходами: типово згорнуто. Єдиний виняток —
  // група, всередині якої стоїть активний пункт: інакше людина бачила б
  // підсвічений розділ і жодного натяку, ЯКА саме вкладка зараз відкрита.
  groups.forEach((box) => {
    const key = box.dataset.subsOf;
    const head = parentOf(key);
    const open =
      !!box.querySelector(".is-active") ||
      !!(head && head.querySelector(".rail-nav-item.is-active"));
    setOpen(key, open);
  });

  document.addEventListener("click", (event) => {
    const caret = event.target.closest("[data-subtoggle]");
    if (caret) {
      // Каретка НЕ веде в розділ: це «зазирнути», а не «перейти».
      event.preventDefault();
      event.stopPropagation();
      const key = caret.dataset.subtoggle;
      const box = document.querySelector('[data-subs-of="' + CSS.escape(key) + '"]');
      setOpen(key, box ? box.hidden : true);
      return;
    }
    const head = event.target.closest("[data-subparent]");
    if (head) setOpen(head.dataset.subparent, true);
  });

  // Група налаштувань лише з окремих сторінок («Діагностика») — рядок у
  // рейці розгортає її посилання, а не веде на першу сторінку (пульт, 12.12.26).
  document.addEventListener("click", (event) => {
    const head = event.target.closest("[data-grp-toggle]");
    if (!head || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const group = head.closest(".rail-grp");
    if (!group) return;
    event.preventDefault();
    const open = !group.classList.contains("is-open");
    group.classList.toggle("is-open", open);
    head.setAttribute("aria-expanded", open ? "true" : "false");
  });

  // Свій розділ відкрили не мишею (палітра Ctrl+K, #hash) — рейку теж треба
  // розгорнути, щоб активна вкладка була видима.
  window.railSubsReveal = function (key) {
    const item = document.querySelector('.rail-nav-item[data-sec="' + CSS.escape(key) + '"]');
    const box = item && item.closest("[data-subs-of]");
    if (box) setOpen(box.dataset.subsOf, true);
  };
})();

// Global toast notifications. Спливаюче повідомлення всередині CRM — щоб
// оператор бачив реальну причину помилки (напр. ukr.net відхилив вхід у пошту),
// а не мовчазний перезавантажений екран. Викликається двома шляхами:
//   1. window.showToast(text, kind) з будь-якого JS.
//   2. Автоматично, коли HTMX-відповідь несе заголовок
//      `HX-Trigger: {"toast": {"message": "...", "kind": "error"}}` — так сервер
//      підіймає тост без окремого клієнтського коду на кожен роут.
// kind: "error" | "success" | "info". Тост сам зникає; його можна закрити хрестиком.
const TOAST_ICONS = {
  error: '<path d="M12 8v5"/><path d="M12 17h.01"/><circle cx="12" cy="12" r="9"/>',
  warning: '<path d="M10.3 4.3 2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.3a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  success: '<path d="m4 12.5 5 5L20 7"/>',
  info: '<path d="M12 16v-5"/><path d="M12 8h.01"/><circle cx="12" cy="12" r="9"/>',
};

// Час життя за важливістю. 0 = не зникає само: помилку, через яку стоїть
// робота, оператор мусить закрити свідомо, інакше вона згорить, поки він
// біля верстата.
const TOAST_LIFE = { error: 0, warning: 9000, info: 7000, success: 5000 };

const TOAST_MAX = 3;

// ── «Аврора»: три канали під три роди подій ─────────────────────────────
// Вигляд «aurora» (Налаштування → Сповіщення) не просто перефарбовує тост, а
// розводить повідомлення по трьох каналах — рішення власника 07.09.26:
//   card  — подія прилетіла ЗЗОВНІ або дія не долетіла в таблицю;
//   line  — підтвердження ВЛАСНОЇ дії (оператор дивиться на кнопку, яку
//           щойно натиснув, тож досить рядка знизу на 2 с);
//   edge  — СТАН збою: він триває, а не стався, тому липкий тост тут зайвий.
// Вигляди «glass» і «card» лишились як були: там усе йде однією колонкою.
const AURORA_EVENT_CHANNEL = {
  offline: "edge",
  sheet_error: "edge",
  mail_error: "edge",
  sheet_recovered: "edge",
};
// Скільки живе рядок-підтвердження. Окремо від TOAST_LIFE: рядок не несе
// подробиць, його завдання — сказати «дійшло» і піти.
const TOAST_LINE_LIFE = 2600;
const TOAST_LINE_MAX = 2;

function toastStackEl() {
  let stack = document.getElementById("toast-stack");
  if (!stack) {
    stack = document.createElement("div");
    stack.id = "toast-stack";
    stack.className = "toast-stack";

    // Тости несуть єдиний зворотний зв'язок для дій, які нічого не міняють на
    // сторінці (запис у таблицю, скасування, помилка синку). Без aria-live
    // вони не існують для зчитувача екрана взагалі.
    stack.setAttribute("role", "status");
    stack.setAttribute("aria-live", "polite");
    stack.dataset.toastPos = "tc";
    stack.dataset.toastStyle = "glass";
    document.body.appendChild(stack);
  }
  return stack;
}

function toastStyleName() {
  const stack = document.getElementById("toast-stack");
  return (stack && stack.dataset.toastStyle) || "glass";
}

// Куди відправити це повідомлення. Явний opts.channel > канал події >
// правило за важливістю. Помилка власної дії свідомо лишається КАРТКОЮ:
// «у таблицю НЕ записано» — найдорожче повідомлення в системі, рядок унизу
// його б поховав.
function auroraChannel(kind, opts) {
  if (toastStyleName() !== "aurora") return "card";
  if (opts && opts.channel) return opts.channel;
  if (opts && opts.event) return AURORA_EVENT_CHANNEL[opts.event] || "card";
  return kind === "error" || kind === "warning" ? "card" : "line";
}

// Нижня стрічка. Один рядок, без подробиць, гасне сам; «Скасувати» лишається,
// бо це єдина дія, яку з підтвердження власної дії справді хочуть.
function showToastLine(message, kind, undoUrl) {
  let zone = document.getElementById("toast-lines");
  if (!zone) {
    zone = document.createElement("div");
    zone.id = "toast-lines";
    zone.className = "toast-lines";
    zone.setAttribute("role", "status");
    zone.setAttribute("aria-live", "polite");
    document.body.appendChild(zone);
  }
  const el = document.createElement("div");
  el.className = "toast-line toast-line-" + kind + " toast-line-in";
  el.innerHTML =
    '<span class="tl-dot" aria-hidden="true"></span><span class="tl-text"></span>' +
    (undoUrl ? '<button type="button" class="tl-undo">Скасувати</button>' : "") +
    '<button type="button" class="tl-close" aria-label="Закрити">×</button>' +
    '<i class="tl-thread" style="animation-duration:' + TOAST_LINE_LIFE + 'ms"></i>';
  el.querySelector(".tl-text").textContent = String(message);

  // Клас на <body> — щоб кнопка звернень (той самий нижній кут) піднялась над
  // стрічкою. Явно, а не через CSS `body:has(.toast-line)`: той теж працює, але
  // змусив би браузер перевіряти умову на кожній мутації під body, а черга
  // підмінює сотні рядків кожні 15 с.
  const syncBodyFlag = () => {
    document.body.classList.toggle("has-toast-line", zone.children.length > 0);
  };
  const dismiss = () => {
    el.classList.remove("toast-line-in");
    el.classList.add("toast-line-out");
    window.setTimeout(() => { el.remove(); syncBodyFlag(); }, 220);
  };
  el.querySelector(".tl-close").addEventListener("click", dismiss);
  const undoBtn = undoUrl && el.querySelector(".tl-undo");
  if (undoBtn) {
    undoBtn.addEventListener("click", () => {
      undoBtn.disabled = true;
      dismiss();
      if (window.htmx) {
        window.htmx.ajax("POST", undoUrl, { source: document.body, swap: "none" });
      }
    });
  }
  zone.appendChild(el);
  while (zone.children.length > TOAST_LINE_MAX) zone.firstChild.remove();
  syncBodyFlag();
  window.setTimeout(() => { if (el.parentNode) dismiss(); }, TOAST_LINE_LIFE);
}

// Світна кромка + чіп. Кромка живе, доки живий бодай один збій; чіп показує,
// який саме, і віддає подробиці при наведенні. «Відновлено» гасить обидва.
const auroraFaults = new Map();
// Один таймер гасіння на всю кромку. Без нього кожне «відновлено» лишало по
// власному таймеру, і СТАРИЙ гасив зелене підтвердження раніше, ніж мало
// згаснути нове: у послідовності збій → відновлено → збій → відновлено
// зелений чіп зникав за секунду замість 2.6 (перевірено наживо 08.09.26).
let _auroraHideTimer = null;
function showToastEdge(message, kind, event) {
  let edge = document.getElementById("toast-edge");
  let chip = document.getElementById("toast-chip");
  if (!edge) {
    edge = document.createElement("div");
    edge.id = "toast-edge";
    edge.className = "toast-edge";
    document.body.appendChild(edge);
  }
  if (!chip) {
    chip = document.createElement("div");
    chip.id = "toast-chip";
    chip.className = "toast-chip";
    chip.setAttribute("role", "status");
    chip.setAttribute("aria-live", "polite");
    chip.setAttribute("tabindex", "0");
    chip.innerHTML =
      '<span class="tc-dot" aria-hidden="true"></span><span class="tc-name"></span>' +
      '<span class="tc-more"></span><div class="toast-chip-detail"></div>';
    document.body.appendChild(chip);
  }

  const recovered = kind === "success" || event === "sheet_recovered";
  if (recovered) {
    auroraFaults.clear();
  } else {
    auroraFaults.set(event || "fault", { message: String(message), at: new Date() });
  }

  const short = {
    sheet_error: "Таблиця",
    mail_error: "Пошта",
    offline: "Зв'язок",
  };
  const keys = [...auroraFaults.keys()];
  edge.classList.toggle("toast-edge-ok", recovered);
  chip.classList.toggle("toast-chip-ok", recovered);
  if (recovered) {
    chip.querySelector(".tc-name").textContent = "Зв'язок відновлено";
    chip.querySelector(".tc-more").textContent = "";
    chip.querySelector(".toast-chip-detail").textContent = String(message);
    edge.classList.add("is-on");
    chip.classList.add("is-on");
    document.body.classList.add("has-toast-chip");
    window.clearTimeout(_auroraHideTimer);
    _auroraHideTimer = window.setTimeout(() => {
      // Гасимо лише якщо за цей час не прилетів новий збій.
      if (!auroraFaults.size) {
        edge.classList.remove("is-on");
        chip.classList.remove("is-on");
        document.body.classList.remove("has-toast-chip");
      }
    }, 2600);
    return;
  }
  // Збій не гасне сам — знімаємо чужий таймер гасіння, якщо він лишився
  // від попереднього «відновлено».
  window.clearTimeout(_auroraHideTimer);
  _auroraHideTimer = null;
  const first = keys[0];
  const since = auroraFaults.get(first).at;
  const hh = String(since.getHours()).padStart(2, "0");
  const mm = String(since.getMinutes()).padStart(2, "0");
  chip.querySelector(".tc-name").textContent =
    (short[first] || "Збій") + (keys.length > 1 ? " +" + (keys.length - 1) : "");
  chip.querySelector(".tc-more").textContent = "з " + hh + ":" + mm;
  chip.querySelector(".toast-chip-detail").textContent = keys
    .map((k) => auroraFaults.get(k).message)
    .join(" · ");
  edge.classList.add("is-on");
  chip.classList.add("is-on");
  // Клас на <body> зсуває верхні тости нижче чіпа. Явно, не через :has() —
  // див. коментар у update_overlay.css біля .has-toast-line.
  document.body.classList.add("has-toast-chip");
}

function showToast(message, kind = "info", timeout, undoUrl, opts) {
  if (!message) return;
  const stack = toastStackEl();
  // Стиль живе на контейнері, щоб перемикався одним атрибутом із налаштувань.
  stack.classList.remove("toast-style-glass", "toast-style-card", "toast-style-aurora");
  stack.classList.add("toast-style-" + (stack.dataset.toastStyle || "glass"));

  const channel = auroraChannel(kind, opts);
  if (channel === "line") return showToastLine(message, kind, undoUrl);
  if (channel === "edge") return showToastEdge(message, kind, opts && opts.event);

  const life = timeout === undefined ? (TOAST_LIFE[kind] ?? 7000) : timeout;
  const el = document.createElement("div");
  el.className = "toast toast-" + kind + " toast-in";
  el.setAttribute("role", kind === "error" ? "alert" : "status");

  // Один рядок → лише заголовок; «Заголовок. Решта» → заголовок + пояснення.
  const split = String(message).match(/^(.{0,64}?[.!?])\s+(.+)$/s);
  const title = split ? split[1] : message;
  const rest = split ? split[2] : "";

  // В «Аврорі» час життя показує кільце довкола іконки, а не смужка внизу:
  // картка тоді не має «дна», яке з'їдає рух, і залишок видно біля глифа.
  const ring =
    toastStyleName() === "aurora" && life > 0
      ? '<svg class="toast-ring" viewBox="0 0 40 40" aria-hidden="true">' +
        '<circle class="tr-bg"/><circle class="tr-fg" style="animation-duration:' + life + 'ms"/></svg>'
      : "";
  el.innerHTML =
    '<div class="toast-ic">' + ring + '<svg class="toast-glyph" viewBox="0 0 24 24">' +
    (TOAST_ICONS[kind] || TOAST_ICONS.info) +
    '</svg></div><div class="toast-body"><div class="toast-title"></div>' +
    (rest ? '<div class="toast-text"></div>' : "") +
    '</div>' +
    (undoUrl ? '<button type="button" class="toast-undo">Скасувати</button>' : "") +
    '<button type="button" class="toast-close" aria-label="Закрити">×</button>' +
    (life > 0 ? '<i class="toast-life" style="animation-duration:' + life + 'ms"></i>' : "");
  el.querySelector(".toast-title").textContent = title;
  if (rest) el.querySelector(".toast-text").textContent = rest;

  const dismiss = () => {
    el.classList.remove("toast-in");
    el.classList.add("toast-out");
    window.setTimeout(() => el.remove(), 220);
  };
  el.querySelector(".toast-close").addEventListener("click", dismiss);

  // «Скасувати» — POST the undo endpoint via htmx so its own HX-Trigger toast
  // (успіх/помилка) is processed. The reverted row refreshes on the next queue
  // poll (~15s). Guard against a double-click while the request is in flight.
  const undoBtn = undoUrl && el.querySelector(".toast-undo");
  if (undoBtn) {
    undoBtn.addEventListener("click", () => {
      undoBtn.disabled = true;
      dismiss();
      if (window.htmx) {
        window.htmx.ajax("POST", undoUrl, { source: document.body, swap: "none" });
      }
    });
  }

  // Згори нові стають першими, знизу — останніми, щоб рух завжди йшов від краю.
  const pos = stack.dataset.toastPos || "tc";
  if (pos === "tc" || pos === "tr") stack.insertBefore(el, stack.firstChild);
  else stack.appendChild(el);

  if (life > 0) window.setTimeout(() => { if (el.parentNode) dismiss(); }, life);
  while (stack.children.length > TOAST_MAX) stack.firstChild.remove();
}

window.showToast = showToast;

// A "file by link" download adds an attachment and (maybe) STL files, but the
// per-row swap can't refresh the attachment list or the STL preview. The server
// fires mailFilesChanged; re-render the whole detail panel once, debounced so a
// "download all" of many links refreshes a single time after the last one.
let mailFilesRefreshTimer = null;
let mailCardRefreshInFlight = false;

// Перемалювати картку листа, НЕ зсунувши її (власник 18.10.26: «картка не
// має стрибати»). Свіжа картка приходить з УСІМ згорнутим, тож без цього
// розкритий список посилань (<details class="mc-dl">) схлопувався на сотні
// пікселів, прокрутка панелі обрізалась, а причини відмов у рядках посилань
// зникали — рядок знову виглядав «ще не качали». Тому зберігаємо: розкриті
// <details>, прокрутку панелі, вписане оператором і рядки посилань із
// помилкою (якщо свіжа картка не вважає їх уже скачаними).
function refreshMailCardKeepingPlace(id) {
  const detail = document.getElementById("mail-detail");
  const root = detail && detail.querySelector("[data-mail-id]");
  if (!root || !window.htmx || String(root.dataset.mailId) !== String(id)) return null;
  // Змінене оператором (клієнт, матеріал, к-сть) не має злетіти від
  // перемальовування: запамʼятати поля, чиє значення вже не те, що прийшло з
  // сервера (defaultValue), і повернути їх у свіжу картку.
  const edited = {};
  root.querySelectorAll("input[id]:not([type=checkbox]):not([type=hidden]), textarea[id]").forEach((el) => {
    if (el.value !== el.defaultValue) edited[el.id] = el.value;
  });
  const openDetails = [];
  root.querySelectorAll("details[class][open]").forEach((d) => openDetails.push(d.className));
  const failed = {};
  root.querySelectorAll(".linkrow.error[data-link-ref]").forEach((row) => {
    failed[row.dataset.linkRef] = row.outerHTML;
  });
  const scrollTop = detail.scrollTop;
  mailCardRefreshInFlight = true;
  return window.htmx
    .ajax("GET", `/mail/${id}?panel=1`, { target: "#mail-detail", swap: "innerHTML" })
    .then(() => {
      // Своп іде синхронно перед цим колбеком (мікрозадача до малювання), тож
      // проміжного згорнутого кадру оператор не бачить.
      Object.keys(edited).forEach((key) => {
        const el = document.getElementById(key);
        if (el) el.value = edited[key];
      });
      openDetails.forEach((cls) => {
        const d = detail.querySelector("details[class='" + cls.replace(/'/g, "\\'") + "']");
        if (d) d.open = true;
      });
      detail.querySelectorAll(".linkrow[data-link-ref]").forEach((row) => {
        const html = failed[row.dataset.linkRef];
        if (!html || row.classList.contains("handled")) return;
        const tpl = document.createElement("template");
        tpl.innerHTML = html.trim();
        const restored = tpl.content.firstElementChild;
        if (!restored) return;
        restored.classList.remove("htmx-request");
        restored.removeAttribute("disabled");
        row.replaceWith(restored);
        window.htmx.process(restored);
      });
      detail.scrollTop = scrollTop;
    })
    .finally(() => {
      mailCardRefreshInFlight = false;
    });
}

function scheduleMailFilesRefresh() {
  window.clearTimeout(mailFilesRefreshTimer);
  mailFilesRefreshTimer = window.setTimeout(() => {
    mailFilesRefreshTimer = null;
    // Ще качаються інші посилання («Скачати за посиланням» шле всі разом, і
    // вони закінчуються в різний час) — НЕ перемальовувати: своп викинув би
    // рядки, чий запит у дорозі, їхні відповіді вже не дійшли б до body (сигнал
    // з відірваного елемента не спливає), і файли, скачані пізніше, та їхнє
    // STL-прев'ю зʼявлялись би лише після F5 (власник 25.09.26). Чекаємо, поки
    // допрацює останнє, — і оновлюємо картку ОДИН раз.
    if (
      linkQueueBusy() ||
      mailCardRefreshInFlight ||
      document.querySelector("#mail-detail .linkrow.htmx-request")
    ) {
      scheduleMailFilesRefresh();
      return;
    }
    // Корінь картки «Стрічка» — .mailcard[data-mail-id]. Тут стояв селектор
    // старої картки з вкладками (.mail-seg), і після переходу на «Стрічку»
    // обробник мовчки нічого не робив: скачані за посиланням файли й прев'ю
    // зʼявлялись лише після F5 (власник 25.09.26).
    const root = document.querySelector("#mail-detail [data-mail-id]");
    if (!root) return;
    refreshMailCardKeepingPlace(root.dataset.mailId);
  }, 450);
}

document.body.addEventListener("mailFilesChanged", scheduleMailFilesRefresh);
// mail.js (лист докачався у фоні) оновлює картку цим самим шляхом, а не
// власним GET: інакше картка перемальовувалась посеред черги посилань.
window.kmScheduleMailCardRefresh = scheduleMailFilesRefresh;

// «Скачати за посиланням» — ЧЕРГОЮ, по LINK_PARALLEL файлів одночасно.
//
// Раніше кнопка будила всі рядки разом (`dl-all from:body`): лист із 18
// файлами Google Диску = 18 POST за раз (прод 08.10.26 01:35, лист 1050). Браузер
// тримає до одного сервера лише 6 зʼєднань, тож ВСІ інші запити сторінки —
// полли списку й дзеркала, кліки, відкриття листа — стояли в черзі за файлами,
// поки ті качались, і сторінка «зависала» (власник 08.10.26). Тепер у дорозі
// не більше двох скачувань, чотири зʼєднання лишаються сторінці.
//
// Черга тримає НЕ вузли DOM, а (лист, посилання): прод 16–17.10.26 — кожне
// натискання качало рівно 3–4 файли й зупинялось. Перший скачаний файл будив
// оновлення списку, а воно — перемальовування картки (mail.js), і решта черги
// лишалась на відірваних вузлах, які пропускались мовчки. Тепер рядок шукається
// в живій картці в момент запуску, а картку посеред черги не перемальовує
// ніхто (`window.kmScheduleMailCardRefresh` чекає, поки черга спорожніє).
//
// Уже скачані рядки (done/skip/handled) у чергу не йдуть — сервер однаково
// відповів би «такий файл уже є». Клік по ОДНОМУ рядку працює як був.
const LINK_PARALLEL = 2;
const linkQueue = [];
let linkInFlight = 0;
let linkBatch = null;

function linkQueueBusy() {
  return linkQueue.length > 0 || linkInFlight > 0;
}

function findLinkRow(mailId, ref) {
  const rows = document.querySelectorAll('#mail-detail .linkrow[data-link-mail="' + mailId + '"]');
  for (const row of rows) {
    if (row.dataset.linkRef === ref) return row;
  }
  return null;
}

function linkBatchSummary() {
  const batch = linkBatch;
  linkBatch = null;
  if (!batch || !window.showToast) return;
  let ok = 0;
  let failed = 0;
  batch.refs.forEach((ref) => {
    const row = findLinkRow(batch.mailId, ref);
    if (!row) return;
    if (row.matches(".done, .skip, .handled")) ok += 1;
    else failed += 1;
  });
  if (failed) {
    window.showToast(
      "Не скачано за посиланням: " + failed + " з " + (ok + failed) + " — причина в рядку, клік по ньому повторює",
      "error",
    );
  } else if (ok) {
    window.showToast("Скачано всі файли за посиланням (" + ok + ")", "success");
  }
}

function pumpLinkQueue() {
  while (linkInFlight < LINK_PARALLEL && linkQueue.length) {
    const item = linkQueue.shift();
    const row = findLinkRow(item.mailId, item.ref);
    // Лист закрито (відкрито інший) або рядок уже скачано / в дорозі.
    if (!row || !window.htmx || row.matches(".done, .skip, .handled, .htmx-request")) continue;
    linkInFlight += 1;
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      linkInFlight = Math.max(0, linkInFlight - 1);
      pumpLinkQueue();
    };
    // Події htmx запит шле на САМ рядок; після outerHTML-свопу він відірваний
    // і до body нічого не спливає (CLAUDE.md §14, шкала D3) — тому слухаємо на
    // рядку, плюс запасний таймер, щоб черга не стала навіки на загубленій події.
    ["htmx:afterRequest", "htmx:sendError", "htmx:timeout", "htmx:responseError"].forEach((name) => {
      row.addEventListener(name, done, { once: true });
    });
    window.setTimeout(done, HTMX_SLOW_TIMEOUT_MS + 5000);
    window.htmx.trigger(row, "dl-go");
  }
  if (!linkQueueBusy() && linkBatch) {
    // Відповідь останнього рядка ще свопається — підсумок після неї.
    window.setTimeout(linkBatchSummary, 50);
  }
}

document.body.addEventListener("dl-all", () => {
  const rows = document.querySelectorAll("#mail-detail .linkrow[data-link-ref]:not(.done):not(.skip):not(.handled)");
  rows.forEach((row) => {
    const item = { mailId: row.dataset.linkMail, ref: row.dataset.linkRef };
    if (row.classList.contains("htmx-request")) return;
    if (linkQueue.some((q) => q.mailId === item.mailId && q.ref === item.ref)) return;
    linkQueue.push(item);
  });
  const all = document.querySelectorAll("#mail-detail .linkrow[data-link-ref]");
  if (all.length) {
    linkBatch = { mailId: all[0].dataset.linkMail, refs: [...all].map((r) => r.dataset.linkRef) };
  }
  pumpLinkQueue();
});

// Дедлайн на HTMX-запит.
//
// htmx лишає `xhr.timeout` нулем — тобто «чекати стільки, скільки віддасть
// ОС». На обірваному Wi-Fi це хвилини: кнопка сидить у htmx-request, полл
// тримає зʼєднання, і жоден наш обробник помилки не спрацьовує, бо помилки
// формально ще немає. Другий оператор ходитиме по мережі, тож ця тиша стає
// щоденною. Звичайний запит у нас — локальна база й десяті долі секунди, тому
// 10 с вистачає з великим запасом, а після них htmx кине htmx:timeout і рука
// звільниться.
const HTMX_TIMEOUT_MS = 10000;

// Виняток — запити, довгі ЗА ПРИРОДОЮ, а не через мережу: перевірки звʼязку в
// налаштуваннях (IMAP, доступ до таблиці, проба мережевого шляху), OAuth (сам
// сервер чекає на згоду адміна до 180 с), скачування й розпакування вкладень,
// знімок з обладнання, обхід export по SMB. Дедлайн їм лишаємо теж, але вже
// не «розумний», а страхувальний: він рятує від вічного зависання, не рубаючи
// живу роботу. Новий довгий роут — сюди, інакше він обірветься на 10-й секунді
// з тостом про помилку.
const HTMX_SLOW_TIMEOUT_MS = 300000;
const HTMX_SLOW_PATHS = [
  // Увесь екран налаштувань: він адмінський і рідкісний, а майже кожна його
  // кнопка кудись стукає — дешевше дати запас цілому розділу, ніж вгадувати
  // поіменно, яка перевірка сьогодні довша за десять секунд.
  /^\/settings(?:\/|$)/,
  /^\/mail\/\d+\/(?:download-attachments|redownload|fetch-link|extract-archives|accept)$/,
  // Конвеєр: кілька листів підряд, кожен — перенос файлів по SMB і рядок у
  // таблиці; на 10-й секунді браузер кинув би тост про помилку, а сервер
  // тим часом приймав би далі.
  /^\/mail\/accept-batch$/,
  /^\/(?:furnaces|machines)\/refresh$/,
  /^\/handout\/cards$/,
  /^\/vyrobitok\/day-sync$/,
  // Відкриття теки в Провіднику: шлях — мережева шара, і мертвий хост
  // відповідає не швидше за ОС.
  /\/(?:open-)?folder$/,
];

if (window.htmx) window.htmx.config.timeout = HTMX_TIMEOUT_MS;

document.body.addEventListener("htmx:configRequest", (event) => {
  const detail = event.detail || {};
  const path = String(detail.path || "").split("?")[0];
  if (HTMX_SLOW_PATHS.some((re) => re.test(path))) {
    detail.timeout = HTMX_SLOW_TIMEOUT_MS;
  }
});

// Спрацьований дедлайн мусить бути чутним рівно так само, як 5xx нижче: htmx
// кидає на нього ОКРЕМУ подію (не responseError і не sendError), тож без цього
// обробника кнопка мовчала б — та сама пастка, від якої лікує наступний блок.
document.body.addEventListener("htmx:timeout", (event) => {
  const elt = event.detail && event.detail.elt;
  const trigger = (elt && elt.getAttribute && elt.getAttribute("hx-trigger")) || "";
  // Фоновий полл — мовчки: у нього вже є свій сигнал (перевірка пульсу), а
  // тост кожні 15 с перетворив би екран на стрічку однакових повідомлень.
  if (/every\s/.test(trigger)) return;
  showToast("Сервер не відповів вчасно — дію не виконано", "error");
});

// Провал HTMX-запиту мусить бути ЧУТНИМ.
//
// Сторінка помилки свідомо не віддається на HX-Request (вона зламала б
// розмітку, вставившись у середину таблиці) — але заміни в неї не було, тобто
// на черзі й у тріажі, де майже все ходить через HTMX, 500 не показував
// НІЧОГО. Оператор тисне «Взяти», сервер падає, кнопка мовчить. Це рівно та
// пастка, яку в цьому проєкті вже ловили з тихим провалом запису в таблицю:
// мовчазна помилка гірша за гучну, бо робота лишається «можна брати» для всіх
// інших і піде в повторне фрезерування.
document.body.addEventListener("htmx:responseError", (event) => {
  const detail = event.detail || {};
  const status = (detail.xhr && detail.xhr.status) || 0;
  // Фонові полли (черга кожні 15 с, смуга й секція печей — 30 с) НЕ мають
  // права нікуди вести й нічого показувати. Інакше одна протухла сесія
  // викидала б оператора зі сторінки посеред видачі — сам, без жодної його
  // дії, і з утраченим місцем у списку. Дію від полла відрізняємо за тим, що
  // полл ходить по таймеру: у htmx це `every …s` у hx-trigger.
  const elt = detail.elt;
  const trigger = (elt && elt.getAttribute && elt.getAttribute("hx-trigger")) || "";
  if (/every\s/.test(trigger)) return;

  // 401 — сесія скінчилась; тост тут нічого не дає, треба на вхід.
  if (status === 401) { window.location.href = "/login"; return; }
  const what = status ? " (код " + status + ")" : "";
  showToast("Дію не виконано" + what + " — спробуйте ще раз", "error");
});

// Мережа обірвалась посеред дії — окремо від 5xx: тут винен не застосунок, і
// порада інша.
document.body.addEventListener("htmx:sendError", (event) => {
  // Та сама межа: обрив зв'язку на фоновому поллі вже має свій сигнал —
  // тост «Втрачено зв'язок» від перевірки пульсу. Другий тост кожні 15 секунд
  // перетворив би екран на стрічку однакових повідомлень.
  const elt = event.detail && event.detail.elt;
  const trigger = (elt && elt.getAttribute && elt.getAttribute("hx-trigger")) || "";
  if (/every\s/.test(trigger)) return;
  showToast("Немає зв'язку із застосунком — дію не виконано", "error");
});

// HTMX fires a DOM event named after each key in the response's HX-Trigger
// header. The server sends {"toast": {...}} for anything the operator must see.
document.body.addEventListener("toast", (event) => {
  const d = (event && event.detail) || {};
  showToast(d.message || d.value || "", d.kind || "info", undefined, d.undoUrl);
});

// «Спокійне оновлення» (власник 01.10.26, вигляд D3 «шкала-блюпринт», 44 px;
// CSS — static/css/loader.css). Сторінка під час оновлення НЕ змінюється:
// вміст області лишається на місці й лише пригасає, а по центру — шкала. Лише
// на ДІЇ людини: елемент або його предок несе `data-kload="<селектор області>"`
// (або `data-kload="self"` — маленька шкала в самій кнопці). Фонові полли
// (`every …` у hx-trigger) не показують нічого ніколи: оператор дивиться на
// чергу весь день, і шкала щопівхвилини тягнула б погляд від лотка.
// Поява — з затримкою в CSS (300 мс): швидка відповідь не блимає взагалі.
const KLOAD_SVG = (() => {
  let ticks = "";
  for (let i = 0; i < 12; i += 1) {
    // Затримка від’ємна: кожна риска стартує посеред свого циклу, тож світло
    // біжить по колу за годинниковою стрілкою з першого ж кадру.
    const delay = (-(12 - i) / 12 * 1.1).toFixed(3);
    ticks += '<line x1="0" y1="-9.5" x2="0" y2="-16.5" transform="rotate(' + i * 30 +
      ')" style="animation-delay:' + delay + 's"/>';
  }
  let minor = "";
  for (let i = 0; i < 60; i += 1) {
    if (i % 5 === 0) continue;
    minor += '<line x1="0" y1="-19" x2="0" y2="-20.2" transform="rotate(' + i * 6 + ')"/>';
  }
  return '<svg class="kload" viewBox="-22 -22 44 44" aria-hidden="true">' +
    '<circle class="kload-ring" r="20.5"/><g class="kload-minor">' + minor + "</g>" + ticks + "</svg>";
})();

const kloadActive = new Set();

function kloadHostFor(elt) {
  const owner = elt && elt.closest && elt.closest("[data-kload]");
  if (!owner) return null;
  const sel = owner.getAttribute("data-kload");
  if (sel === "self") return owner;
  return sel ? document.querySelector(sel) : null;
}

function kloadStart(host) {
  if (!host) return;
  const mini = host.getAttribute("data-kload") === "self";
  if (!host.querySelector(":scope > .kload-veil")) {
    host.insertAdjacentHTML("beforeend",
      '<span class="kload-veil" aria-hidden="true"><span class="kload-puck">' + KLOAD_SVG + "</span></span>");
  }
  host.classList.add("kload-host", "is-loading");
  if (mini) host.classList.add("kload-mini");
  host.setAttribute("aria-busy", "true");
  kloadActive.add(host);
  // Запобіжник: відповідь могла не прийти зовсім (обрив, вкладку закрили).
  // Вічно пригаслий список гірший за відсутню шкалу.
  clearTimeout(host._kloadTimer);
  host._kloadTimer = setTimeout(() => kloadStop(host), 30000);
}

function kloadStop(host) {
  if (!host) return;
  clearTimeout(host._kloadTimer);
  host.classList.remove("is-loading");
  host.removeAttribute("aria-busy");
  kloadActive.delete(host);
}

function kloadStopAll() {
  [...kloadActive].forEach(kloadStop);
}

// Шкала належить ЗАПИТУ, а не сторінці: фоновий полл, що завершився посеред
// дії оператора (навантаження ПК — кожні 4 с), не має її знімати.
const kloadByXhr = new WeakMap();

// Два кліки підряд по фільтрах (рецензія 01.10.26): шкалу знімає лише
// ОСТАННІЙ запит області. Перша відповідь, що прийшла раніше, інакше знімала
// пригасання, поки друга ще в дорозі, — і на мить світився старий список.
function kloadFinish(xhr) {
  const host = xhr && kloadByXhr.get(xhr);
  if (!host) return;
  kloadByXhr.delete(xhr);
  if (host._kloadLatest === xhr) kloadStop(host);
}

function kloadStopFor(event) {
  kloadFinish(event.detail && event.detail.xhr);
}

document.body.addEventListener("htmx:beforeRequest", (event) => {
  const elt = event.detail && event.detail.elt;
  const trigger = (elt && elt.getAttribute && elt.getAttribute("hx-trigger")) || "";
  if (/every\s/.test(trigger)) return;
  const host = kloadHostFor(elt);
  if (!host) return;
  kloadStart(host);
  const xhr = event.detail.xhr;
  if (!xhr) return;
  kloadByXhr.set(xhr, host);
  host._kloadLatest = xhr;
  // Запасний вихід — сам запит, а не події htmx. Події йдуть від елемента, з
  // якого стартував запит, і коли того вже немає в документі (другий клік по
  // фільтру: перша відповідь замінила смугу фільтрів разом із посиланням),
  // до body вони не доходять — шкала висіла б до 30 с (спіймано наживо
  // 01.10.26). Так само для дій без заміни (`hx-swap="none"`): afterSettle
  // там не буває. `loadend` настає завжди (успіх, помилка, переривання);
  // 350 мс — заміна вже на місці (settle ~20 мс, View Transition — кадр-два).
  xhr.addEventListener("loadend", () => setTimeout(() => kloadFinish(xhr), 350));
});
// Звичайний шлях — одразу, щойно новий вміст на місці (afterSettle), щоб між
// «зняли пригасання» і «прийшли нові дані» не було кадру зі старими даними
// в повну яскравість. Провал — одразу (заміни не буде).
document.body.addEventListener("htmx:afterSettle", kloadStopFor);
document.body.addEventListener("htmx:afterRequest", (event) => {
  if (!(event.detail || {}).successful) kloadStopFor(event);
});

// Звичайні переходи (дні видачі, «Синхронізувати» — повна сторінка, не htmx):
// шкала живе від кліку до появи нової сторінки. Ctrl/середня кнопка відкриває
// нову вкладку — тут сторінка лишається, і шкали не має бути.
document.addEventListener("click", (event) => {
  if (event.defaultPrevented || event.button !== 0) return;
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest && event.target.closest("a[href]");
  if (!link || link.target === "_blank" || link.hasAttribute("download")) return;
  if (link.closest("[hx-boost='true']") || link.hasAttribute("hx-get")) return;
  const host = kloadHostFor(link);
  if (host) kloadStart(host);
});
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (event.defaultPrevented || !form || form.hasAttribute("hx-post") || form.hasAttribute("hx-get")) return;
  // Нова вкладка — ця сторінка лишається, шкалі не буде кому зникнути.
  const target = (event.submitter && event.submitter.getAttribute("formtarget")) || form.target;
  if (target === "_blank") return;
  const host = kloadHostFor(form);
  if (host) kloadStart(host);
});
// Смуги верстатів і Sisma над тріажем пошти (mail_triage.html): їхня висота
// міняється (кількість верстатів, перенос у два ряди, вимкнено в шестерні),
// а панелі пошти мусять закінчуватись у межах екрана. Висоту обгортки
// віддаємо в CSS-змінну --m-strips-h (v2a_mail.css). Обгортка не свапається
// (свапаються смуги всередині), тож один спостерігач на всю сторінку.
(function watchMailStrips() {
  const wrap = document.querySelector(".mailv2 .m-machines");
  const page = wrap && wrap.closest(".mailv2");
  if (!wrap || !page || !window.ResizeObserver) return;
  const apply = () => page.style.setProperty("--m-strips-h", wrap.offsetHeight + "px");
  new ResizeObserver(apply).observe(wrap);
  apply();
})();

// Повернення «Назад» віддає сторінку з кешу браузера разом зі шкалою.
window.addEventListener("pageshow", (event) => { if (event.persisted) kloadStopAll(); });

// Liquid segmented toggle for the mail-download mode. Shared by /settings and
// the /mail triage header (same markup, one handler). The endpoint blindly
// flips, so only a click on the INACTIVE side posts. The glass pill slides
// instantly (optimistic); the POST persists; on failure the state reverts so
// the UI never lies about what the server holds. No-JS falls back to nothing
// here (admin, localhost, JS always on) — the compact form used to flip on
// submit, but the animated glass toggle is JS-driven by design.
(function initDownloadToggles() {
  const segs = document.querySelectorAll("[data-dl-toggle]");
  if (!segs.length) return;

  segs.forEach((seg) => {
    seg.querySelectorAll(".dl-seg-opt").forEach((btn) => {
      btn.addEventListener("click", () => {
        const want = btn.dataset.val;
        if (want === seg.dataset.state || seg.classList.contains("is-busy")) return;

        const prev = seg.dataset.state;
        setSeg(seg, want);
        seg.classList.add("is-busy");

        fetch("/settings/mail-download/toggle", {
          method: "POST",
          headers: { "X-Requested-With": "fetch" },
        })
          .then((r) => {
            if (!(r.ok || r.status === 303)) throw new Error("HTTP " + r.status);
            if (window.showToast) {
              window.showToast(
                want === "all"
                  ? "Скачуються всі вкладення"
                  : "Скачуються лише довірені відправники",
                "success"
              );
            }
          })
          .catch(() => {
            setSeg(seg, prev);
            if (window.showToast) window.showToast("Не вдалося змінити режим", "error");
          })
          .finally(() => seg.classList.remove("is-busy"));
      });
    });
  });

  function setSeg(seg, state) {
    seg.dataset.state = state;
    seg.querySelectorAll(".dl-seg-opt").forEach((b) => {
      b.setAttribute("aria-pressed", b.dataset.val === state ? "true" : "false");
    });
    // Settings section: keep its status badge and explanatory paragraph honest.
    const sec = seg.closest(".scon-sec");
    if (sec) {
      sec.dataset.dlState = state;
      const badge = sec.querySelector(".wizard-step-head .connection-state");
      if (badge) {
        badge.textContent = state === "all" ? "Скачує всі" : "Лише довірені";
        badge.classList.toggle("connection-state-ready", state === "all");
      }
    }
  }
})();

// ── Системні тригери спливаючих сповіщень ───────────────────────────────
// Порівнюємо знімок /api/notify-state із попереднім і піднімаємо тост лише на
// ПЕРЕХОДІ (ok → error, кількість зросла). Пропущений опит нічого не «догоняє»
// — наступний просто відображає реальність, тому старий алерт не спливе двічі.
// Перелік увімкнених тригерів задається в Налаштуваннях і приїжджає в
// data-notify-events на .toast-stack.
(function initNotifyTriggers() {
  const stack = document.getElementById("toast-stack");
  if (!stack) return;
  const enabled = new Set((stack.dataset.notifyEvents || "").split(",").filter(Boolean));
  // Без увімкнених подій опитування раніше не запускалось узагалі. Тепер те
  // саме опитування оновлює живі бейджі рейки (`applyRailLive`, 05.10.26), тож
  // воно йде завжди, а тости й далі гейтить `fire` — вимкнена подія мовчить.

  // Follows the sync-speed preset (data-notify-poll, seconds): on Турбо the
  // "технік змінив роботу" alert lands in ~5s, not a fixed 30s. Clamped so a
  // bad value can't hammer the endpoint or stall the alert.
  const pollSec = parseInt(stack.dataset.notifyPoll, 10);
  const POLL_MS = Math.min(60, Math.max(5, Number.isFinite(pollSec) ? pollSec : 15)) * 1000;
  let prev = null;          // перший опит лише запам'ятовує базу, без тостів
  let offlineShown = false;

  // Ключ події їде далі у showToast: у вигляді «Аврора» він вирішує канал
  // (збої → кромка, решта → картка). Гейт лишається тут і тільки тут —
  // вимкнена в Налаштуваннях подія не з'явиться в жодному каналі.
  function fire(event, message, kind) {
    if (enabled.has(event)) showToast(message, kind, undefined, undefined, { event });
  }

  function plural(n, one, few, many) {
    const m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
    return many;
  }

  // ── Живі бейджі рейки (власник 05.10.26: «на сторінці пошти не бачу, що
  // зʼявилась робота в лабораторії») ──────────────────────────────────────
  // Число «Черги» (сьогоднішня лабораторія, «можна брати») і «Нових з пошти»
  // оновлюються з цього ж опитування, без зайвих запитів. «+N нових» — id робіт,
  // яких оператор ще не бачив у черзі; «побачене» живе в localStorage браузера
  // (зручність одного робочого місця, не стан для всіх). Відкрив чергу —
  // побачив (перший знімок на сторінці черги). Далі, поки черга відкрита,
  // нові стають побаченими лише коли вікно у фокусі: поверх може бути Sum3D,
  // і тоді позначка має лишитись.
  const SEEN_KEY = "queueSeenIds";
  const baseTitle = document.title.replace(/^\(\d+\)\s+/, "");
  let lastIds = null;
  let queueOpened = false;  // перший знімок на сторінці черги вже позначено

  // Через KMStore (storage.js): префікс версії й приватний режим — там.
  function readSeen() {
    try {
      const raw = window.KMStore ? window.KMStore.get(SEEN_KEY) : null;
      return raw === null || raw === undefined ? null : new Set(JSON.parse(raw));
    } catch (e) {
      return null;
    }
  }

  function writeSeen(ids) {
    try {
      if (window.KMStore) window.KMStore.set(SEEN_KEY, JSON.stringify(ids));
    } catch (e) { /* сховище недоступне — позначка просто не тримається */ }
  }

  function onQueuePage() {
    return !!document.querySelector('.rail-nav-item.is-active[href="/"]');
  }

  function setBadge(el, n) {
    const before = parseInt(el.textContent, 10) || 0;
    el.textContent = String(n);
    el.hidden = !n;
    if (n > before && !el.hidden) {
      el.classList.remove("is-bump");
      void el.offsetWidth;  // перезапуск анімації, якщо клас уже стояв
      el.classList.add("is-bump");
      window.setTimeout(() => el.classList.remove("is-bump"), 2000);
    }
  }

  function applyRailLive(s) {
    if (typeof s.mail_pending === "number") {
      document.querySelectorAll('[data-live="mail"]').forEach((el) => setBadge(el, s.mail_pending));
    }
    const ids = Array.isArray(s.can_take_ids) ? s.can_take_ids : null;
    if (!ids) return;
    lastIds = ids;
    document.querySelectorAll('[data-live="queue"]').forEach((el) => {
      setBadge(el, ids.length);
      el.title = "Лабораторія сьогодні — можна брати: " + ids.length;
    });
    let seen = readSeen();
    // Перший запуск у цьому браузері — усе наявне вважаємо баченим, інакше
    // «+N» показав би всі сьогоднішні роботи як нові.
    const onQueue = onQueuePage();
    if (seen === null || (onQueue && (!queueOpened || document.hasFocus()))) {
      queueOpened = queueOpened || onQueue;
      writeSeen(ids);
      seen = new Set(ids);
    }
    const fresh = ids.filter((id) => !seen.has(id)).length;
    document.querySelectorAll('[data-live="queue-new"]').forEach((el) => {
      el.textContent = "+" + fresh;
      el.hidden = !fresh;
    });
    document.title = fresh ? "(" + fresh + ") " + baseTitle : baseTitle;
  }

  // Власне вікно-сповіщення KuubMill (05.10.26) вирішує на сервері, чи
  // показуватись, — йому треба знати, що бачить людина: сторінку, видимість
  // вкладки й фокус. Звіт іде з кожним опитуванням; сервер бере його лише з
  // браузера на ПК цеху (петля).
  function presenceQuery() {
    const page = onQueuePage() ? "queue"
      : document.querySelector('.rail-nav-item.is-active[href="/mail"]') ? "mail" : "other";
    return "?page=" + page +
      "&vis=" + (document.hidden ? "0" : "1") +
      "&focus=" + (document.hasFocus() ? "1" : "0") +
      "&origin=" + encodeURIComponent(window.location.origin);
  }

  // Повернувся у вікно з чергою — нові одразу стають побаченими, не чекаючи
  // наступного опитування.
  window.addEventListener("focus", () => {
    if (lastIds && onQueuePage()) applyRailLive({ can_take_ids: lastIds });
  });

  async function poll() {
    let s;
    try {
      const r = await fetch("/api/notify-state" + presenceQuery(), { headers: { "X-Requested-With": "fetch" } });
      // 401/403 — це «ще не увійшли», а не «застосунок упав». Без цієї гілки
      // сторінка входу сама собі повідомляла, що зв'язок втрачено: сервер
      // живий, просто сесії ще немає. Опитування там і не потрібне — нема
      // чого сповіщати, поки нема оператора.
      if (r.status === 401 || r.status === 403) {
        stop();
        return;
      }
      if (!r.ok) throw new Error("HTTP " + r.status);
      s = await r.json();
    } catch (e) {
      // Застосунок не відповідає — сам себе показати він не може, тому це
      // єдиний тригер, який визначається на клієнті.
      if (!offlineShown) {
        offlineShown = true;
        fire("offline", "Втрачено зв'язок із застосунком. Дані на екрані могли застаріти — перевірте, чи працює KuubMill.", "error");
      }
      return;
    }
    if (offlineShown) {
      offlineShown = false;
      fire("sheet_recovered", "Зв'язок із застосунком відновлено.", "success");
    }
    applyRailLive(s);

    if (prev) {
      if (prev.sheet !== "error" && s.sheet === "error") {
        fire("sheet_error", "Google Таблиця не відповідає. " + (s.sheet_label || "Черга не оновлюється."), "error");
      }
      if (prev.mail !== "error" && s.mail === "error") {
        fire("mail_error", "Пошта не відповідає. " + (s.mail_label || "Нові листи не надходять."), "error");
      }
      if ((prev.sheet === "error" && s.sheet !== "error") || (prev.mail === "error" && s.mail !== "error")) {
        fire("sheet_recovered", "Синхронізація відновлена.", "success");
      }
      // Тост «нові роботи» СВІДОМО вимкнено (05.09.26): s.orders — це РОЗМІР
      // черги (status != видано), тож повернення «видано»→«нове» (повернули
      // синю заливку / зняли галочку) роздувало його й показувало неіснуючі
      // «нові роботи». Повернути можна разом із фіксом підрахунку — коли
      // orders рахуватиме появу роботи, а не розмір черги. Подію також прибрано
      // зі списку в settings_store.NOTIFY_EVENTS.
      if (s.mail_pending > prev.mail_pending) {
        const n = s.mail_pending - prev.mail_pending;
        fire("new_mail", n + " " + plural(n, "новий лист", "нові листи", "нових листів") + " у тріажі.", "info");
      }
      // Технік виправив рядок, який оператор міг уже читати. Це попередження,
      // а не інфо: фрезерувати за старою версією = брак, за який платить лаба.
      if (s.changed > prev.changed) {
        const n = s.changed - prev.changed;
        fire(
          "sheet_changed",
          n + " " + plural(n, "роботу", "роботи", "робіт") +
            " змінив технік у таблиці. Позначені в черзі — перевірте перед фрезеруванням.",
          "warning"
        );
      }
      // Записка передачі зміни. Чесно про межу: `prev` живе в пам'яті вкладки,
      // тож тост спрацює лише якщо записку написали, поки застосунок уже
      // відкритий. Сценарій «прийшов о 08:00, відкрив свіжу сторінку» він не
      // покриває за побудовою — там працюють картка на черзі й бейдж у рейці.
      if (s.shift > prev.shift) {
        const n = s.shift - prev.shift;
        fire(
          "shift",
          n + " " + plural(n, "нова записка", "нові записки", "нових записок") +
            " передачі зміни. Відкрийте «Зміна».",
          "warning"
        );
      }
      // «Можна брати»: технік доклав шлях до папки. Рахуємо СТАН готовності
      // (job_code є, Sum3D порожній), а не розмір черги — саме через розмір
      // старий `new_orders` показував роботи, яких немає, і був прибраний.
      // З 05.10.26 — ті самі id, що бейдж «Черга» (сьогоднішня лабораторія):
      // число в тості й у рейці однакове, а нова — та, якої не було в
      // попередньому знімку (взяли одну, прийшла інша — тост теж буде).
      const prevIds = new Set(Array.isArray(prev.can_take_ids) ? prev.can_take_ids : []);
      const arrived = (Array.isArray(s.can_take_ids) ? s.can_take_ids : []).filter((id) => !prevIds.has(id));
      if (arrived.length) {
        const n = arrived.length;
        fire(
          "ready_to_take",
          n + " " + plural(n, "роботу", "роботи", "робіт") + " можна брати — технік доклав шлях до папки.",
          "info"
        );
      }
      // Рядок зник із таблиці. archived_at ставить лише синк, коли рядка не
      // знайшлось; retention чергу лише фільтрує за датою і нічого не штампує.
      if (s.deleted > prev.deleted) {
        const n = s.deleted - prev.deleted;
        fire(
          "row_deleted",
          n + " " + plural(n, "рядок", "рядки", "рядків") + " " +
            plural(n, "зник", "зникли", "зникло") + " з таблиці. " +
            plural(n, "Робота перейшла", "Роботи перейшли", "Роботи перейшли") + " в Архів, файли на місці.",
          "warning"
        );
      }
      if (s.update && s.update !== prev.update) {
        fire("update_available", "Доступне оновлення v" + s.update + ". Встановити можна в Налаштуваннях.", "warning");
      }
    }
    prev = s;
  }

  let timer = null;
  function stop() {
    if (timer !== null) {
      window.clearInterval(timer);
      timer = null;
    }
  }

  poll();
  timer = window.setInterval(poll, POLL_MS);
})();

// ── Ліве меню: «магнітний фокус» + підказки у згорнутому режимі ─────────
// Пляма світла під курсором — це дві CSS-змінні на пункті (--mx/--my), сам
// градієнт малює ::after у base.css. Слухач один, делегований на rail, щоб не
// вішати pointermove на кожен пункт.
// Підказка — один спільний елемент на <body>: rail має overflow-y:auto, тож
// будь-який виступ убік усередині нього обрізався б.
(function initRailFocus() {
  const rail = document.querySelector(".topbar-user");
  if (!rail) return;

  rail.addEventListener("pointermove", (event) => {
    const item = event.target.closest(".rail-nav-item");
    if (!item) return;
    const r = item.getBoundingClientRect();
    item.style.setProperty("--mx", event.clientX - r.left + "px");
    item.style.setProperty("--my", event.clientY - r.top + "px");
  });

  let tip = null;
  const showTip = (item) => {
    if (!document.body.classList.contains("rail-collapsed")) return;
    const label = item.querySelector(".rail-label");
    if (!label) return;
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "rail-tip";
      tip.setAttribute("role", "tooltip");
      document.body.appendChild(tip);
    }
    tip.textContent = label.textContent.trim();
    const r = item.getBoundingClientRect();
    tip.style.left = r.right + 10 + "px";
    tip.style.top = r.top + r.height / 2 + "px";
    tip.style.marginTop = "-14px";
    requestAnimationFrame(() => tip.classList.add("is-on"));
  };
  const hideTip = () => { if (tip) tip.classList.remove("is-on"); };

  rail.addEventListener("pointerover", (event) => {
    const item = event.target.closest(".rail-nav-item");
    if (item) showTip(item);
  });
  rail.addEventListener("pointerout", (event) => {
    if (!event.relatedTarget || !event.relatedTarget.closest(".rail-nav-item")) hideTip();
  });
  rail.addEventListener("focusin", (event) => {
    const item = event.target.closest(".rail-nav-item");
    if (item) showTip(item);
  });
  rail.addEventListener("focusout", hideTip);
  // Розгортання/згортання rail миттєво знімає підказку, щоб вона не «зависла».
  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-rail-collapse]")) hideTip();
  });
})();

// ── Вибір теки клієнта в export (картка клієнта, власник 25.09.26) ──────────
// Вікно тек у CRM замість системного Провідника: працює з другого ПК по мережі
// й не випускає за межі export. Список і пошук — у браузері (назви вже в
// розмітці); вміст теки — htmx `/clients/export-peek` на першому розгортанні;
// «Обрати» вписує назву в поле форми й зберігає ту саму формою (htmx чи ні —
// як і кнопка «Зберегти»). Делеговано: картка приходить і фрагментом, і сторінкою.
document.addEventListener("input", (event) => {
  const search = event.target.closest && event.target.closest("[data-fp-search]");
  if (!search) return;
  const body = search.closest(".fp-body");
  const q = search.value.trim().toLowerCase();
  let shown = 0;
  body.querySelectorAll(".fp-item").forEach((item) => {
    const hit = !q || (item.dataset.fpName || "").includes(q);
    item.hidden = !hit;
    if (hit) shown += 1;
  });
  const none = body.querySelector("[data-fp-none]");
  if (none) none.hidden = shown > 0;
});

document.addEventListener("click", (event) => {
  const toggle = event.target.closest && event.target.closest("[data-fp-toggle]");
  if (toggle) {
    const item = toggle.closest(".fp-item");
    const peek = item && item.querySelector(".fp-peek");
    if (peek) {
      peek.hidden = !peek.hidden;
      item.classList.toggle("is-open", !peek.hidden);
    }
    return;
  }
  const choose = event.target.closest && event.target.closest("[data-fp-choose]");
  if (!choose) return;
  const sec = choose.closest(".cp-sec");
  const form = sec && sec.querySelector("form.cp-folder");
  const input = form && form.querySelector('[name="export_folder_name"]');
  if (!input) return;
  input.value = choose.dataset.fpChoose || "";
  choose.textContent = "Зберігаю…";
  if (form.requestSubmit) form.requestSubmit();
  else form.submit();
});

// Відкрили вікно тек — курсор одразу в пошук (toggle не спливає — перехоплення).
document.addEventListener("toggle", (event) => {
  const box = event.target;
  if (!box.matches || !box.matches("details[data-fp]") || !box.open) return;
  const search = box.querySelector("[data-fp-search]");
  if (search) search.focus();
}, true);

/* ── Віджет «Світло» в шапці: клік відкриває сітку годин ──
   Стан «відкрито» живе класом на body, а не у віджеті: полл замінює віджет
   цілком раз на хвилину, і відкрита сітка інакше закривалась би під руками. */
(function () {
  "use strict";
  var OPEN = "power-open";
  function sync() {
    var head = document.querySelector("[data-power-toggle]");
    if (head) head.setAttribute("aria-expanded", document.body.classList.contains(OPEN) ? "true" : "false");
  }
  function close() {
    if (!document.body.classList.contains(OPEN)) return;
    document.body.classList.remove(OPEN);
    sync();
  }
  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!(target instanceof Element)) return;
    if (target.closest("[data-power-toggle]")) {
      document.body.classList.toggle(OPEN);
      sync();
    } else if (!target.closest("#power-widget")) {
      close();
    }
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") close();
  });
  document.body.addEventListener("htmx:afterSettle", function (event) {
    if (event.target && event.target.id === "power-widget") sync();
  });
})();
