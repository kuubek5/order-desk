// «Обладнання» (equipment.html): відкрити/закрити бокову панель запису.
// Решту робить HTMX і сервер.
(function () {
  "use strict";

  function drawer() {
    return document.getElementById("eqp-drawer");
  }

  function openDrawer() {
    var d = drawer();
    if (!d) return;
    d.hidden = false;
    var first = d.querySelector("[data-eqp-autofocus]");
    if (first) first.focus();
  }

  function closeDrawer() {
    var d = drawer();
    if (!d) return;
    d.hidden = true;
    d.innerHTML = "";
  }

  // Вміст панелі приходить із сервера (новий запис / правка / помилка вводу) —
  // кожен такий свап означає «панель має бути відкрита».
  document.body.addEventListener("htmx:afterSwap", function (event) {
    if (event.detail && event.detail.target && event.detail.target.id === "eqp-drawer") openDrawer();
  });

  // Збережено: сервер шле HX-Trigger `eqp-drawer-close`.
  document.body.addEventListener("eqp-drawer-close", closeDrawer);

  // Фільтр «Потребує ТО»: ховає решту списку. Список приходить заново
  // out-of-band після кожної дії — стан тримаємо тут і накладаємо знову.
  var needOnly = false;

  function applyNeed() {
    var list = document.getElementById("eqp-list");
    if (!list) return;
    var chip = list.querySelector("[data-eqp-need]");
    if (!chip) needOnly = false;
    list.classList.toggle("is-need", needOnly);
    if (chip) chip.setAttribute("aria-pressed", needOnly ? "true" : "false");
  }

  document.body.addEventListener("htmx:afterSettle", applyNeed);

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-eqp-close]")) closeDrawer();
    if (event.target.closest("[data-eqp-need]")) {
      needOnly = !needOnly;
      applyNeed();
    }
  });

  document.addEventListener("keydown", function (event) {
    var d = drawer();
    if (event.key === "Escape" && d && !d.hidden) closeDrawer();
  });

})();
