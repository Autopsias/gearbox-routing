/* The Today view. Every word on it comes from a session, so it goes in as text, never as markup.
   A card is drawn again only when its facts change: a half-written note survives a refresh. */
(function () {
  "use strict";
  var token = document.querySelector('meta[name="board-token"]').content;
  var state = null, lost = null, clicks = 0, drawn = {}, timer = null, heldBefore = 0, tabFilter = "all";
  var rich = window.message.inline, blocks = window.message.blocks;

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text, kids) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== null && text !== undefined) { node.textContent = text; }
    (kids || []).forEach(function (kid) { if (kid) { node.append(kid); } });
    return node;
  }
  function clock(t) { return new Date(t * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }); }
  function when(t) {
    var day = new Date(t * 1000);
    return (day.toDateString() === new Date().toDateString() ? "at" : "on " + day.toLocaleDateString("en-GB", { day: "numeric", month: "long" }) + " at") + "\u00a0" + clock(t);
  }
  function count(n, one, many) { return n + "\u00a0" + (n === 1 ? one : many); }
  function source(card) { return card.tab ? "Asked in “" + card.tab + "” " + when(card.asked) : card.source; }
  function project(card) { var link = el("a", "", card.source); link.href = "/projects/" + card.project + "#q" + card.id; return link; }

  function post(path, body) {
    clicks += 1;
    return fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Board-Token": token }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (answer) { if (!r.ok) { throw new Error(answer.error); } clicks += 1; return answer; }); });
  }

  function whole(text) { return el("details", "", null, [el("summary", "", "Read the full message"), el("p", "whole", text)]); }
  function request(text) {
    var cut = text.length > 80 ? Math.max(text.lastIndexOf(" ", 80), 40) : text.length;
    return [el("p", "request", "The last request in this tab: " + text.slice(0, cut) + (cut < text.length ? " …" : "")),
      cut < text.length ? el("details", "", null, [el("summary", "", "The rest of the request"), el("p", "whole", "… " + text.slice(cut).trim())]) : null];
  }
  function starter(job, start, cannot, title) {
    var has = start && start.tab, said = el("p", "result", !has && start && start.text || cannot || ""), button = null;
    said.setAttribute("role", "status");
    if (has) { return progress(has); }
    if (start && start.soon) { return [el("div", "progress", null, [el("p", "", null, [el("em", "wait", "Starts"), " " + start.text + " What it does stands here when the page can read it."])])]; }
    if (!cannot && !(start && start.off)) {
      button = el("button", "act go", "Start a tab for it");
      button.type = "button"; button.setAttribute("aria-label", "Start a tab for: " + title);
      button.addEventListener("click", function () {
        button.disabled = true; button.textContent = "Starting…"; said.className = "result"; said.textContent = "Orca opens the tab. This takes some seconds.";
        post("/start", { job: job }).then(take, function (fault) {
          button.disabled = false; button.textContent = "Start a tab for it"; said.className = "result bad"; said.textContent = $("told").textContent = "No tab started. " + fault.message;
        });
      });
    }
    return [button, said];
  }
  function does(t) {
    return { works: ["done", "Works"], tab: ["wait", "Waits for “" + t["for"] + "”"], you: ["no", "Waiting for you"], stopped: ["", "Stopped " + when(t.changed)], finished: ["", "Finished"] }[t.does];
  }
  function progress(t) {
    var says = does(t), asks = t.does === "you" && state.cards.filter(function (c) { return c.session === t.session && waiting(c); })[0], link = asks && el("a", "", "Its question stands above.");
    if (link) { link.href = "#c" + asks.id; }
    return [el("div", "progress", null, [
      el("p", "", null, [el("em", says[0], says[1]), " The tab “" + t.name + "” has this job" + (t.since ? " since " + clock(t.since) : "") + ". ", link || (t.does === "finished" ? "The list is read again each hour. The job leaves it when the problem is gone." : null)]),
      t.now && (!t.since || t.said_at > t.since) ? el("p", "latest", "Its latest words, " + when(t.said_at) + ": " + t.now) : null].concat(visit(t.name, { session: t.session })))];
  }

  /* ---- in-page preview helpers ---- */
  function openPlan(p) {
    if (!window.viewer) { return; }
    window.viewer.open({
      title: p.name,
      kindLabel: "Plan · " + p.repo,
      media: "iframe",
      url: "/view/plan/" + encodeURIComponent(p.repo) + "/" + encodeURIComponent(p.plan)
    });
  }
  function openCos(cos) {
    if (!window.viewer) { return; }
    window.viewer.open({
      title: cos.title || "COS Morning Brief",
      kindLabel: "COS Morning Brief",
      media: "iframe",
      sandbox: "",
      url: "/view/cos/latest"
    });
  }
  function openProjectFile(projectSlug, fileIndex, title) {
    if (!window.viewer) { return post("/open", { project: projectSlug, file: fileIndex }); }
    window.viewer.open({
      title: title || "Preview",
      kindLabel: "Project preview",
      media: "iframe",
      url: "/view/project/" + encodeURIComponent(projectSlug) + "/" + fileIndex,
      onExternal: function () { return post("/open", { project: projectSlug, file: fileIndex }); }
    });
  }

  /* ---- one decision ---- */
  function option(card, one) {
    var radio = el("input"), name = el("b", "", null, card.project ? [] : [el("i", "", one.key)]);
    radio.type = "radio"; radio.name = card.id; radio.value = one.key;
    radio.checked = one.key === card.pick;
    name.append(one.text);
    return el("label", "opt", null, [radio, el("span", "", null, [name, one.key === card.pick ? el("em", "", "Recommended") : null, one.detail ? el("small", "", one.detail) : null])]);
  }
  function ownWords(card) {
    var radio = el("input");
    radio.type = "radio"; radio.name = card.id; radio.value = "own";
    return el("label", "opt", null, [radio, el("span", "", null, [el("b", "", "None of these"), el("small", "", "Write your answer in the field below.")])]);
  }
  function step(card, one, i) {
    var row = el("li", "step", null, [el("p", "", null, rich(one.text))]), set = el("fieldset", "", null, [el("legend", "told", "Step " + (i + 1))]);
    [["do", "Do it for me"], ["done", "I did it"], ["skip", "Skip"]].forEach(function (pair) {
      var radio = el("input"), label = el("label", "", null, [radio, el("span", "", pair[1])]);
      radio.type = "radio"; radio.name = card.id + "-" + i; radio.value = pair[0]; radio.checked = pair[0] === "do";
      set.append(label);
    });
    row.append(set);
    return row;
  }
  function foot(card, box) {
    var row = el("div", "send"), button = el("button"), yes = el("button", "loud"), no = el("button", "quiet", "Cancel"), note = el("input"), ask = el("p");
    function on() { return !card.options.length && !card.steps.length ? ["own"] : Array.from(box.querySelectorAll("input[type=radio]:checked")).map(function (r) { return r.value; }); }
    function risk() {
      if (card.steps.length) { return on().map(function (v, i) { return v === "do" && card.steps[i].risk; }).filter(Boolean)[0]; }
      return (card.options.filter(function (o) { return o.key === on()[0]; })[0] || {}).risk;
    }
    function name() { return card.steps.length ? (card.steps.length > 1 ? "" : " “" + { "do": "Do it", done: "I did it", skip: "Skip" }[on()[0]] + "”") : on()[0] === "own" ? " my words" : " " + (on()[0] || "…"); }
    function able() { button.disabled = !on().length || on()[0] === "own" && !note.value.trim(); }
    function ready() { button.textContent = card.project ? "Save" : "Send" + name(); able(); row.replaceChildren(note, button); }
    function go(sure) {
      send(card, card.steps.length ? { steps: on() } : { key: on()[0] }, note.value, sure, [button, yes], box, ready);
    }
    [button, yes, no].forEach(function (b) { b.type = "button"; });
    var key = "answer:" + card.id + ":" + card.asked, kept = JSON.parse(sessionStorage.getItem(key) || "null");
    function keep() { sessionStorage.setItem(key, JSON.stringify({ note: note.value, on: on() })); }
    note.dataset.k = key;
    if (kept) {
      note.value = kept.note;
      var names = [];
      box.querySelectorAll("input[type=radio]").forEach(function (r) {
        if (names.indexOf(r.name) < 0) { names.push(r.name); }
        if (kept.on[names.indexOf(r.name)] === r.value) { r.checked = true; }
      });
    }
    note.addEventListener("input", function () { keep(); able(); });
    note.maxLength = 600; note.placeholder = (!card.project ? "Your words" : card.options.length ? "What to change" : "Your answer") + " (no passwords)"; note.setAttribute("aria-label", "Your own words about: " + card.title);
    button.addEventListener("click", function () {
      var why = risk();
      if (!why) { go(false); return; }
      ask.textContent = why + ". Are you sure?"; yes.textContent = "Yes, send" + name();
      row.replaceChildren(ask, no, yes); yes.focus();
    });
    yes.addEventListener("click", function () { go(true); });
    no.addEventListener("click", function () { ready(); button.focus(); });
    box.addEventListener("change", function (e) { if (e.target.type === "radio") { keep(); ready(); } });
    ready();
    return row;
  }
  function visit(name, body, label) { return opener(label || "Open in Orca", "Open in Orca: the tab “" + name + "”", "/visit", body); }
  function opener(words, label, path, body) {
    var button = el("button", "visit", words), problem = el("p", "said");
    button.type = "button"; button.setAttribute("aria-label", label);
    button.addEventListener("click", function () {
      button.disabled = true;
      post(path, body).then(function () { return ""; }, function (fault) { return fault.message; })
        .then(function (said) { button.disabled = false; problem.textContent = said; $("told").textContent = said; });
    });
    return [button, problem];
  }
  function previewBtn(card) {
    var button = el("button", "visit", "Preview here");
    button.type = "button";
    button.setAttribute("aria-label", "Preview in page: " + card.title);
    button.addEventListener("click", function () { openProjectFile(card.project, card.show, card.title); });
    return [button];
  }
  function ask(card, second) {
    var box = el("article", "ask"), title = el("h2", "", card.title || "A decision in “" + card.tab + "”"), fields = el("fieldset"), reason = "intro" in card ? card.intro : card.why[0];
    title.id = "t" + card.id; box.id = "c" + card.id;
    box.setAttribute("aria-labelledby", title.id);
    if (card.steps.length) { fields = el("ol", "todo", null, card.steps.map(function (one, i) { return step(card, one, i); })); }
    else { fields.append(el("legend", "told", card.title), ...card.options.map(function (one) { return option(card, one); }), ...(card.box || card.project || !card.options.length ? [] : [ownWords(card)])); }
    box.append(title);
    if (!second) { box.append(el("div", "from", null, [card.project ? el("p", "", null, [project(card)]) : el("p", "", source(card))].concat(card.tab ? visit(card.tab, { card: card.id }) : card.project && card.show !== null ? previewBtn(card) : []))); }
    if (card.typed) { box.append(el("p", "back", "Somebody typed in this tab " + when(card.typed) + ", after this question.")); }
    if (card.back) { box.append(el("p", "back", "The coordinator gave this back to its tab " + when(card.back) + ".")); }
    if (card.request && !second && !(card.about && card.about.led.some(function (m) { return m.who === "typed"; }))) { box.append(...request(card.request).filter(Boolean)); }
    (card.project ? card.why : [reason]).filter(Boolean).forEach(function (why) { box.append(el("p", "why", why)); });
    if (!card.job) { box.append(fields); }
    if (card.idle) { box.append(el("p", "idle-cost", "If you do nothing: " + card.idle)); }
    if (card.box) {
      fields.className = "boxed";
      box.append(el("p", "idle-cost", "This question is an open box in the tab “" + card.tab + "”. Claude Code takes the answer only there."));
    } else if (card.job) { box.append(...starter(card.job, card.start, card.cannot, card.title).filter(Boolean)); }
    else { box.append(el("p", "said"), foot(card, box)); }
    if (!card.about && !card.project && (card.text || card.why.length > 1)) { box.append(whole(card.text || card.why.join("\n\n"))); }
    return box;
  }
  function led(m) {
    var first = m.text.replace(/```[\s\S]*?```/g, " ").replace(/\*\*|`|^[#>\s|-]+/gm, "").replace(/\s+/g, " ").trim(), short = first.length > 150 ? first.slice(0, first.lastIndexOf(" ", 150)) + " … " : first;
    var line = [el("time", "", clock(m.at)), el("span", "", (m.who === "typed" ? "Typed in this tab: " : "") + short)], all = short !== m.text;
    if (all) { line[1].append(el("b", "", "Read all")); }
    return el("li", m.who, null, [!all ? el("p", "", null, line) : el("details", "", null, [el("summary", "", null, line), el("div", "words", null, blocks(m.text))])]);
  }
  function about(card) {
    var facts = card.about, box = el("section", "about"), long = facts.parts.reduce(function (n, p) { return n + p.text.length; }, 0) > 900, more = el("button", "act more", "Show the whole report");
    var parts = facts.parts.map(function (p, i) {
      return el("div", "", null, [el("h3", "", p.head || (i ? "Its message " : "What the tab wrote ") + when(p.at)), el("div", "words", null, blocks(p.text))]);
    });
    box.setAttribute("aria-label", "The background of: " + (card.title || "a decision"));
    box.append(el("div", "report" + (long ? " long" : ""), null, parts));
    if (long) {
      more.type = "button";
      more.addEventListener("click", function () { box.querySelector(".report").classList.remove("long"); more.remove(); });
      box.append(more);
    }
    if (facts.led.length) {
      var before = el("details", "before", null, [el("summary", "", "What led to this question (" + facts.led.length + ")"), el("ol", "led", null, facts.led.map(led))]);
      before.open = window.innerWidth > 560;
      box.append(before);
    }
    return box;
  }
  function sheet(group) {
    var first = group.cards[0], has = first.about && (first.about.parts.length || first.about.led.length);
    return el("div", "sheet" + (has ? "" : " alone") + (group.cards.length > 1 ? " many" : ""), null, [el("div", "deck", null, group.cards.map(function (c, i) { return ask(c, i > 0); })), has ? about(first) : null]);
  }
  function past(card) {
    var sent = card.sent, from = card.tab ? " In “" + card.tab + "”." : "";
    var passed = card.wrote && card.wrote.by, ok = passed || sent && sent.delivered;
    var got = card.project ? "A tab of the project gets it" : passed ? "The coordinator passed it on" : !sent ? "You wrote there" : sent.delivered ? "The tab has it" : state.coordinator || state.boss.mode === "on" ? "The coordinator passes it on" : "Waits for a coordinator";
    var said = !sent ? [(passed ? "The coordinator wrote: “" : "You wrote: “") + card.wrote.text + "”"] : card.project ? [sent.key === "own" ? "" : sent.option + " ", sent.note] : [card.steps.length ? "" : sent.key + " "].concat(rich(sent.option), sent.note ? " Your words: " + sent.note : "");
    return el("li", "", null, [el("time", "", clock((sent || card.wrote).ts)), el("p", "", card.title || "A decision", [el("small", "", null, said.concat(from))]), el("em", ok ? "done" : "wait", got),
      sent || card.closed ? null : el("details", "", null, [el("summary", "", "Answer it here too"), sheet({ cards: [card] })])]);
  }
  function send(card, given, note, sure, buttons, box, ready) {
    buttons.forEach(function (b) { b.disabled = true; });
    post("/pick", Object.assign({ card: card.id, seen: card.seen, note: note, confirmed: sure }, given))
      .then(function (answer) { sessionStorage.removeItem("answer:" + card.id + ":" + card.asked); take(answer); $("sentnote").textContent = "Your answer is sent. It is under “Already answered” now."; $("asks").focus({ preventScroll: true }); },
        function (problem) { buttons.forEach(function (b) { b.disabled = false; }); ready(); box.querySelector(":scope > .said").textContent = problem.message; $("told").textContent = problem.message; });
  }

  /* ---- COS Morning Brief ---- */
  function drawCos() {
    var cos = state.cos, box = $("cos-part");
    if (!cos) { box.hidden = true; return; }
    var sig = JSON.stringify(cos);
    if (box.dataset.sig === sig) { return; }
    box.dataset.sig = sig;
    box.hidden = false;
    $("cos-title").textContent = cos.date + (cos.run ? " · " + cos.run : "");
    $("cos-meta").textContent = cos.at ? "Updated " + when(cos.at) : "";
    var c = cos.counts || {}, chips = [];
    if (c.need_you !== undefined) { chips.push(el("li", c.need_you ? "hot" : "", count(c.need_you, "thread needs you", "threads need you"))); }
    if (c.worth_eyes !== undefined) { chips.push(el("li", "eye", count(c.worth_eyes, "worth your eyes", "worth your eyes"))); }
    if (c.staged !== undefined) { chips.push(el("li", "", count(c.staged, "candidate staged", "candidates staged"))); }
    if (c.drafts !== undefined) { chips.push(el("li", "", count(c.drafts, "draft ready", "drafts ready"))); }
    if (c.would_archive !== undefined) { chips.push(el("li", "", c.would_archive + "\u00a0archived / shadow")); }
    $("cos-chips").replaceChildren(...chips);
    var hl = (cos.highlights || [])[0] || (cos.tldr || [])[0] || "";
    $("cos-hl").hidden = !hl;
    $("cos-hl").textContent = hl;
  }

  /* ---- plans ---- */
  function plan(p) {
    var said = p.merging ? "All " + count(p.squares.length, "session", "sessions") + (p.merge === "done" ? " done and merged" : " done, now the merge") : p.done + " of " + count(p.squares.length, "session", "sessions") + " done";
    var steps = el("div", "steps", null, p.squares.map(function (s) { return el("i", s); }).concat([el("i", "m " + p.merge)]));
    var small = el("small"), left = el("div", "left"), h = p.left_s === null ? null : p.left_s / 3600;
    steps.setAttribute("role", "img"); steps.setAttribute("aria-label", said);
    if (p.tab) { small.append("Tab “" + p.tab + "”" + (p.said_at ? ", " + when(p.said_at) : "")); }
    if (h !== null && h < 2.5) {
      left.append(el("b", "", h <= 0 ? "Reached" : h < 1 ? Math.round(h * 60) + " min" : Math.round(h) + " h"), el("span", "", h <= 0 ? "its time limit" : "left on its limit"));
      left.classList.add("near");
    }
    var heading;
    if (p.has_page) {
      heading = el("button", "plan-link", p.name);
      heading.type = "button";
      heading.addEventListener("click", function () { openPlan(p); });
    } else {
      heading = el("h3", "", p.name);
    }
    var openBtn = null;
    if (p.has_page) {
      openBtn = el("button", "visit", "Open plan");
      openBtn.type = "button";
      openBtn.setAttribute("aria-label", "Open plan page: " + p.name);
      openBtn.addEventListener("click", function () { openPlan(p); });
    }
    return el("article", "plan " + p.shows, null, [
      el("div", "plan-id", null, [
        el("div", "plan-title-row", null, [heading, el("span", "repo", p.repo)]),
        p.goal ? el("p", "plan-goal", p.goal) : null
      ]),
      el("div", "prog", null, [steps, el("p", "count", said)]),
      el("div", "now", null, [
        p.shows === "still" ? el("b", "", "Stands still" + (p.still_since ? " since " + clock(p.still_since) : "")) : null,
        el("p", "", p.now, [small])
      ].concat(p.job ? starter(p.job, p.start, null, p.name) : [])),
      el("div", "plan-right", null, [openBtn, left.childNodes.length ? left : null])
    ]);
  }
  function direction(o) {
    var d = o.first, words = o.to.map(function (x) { return x.word; }), same = words.every(function (w) { return w === words[0]; });
    var tone = { Done: "done", "Not done": "no", "Refused, not sent": "no" }[d.word] || "wait";
    var small = el("small", "", "To " + o.to.map(function (x) { return "“" + x.to + "”" + (same ? "" : " (" + x.word + ")"); }).join(", ") + ".");
    if (d.reason) { small.append(" ", el("b", "", "Why:"), " " + d.reason); }
    if (d.why) { small.append(" ", el("b", "", "Not sent:"), " " + d.why); }
    var cut = d.message && d.message.replace(/\s+/g, " ").length > d.text.length;
    return el("li", "", null, [el("time", "", clock(d.at)), el("div", "", null, [el("p", "", d.text, [small]), cut ? whole(d.message) : null]), same ? el("em", tone, d.word) : null]);
  }
  function orders(list) {
    var rows = {};
    return list.reduce(function (out, d) {
      var key = JSON.stringify([d.message || d.text, d.why || ""]);
      if (!rows[key]) { out.push(rows[key] = { first: d, to: [] }); }
      rows[key].to.push({ to: d.to, word: d.word });
      return out;
    }, []);
  }
  function repair(r) {
    var link = el("a", "", "Pull request");
    link.href = /^https:\/\//.test(r.link) ? r.link : "#";
    return el("li", "", null, [el("p", "", r.what, [el("small", "", "Merged " + when(r.at) + ". ", [link])])]);
  }
  function waiting(c) { return !c.sent && !c.wrote; }
  function job(j) {
    return el("li", "", null, [el("p", "", j.title, [j.text && j.text !== j.title ? el("small", "", (j.start && j.start.tab ? "The problem was: " : "") + j.text) : null])].concat(starter(j.id, j.start, j.cannot, j.title)));
  }
  function tab(t) {
    var labelMap = { works: "Working", tab: "Waits for tab", you: "Needs you", stopped: "Stopped", finished: "Finished" };
    var snippet = t.above ? count(t.above, "question", "questions") + " above" : t.does === "tab" ? "Waits for “" + t["for"] + "”" : t.now || "No recent message.";
    var btn = visit(t.name, { session: t.session }, "Open tab");
    return el("li", "tab-card is-" + t.does, null, [
      el("div", "tab-card-top", null, [
        el("h3", "", t.name),
        el("span", "tab-badge", null, [el("i"), document.createTextNode(labelMap[t.does] || t.does)])
      ]),
      el("p", "tab-snippet", snippet),
      el("div", "tab-foot", null, [
        el("span", "tab-time", t.changed ? when(t.changed) : ""),
        btn[0],
        btn[1]
      ])
    ]);
  }
  function drawTabFilters(allTabs) {
    var counts = { all: allTabs.length, you: 0, works: 0, stopped: 0, tab: 0, finished: 0 };
    allTabs.forEach(function (t) { counts[t.does] = (counts[t.does] || 0) + 1; });
    var defs = [["all", "All"], ["you", "Needs you"], ["works", "Working"], ["stopped", "Stopped"], ["tab", "Waiting"], ["finished", "Finished"]]
      .filter(function (d) { return d[0] === "all" || counts[d[0]]; });
    if (tabFilter !== "all" && !counts[tabFilter]) { tabFilter = "all"; }
    var bar = $("tab-filters");
    if (defs.length <= 2) { bar.hidden = true; return; }
    bar.hidden = false;
    var sig = JSON.stringify([tabFilter, defs.map(function (d) { return [d[0], counts[d[0]]]; })]);
    if (bar.dataset.sig === sig) { return; }
    bar.dataset.sig = sig;
    bar.replaceChildren(...defs.map(function (d) {
      var b = el("button", "", d[1] + " (" + counts[d[0]] + ")");
      b.type = "button";
      b.setAttribute("aria-pressed", String(tabFilter === d[0]));
      b.addEventListener("click", function () { tabFilter = d[0]; take(state); });
      return b;
    }));
  }

  /* ---- the coordinator ---- */
  function boss() {
    var b = state.boss, until = b.until && clock(b.until) + (new Date(b.until * 1000).toDateString() === new Date().toDateString() ? " today" : " tomorrow");
    var last = b.talk[b.talk.length - 1];
    var looked = b.waits ? state.now - last.at < 300 ? " It has your order and checks first that no agent wrote it. The answer takes about two minutes." : " Your order of " + clock(last.at) + " still waits for its answer." : b.busy ? " Looking at tabs now." : b.looked_at ? " Last checked " + when(b.looked_at) + "." : "";
    var pillLabel = { off: "Coordinator · OFF", propose: "Coordinator · TRIAL", on: "Coordinator · ON", paused: "Coordinator · PAUSED" }[b.mode] || "Coordinator";
    var said = { off: b.live && b.orca === false ? "Off. It needs the Orca app. Without Orca, type /coordinate in a tab." : b.live ? "Off — press Start to direct open tabs for 24 h." : "Off — press Start to propose orders for 24 h.",
      propose: "Trial until " + until + ": proposes only, sends nothing." + (b.live ? " Stop, then Start to go live." : "") + looked,
      on: "Active until " + until + "." + looked,
      paused: "Paused — press Resume to continue directing tabs." }[b.mode];
    $("boss").className = "boss is-" + b.mode;
    if ($("boss-title").textContent !== pillLabel) { $("boss-title").textContent = pillLabel; }
    if ($("boss-state").textContent !== said) { $("boss-state").textContent = said; }
    var offers = { off: ["start"], paused: ["resume", "stop"] }[b.mode] || ["pause", "stop"];
    document.querySelectorAll("[data-do]").forEach(function (x) { x.hidden = offers.indexOf(x.dataset.do) < 0; });
    $("order-send").disabled = b.mode === "off" || b.mode === "paused";
    var talk = JSON.stringify(b.talk);
    if ($("boss-talk").dataset.said !== talk) {
      $("boss-talk").dataset.said = talk;
      $("boss-talk").replaceChildren(...b.talk.flatMap(function (one) { return [el("dt", "", one.who + ", " + clock(one.at)), el("dd", "", one.text)]; }));
    }
    var newest = b.talk[b.talk.length - 1], old = newest && state.tabs.some(function (t) { return t.changed > newest.at; });
    $("boss-last").hidden = !newest;
    if (newest) {
      $("boss-last-title").textContent = (newest.who === "You" ? "Your last order, " : "Last answer, ") + when(newest.at) + (old && newest.who !== "You" ? ". Older than newest tab change." : "");
    }
  }
  function tell(body, buttons) {
    buttons.forEach(function (x) { x.disabled = true; });
    return post("/coordinator", body).then(function (answer) { $("boss-said").textContent = ""; buttons.forEach(function (x) { x.disabled = false; }); take(answer); return true; },
      function (problem) { $("boss-said").textContent = problem.message; buttons.forEach(function (x) { x.disabled = false; }); return false; });
  }
  function order() {
    var box = $("order"), text = box.value.trim();
    if (!text || $("order-send").disabled) { return; }
    tell({ do: "order", text: text }, [$("order-send")]).then(function (ok) { if (ok && box.value.trim() === text) { box.value = ""; sessionStorage.removeItem("order"); } });
  }

  /* ---- drawing ---- */
  function few(id, items, first) {
    var button = $(id + "-more"), all = button.getAttribute("aria-expanded") === "true";
    button.hidden = items.length < first + 2;
    button.textContent = all ? "Show fewer" : "Show all " + items.length;
    return button.hidden || all ? items : items.slice(0, first);
  }
  function put(id, items, make, key) {
    var list = $(id), old = drawn[id] || {}, fresh = {};
    var nodes = items.map(function (item, i) {
      var k = key ? item[key] : i, facts = JSON.stringify(item);
      fresh[k] = old[k] && old[k].facts === facts ? old[k] : { facts: facts, node: make(item) };
      return fresh[k].node;
    });
    var had = document.activeElement, held = had && list.contains(had) && had.dataset.k, caret = held && had.selectionStart;
    if (nodes.length !== list.children.length || nodes.some(function (n, j) { return list.children[j] !== n; })) { list.replaceChildren(...nodes); }
    if (had !== document.activeElement && list.contains(had)) { had.focus({ preventScroll: true }); }
    else if (held && !list.contains(had)) {
      var again = Array.from(list.querySelectorAll("[data-k]")).filter(function (n) { return n.dataset.k === held; })[0];
      if (again) { again.focus({ preventScroll: true }); again.setSelectionRange(caret, caret); }
    }
    drawn[id] = fresh;
    if ($(id + "-part")) { $(id + "-part").hidden = !items.length; }
  }
  function given(j) { var start = (state.starts || {})[j.id] || {}; return start.tab ? "tab" : start.soon ? "soon" : ""; }
  function gets(one, many) {
    var had = state.jobs.map(given), tabs = had.filter(function (g) { return g === "tab"; }).length, soon = had.filter(function (g) { return g === "soon"; }).length;
    return [tabs ? count(tabs, one + " has a tab", many + " have a tab") : "", soon ? count(soon, tabs ? "starts" : one + " starts", tabs ? "start" : many + " start") : ""].filter(Boolean).join(", ");
  }
  function words() {
    var open = state.waiting, n = { works: 0, tab: 0, you: 0, stopped: 0, finished: 0 };
    state.tabs.forEach(function (t) { n[t.does] += 1; });
    var free = state.jobs.filter(function (j) { return !given(j); }), held = state.jobs.length - free.length;
    var since = free.map(function (j) { return j.since; }).filter(Boolean), oldest = since.length ? Math.min(...since) : null;
    var said = JSON.stringify([open, n, state.jobs.map(given), state.plans.map(function (p) { return [p.name, p.shows]; }), free.length, held, oldest]);
    if ($("headline").dataset.said === said) { return; }
    $("headline").dataset.said = said;
    $("headline").textContent = open ? count(open, "answer waits for you", "answers wait for you") : "Nothing waits for you";
    var still = state.plans.filter(function (p) { return p.shows === "still"; }).map(function (p) { return "“" + p.name + "”"; }), link = el("a", "", still.join(" and "));
    link.href = "#plans-part";
    $("advice").replaceChildren(...(still.length ? [link, " ", el("b", "", still.length === 1 ? "stands still." : "stand still.")] : []));
    var jobs = el("a", "", free.length ? count(free.length, "job waits for an agent", "jobs wait for an agent") : gets("job", "jobs"));
    jobs.href = "#jobs-part";
    jobs.addEventListener("click", function () { $("jobs-part").open = true; });
    $("jobline").hidden = !state.jobs.length;
    $("jobline").replaceChildren(open ? "" : "No question waits. ", jobs, oldest ? ", the oldest since " + new Date(oldest * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "long" }) + "." : ".", free.length && held ? " " + gets("more", "more") + "." : "");
    $("tally").textContent = count(state.tabs.length, "tab", "tabs") + ": " + [["works", "working", "working"], ["you", "needs you", "need you"], ["tab", "waits for another tab", "wait for another tab"], ["stopped", "stopped", "stopped"], ["finished", "finished", "finished"]]
      .filter(function (w) { return n[w[0]]; }).map(function (w) { return count(n[w[0]], w[1], w[2]); }).join(" · ");
    document.title = (open ? "(" + open + ") " : "") + "Today · Run Board";
  }
  function questions() {
    var open = state.cards.filter(waiting), keys = open.map(function (c) { return c.session || c.id; });
    var starts = state.starts || {};
    return keys.filter(function (k, i) { return keys.indexOf(k) === i; }).flatMap(function (k) { return open.filter(function (c, i) { return keys[i] === k; }); })
      .map(function (c) {
        var back = state.directions.filter(function (d) { return d.card === c.id && d.word !== "Refused, not sent" && d.word !== "Proposed, not sent"; })[0];
        return Object.assign({}, c, { back: back ? back.at : null, start: c.job ? starts[c.job] : null });
      });
  }
  function sheets(cards) {
    var groups = [];
    cards.forEach(function (c) {
      var last = groups[groups.length - 1], key = c.context || c.id;
      if (last && last.key === key) { last.cards.push(c); } else { groups.push({ key: key, cards: [c] }); }
    });
    return groups;
  }
  function noticed(next) {
    var open = state && state.read_at ? state.cards.filter(waiting).map(function (c) { return c.id; }) : [];
    var one = next.cards.filter(function (c) { return !c.sent && c.wrote && !c.wrote.by && open.indexOf(c.id) >= 0; })[0];
    if (one) { $("sentnote").textContent = "You answered “" + (one.title || "a decision") + "” in its tab " + when(one.wrote.ts) + ". It is under “Already answered” now."; }
  }
  function index(cards) {
    $("index").hidden = cards.length < 3;
    put("index", cards.length < 3 ? [] : cards.map(function (c) { return { id: c.id, title: c.title || "A decision in “" + c.tab + "”" }; }), function (c) {
      var link = el("a", "", c.title);
      link.href = "#c" + c.id;
      return el("li", "", null, [link]);
    }, "id");
  }
  function fresh() {
    var alarms = [], slow = state && state.read_at && state.now - state.read_at > 60;
    if (lost) { alarms.push("The board stopped at " + clock(lost / 1000) + ", so this page is old. Start it again: ~/.claude/scripts/run-board"); }
    if (state && state.problem) { alarms.push("The page cannot read the tabs: " + state.problem); }
    if (state && state.boss.why) { alarms.push("The coordinator paused itself. " + state.boss.why); }
    if (state && state.boss.problem) { alarms.push("The coordinator has a fault: " + state.boss.problem); }
    var none = state && state.read_at && !state.coordinator && state.boss.mode !== "on";
    $("nobody").textContent = !none ? "" : state.boss.orca === false ? "No coordinator passes your answers on, and without Orca no tab gets them by itself. Type /coordinate in a tab: it carries them." :
      "No coordinator passes your answers on. An answer still goes to its own tab at once. For the rest, " + (state.boss.live ? "press Start." : "type /coordinate in a tab.");
    var said = alarms.join("\n");
    if ($("alarms").dataset.said !== said) { $("alarms").dataset.said = said; $("alarms").replaceChildren(...alarms.map(function (a) { return el("p", "alarm", a); })); }
    $("fresh").className = "fresh" + (lost || (state && state.problem) ? " stale" : slow ? " slow" : "");
    $("fresh").textContent = state && state.read_at ? (slow ? "Last read " : "Read ") + when(state.read_at) : "Reading";
  }
  function take(next) {
    if (state && state.server !== next.server) { location.reload(); return; }
    next.cards.forEach(function (c) { c.about = (next.contexts || {})[c.context]; });
    noticed(next);
    state = next; lost = null;
    $("boss").hidden = false;
    boss();
    drawCos();
    if (state.read_at) {
      var answered = state.cards.filter(function (c) { return !waiting(c); }), open = questions(), starts = state.starts || {}, sent = orders(state.directions);
      var repairs = state.repairs || [];
      index(open);
      put("asks", sheets(open), sheet, "key");
      put("past", answered, past, "id");
      $("past-title").textContent = "Already answered (" + answered.length + ")";
      put("plans", state.plans.map(function (p) { return Object.assign({}, p, { start: p.job ? starts[p.job] : null }); }), plan, "plan");
      put("jobs", state.jobs.map(function (j) { return Object.assign({}, j, { start: starts[j.id] }); }), job, "id");
      var held = state.jobs.filter(given).length;
      if (held > heldBefore) { $("jobs-part").open = true; }
      heldBefore = held;
      $("jobs-title").textContent = "Agents can do this (" + state.jobs.length + ")";
      $("jobs-note").textContent = (held ? gets("job", "jobs") + ". " : "") + (held < state.jobs.length ? "Each job starts only when you press its button." : "");
      put("repairs", repairs, repair);
      $("repairs-title").textContent = "Repaired by itself in the last 7 days (" + repairs.length + ")";
      put("directions", sent, direction);
      $("directions-title").textContent = "What the coordinator ordered (" + sent.length + ")";
      var asks = {};
      open.forEach(function (c) { if (c.session) { asks[c.session] = (asks[c.session] || 0) + 1; } });
      var allTabs = state.tabs.map(function (t) { return Object.assign({}, t, { above: t.does === "you" ? asks[t.session] || 0 : 0 }); });
      drawTabFilters(allTabs);
      var shownTabs = tabFilter === "all" ? allTabs : allTabs.filter(function (t) { return t.does === tabFilter; });
      put("tabs", few("tabs", shownTabs, 9), tab, "session");
      words();
    }
    fresh();
  }
  function read() {
    var before = clicks;
    fetch("/today.json", { cache: "no-store" }).then(function (r) {
      if (!r.ok) { throw new Error(r.status); }
      return r.json();
    }).then(function (next) { if (before === clicks) { take(next); } })
      .catch(function () { lost = lost || Date.now(); fresh(); }).then(function () { clearTimeout(timer); timer = setTimeout(read, document.hidden ? 15000 : state && state.read_at ? 1500 : 500); });
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { read(); } });
  $("tabs-more").addEventListener("click", function () { this.setAttribute("aria-expanded", String(this.getAttribute("aria-expanded") !== "true")); take(state); });
  $("cos-open").addEventListener("click", function () { if (state && state.cos) { openCos(state.cos); } });
  $("order-toggle").addEventListener("click", function () {
    var box = $("boss-compose"), open = box.hidden;
    box.hidden = !open;
    this.setAttribute("aria-expanded", String(open));
    if (open) { $("order").focus(); }
  });
  $("check").addEventListener("click", function () {
    var button = this;
    button.disabled = true; button.textContent = "Checking…";
    post("/check", {})
      .then(function (answer) {
        take(answer);
        var wrote = answer.cards.filter(function (c) { return c.wrote && !c.sent; }).length;
        $("checked").textContent = "Checked " + count(answer.tabs.length, "tab", "tabs") + " at " + clock(answer.read_at) + ". " + count(answer.waiting, "answer waits", "answers wait") + " for you" +
          (wrote ? ", and to " + count(wrote, "question", "questions") + " you wrote something in the tab already." : ".");
      }).catch(function (problem) { $("checked").textContent = "The check failed: " + problem.message; })
      .then(function () { button.disabled = false; button.textContent = "Check tabs"; });
  });
  document.querySelectorAll("[data-do]").forEach(function (button) {
    button.addEventListener("click", function () {
      tell({ do: button.dataset.do }, [button]).then(function () { if (button.hidden) { document.querySelector("[data-do]:not([hidden])").focus(); } });
    });
  });
  $("order").value = sessionStorage.getItem("order") || "";
  if ($("order").value) { $("boss-compose").hidden = false; $("order-toggle").setAttribute("aria-expanded", "true"); }
  $("order").addEventListener("input", function () { sessionStorage.setItem("order", this.value); });
  $("order").addEventListener("keydown", function (e) { if (e.key === "Enter" && !e.isComposing) { order(); } });
  $("order-send").addEventListener("click", order);
  read();
})();
