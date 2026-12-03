/* Pipeline drag and drop: moving a card posts the new stage. */
(function () {
  const board = document.querySelector("[data-board]");
  if (!board) return;
  const csrf = board.dataset.csrf;
  let dragged = null;
  board.querySelectorAll(".deal[draggable=true]").forEach((card) => {
    card.addEventListener("dragstart", (e) => {
      dragged = card; card.classList.add("dragging");
      e.dataTransfer.setData("text/plain", card.dataset.id);
    });
    card.addEventListener("dragend", () => { card.classList.remove("dragging"); });
  });
  board.querySelectorAll(".lane-body").forEach((lane) => {
    lane.addEventListener("dragover", (e) => { e.preventDefault(); lane.classList.add("drop-hover"); });
    lane.addEventListener("dragleave", () => lane.classList.remove("drop-hover"));
    lane.addEventListener("drop", async (e) => {
      e.preventDefault(); lane.classList.remove("drop-hover");
      if (!dragged || dragged.parentElement === lane) return;
      const from = dragged.parentElement;
      lane.prepend(dragged);
      const body = new FormData(); body.append("stage", lane.dataset.stage);
      const r = await fetch(`/crm/leads/${dragged.dataset.id}/stage/`, {
        method: "POST", body, headers: {"X-CSRFToken": csrf, "X-Requested-With": "fetch"}});
      if (!r.ok) {
        from.prepend(dragged);
        let msg = "The move was refused.";
        try { msg = (await r.json()).error || msg; } catch (err) { /* keep default */ }
        alert(msg);
      } else { window.location.reload(); }
    });
  });
})();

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
