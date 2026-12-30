/* First Mate page runtime. No dependencies, no external hosts.
   The page is fully usable from file:// — the decision server is an optional extra. */
(function () {
  "use strict";

  /* ---- theme toggle (three states: stored light, stored dark, OS default) ---- */
  var root = document.documentElement;
  var toggle = document.getElementById("theme-toggle");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var dark = root.getAttribute("data-theme") === "dark" ||
        (!root.getAttribute("data-theme") &&
         window.matchMedia("(prefers-color-scheme: dark)").matches);
      var next = dark ? "light" : "dark";
      root.setAttribute("data-theme", next);
      try { localStorage.setItem("fleet-theme", next); } catch (e) { /* private window */ }
    });
  }

  /* ---- follow-ups: answer, move or drop one ledger item ---- */
  function fuAct(btn) {
    var box = btn.closest(".fu");
    var out = box.querySelector(".hold-result");
    function say(text, isError) { out.textContent = text; out.className = "hold-result" + (isError ? " err" : ""); }
    var op = btn.getAttribute("data-op"), id = btn.getAttribute("data-id");
    var text = op === "move" ? box.querySelector(".fu-date").value : box.querySelector(".fu-text").value;
    /* Run Board puts its token in a meta tag when it serves the page */
    var board = document.querySelector('meta[name="board-token"]');
    if (!board) {
      var cmd = { answer: "close " + id + " --result '<your words>'", move: "defer " + id + " --to YYYY-MM-DD",
                  drop: "drop " + id + " --why '<why>'" }[op];
      say("This page is a file on disk, so the button cannot write. Open it with `fleet`, " +
          "or in a terminal run: python3 ~/.claude/scripts/followup.py " + cmd, true);
      return;
    }
    say("Sending…", false);
    fetch("/followup", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Board-Token": board.content },
      body: JSON.stringify({ action: "followup", op: op, id: id, text: text, seen: btn.getAttribute("data-seen") })
    }).then(function (r) {
      return r.json().then(function (b) { return { ok: r.ok, body: b }; });
    }).then(function (res) {
      var b = res.body || {};
      if (!res.ok) { say((b.error || "refused") + (b.detail ? " — " + b.detail : ""), true); return; }
      if (b.stale) { say(b.stale, true); return; }
      say("Saved. Reloading…", false);
      window.location.reload();            /* the server re-rendered the site */
    }).catch(function (e) { say("Could not reach the decision server: " + e.message, true); });
  }

  /* ---- copy: a card's prompt or command to the clipboard. It never posts:
     closing a plan is Claude's job, never a page write. ---- */
  function copy(btn) {
    var text = btn.getAttribute("data-copy") || "";
    var box = btn.closest(".card") || btn.closest(".plan-board-banner");
    var out = box ? (box.querySelector(":scope > .hold-result") ||
                     box.querySelector(".copy-status")) : null;
    var baseClass = out && out.classList.contains("copy-status") ? "copy-status" : "hold-result";
    function say(msg, isError) {
      if (out) { out.textContent = msg; out.className = baseClass + (isError ? " err" : ""); }
    }
    var failMsg = btn.getAttribute("data-copy-failed") ||
      "Could not copy. Open Details and evidence and copy the text there.";
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      say(ok ? (btn.getAttribute("data-copied") || "Copied.") : failMsg, !ok);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        navigator.clipboard.writeText(text).then(function () {
          say(btn.getAttribute("data-copied") || "Copied.", false);
        }, fallback);
      } catch (e) {
        fallback();
      }
    } else {
      fallback();
    }
  }

  document.addEventListener("click", function (ev) {
    var c = ev.target.closest ? ev.target.closest(".copy") : null;
    if (c) { copy(c); return; }
    var f = ev.target.closest ? ev.target.closest(".fu-act") : null;
    if (f) { fuAct(f); return; }
    var w = ev.target.closest ? ev.target.closest("[data-window]") : null;
    if (w) {
      var win = w.getAttribute("data-window");
      var group = w.closest(".switch");
      group.querySelectorAll("button").forEach(function (x) {
        x.setAttribute("aria-pressed", String(x === w));
      });
      document.querySelectorAll("[data-window-panel]").forEach(function (p) {
        p.hidden = p.getAttribute("data-window-panel") !== win;
      });
    }
  });
})();
