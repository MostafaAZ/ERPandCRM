/* Small plain JavaScript for the shell and the page building blocks.
   No framework and no build step. Every feature also works without it
   (links and forms stay ordinary links and forms). */
(function () {
  "use strict";
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };
  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };

  /* Page header: drop the parts a page left empty. */
  function tidyHeader() {
    $$("[data-optional]").reverse().forEach(function (el) {
      if (!el.textContent.trim() && !el.querySelector("img,svg,input,select,button,a,.status")) el.remove();
    });
  }

  /* Sidebar: "All modules" shows the module list without leaving the page. */
  function sidebar() {
    var nav = $(".sidebar-nav");
    if (!nav) return;
    $$("[data-nav-show]", nav).forEach(function (a) {
      a.addEventListener("click", function (e) {
        e.preventDefault();
        nav.setAttribute("data-view", a.getAttribute("data-nav-show"));
        var first = $(".nav-panel-modules a", nav);
        if (first) first.focus();
      });
    });
  }

  /* Lists: the whole row opens the record. */
  function rowLinks() {
    $$("tr[data-href]").forEach(function (tr) {
      tr.addEventListener("click", function (e) {
        if (e.target.closest("a,button,input,select,textarea,label,summary")) return;
        if (window.getSelection && String(window.getSelection())) return;  // selecting text
        if (e.ctrlKey || e.metaKey) window.open(tr.dataset.href, "_blank");
        else window.location = tr.dataset.href;
      });
    });
  }

  /* List toolbar: filters apply at once; the search waits for a pause. */
  function liveFilters() {
    $$("form[data-live]").forEach(function (form) {
      var timer;
      var submit = function () {
        $$("input,select", form).forEach(function (el) { if (!el.value && el.name) el.disabled = true; });
        form.submit();
      };
      $$("select,input[type=date],input[type=checkbox]", form).forEach(function (el) {
        el.addEventListener("change", submit);
      });
      $$("input[type=search],input[type=text]", form).forEach(function (el) {
        el.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(submit, 450); });
      });
      $$(".js-hide", form).forEach(function (el) { el.hidden = true; });
    });
  }

  /* Forms: line tables with add / remove row and live totals. */
  function num(v) {
    var n = parseFloat(String(v || "").replace(/,/g, ""));
    return isNaN(n) ? 0 : n;
  }
  function fmt(n) { return n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }

  function lineTables() {
    $$("[data-formset]").forEach(function (box) {
      var prefix = box.dataset.formset;
      var total = $("input[name='" + prefix + "-TOTAL_FORMS']", box);
      var body = $("tbody", box);
      var tpl = $("template", box);
      var qty = box.dataset.qty, price = box.dataset.price;

      var recalc = function () {
        if (!qty || !price) return;
        var sum = 0;
        $$("tbody tr", box).forEach(function (tr) {
          var del = $("input[name$='-DELETE']", tr);
          var q = $("[name$='-" + qty + "']", tr), p = $("[name$='-" + price + "']", tr);
          var line = (del && del.checked) || !q || !p ? 0 : num(q.value) * num(p.value);
          var cell = $(".line-total", tr);
          if (cell) cell.textContent = line ? fmt(line) : "";
          sum += line;
        });
        var out = $(".lines-total", box);
        if (out) out.textContent = fmt(sum);
      };

      box.addEventListener("input", recalc);
      box.addEventListener("change", function (e) {
        if (e.target.matches("input[name$='-DELETE']")) {
          e.target.closest("tr").classList.toggle("is-removed", e.target.checked);
        }
        recalc();
      });
      box.addEventListener("click", function (e) {
        var rm = e.target.closest("[data-remove-row]");
        if (rm) {
          var tr = rm.closest("tr"), del = $("input[name$='-DELETE']", tr);
          if (del) { del.checked = !del.checked; tr.classList.toggle("is-removed", del.checked); }
          else if (tr.dataset.new) tr.remove();
          recalc();
        }
        var add = e.target.closest("[data-add-row]");
        if (add && tpl && total) {
          var n = parseInt(total.value, 10);
          var max = $("input[name='" + prefix + "-MAX_NUM_FORMS']", box);
          if (max && n >= parseInt(max.value, 10)) return;
          var holder = document.createElement("tbody");
          holder.innerHTML = tpl.innerHTML.replace(/__prefix__/g, n);
          var row = holder.firstElementChild;
          row.dataset.new = "1";
          body.appendChild(row);
          total.value = n + 1;
          var first = $("input:not([type=hidden]),select", row);
          if (first) first.focus();
        }
      });
      recalc();
    });
  }

  /* Forms: move focus to the error summary so it is read out first. */
  function errorSummary() {
    var box = $(".error-summary");
    if (box) { box.setAttribute("tabindex", "-1"); box.focus(); }
  }

  /* Command palette (Ctrl+K / Cmd+K, or the search box). */
  function palette() {
    var root = $("#palette");
    if (!root) return;
    var input = $("#palette-q", root), list = $("#palette-list", root);
    var t = root.dataset, items = [], active = 0, timer, last = null, seq = 0, opener = null;

    function render(data) {
      var groups = [];
      if (data.recent && data.recent.length) groups.push([t.tRecent, data.recent.map(function (r) {
        return { url: r.url, label: r.label, sub: r.module, icon: r.icon || "bi-clock-history" };
      })]);
      if (data.pages && data.pages.length) groups.push([t.tPages, data.pages.map(function (p) {
        return { url: p.url, label: p.label, sub: p.module, icon: p.icon || "bi-window" };
      })]);
      var byGroup = {};
      (data.records || []).forEach(function (r) {
        (byGroup[r.group] = byGroup[r.group] || []).push({ url: r.url, label: r.label, sub: r.detail, icon: "bi-file-earmark-text" });
      });
      Object.keys(byGroup).forEach(function (g) { groups.push([g, byGroup[g]]); });
      items = []; var html = "";
      groups.forEach(function (g) {
        html += '<li class="palette-group" role="presentation">' + esc(g[0]) + "</li>";
        g[1].forEach(function (it) {
          var i = items.length; items.push(it);
          html += '<li role="option" id="pal-' + i + '" class="palette-item" data-i="' + i + '"><i class="bi ' + esc(it.icon) + '" aria-hidden="true"></i>' +
            '<span class="palette-label">' + esc(it.label) + "</span>" + (it.sub ? '<span class="palette-sub">' + esc(it.sub) + "</span>" : "") + "</li>";
        });
      });
      var q = input.value.trim();
      if (q.length >= 2) {
        items.push({ url: t.searchUrl + "?q=" + encodeURIComponent(q) });
        html += '<li role="option" id="pal-' + (items.length - 1) + '" class="palette-item palette-all" data-i="' + (items.length - 1) + '"><i class="bi bi-search" aria-hidden="true"></i><span class="palette-label">' + esc(t.tAll) + " “" + esc(q) + "”</span></li>";
      }
      if (!items.length) html = '<li class="palette-empty" role="presentation">' + esc(q ? t.tNone : t.tHint) + "</li>";
      list.innerHTML = html;
      select(0);
    }

    function select(i) {
      if (!items.length) { input.removeAttribute("aria-activedescendant"); return; }
      active = (i + items.length) % items.length;
      $$(".palette-item", list).forEach(function (li) { li.classList.toggle("active", +li.dataset.i === active); li.setAttribute("aria-selected", +li.dataset.i === active); });
      var el = $("#pal-" + active, list);
      input.setAttribute("aria-activedescendant", "pal-" + active);
      if (el) el.scrollIntoView({ block: "nearest" });
    }

    function load() {
      var q = input.value.trim();
      if (q === last) return;
      last = q; var mine = ++seq;
      fetch(t.url + "?q=" + encodeURIComponent(q), { headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (data) { if (mine === seq) render(data); })
        .catch(function () { if (mine === seq) render({}); });
    }

    function open(text) {
      opener = document.activeElement;
      root.hidden = false;
      document.body.classList.add("palette-open");
      input.value = text || "";
      last = null; load();
      input.focus();
    }
    function close() {
      root.hidden = true;
      document.body.classList.remove("palette-open");
      if (opener && opener.focus) opener.focus();
    }
    function go(i) { if (items[i]) window.location = items[i].url; }

    document.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && (e.key === "k" || e.key === "K")) {
        e.preventDefault();
        root.hidden ? open() : close();
      } else if (e.key === "/" && root.hidden && !e.target.closest("input,textarea,select,[contenteditable]")) {
        e.preventDefault(); open();
      }
    });
    input.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(load, 140); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { e.preventDefault(); select(active + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); select(active - 1); }
      else if (e.key === "Home" && e.ctrlKey) { e.preventDefault(); select(0); }
      else if (e.key === "Enter") {
        e.preventDefault();
        if (items.length) go(active);
        else if (input.value.trim()) window.location = t.searchUrl + "?q=" + encodeURIComponent(input.value.trim());
      } else if (e.key === "Escape") { e.preventDefault(); close(); }
      else if (e.key === "Tab") { e.preventDefault(); select(active + (e.shiftKey ? -1 : 1)); }
    });
    list.addEventListener("mousemove", function (e) { var li = e.target.closest(".palette-item"); if (li && +li.dataset.i !== active) select(+li.dataset.i); });
    list.addEventListener("click", function (e) { var li = e.target.closest(".palette-item"); if (li) go(+li.dataset.i); });
    root.addEventListener("mousedown", function (e) { if (e.target === root) close(); });

    $$("[data-palette-open]").forEach(function (form) {
      var field = $("input", form);
      var trigger = function (e) { e.preventDefault(); field.blur(); open(field.value); };
      field.addEventListener("focus", trigger);
      field.addEventListener("click", trigger);
      form.addEventListener("submit", function (e) { e.preventDefault(); open(field.value); });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    tidyHeader(); sidebar(); rowLinks(); liveFilters(); lineTables(); errorSummary(); palette();
  });
})();
