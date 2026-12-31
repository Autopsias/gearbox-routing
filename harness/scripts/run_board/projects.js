/* The Projects view: graceful in-page viewer, interactive 3D building & List views with
   Prioritize + Start tab actions, and inline saving for spec decisions & prototype reviews. */
const said = document.getElementById("said");
async function postJson(path, body) {
  try {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Board-Token": document.querySelector("meta[name=board-token]").content },
      body: JSON.stringify(body)
    });
    const data = await r.json();
    return { ok: r.ok, data: data, error: data.error || "" };
  } catch {
    return { ok: false, data: {}, error: "The board does not answer." };
  }
}
async function post(path, body) {
  return (await postJson(path, body)).error;
}

document.addEventListener("click", async (event) => {
  const file = event.target.closest("[data-open]");
  if (file) {
    const proj = file.dataset.project, idx = +file.dataset.open;
    if (window.viewer) {
      window.viewer.open({
        title: file.dataset.title || file.textContent.trim(),
        kindLabel: file.dataset.kind || "Preview",
        media: file.dataset.media || "iframe",
        url: `/view/project/${encodeURIComponent(proj)}/${idx}`,
        onExternal: async () => {
          const err = await post("/open", { project: proj, file: idx });
          if (err) { said.textContent = err; said.hidden = false; }
        }
      });
      return;
    }
    said.textContent = await post("/open", { project: proj, file: idx });
    said.hidden = !said.textContent;
    return;
  }

  const planBtn = event.target.closest("[data-open-plan]");
  if (planBtn && window.viewer) {
    window.viewer.open({
      title: planBtn.dataset.title || planBtn.dataset.openPlan,
      kindLabel: "Plan",
      media: "iframe",
      url: `/view/plan/${encodeURIComponent(planBtn.dataset.project)}/${encodeURIComponent(planBtn.dataset.openPlan)}`
    });
    return;
  }

  const prioBtn = event.target.closest("[data-prio-req]");
  if (prioBtn) {
    const proj = prioBtn.dataset.project, reqId = prioBtn.dataset.prioReq;
    const next = prioBtn.getAttribute("aria-pressed") !== "true";
    prioBtn.disabled = true;
    const res = await postJson("/prioritize", { project: proj, req: reqId, active: next });
    prioBtn.disabled = false;
    const msg = prioBtn.parentElement && prioBtn.parentElement.querySelector(".req-msg");
    if (!res.ok) {
      if (msg) { msg.textContent = res.error; msg.className = "req-msg bad"; }
      else { said.textContent = res.error; said.hidden = false; }
      return;
    }
    const on = Boolean(res.data.prioritized);
    document.dispatchEvent(new CustomEvent("rb-priority-changed", { detail: { project: proj, req: reqId, on: on } }));
    if (msg) { msg.textContent = on ? "Pinned for next plan." : "Removed from priorities."; msg.className = "req-msg"; }
    return;
  }

  const startBtn = event.target.closest("[data-start-req]");
  if (startBtn) {
    const proj = startBtn.dataset.project, reqId = startBtn.dataset.startReq;
    const msg = startBtn.parentElement && startBtn.parentElement.querySelector(".req-msg");
    startBtn.disabled = true;
    startBtn.textContent = "Starting…";
    if (msg) { msg.textContent = "Opening an Orca tab…"; msg.className = "req-msg"; }
    const err = await post("/start-req", { project: proj, req: reqId });
    if (err) {
      startBtn.disabled = false;
      startBtn.textContent = "Start tab to plan/fix";
      if (msg) { msg.textContent = err; msg.className = "req-msg bad"; }
      else { said.textContent = err; said.hidden = false; }
    } else {
      startBtn.textContent = "Tab started";
      if (msg) { msg.textContent = "Orca tab opened for " + reqId + "."; msg.className = "req-msg"; }
    }
  }
});

