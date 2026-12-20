// Bulk entry: add more grid rows, tick or untick all review rows, dim unticked rows.
(function () {
  "use strict";
  const form = document.getElementById("bulk-form");
  if (!form) return;
  const count = document.getElementById("bulk-count");
  const MAX = 200;

  const add = form.querySelector("[data-add-rows]");
  if (add) {
    add.hidden = false;
    add.addEventListener("click", function () {
      const rows = form.querySelectorAll(".bulk-row[data-row]");
      const last = rows[rows.length - 1];
      let n = rows.length;
      for (let k = 0; k < 10 && n < MAX; k++, n++) {
        const row = last.cloneNode(true);
        row.classList.remove("bad");
        row.querySelectorAll(".bulk-msg").forEach(function (m) { m.remove(); });
        row.querySelectorAll("input, select").forEach(function (el) {
          el.name = el.name.replace(/\d+$/, String(n));
          if (el.hasAttribute("data-keep")) return;
          if (el.tagName === "SELECT") el.selectedIndex = 0; else el.value = "";
        });
        last.parentNode.appendChild(row);
      }
      count.value = String(n);
      if (n >= MAX) add.hidden = true;
    });
  }

  function sync(box) {
    const row = box.closest(".bulk-row");
    if (row) row.classList.toggle("off", !box.checked);
  }
  form.addEventListener("change", function (e) {
    if (e.target.matches(".keep input")) sync(e.target);
  });
  document.querySelectorAll("[data-tick]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const on = btn.getAttribute("data-tick") === "all";
      form.querySelectorAll(".keep input").forEach(function (b) { b.checked = on; sync(b); });
    });
  });
})();
