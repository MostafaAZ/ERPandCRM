/* Pipeline board: drag and drop, arrow keys on a focused card, and the
   "Move to" menu all post the new stage. The page then reloads so the stage
   totals are right, and focus returns to the moved card. */
(function () {
  const board = document.querySelector("[data-board]");
  if (!board) return;
  const csrf = board.dataset.csrf;
  const status = document.querySelector("[data-board-status]");
  const lanes = () => Array.from(board.querySelectorAll(".lane-body"));
  const laneName = (lane) => lane.closest(".lane").getAttribute("aria-label");

  async function move(card, lane) {
    if (!lane || card.parentElement === lane) return;
    const from = card.parentElement;
    lane.prepend(card);
    const body = new FormData(); body.append("stage", lane.dataset.stage);
    const r = await fetch(`/crm/leads/${card.dataset.id}/stage/`, {
      method: "POST", body, headers: {"X-CSRFToken": csrf, "X-Requested-With": "fetch"}});
    if (!r.ok) {
      from.prepend(card);
      let msg = "The move was refused.";
      try { msg = (await r.json()).error || msg; } catch (err) { /* keep default */ }
      if (status) status.textContent = msg;
      alert(msg);
      card.focus();
      return;
    }
    sessionStorage.setItem("crm-board-focus", card.dataset.id);
    sessionStorage.setItem("crm-board-said", `Moved to ${laneName(lane)}.`);
    window.location.reload();
  }

  let dragged = null;
  board.querySelectorAll(".deal[draggable=true]").forEach((card) => {
    card.addEventListener("dragstart", (e) => {
      dragged = card; card.classList.add("dragging");
      e.dataTransfer.setData("text/plain", card.dataset.id);
    });
    card.addEventListener("dragend", () => card.classList.remove("dragging"));
    card.addEventListener("keydown", (e) => {
      if (e.target !== card) return;
      if (e.key === "Enter") { card.querySelector(".deal-title").click(); return; }
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const all = lanes();
      const i = all.indexOf(card.parentElement);
      const rtl = document.documentElement.dir === "rtl";
      const step = (e.key === "ArrowRight") !== rtl ? 1 : -1;
      const target = all[i + step];
      if (target && target.dataset.won === "1") {
        if (!confirm(`Mark this opportunity as won?`)) return;
      }
      move(card, target);
    });
  });
  board.querySelectorAll("[data-move-to]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      const card = btn.closest(".deal");
      move(card, board.querySelector(`.lane-body[data-stage="${btn.dataset.moveTo}"]`));
    });
  });
  lanes().forEach((lane) => {
    lane.addEventListener("dragover", (e) => { e.preventDefault(); lane.classList.add("drop-hover"); });
    lane.addEventListener("dragleave", () => lane.classList.remove("drop-hover"));
    lane.addEventListener("drop", (e) => {
      e.preventDefault(); lane.classList.remove("drop-hover");
      if (dragged) move(dragged, lane);
    });
  });
  board.parentElement.querySelectorAll("[data-toggle-add]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const form = document.getElementById(btn.dataset.toggleAdd);
      form.hidden = !form.hidden;
      btn.setAttribute("aria-expanded", String(!form.hidden));
      if (!form.hidden) form.querySelector("input:not([type=hidden])").focus();
    });
  });
  const focusId = sessionStorage.getItem("crm-board-focus");
  if (focusId) {
    sessionStorage.removeItem("crm-board-focus");
    const card = board.querySelector(`.deal[data-id="${focusId}"]`);
    if (card) { card.focus(); card.scrollIntoView({block: "nearest", inline: "nearest"}); }
    if (status) status.textContent = sessionStorage.getItem("crm-board-said") || "";
    sessionStorage.removeItem("crm-board-said");
  }
})();

/* Filters that apply as soon as a choice changes (search: press Enter). */
document.querySelectorAll("form[data-autosubmit]").forEach((form) => {
  form.addEventListener("change", (e) => {
    if (e.target.type === "search" || e.target.type === "text") return;
    form.requestSubmit ? form.requestSubmit() : form.submit();
  });
});

/* Check in at a route stop: send the phone's position when the rep allows it. */
document.querySelectorAll("form[data-checkin]").forEach((form) => {
  form.addEventListener("submit", (e) => {
    if (form.dataset.located || !navigator.geolocation) return;
    e.preventDefault();
    const btn = form.querySelector("button"); if (btn) btn.disabled = true;
    const send = () => { form.dataset.located = "1"; form.submit(); };
    navigator.geolocation.getCurrentPosition((pos) => {
      form.querySelector("[name=lat]").value = pos.coords.latitude.toFixed(6);
      form.querySelector("[name=lon]").value = pos.coords.longitude.toFixed(6);
      send();
    }, send, {enableHighAccuracy: true, timeout: 8000, maximumAge: 60000});
  });
});

/* Charts described as JSON by the server. */
window.crmCharts = function (charts, currency) {
  const palette = ["#1d4ed8", "#0e7490", "#b45309", "#15803d", "#b91c1c", "#6250d6", "#64748b", "#0f766e"];
  charts.forEach((c) => {
    const el = document.getElementById("chart-" + c.id);
    if (!el || !window.Chart) return;
    const multi = c.type === "doughnut";
    new Chart(el, {
      type: c.type,
      data: {labels: c.labels, datasets: c.datasets.map((d, i) => ({
        label: d.label, data: d.data, borderWidth: c.type === "line" ? 2 : 0, tension: .3,
        backgroundColor: multi ? palette : palette[i % palette.length],
        borderColor: palette[i % palette.length], borderRadius: c.type === "bar" ? 6 : 0}))},
      options: {maintainAspectRatio: false, plugins: {legend: {display: multi || c.datasets.length > 1, position: "bottom"},
        tooltip: {callbacks: {label: (ctx) => `${ctx.dataset.label}: ${Number(ctx.raw).toLocaleString()}${c.money ? " " + currency : ""}`}}},
        scales: multi ? {} : {y: {beginAtZero: true, ticks: {callback: (v) => Number(v).toLocaleString()}}}}
    });
  });
};

/* Activity form: show the offer fields only for near-expiry offers. */
(function () {
  const sel = document.getElementById("id_activity_type");
  const box = document.querySelector("[data-offer-fields]");
  if (!sel || !box) return;
  const ids = JSON.parse(box.dataset.offerTypes || "[]").map(String);
  const sync = () => { box.style.display = ids.includes(sel.value) ? "" : "none"; };
  sel.addEventListener("change", sync); sync();
})();