/* Refresh when files change in the background */
(async () => {
  const mine = document.querySelector("meta[name=read]");
  let busy = false;
  for (const what of ["pointerdown", "keydown", "input"]) addEventListener(what, () => { busy = true; }, { once: true });
  if (Date.now() / 1000 - mine.content < 5) return;
  for (let i = 0; i < 20; i++) {
    await new Promise((go) => setTimeout(go, 700));
    const page = await fetch(location.pathname).then((r) => r.ok ? r.text() : "").catch(() => "");
    const next = page && new DOMParser().parseFromString(page, "text/html");
    const read = next && next.querySelector("meta[name=read]");
    if (!read || read.content === mine.content) continue;
    if (read.dataset.mark === mine.dataset.mark) document.querySelector(".fresh").textContent = next.querySelector(".fresh").textContent;
    else if (!busy) location.reload();
    else {
      said.innerHTML = 'Something changed here. <a href="">Show it</a>';
      said.hidden = false;
    }
    return;
  }
})();

/* Inline answers with sessionStorage draft persistence */
for (const form of document.querySelectorAll(".reply")) {
  const words = form.querySelector("textarea"), save = form.querySelector("button"), key = "answer:" + form.dataset.card;
  const choice = () => form.querySelector("input:checked")?.value;
  const able = () => { save.disabled = form.querySelector("input") ? !choice() && !words.value.trim() || choice() === "change" && !words.value.trim() : !words.value.trim(); };
  const kept = JSON.parse(sessionStorage.getItem(key) || "null");
  if (kept) {
    words.value = kept.words;
    for (const one of form.querySelectorAll("input")) one.checked = one.value === kept.choice;
  }
  able();
  form.addEventListener("input", () => { sessionStorage.setItem(key, JSON.stringify({ words: words.value, choice: choice() })); able(); });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    save.disabled = true;
    const problem = await post("/pick", { card: form.dataset.card, seen: form.dataset.seen, key: choice() || "own", note: words.value });
    form.querySelector(".said").textContent = problem;
    if (problem) return able();
    sessionStorage.removeItem(key);
    const done = document.createElement("div"), option = form.querySelector("input:checked + span b")?.textContent;
    done.className = "given";
    done.tabIndex = -1;
    done.innerHTML = `<p class="saved">Saved</p><p><b>You answered:</b> ${esc([option && option + ".", words.value.trim()].filter(Boolean).join(" "))}</p><p>A tab of the project gets it in about one minute, and writes it into the specification.</p><button type="button" class="visit">Change the answer</button>`;
    done.querySelector("button").addEventListener("click", () => { done.replaceWith(form); able(); words.focus(); });
    form.replaceWith(done);
    done.focus({ preventScroll: true });
  });
}

/* One-by-one answer carousel */
const turns = document.querySelector(".turns");
if (turns) {
  const buttons = [...document.querySelectorAll("[data-turn]")], calm = matchMedia("(prefers-reduced-motion:reduce)"), step = () => turns.clientWidth + 16;
  const at = () => Math.round(turns.scrollLeft / step());
  const ends = () => { buttons[0].disabled = at() === 0; buttons[1].disabled = at() >= turns.children.length - 1; };
  for (const button of buttons) button.addEventListener("click", () => turns.scrollTo({ left: (at() + +button.dataset.turn) * step(), behavior: calm.matches ? "auto" : "smooth" }));
  turns.addEventListener("scroll", ends, { passive: true });
  ends();
}

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
const cut = (s, n) => s.length > n ? s.slice(0, n).replace(/\s+\S*$/, "") + "…" : s;
const WORD = { met: "Met", gap: "Not met", soon: "Will be checked", never: "Never checked", none: "In no plan" };
const LOW = 0.34, TALL = 0.62, FLAT = 0.1, HIGH = 1.15;

