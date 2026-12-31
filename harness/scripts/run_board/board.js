/* Run Board. The server sends facts (times, states); this file draws them on one time axis.
   Two clocks: every 2 s it asks for new facts, every 1 s it moves the bars and the countdowns. */
(function () {
  "use strict";
  var WORDS = { passed: "Passed", failed: "Failed", cancelled: "Stopped", skipped: "Skipped", ended: "No result" };
  var SHOWN = 5, FEW = 3;
  var token = document.querySelector('meta[name="board-token"]').content;
  var watched = 0, state = null, skew = 0, lost = null, span = [0, 1], toggled = {}, more = {}, drawn = {};
  var pressing = false, clicks = 0, said = {}, lineWas = "";      // a click must not land on a row that a redraw just moved

  function $(id) { return document.getElementById(id); }
  function esc(text) {
    return String(text === null || text === undefined ? "" : text).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function now() { return Date.now() / 1000 - skew; }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }
  function clock(t) { return new Date((t + skew) * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }); }
  function dur(s) {
    s = Math.max(0, Math.round(s));
    if (s < 60) { return s + " s"; }
    var m = Math.round(s / 60);
    return m < 60 ? m + " min" : Math.floor(m / 60) + " h" + (m % 60 ? " " + m % 60 + " min" : "");
  }
  function repo(name) { return name.split("/").pop(); }
  function link(url, text) { return /^https:\/\/github\.com\//.test(url || "") ? '<a href="' + esc(url) + '" target="_blank" rel="noopener">' + esc(text) + "</a>" : esc(text); }

  /* ---- bars: data-a and data-b are times; "now" moves; tick() turns them into positions ---- */
  function bar(kind, a, b, title) {
    return a === null || a === undefined || b === null || b === undefined ? "" :
      '<i class="' + kind + '" data-a="' + a + '" data-b="' + b + '"' + (title ? ' title="' + esc(title) + '"' : "") + "></i>";
  }
  function failMarks(run) {                    // where on the bar of a CI run a job failed
    return (run.jobs || []).filter(function (j) { return j.state === "failed" && j.finished_at; })
      .map(function (j) { return bar("bad fail", j.finished_at, j.finished_at, j.name + " failed at " + clock(j.finished_at)); }).join("");
  }
  var NOW = '<i class="mark" data-a="now" data-b="now"></i>';
  function liveBars(item) {
    var out = item.queued_at ? bar("wait", item.queued_at, item.started_at || "now") : "";
    if (item.idle_since) { return out + bar("run", item.started_at, item.idle_since).replace('"run"', '"run still"') + bar("wait", item.idle_since, "now"); }
    if (!item.started_at) { return out + (item.starts_at && item.eta ? bar("hope free", item.starts_at, item.eta) : ""); }
    if (!item.eta) { return out + bar("run", item.started_at, "now") + bar("open", "now", "end"); }
    return out + bar("run", item.started_at, "now", null).replace("></i>", ' data-max="' + item.eta + '"></i>') +
      bar("late", item.eta, "now") + bar("hope", "now", item.eta);
  }
  function stepBars(job) {
    var steps = job.steps.filter(function (s) { return s.started_at && (s.state === "running" || s.finished_at - s.started_at >= 1); });
    if (!steps.length) { return liveBars(job); }
    var out = job.queued_at ? bar("wait", job.queued_at, job.started_at) : "";
    steps.forEach(function (s) {
      if (s.state === "running") {
        out += liveBars({ started_at: s.started_at, eta: job.eta });
      } else {
        out += bar((s.state === "passed" ? "done" : s.state === "failed" ? "bad" : "off") + " seam", s.started_at, s.finished_at,
          s.name + ": " + dur(s.finished_at - s.started_at));
      }
    });
    return out;
  }
  function jobBars(job) { return doneBars(job) + NOW; }
  function doneBars(job) {
    if (job.state === "to come") { return bar("hope free", job.starts_at, job.eta); }
    if (job.state === "running" || job.state === "queued") { return stepBars(job); }
    return bar("wait", job.queued_at, job.started_at) +
      bar(job.state === "passed" ? "done" : job.state === "failed" ? "bad" : "off", job.started_at, job.finished_at);
  }

  /* ---- words ---- */
  function stepNow(job) {
    var i = job.steps.findIndex(function (s) { return s.state === "running"; });
    return i < 0 ? "" : job.steps[i].name + " (step " + (i + 1) + " of " + job.steps.length + ")";
  }
  function count(jobs, wanted) { return jobs.filter(function (j) { return j.state === wanted; }).length; }
  function stage(run) {
    var jobs = (run.jobs || []).filter(function (j) { return j.state !== "skipped"; });
    if (said[run.ticket]) { return '<b class="refused">' + esc(said[run.ticket]) + "</b>"; }
    if (run.waits_for) { return esc(run.waits_for); }
    if (run.kind === "ci") {
      if (!jobs.length) { return "GitHub prepares the first job."; }
      var active = jobs.filter(function (j) { return j.state === "running"; });
      var out = count(jobs, "passed") + " of " + plural(jobs.length, "job") + " passed" + (count(jobs, "failed") ? ", " + count(jobs, "failed") + " failed. " : ". ");
      if (!active.length) {
        var waiting = jobs.find(function (j) { return j.state === "queued"; });
        return out + esc(waiting ? waiting.name + ": " + waiting.waits_for : "The next job starts soon.");
      }
      var slow = active.reduce(function (a, b) { return (b.eta || 0) > (a.eta || 0) ? b : a; });
      if (active.length > 1 && active.every(function (j) { return stepNow(j) && stepNow(j) === stepNow(slow); })) {
        return out + esc("Now: " + active.length + " jobs, " + stepNow(slow) + ".");
      }
      return out + esc("Now: " + slow.name + (stepNow(slow) ? ", " + stepNow(slow) : "") + (active.length > 1 ? ", and " + (active.length - 1) + " more" : "") + ".");
    }
    var parts = [];
    if (run.progress !== null && run.progress !== undefined) { parts.push(run.progress + "% of the tests are done."); }
    if (run.used_gb) { parts.push("Uses " + run.used_gb.toFixed(1) + " GB and " + run.used_cores.toFixed(1) + " cores."); }
    if (run.in_queue && run.limit_at && run.eta && run.eta < now()) { parts.push("The queue stops it at " + clock(run.limit_at) + "."); }
    return parts.join(" ");
  }
  function failure(run) {
    var jobs = (run.jobs || []).filter(function (j) { return j.state === "failed"; });
    if (run.kind === "ci") { return !jobs.length ? "" : jobs.length === 1 ? jobs[0].name + " failed" : jobs.length + " jobs failed"; }
    return run.output && run.output.failed ? plural(run.output.failed, "failure") + " so far" : "";
  }
  function who(run) {
    var by = [run.session, run.space ? "space " + run.space : null];
    if (!run.session && !run.space) { by = [run.plan ? "plan " + run.plan : run.branch && run.branch !== "HEAD" ? "branch " + run.branch : null]; }
    return by.filter(Boolean).join(" · ");
  }
  function what(run) {
    if (run.target) { return "Tests sent to AWS by a session: " + run.target; }
    return run.about && run.about !== run.title ? run.title + ": " + run.about : run.title;
  }
  /* [big text, small text, tone] for the right column; recomputed every second */
  function when(item) {
    var t = now();
    if (item.state === "to come") { return ["Not started", item.usual ? "usually " + dur(item.usual) : "", ""]; }
    if (item.finished_at) { return [WORDS[item.state] || item.state, item.started_at ? "in " + dur(item.finished_at - item.started_at) : "", item.state === "failed" ? "bad" : ""]; }
    if (item.state === "queued") {
      if (item.why === "aws") { return ["On AWS", "since " + dur(t - item.queued_at), ""]; }
      if (item.to_aws) { return ["Goes to AWS", "in a few seconds", ""]; }
      if (item.hold_until) { return ["On hold", "until " + clock(item.hold_until), ""]; }
      if (item.starts_at && item.starts_at > t + 30) { return ["Starts " + (item.why === "cpu" ? "by " + clock(item.starts_at) : "in ~" + dur(item.starts_at - t)), item.eta ? "ends about " + clock(item.eta) : "no end time yet", ""]; }
      if (item.idle_since) { return ["Waits " + dur(t - item.idle_since), "no job runs since " + clock(item.idle_since), ""]; }
      return ["Waits " + dur(t - item.queued_at), item.starts_at ? "starts soon" : "no start time yet", ""];
    }
    if (!item.eta) { return ["Runs " + dur(t - item.started_at), "no estimate yet", ""]; }
    if (Math.abs(item.eta - t) < 60) { return ["About to end", "usually " + dur(item.eta - item.started_at), ""]; }
    if (item.eta <= t) { return [dur(t - item.eta) + " over", "usually " + dur(item.eta - item.started_at), "late"]; }
    return [dur(item.eta - t) + " left", "ends about " + clock(item.eta), ""];
  }

  /* ---- html ---- */
  var CHEVRON = '<svg class="chev" viewBox="0 0 12 12" aria-hidden="true"><path d="M4 2l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  function act(run, action, words, loud) {
    return '<button type="button" class="act' + (loud ? " loud" : "") + '" data-key="' + esc(action + run.ticket) + '" data-act="' + action + '" data-ticket="' + esc(run.ticket) + '" aria-label="' +
      esc(words + ": " + repo(run.repo) + ", " + what(run)) + '">' + words + "</button>";
  }
  function acts(run) {                         // what the owner can change on a run that waits
    if (!run.ticket || run.state !== "queued" || !run.steerable || run.why === "aws" || run.to_aws) { return ""; }
    if (run.hold_until) { return act(run, "release", "Release"); }
    return (run.position > 1 ? act(run, "first", "Run next") : run.first ? act(run, "release", "Undo “run next”") : "") +
      (run.aws ? act(run, "aws", "Send to AWS") : "") + act(run, "hold", "Hold");
  }
  function rowHtml(run) {
    var i = state.runs.indexOf(run), open = Boolean(toggled[run.id]), by = who(run), words = stage(run), bad = failure(run), can = acts(run);
    return '<div class="run' + (run.hold_until ? " held" : "") + '" id="' + esc(run.id) + '"><div class="row" data-run="' + esc(run.id) + '"><button type="button" class="who" data-key="' + esc(run.id) + '" aria-expanded="' + open + '">' +
      CHEVRON + (run.position ? '<i class="pos">' + run.position + "</i>" : "") + "<span><b>" + esc(repo(run.repo)) + (bad ? '<em>' + esc(bad) + "</em>" : "") + '</b><span class="what" title="' + esc(what(run)) + '">' + esc(what(run)) + "</span>" +
      (by ? '<span class="by" title="' + esc(by) + '">' + esc(by) + "</span>" : "") + "</span></button>" +
      '<div class="track"><span class="bars">' + liveBars(run) + failMarks(run) + NOW + "</span>" +
      (words || can ? '<div class="foot"><span class="stage">' + words + "</span>" + (can ? '<span class="acts">' + can + "</span>" : "") + "</div>" : "") + "</div>" +
      '<div class="when" data-when="' + i + '"></div></div>' + (open ? moreHtml(run, i) : "") + "</div>";
  }
  function moreHtml(run, i) {
    var jobs = (run.jobs || []).map(function (job, j) {
      if (job.state === "skipped") { return ""; }
      var note = job.waits_for || (job.state === "running" ? stepNow(job) : "");
      return '<div class="row job' + (job.state === "to come" ? " next" : "") + '"><span class="who"><b>' + link(job.url, job.name) + "</b></span>" +
        '<span class="track"><span class="bars">' + jobBars(job) + "</span>" + (note ? '<span class="stage">' + esc(note) + "</span>" : "") + "</span>" +
        '<span class="when" data-when="' + i + "/" + j + '"></span></div>';
    }).join("");
    var ruler = jobs ? '<div class="row job ruler" aria-hidden="true"><span class="who">Time scale of this run</span><span class="track"><span class="ticks"></span></span></div>' : "";
    return '<div class="more" data-zoom="' + i + '">' + ruler + jobs + facts(run) + "</div>";
  }
  function facts(run) {
    var u = run.usual, rows = [
      ["On GitHub", run.url ? link(run.url, "Open this run") : ""], ["Change", esc(run.kind === "ci" && !run.target ? run.about : "")], ["Session", esc(run.session)], ["Space", esc(run.space)], ["Plan", run.plan === run.space ? "" : esc(run.plan)],
      ["Branch", run.branch && run.branch !== "HEAD" ? "<code>" + esc(run.branch) + "</code>" : ""],
      ["Usual time", u ? (dur(u.low) === dur(u.high) ? dur(u.typical) : dur(u.low) + " to " + dur(u.high)) + ", from " + plural(u.count, "past run") : ""],
      ["Estimate", run.eta_from === "output" ? "from the percentage that the test prints" : ""],
      ["Memory", run.peak_gb && run.started_at ? "at most " + run.peak_gb.toFixed(1) + " GB until now" : run.gb ? "it needs about " + run.gb.toFixed(1) + " GB" : ""],
      ["AWS", run.ticket && run.state === "queued" && !run.aws && !run.aws_refused ? "AWS cannot run this one" : ""],
      ["Time limit", run.limit_at ? "The queue can stop it at " + clock(run.limit_at) : ""],
      ["Folder", run.folder ? "<code>" + esc(run.folder) + "</code>" : ""], ["Command", run.command ? "<code>" + esc(run.command) + "</code>" : ""]];
    return '<dl class="facts">' + rows.filter(function (r) { return r[1]; }).map(function (r) { return "<div" + (r[0] === "Command" || r[0] === "Folder" ? ' class="wide"' : "") + "><dt>" + r[0] + "</dt><dd>" + r[1] + "</dd></div>"; }).join("") + "</dl>";
  }
  /* ---- how full the Mac is ---- */
  function meter(name, big, small, total, unit, parts, note) {
    return '<div class="meter"><h2>' + name + "</h2><p><b>" + big + "</b> " + small + '</p><div class="fill" aria-hidden="true">' + parts.map(function (p) {
      return '<i class="' + p[0] + '" data-w="' + Math.max(0, Math.min(100, p[1] / total * 100)).toFixed(1) + '"></i>';
    }).join("") + '</div><ul class="parts">' + parts.map(function (p) { return '<li class="' + p[0] + '">' + p[2] + " " + p[1].toFixed(1) + " " + unit + "</li>"; }).join("") + "</ul>" + (note ? "<p>" + note + "</p>" : "") + "</div>";
  }
  function meters() {
    var m = state.mac, u = m.used, html = "";
    $("meters").hidden = !u.rest;
    if (!u.rest) { return; }
    if (m.busy !== null) {
      html += meter("Processor", Math.round(m.busy * 100) + "%", "busy, " + m.cores + " cores", m.cores, "cores", [
        ["queue", u.queue.cores, "Queue"], ["tests", u.tests.cores, "Other tests"], ["rest", Math.max(0, m.busy * m.cores - u.queue.cores - u.tests.cores), "Other apps"]]);
    }
    if (m.free_gb !== null) {
      html += meter("Memory", Math.max(0, m.free_gb - m.reserve).toFixed(1) + " GB", "free for tests", m.total_gb, "GB", [
        ["queue", u.queue.gb, "Queue"], ["tests", u.tests.gb, "Other tests"], ["rest", Math.max(0, m.total_gb - m.free_gb - u.queue.gb - u.tests.gb), "Other apps"]], "This computer has " + m.total_gb + " GB. " + m.reserve + " GB more always stays free.");
    }
    var aws = state.runs.filter(function (r) { return r.place === "aws"; });
    var machines = aws.reduce(function (n, r) { return n + r.jobs.filter(function (j) { return j.state === "running" && j.place === "aws"; }).length; }, 0);
    var ends = aws.map(function (r) { return r.eta; }).filter(function (t) { return t && t > now(); });
    html += '<div class="meter"><h2>AWS</h2>' + (aws.length ? "<p><b>" + plural(aws.length, "run") + "</b> on " + plural(machines, "machine") + "</p><p>" +
      (ends.length ? (aws.length === 1 ? "It ends about " : "The last one ends about ") + clock(Math.max.apply(null, ends)) + ". " : "") + '<a href="#g-aws">Show ' + (aws.length === 1 ? "it" : "them") + "</a></p>" : "<p><b>" + (state.github.old ? "Not read yet" : "Free") + "</b></p>") +
      "<p class=\"far\">Each AWS job gets its own machine, so AWS has no queue.</p></div>";
    put("meters", html);
    document.querySelectorAll("[data-w]").forEach(function (el) { el.style.width = el.dataset.w + "%"; });
  }

  /* ---- the groups ---- */
  function groups() {
    var m = state.mac, all = state.runs;
    function some(test) { return all.filter(test).sort(order); }
    var works = some(function (r) { return r.in_queue && r.state === "running"; }), line = some(function (r) { return r.in_queue && r.state === "queued" && r.why !== "aws"; });
    var held = works.filter(function (r) { return r.slot; }).length, first = waiting()[0];
    return [
      { id: "now", title: "Runs now", runs: works, note: held + " of " + plural(m.places || 1, "place") + (held === 1 ? " is" : " are") + " in use." +
        (held < m.places && first && first.why === "memory" ? " The other one opens when there is memory for the next run." : ""), none: "No run is in the queue." },
      { id: "line", title: "Waits in the queue", runs: line, note: "They start in this order. A smaller run can pass one that waits for memory, until that one has waited 10 minutes." },
      { id: "free", title: "Runs outside the queue", few: true, runs: some(function (r) { return r.place === "mac" && !r.in_queue && r.kind !== "ci"; }),
        note: "They started without the queue. The queue counts their memory before it starts a run." },
      { id: "mac-ci", title: "CI on this computer", runs: some(function (r) { return r.place === "mac" && r.kind === "ci"; }) },
      { id: "aws", title: "CI on AWS", runs: some(function (r) { return r.place === "aws" || r.why === "aws"; }), none: awsIdle() },
      { id: "github", title: "CI on GitHub machines", runs: some(function (r) { return r.place === "github"; }) }
    ].filter(function (g) { return g.runs.length || g.none; });
  }
  function awsIdle() {
    if (state.github.old) { return "The board asks GitHub now: " + (state.github.repos - state.github.waits) + " of " + state.github.repos + " repos read."; }
    var last = state.finished.find(function (r) { return r.place === "aws"; });
    return "Nothing runs here now." + (last ? " The last run was " + esc(repo(last.repo)) + ", which " + ({ passed: "passed", failed: "failed", cancelled: "was stopped" }[last.state] || "ended") + " at " + clock(last.finished_at) + "." : "");
  }
  function load(runs, aws) {                        // the count alone misleads: seven small tests can use one core
    var use = { cores: 0, gb: 0 };
    runs.forEach(function (r) {
      if (!aws) { use.cores += r.used_cores || 0; use.gb += r.used_gb || 0; return; }
      (r.jobs || []).forEach(function (j) { if (j.state === "running" && j.size) { use.cores += j.size.cores; use.gb += j.size.gb; } });
    });
    return plural(runs.length, "run") + (!use.cores && !use.gb ? "" : aws ? " on machines with " + use.cores + " cores and " + use.gb + " GB" :
      " with " + use.cores.toFixed(1) + " cores and " + use.gb.toFixed(1) + " GB in use");
  }
  function groupHtml(g) {
    var cut = g.few && !more[g.id] && g.runs.length > FEW + 1;
    return '<div class="group" id="g-' + g.id + '"><div class="group-head"><h2>' + g.title + "</h2>" + (g.runs.length ? '<p class="load">' + load(g.runs, g.id === "aws") + "</p>" : "") + (g.note && g.runs.length ? "<p>" + g.note + "</p>" : "") + "</div>" +
      (g.runs.length ? (cut ? g.runs.slice(0, FEW) : g.runs).map(rowHtml).join("") : '<p class="none">' + g.none + "</p>") +
      (g.few && g.runs.length > FEW + 1 ? '<button type="button" class="all" data-key="more-' + g.id + '" data-more="' + g.id + '">' + (cut ? "Show all " + g.runs.length : "Show fewer") + "</button>" : "") + "</div>";
  }
  function order(a, b) {
    if (a.in_queue && b.in_queue && a.state === "queued" && b.state === "queued") { return (a.position || 1e6) - (b.position || 1e6) || a.queued_at - b.queued_at; }
    if (a.kind === "ci" && b.kind === "ci" && !failure(a) !== !failure(b)) { return failure(a) ? -1 : 1; }
    if (a.state !== b.state) { return a.state === "running" ? -1 : 1; }
    return a.state === "queued" ? a.queued_at - b.queued_at : a.started_at - b.started_at;
  }
  function jobOrder(a, b) {                   // part 1, 2, 3 and not the order in which GitHub made them
    var far = (a.queued_at || Infinity) - (b.queued_at || Infinity);
    return Math.abs(far) > 5 ? far : a.name.localeCompare(b.name, "en", { numeric: true });
  }
  function put(id, html) {                     // replace only what changed, and keep the keyboard focus
    if (drawn[id] === html) { return; }
    var focus = document.activeElement, held = focus && $(id).contains(focus) && focus.getAttribute("data-key");
    drawn[id] = html;
    $(id).innerHTML = html;
    if (held) { var again = document.querySelector('[data-key="' + CSS.escape(held) + '"]'); if (again) { again.focus({ preventScroll: true }); } }
  }
  function slide(change) {                     // the rows move to their new place, so the eye can follow a click
    var was = {};
    document.querySelectorAll("#g-line .run").forEach(function (el) { was[el.id] = el.getBoundingClientRect().top; });
    change();
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) { return; }
    document.querySelectorAll("#g-line .run").forEach(function (el) {
      var by = was[el.id] - el.getBoundingClientRect().top;
      if (by) { el.animate([{ transform: "translateY(" + by + "px)" }, { transform: "none" }], { duration: 260, easing: "cubic-bezier(.2,.8,.2,1)" }); }
    });
  }

  function draw() {
    $("board").hidden = $("past").hidden = false;
    $("board").classList.toggle("idle", !state.runs.length);
    $("legend").hidden = !state.runs.length;
    state.runs.forEach(function (r) { (r.jobs || []).sort(jobOrder); });
    var html = groups().map(groupHtml).join(""), line = waiting().map(function (r) { return r.id; }).join();
    if (line !== lineWas) { lineWas = line; slide(function () { put("groups", html); }); } else { put("groups", html); }
    meters();
    words();
    ended();
  }
  function waiting() { return state.runs.filter(function (r) { return r.position; }).sort(order); }
  function words() {
    var all = state.runs, bad = all.filter(failure), line = waiting(), last = state.finished[0], works = all.filter(function (r) { return r.state === "running"; }).length;
    var others = all.filter(function (r) { return r.state === "queued" && !r.in_queue; }).length;
    var why = line.length ? { memory: " for memory", cpu: " for the processor", place: " for a free place" }[line[0].why] || "" : "";
    $("headline").textContent = line.length ? plural(line.length, "run waits", "runs wait") + (line.length > 1 && why ? ", the first one" : "") + why :
      others ? plural(others, "CI run waits", "CI runs wait") : works ? "Nothing waits, " + plural(works, "run works", "runs work") : state.github.old ? "Nothing runs on this computer" : "Nothing runs now";
    var html = !all.length && last ? '<p>' + link(last.url, repo(last.repo)) + ' <span class="word ' + esc(last.state) + '">' + (last.state === "ended" ? "ended" : (WORDS[last.state] || esc(last.state)).toLowerCase()) + "</span> " + dur(now() - last.finished_at) + " ago.</p>" : advice(line, bad.length);
    put("advice", html);
    put("failures", bad.map(function (r) { return '<li><a href="#' + esc(r.id) + '" data-show="' + esc(r.id) + '"><b>' + esc(repo(r.repo)) + "</b> " + esc(failure(r)) + "</a></li>"; }).join(""));
    document.title = (bad.length ? bad.length + " failing · " : "") + $("headline").textContent + " · Run Board";
  }
  function advice(line, bad) {                      // what the owner can do now, or that there is nothing to do
    var t = now(), first = line[0];
    var far = line.filter(function (r) { return r.aws && r.steerable && !r.to_aws && (!r.starts_at || r.starts_at - t > 300); }).slice(0, 2);
    var out = far.map(function (r) {
      return "<p><b>" + esc(repo(r.repo)) + "</b> (" + esc(what(r)) + ") " + (r.starts_at ? "starts here in about " + dur(r.starts_at - t) : "has no start time here") + ". AWS can start it now. " + act(r, "aws", "Send to AWS", true) + "</p>";
    });
    if (first && first.why === "memory" && state.mac.free_gb !== null) {
      out.unshift("<p><b>" + esc(repo(first.repo)) + "</b> is next. It starts when " + Math.max(0.1, first.gb - state.mac.free_gb + state.mac.reserve).toFixed(1) + " GB more is free. Most memory is in " +
        state.mac.apps.map(function (a) { return esc(a.name) + " (" + a.gb + " GB)"; }).join(", ") + ".</p>");
    }
    if (!out.length) {
      out.push("<p>" + (bad ? "The queue needs no decision from you." : "No run needs you.") + (first ? " Next is " + esc(repo(first.repo)) + (first.starts_at ? first.starts_at - t > 30 ? (first.why === "cpu" ? ", within " : ", in about ") + dur(first.starts_at - t) : ", in a moment" : "") + "." : "") + "</p>");
    }
    return out.join("");
  }
  function ended() {
    var rows = state.finished.slice(0, more.ended ? undefined : SHOWN);
    var html = !rows.length ? "<p>No run ended in the last 3 hours.</p>" : "<table><thead><tr><th>Result</th><th>Repo</th><th>Run</th><th>Session, space or branch</th><th>Where</th><th>Took</th><th>Ended</th></tr></thead><tbody>" +
      rows.map(function (r) {
        var run = what(r) + (r.times > 1 ? ", " + r.times + " times" : "");
        return '<tr><td><span class="word ' + esc(r.state) + '">' + (WORDS[r.state] || esc(r.state)) + "</span></td><td><b>" + link(r.url, repo(r.repo)) + '</b></td><td title="' + esc(run) + '">' + esc(run) +
          '</td><td title="' + esc(who(r)) + '">' + esc(who(r)) + "</td><td>" + (r.place === "mac" ? "Here" : r.place === "aws" ? "AWS" : "GitHub") +
          "</td><td>" + dur(r.finished_at - (r.started_at || r.queued_at)) + '</td><td data-ago="' + r.finished_at + '"></td></tr>';
      }).join("") + "</tbody></table>" + (state.finished.length > SHOWN ? '<button type="button" class="all" data-key="more-ended" data-more="ended">' + (more.ended ? "Show fewer" : "Show all " + state.finished.length) + "</button>" : "");
    if (rows.some(function (r) { return r.state === "ended"; })) { html = '<p class="note">“No result” means that only the session has the output, so the board cannot see if the test passed.</p>' + html; }
    put("ended", html);
  }

  /* ---- time ---- */
  function window_() {
    var t = now(), first = t - 600, end = t + 600;
    state.runs.forEach(function (r) {
      first = Math.min(first, r.queued_at || t, r.started_at || t);
      end = Math.max(end, r.eta || 0);
    });
    span = [Math.floor(Math.max(first, t - 1800) / 60) * 60 - 30, Math.ceil(Math.min(end, t + 2700) / 60) * 60 + 60];
  }
  /* An opened run has its own scale: a run of 5 minutes is too small on the scale of all runs. */
  function zoom(run, t) {
    var first = run.queued_at || run.started_at, end = Math.max(t, run.eta || 0), pad = Math.max(10, (end - first) * 0.04);
    return [first - pad / 2, end + pad];
  }
  function axis(scale, span, t) {
    if (!scale.clientWidth) { return; }
    function at(x) { return (x - span[0]) / (span[1] - span[0]) * 100; }
    var steps = [60, 120, 300, 600, 900, 1800, 3600], room = Math.max(3, Math.floor(scale.clientWidth / 80));
    var step = steps.find(function (s) { return (span[1] - span[0]) / s <= room; }) || 3600, half = 20 / scale.clientWidth * 100;
    var marks = [[t, "now " + clock(t), "tick now"]];
    for (var x = Math.ceil(span[0] / step) * step; x < span[1]; x += step) {
      if (Math.abs(at(x) - at(t)) > half * 3.2 && clock(x) !== clock(t) && at(x) > half && at(x) < 100 - half) { marks.push([x, clock(x), "tick"]); }
    }
    scale.replaceChildren.apply(scale, marks.map(function (m) {
      var el = document.createElement("span");
      el.className = m[2]; el.textContent = m[1]; el.style.left = at(m[0]) + "%";
      return el;
    }));
  }
  function place(el, t, span) {
    function at(x) { return (x - span[0]) / (span[1] - span[0]) * 100; }
    var a = el.dataset.a === "now" ? t : +el.dataset.a, b = el.dataset.b === "now" ? t : el.dataset.b === "end" ? span[1] : +el.dataset.b;
    if (el.dataset.max && b > +el.dataset.max) { b = +el.dataset.max; el.classList.add("still"); }
    var left = Math.max(0, at(a)), right = Math.min(100, at(b));
    if (/mark|fail/.test(el.className)) { el.style.left = left + "%"; return; }
    el.hidden = right <= left;
    el.classList.toggle("thin", right - left < 1);
    el.style.left = left + "%";
    el.style.width = right - left + "%";
  }
  function tick() {
    if (!state) { return; }
    var t = now();
    window_();
    axis($("scale"), span, t);
    document.querySelectorAll(".bars i").forEach(function (el) {
      var own = el.closest("[data-zoom]");
      place(el, t, own ? zoom(state.runs[+own.dataset.zoom], t) : span);
    });
    document.querySelectorAll(".ticks").forEach(function (el) { axis(el, zoom(state.runs[+el.closest("[data-zoom]").dataset.zoom], t), t); });
    document.querySelectorAll("[data-when]").forEach(function (el) {
      var key = el.dataset.when.split("/"), run = state.runs[+key[0]], item = key.length > 1 ? run.jobs[+key[1]] : run, w = when(item);
      el.className = "when " + w[2];
      var html = "<b>" + esc(w[0]) + "</b><span>" + esc(w[1]) + "</span>";
      if (el.innerHTML !== html) { el.innerHTML = html; }
    });
    document.querySelectorAll("[data-ago]").forEach(function (el) { el.textContent = dur(t - +el.dataset.ago) + " ago"; });
    fresh(t);
  }
  function fresh(t) {
    var g = state.github, alarms = [], old = state.mac.scanned_at && t - state.mac.scanned_at > 60;
    if (lost) { alarms.push("The board stopped at " + clock(lost) + ", so this page is old. Start it again: <code>~/.claude/scripts/run-board</code>"); }
    if (g.old && g.checked_at && t - g.checked_at > 120 && watched > 60) { alarms.push("GitHub was last read " + dur(t - g.checked_at) + " ago, so CI runs are not shown."); }
    if (g.error) { alarms.push(esc(g.error) + ". CI runs can be missing."); }
    if (g.unread.length) { alarms.push("GitHub did not answer for " + esc(g.unread.map(repo).join(", ")) + " (" + esc(g.reason) + "). Their CI runs can be missing or old."); }
    Object.keys(state.problems).forEach(function (k) { alarms.push("A part of the board fails (" + esc(k) + "): " + esc(state.problems[k])); });
    put("alarms", alarms.map(function (a) { return '<p class="alarm">' + a + "</p>"; }).join(""));
    $("fresh").className = "fresh" + (alarms.length || old ? " stale" : "");
    var text = "This computer " + (state.mac.scanned_at ? dur(t - state.mac.scanned_at) + " ago" : "now") + ", " +
      (g.old ? "GitHub " + (g.repos - g.waits) + " of " + g.repos + " repos" : g.checked_at ? "GitHub " + dur(t - g.checked_at) + " ago" : "GitHub gave no answer yet");
    if ($("fresh").textContent !== text) { $("fresh").textContent = text; }
  }

  function take(fresh_) {
    if (state && state.server !== fresh_.server) { location.reload(); return; }      // the board started again, maybe with new code
    state = fresh_; skew = Date.now() / 1000 - state.now; lost = null;
    draw(); tick();
  }
  function ask() {
    var before = clicks;
    fetch("/state.json", { cache: "no-store" }).then(function (r) {
      if (!r.ok) { throw new Error(r.status); }
      return r.json();
    }).then(function (fresh_) { if (before === clicks && !pressing) { take(fresh_); } })      // an answer from before a click shows the old order
      .catch(function () { lost = lost || now(); if (state) { tick(); } }).then(function () { setTimeout(ask, document.hidden ? 15000 : 2000); });
  }
  function press(button) {                     // one click on a run that waits
    var ticket = button.dataset.ticket;
    clicks += 1;
    said = {};
    document.querySelectorAll('[data-ticket="' + CSS.escape(ticket) + '"]').forEach(function (b) { b.disabled = true; });
    fetch("/order", { method: "POST", headers: { "Content-Type": "application/json", "X-Board-Token": token }, body: JSON.stringify({ action: button.dataset.act, ticket: ticket }) })
      .then(function (r) { return r.json().then(function (answer) { if (!r.ok) { throw new Error(answer.error); } return answer; }); })
      .then(function (answer) { take(answer); }, function (problem) { said[ticket] = problem.message; })
      .then(function () {
        var run = state.runs.find(function (r) { return r.ticket === ticket; });
        clicks += 1; drawn = {};
        draw(); tick();
        if (!run) { return; }
        $("told").textContent = repo(run.repo) + ": " + (run.position ? "number " + run.position + " in the line. " : "") + (said[ticket] || run.waits_for || "");
        if (document.activeElement === document.body) { document.querySelector('[data-key="' + CSS.escape(run.id) + '"]').focus({ preventScroll: true }); }      // the clicked button is gone
      });
  }
  function toggle(id) { toggled[id] = !toggled[id]; draw(); tick(); }
  document.addEventListener("pointerdown", function () { pressing = true; });
  ["pointerup", "pointercancel"].forEach(function (name) { document.addEventListener(name, function () { setTimeout(function () { pressing = false; }, 0); }); });
  document.addEventListener("click", function (event) {
    var on = event.target, button = on.closest("[data-act]"), row = on.closest(".row[data-run]"), jump = on.closest("[data-show]"), all = on.closest("[data-more]");
    if (button) { press(button); return; }
    if (row && !on.closest("a") && !String(window.getSelection())) { toggle(row.dataset.run); }
    if (jump) { toggled[jump.dataset.show] = true; draw(); tick(); }
    if (all) { more[all.dataset.more] = !more[all.dataset.more]; draw(); tick(); }
  });
  document.addEventListener("visibilitychange", function () { if (!document.hidden && state) { tick(); } });
  window.addEventListener("resize", tick);
  setInterval(function () { watched = document.hidden ? 0 : watched + 1; tick(); }, 1000);
  ask();
})();