function building(root) {
  const { address, name, lost: apart, plans, reqs, priorities = [] } = JSON.parse(root.dataset.project);
  const byId = Object.fromEntries(reqs.map((r) => [r.id, r]));
  const prioSet = new Set(priorities);
  if (!plans.length || !reqs.length) return;
  const gaps = reqs.filter((r) => r.state === "gap"), free = gaps.filter((r) => r.next === null), lost = reqs.filter((r) => r.state === "none");
  const narrow = () => root.clientWidth < 560;
  for (const r of reqs) r.floors = Object.keys(r.on).map(Number).sort((a, b) => a - b);
  const checked = reqs.some((r) => r.now !== null), failed = reqs.some((r) => Object.values(r.on).some((c) => c.s === "gap"));
  const words = {
    building: "Each floor is a plan, and the lowest floor comes first. Each block is a requirement. Click any gap to prioritise it or start a tab." + (!checked ? "" :
      (failed ? " Red threads show failed checks; rings above the roof have no later check." : "")),
    list: "Each plan and each requirement, with direct actions to prioritise gaps or open plan pages."
  };
  const has = (state) => reqs.some((r) => r.state === state);
  const signs = [["met", "met", has("met")], ["gap", "not met", has("gap")], ["old", "earlier result", reqs.some((r) => r.floors.some((i) => i !== r.now && r.on[i].s !== "soon"))], ["never", "never checked", has("never")],
    ["again", "checked again later", gaps.some((r) => r.next !== null)], ["soon", "not checked yet", has("soon")], ["none", "in no plan", lost.length]].filter((s) => s[2]);
  root.insertAdjacentHTML("afterbegin", `<div class="space"><div class="look" role="group" aria-label="View"><button type="button" data-view="building">Building</button><button type="button" data-view="list">List</button></div>
<svg class="draw" tabindex="0" role="img"></svg><p class="tip" hidden></p><ul class="signs">${signs.map((s) => `<li><i class="q ${s[0]}"></i>${s[1]}</li>`).join("")}<li class="hint"></li></ul></div><div class="beside" aria-live="polite"></div>`);
  const svg = root.querySelector(".draw"), tip = root.querySelector(".tip"), panel = root.querySelector(".beside"), note = document.getElementById("note"), hint = root.querySelector(".hint");
  svg.setAttribute("aria-label", `${name} as a building with ${plans.length} floors. The list view has the same facts. Arrow keys turn it or pick a floor.`);
  let turn = -26, tilt = 19, chosen = null, over = null, drag = null, moved = false;

  const rooms = [...plans.keys(), null].map((i) => ({ i, all: reqs.filter((r) => r.first === i) })).filter((g) => g.all.length);
  let W = 0, D = 1, side = 0;
  function lay() {
    D = clamp(Math.round(Math.sqrt(reqs.length / (narrow() ? 3 : 7))), 1, 5);
    W = side = 0;
    for (const g of rooms) {
      if (g.i === null && W) W += 1.2;
      g.x = W;
      g.all.forEach((r, k) => { r.x = W + Math.floor(k / D) + 0.5; r.z = k % D + 0.5; });
      W += Math.ceil(g.all.length / D) + 0.6;
      if (g.i !== null) side = W - 0.6;
    }
    W -= 0.6;
  }

  function draw() {
    const w = svg.clientWidth, small = narrow(), many = plans.length > 4, h = small ? (many ? 410 : 330) : many ? 640 : 430;
    if (!w) return;
    lay();
    hint.textContent = small ? "Drag to turn. Choose a floor." : "Drag to turn. Click a floor or block to act.";
    const names = small ? 54 : clamp(Math.max(...plans.map((p) => Math.max(p.short.length * 7.6, p.words.length * 6.6))) + 60, 180, 290);
    const a = turn * Math.PI / 180, b = tilt * Math.PI / 180, [ca, sa, cb, sb] = [Math.cos(a), Math.sin(a), Math.cos(b), Math.sin(b)];
    const flat = (x, y, z) => { const u = x - W / 2, v = z - D / 2, far = v * ca - u * sa; return [u * ca + v * sa, far * sb - y * cb]; };
    const x0 = -0.3, xe = W + 0.3, x1 = side ? side + 0.3 : xe, z0 = -0.3, z1 = D + 0.3, base = -1.1;
    let step = 2;
    const size = () => {
      const all = [base, (plans.length - 1) * step + (lost.length ? 1.2 : free.length ? HIGH + 0.15 : 0.9)].flatMap((y) => [x0, y === base ? xe : x1].flatMap((x) => [z0, z1].map((z) => flat(x, y, z))));
      const xs = all.map((p) => p[0]), ys = all.map((p) => p[1]);
      return [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
    };
    let [l, r, t, u] = size();
    const wide = Math.min((w - names - 26) / (r - l), 58);
    if (plans.length > 1) step = clamp(step + ((h - 40) / wide - (u - t)) / ((plans.length - 1) * cb), Math.max(1.55, 43 / (wide * cb)), 3.6);
    [l, r, t, u] = size();
    const s = Math.min((w - names - 26) / (r - l), (h - 40) / (u - t), 58), ox = names + (w - names - 26 - (r - l) * s) / 2 - l * s, oy = 20 + (h - 40 - (u - t) * s) / 2 - t * s;
    const at = (x, y, z) => { const p = flat(x, y, z); return [ox + p[0] * s, oy + p[1] * s]; };
    const shape = (c, ...p) => `<polygon class="${c}" points="${p.map((q) => q[0].toFixed(1) + "," + q[1].toFixed(1)).join(" ")}"/>`;
    const solid = (xa, xb, ya, yb, za, zb) => {
      const sideX = sa < 0 ? xb : xa;
      return shape("f", at(xa, ya, zb), at(xb, ya, zb), at(xb, yb, zb), at(xa, yb, zb)) + shape("s", at(sideX, ya, za), at(sideX, ya, zb), at(sideX, yb, zb), at(sideX, yb, za)) + shape("t", at(xa, yb, za), at(xb, yb, za), at(xb, yb, zb), at(xa, yb, zb));
    };
    const line = (q, from, to, c) => { const [m, n] = [at(q.x, from, q.z), at(q.x, to, q.z)]; return `<line class="${c}" x1="${m[0]}" y1="${m[1]}" x2="${n[0]}" y2="${n[1]}"/>`; };
    const back = [...reqs].sort((p, q) => (p.z * ca - p.x * sa) - (q.z * ca - q.x * sa));
    const one = chosen && chosen.r ? chosen.r : over, only = chosen && chosen.f !== undefined ? chosen.f : null;
    const top = (q, i) => i * step + (q.now !== i ? (q.on[i].s === "soon" ? 0 : FLAT) : q.state === "gap" ? TALL : LOW);
    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    svg.setAttribute("height", h);
    let out = `<g class="shade">${shape("", at(x0, base, z0), at(xe + 1, base, z0 + 0.8), at(xe + 1, base, z1 + 0.9), at(x0 + 0.3, base, z1 + 0.5))}</g><g class="ground">${solid(x0, xe, base, -0.12, z0, z1)}</g>`;
    let labels = "", ends = "", prioMarks = "";
    for (const q of lost) {
      const isPrio = prioSet.has(q.id);
      out += `<g class="cell none${isPrio ? " prio" : ""}${one && one !== q.id ? " dim" : ""}" data-r="${esc(q.id)}">${shape("t", at(q.x - 0.38, -0.12, q.z - 0.38), at(q.x + 0.38, -0.12, q.z - 0.38), at(q.x + 0.38, -0.12, q.z + 0.38), at(q.x - 0.38, -0.12, q.z + 0.38))}</g>`;
      if (isPrio) {
        const pt = at(q.x, 0.25, q.z);
        prioMarks += `<g class="prio-mark" data-r="${esc(q.id)}"><circle cx="${pt[0]}" cy="${pt[1]}" r="5.5"/></g>`;
      }
    }
    const room = plans.length > 1 ? step * s * cb : 99, fit = Math.floor((names - 56) / 7.4);
    const title = (text) => {
      if (text.length <= fit || room < 60) return [cut(text, fit)];
      const splitAt = Math.max(text.lastIndexOf(" ", fit), 1);
      return [text.slice(0, splitAt), cut(text.slice(splitAt + 1), fit)];
    };
    plans.forEach((p, i) => {
      const y = i * step;
      out += `<g class="floor${only !== null && only !== i ? " off" : ""}" data-f="${i}"><g class="plate ${p.state || "later"}">${solid(x0, x1, y - 0.12, y, z0, z1)}</g>`;
      for (const g of rooms.slice(1).filter((g) => g.i !== null)) { const [m, n] = [at(g.x - 0.3, y, z0), at(g.x - 0.3, y, z1)]; out += `<line class="wall" x1="${m[0]}" y1="${m[1]}" x2="${n[0]}" y2="${n[1]}"/>`; }
      let lines = "";
      for (const q of back) {
        const c = q.on[i];
        if (!c) continue;
        const old = c.s !== "soon" && q.now !== i, me = one === q.id, dim = one && !me ? " dim" : "", isPrio = prioSet.has(q.id) && q.now === i;
        const k = [q.x - 0.38, q.x + 0.38], m = [q.z - 0.38, q.z + 0.38];
        const cls = `cell ${c.s}${old ? " old" : ""}${c.s === "soon" && q.state === "gap" && q.next === i ? " again" : ""}${isPrio ? " prio" : ""}${me ? " hot" : ""}${dim}`;
        out += `<g class="${cls}" data-r="${esc(q.id)}">${c.s === "soon" ? shape("t", at(k[0], y, m[0]), at(k[1], y, m[0]), at(k[1], y, m[1]), at(k[0], y, m[1])) : solid(k[0], k[1], y, top(q, i), m[0], m[1])}</g>`;
        const next = q.floors.find((f) => f > i);
        if (next !== undefined && (me || c.s === "gap")) lines += line(q, top(q, i), next * step, `thread${q.state === "gap" ? "" : " ok"}${me ? " mine" : ""}${dim}`);
        if (q.state === "gap" && q.now === i && q.next === null) {
          const roof = (plans.length - 1) * step + HIGH, e = at(q.x, roof, q.z);
          lines += line(q, top(q, i), roof, `thread${dim}`);
          ends += `<g class="${isPrio ? "prio-mark" : "end"}${dim}" data-r="${esc(q.id)}"><circle cx="${e[0]}" cy="${e[1]}" r="${isPrio ? "6" : "4.5"}"/></g>`;
        } else if (isPrio) {
          const pt = at(q.x, top(q, i) + 0.32, q.z);
          prioMarks += `<g class="prio-mark${dim}" data-r="${esc(q.id)}"><circle cx="${pt[0]}" cy="${pt[1]}" r="5.5"/></g>`;
        }
      }
      out += lines + "</g>";
      const e = [[x0, z0], [x0, z1], [x1, z0], [x1, z1]].map((c) => at(c[0], y, c[1])).sort((c, d) => c[0] - d[0])[0], long = small ? [""] : title(p.short);
      labels += `<g class="name ${p.state || "later"}${only === i ? " me" : ""}" data-f="${i}"><rect x="${small ? -3 : 0}" y="${e[1] - (small ? 22 : 21) - 9 * (long.length - 1)}" width="${small ? 44 : names - 12}" height="${(small ? 44 : 42) + 18 * (long.length - 1)}" rx="10"/><circle cx="19" cy="${e[1]}" r="13"/><text class="n" x="19" y="${e[1] + 4.5}">${p.n}</text>`
        + (small ? "" : long.map((t, k) => `<text class="a" x="42" y="${e[1] - 3 - 9 * (long.length - 1) + 18 * k}">${esc(t)}</text>`).join("") + `<text class="b" x="42" y="${e[1] + 14 + 9 * (long.length - 1)}">${esc(p.words)}</text>`) + (p.state === "run" ? `<circle class="work" cx="19" cy="${e[1]}" r="13"/>` : "") + "</g>";
    });
    if (free.length && (only === null || free.some((q) => q.now === only))) {
      const e = free.map((q) => at(q.x, (plans.length - 1) * step + HIGH, q.z)).sort((c, d) => c[1] - d[1])[0];
      out += ends + `<text class="roof" x="${clamp(e[0], names + 60, w - 70)}" y="${e[1] - 11}">no later check</text>`;
    }
    if (lost.length && side && only === null) {
      const e = [at(xe, -0.12, z0), at(xe, -0.12, z1), at(side + 1, -0.12, z1)].sort((c, d) => c[1] - d[1])[0];
      out += `<text class="roof none" x="${clamp(e[0], names + 60, w - 40)}" y="${e[1] - 12}">in no plan</text>`;
    }
    svg.innerHTML = out + prioMarks + labels;
    const q = over && !chosen && byId[over];
    tip.hidden = !q || small;
    if (q && !small) {
      const p = at(q.x, q.now === null ? 0 : top(q, q.now), q.z);
      tip.textContent = (prioSet.has(q.id) ? "★ " : "") + cut(q.short, 90);
      tip.style.left = clamp(p[0] - tip.offsetWidth / 2, 4, w - tip.offsetWidth - 4) + svg.offsetLeft + "px";
      tip.style.top = Math.max(4, svg.offsetTop + p[1] - tip.offsetHeight - 14) + "px";
    }
  }

  const reqActionHtml = (r) => {
    if (!["gap", "none", "never"].includes(r.state)) return "";
    const isPrio = prioSet.has(r.id);
    return `<div class="req-acts"><button type="button" class="act-sm${isPrio ? " is-prio" : ""}" data-prio-req="${esc(r.id)}" data-project="${esc(address)}" aria-pressed="${isPrio}">${isPrio ? "Prioritised" : "Prioritise for next plan"}</button><button type="button" class="act-sm" data-start-req="${esc(r.id)}" data-project="${esc(address)}">Start tab to plan/fix</button><span class="req-msg" role="status"></span></div>`;
  };
  const list = (some) => `<ul class="rows">${some.map((r) => `<li><button type="button" data-r="${esc(r.id)}"><i class="q ${r.state}"></i><span>${esc(r.short)}${prioSet.has(r.id) ? ' <span class="prio-pill">Prioritised</span>' : ""}</span></button></li>`).join("")}</ul>`;
  const block = (title, some, bad) => some.length ? `<h4${bad ? ' class="bad"' : ""}>${title}</h4>${list(some)}` : "";

  function write() {
    if (chosen && chosen.r) {
      const r = byId[chosen.r];
      panel.innerHTML = `<button type="button" class="all-again">Show all</button><p>${esc(r.id)}${r.first === null ? "" : ", first in plan " + plans[r.first].n}${prioSet.has(r.id) ? ' <span class="prio-pill">Prioritised</span>' : ""}</p><h3>${esc(r.short)}</h3>${r.about ? `<p>${esc(r.about)}.</p>` : ""}${r.rest ? `<p>${esc(r.rest)}</p>` : ""}${reqActionHtml(r)}<ol class="story">${[...r.floors].reverse().map((i) =>
        `<li><i class="q ${r.on[i].s}"></i><div><b>${WORD[r.on[i].s]}</b> in plan ${plans[i].n}${r.on[i].d ? ", " + esc(r.on[i].d) : ""}${r.on[i].proof ? `<details><summary>Proof</summary>${esc(r.on[i].proof)}</details>` : ""}</div></li>`).join("")}</ol>${r.state === "gap" && r.next === null ? '<p class="bad">No later plan checks it. Prioritise it above or start a tab to close it.</p>' : r.state === "none" ? "<p>No plan covers this yet. Prioritise it above or start a tab to plan it.</p>" : ""}`;
    } else if (chosen) {
      const p = plans[chosen.f], here = reqs.filter((r) => r.now === chosen.f), later = reqs.filter((r) => r.on[chosen.f] && r.on[chosen.f].s === "soon");
      const openBtn = p.has_page && p.name ? `<div class="beside-plan-acts"><button type="button" class="act-sm" data-open-plan="${esc(p.name)}" data-project="${esc(address)}" data-title="${esc(p.title)}">Open plan page</button></div>` : "";
      panel.innerHTML = `<button type="button" class="all-again">Show all</button><p>Plan ${p.n}, ${esc(p.words)}</p><h3>${esc(p.title)}</h3>${openBtn}` + block("Not met, and no later plan checks it", here.filter((r) => r.state === "gap" && r.next === null), true) + block("Not met", here.filter((r) => r.state === "gap" && r.next !== null)) + block("It will check", later) + block("Met", here.filter((r) => r.state === "met")) + block("Never checked", here.filter((r) => r.state === "never"));
    } else {
      const met = reqs.filter((r) => r.state === "met").length, healed = reqs.filter((r) => r.healed).length;
      const prioItems = reqs.filter((r) => prioSet.has(r.id));
      panel.innerHTML = `<h3>${gaps.length ? gaps.length + " not met" : met === reqs.length ? `All ${met} are met` : met ? `${met} of ${reqs.length} are met` : "Nothing is checked yet"}</h3>${healed ? `<p>${healed} failed in an earlier plan and ${healed > 1 ? "are" : "is"} met now.</p>` : ""}${gaps.length || lost.length ? "<p>Select any issue below (or on the building) to prioritise it or start a tab to fix it.</p>" : ""}`
        + block("Prioritised for next plan", prioItems)
        + block(`No later plan checks ${free.length > 1 ? "these" : "this"}`, free, true)
        + plans.map((p, i) => { const some = gaps.filter((r) => r.next === i); return block(`Plan ${p.n} checks ${some.length > 1 ? "these" : "this"} again`, some); }).join("")
        + block(esc(apart), lost)
        + (gaps.length || lost.length ? "" : `<ul class="rows">${plans.map((p, i) => `<li><button type="button" data-f="${i}"><i class="q ${p.state === "done" ? "met" : "soon"}"></i><span>${esc(p.short)}<small>Plan ${p.n}, ${esc(p.words)}</small></span></button></li>`).join("")}</ul>`);
    }
    panel.scrollTop = 0;
  }
  function choose(next) { chosen = next; over = null; write(); draw(); }
  function show(view) {
    root.classList.toggle("aslist", view === "list");
    for (const b of root.querySelectorAll("[data-view]")) b.setAttribute("aria-pressed", b.dataset.view === view);
    note.textContent = words[view];
    draw();
  }

  document.addEventListener("rb-priority-changed", (ev) => {
    if (ev.detail.project !== address) return;
    const reqId = ev.detail.req, on = ev.detail.on;
    if (on) prioSet.add(reqId); else prioSet.delete(reqId);
    // Sync list-view buttons & badges
    root.querySelectorAll(`[data-prio-req="${CSS.escape(reqId)}"]`).forEach((b) => {
      b.setAttribute("aria-pressed", String(on));
      b.classList.toggle("is-prio", on);
      b.textContent = on ? "Prioritised" : "Prioritise for next plan";
    });
    root.querySelectorAll(`[data-req-row="${CSS.escape(reqId)}"] summary span`).forEach((span) => {
      const pill = span.querySelector(".prio-pill");
      if (on && !pill) span.insertAdjacentHTML("beforeend", ' <span class="prio-pill">Prioritised</span>');
      else if (!on && pill) pill.remove();
    });
    write();
    draw();
  });

  root.addEventListener("click", (event) => {
    if (event.target.closest("[data-prio-req],[data-start-req],[data-open-plan]")) return;
    const view = event.target.closest("[data-view]"), r = event.target.closest("[data-r]"), f = event.target.closest("[data-f]");
    if (view) show(view.dataset.view);
    else if (event.target.closest(".all-again")) { choose(null); svg.focus({ preventScroll: true }); }
    else if (moved) return;
    else if (r && !(narrow() && svg.contains(r))) choose(chosen && chosen.r === r.dataset.r ? null : { r: r.dataset.r });
    else if (f) choose(chosen && chosen.f === +f.dataset.f ? null : { f: +f.dataset.f });
  });
  root.addEventListener("pointerover", (event) => {
    const r = event.target.closest("[data-r]"), id = r && root.contains(r) ? r.dataset.r : null;
    if (drag || event.pointerType === "touch" || id === over || (chosen && chosen.r)) return;
    over = id;
    draw();
  });
  root.addEventListener("pointerleave", () => { if (over) { over = null; draw(); } });
  svg.addEventListener("pointerdown", (event) => { drag = [event.clientX, event.clientY, turn, tilt]; moved = false; });
  addEventListener("pointermove", (event) => {
    if (!drag) return;
    const dx = event.clientX - drag[0], dy = event.clientY - drag[1];
    if (!moved && Math.hypot(dx, dy) < 6) return;
    moved = true;
    over = null;
    turn = clamp(drag[2] + dx * 0.35, -65, 65);
    if (event.pointerType !== "touch") tilt = clamp(drag[3] + dy * 0.3, 8, 70);
    draw();
  });
  for (const end of ["pointerup", "pointercancel"]) addEventListener(end, () => { drag = null; setTimeout(() => { moved = false; }); });
  svg.addEventListener("keydown", (event) => {
    const way = { ArrowLeft: -8, ArrowRight: 8 }[event.key], up = { ArrowUp: 1, ArrowDown: -1 }[event.key];
    if (way) { turn = clamp(turn + way, -65, 65); draw(); }
    else if (up) choose({ f: clamp((chosen && chosen.f !== undefined ? chosen.f : up > 0 ? -1 : plans.length) + up, 0, plans.length - 1) });
    else if (event.key === "Escape") choose(null);
    else return;
    event.preventDefault();
  });
  new ResizeObserver(draw).observe(svg.parentNode);
  write();
  show(narrow() ? "list" : "building");
}
document.querySelectorAll(".tower").forEach(building);
