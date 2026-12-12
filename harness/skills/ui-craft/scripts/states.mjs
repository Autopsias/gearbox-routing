#!/usr/bin/env node
// Two checks at widths 1366 and 390: dead-link (an a[href^="#"] going nowhere, by behaviour)
// and text-under-element (text painted under another element). node states.mjs <url|file> [--init seed.js] [--widths 1366,390]
// Run from the ui-craft stage work copy (scripts/stage.sh). Exit 0 = nothing found, 1 = findings, 2 = not checked (no browser, load failure, HTTP error, nothing to check).
import { readFileSync, existsSync } from 'node:fs'
import { createRequire } from 'node:module'; import { resolve } from 'node:path'; import { pathToFileURL } from 'node:url'

const o = { widths: '1366,390' }
let target
const a = process.argv.slice(2)
const bail = (msg) => { console.error('states: not checked: ' + msg); process.exit(2) }
for (let i = 0; i < a.length; i++) {
  if (a[i] === '--init' || a[i] === '--widths') { o[a[i].slice(2)] = a[++i]; if (o[a[i - 1].slice(2)] === undefined) bail(a[i - 1] + ' needs a value') }
  else if (!target) target = a[i]
  else { console.error('states: unexpected argument ' + a[i]); process.exit(2) }
}
if (!target) bail('usage: node states.mjs <url|file> [--init seed.js] [--widths 1366,390]')
if (!/^[a-z]+:\/\//.test(target) && !existsSync(target)) bail('no such file ' + target)
const url = /^[a-z]+:\/\//.test(target) ? target : pathToFileURL(resolve(target)).href
let init = null
if ('init' in o) try { init = readFileSync(o.init, 'utf8') } catch { bail('cannot read --init file ' + o.init) }

let chromium
try {
  const req = createRequire(pathToFileURL(process.cwd() + '/'))
  const mod = await import(pathToFileURL(req.resolve('playwright-core')).href)
  chromium = mod.chromium ?? mod.default.chromium
} catch { bail('playwright-core not found from ' + process.cwd() + ' (run from the stage work copy)') }
let browser
try {
  const p = process.env.CHROME_PATH   // set = use only that binary, as stageshow's launcher does
  const tries = p ? [{ executablePath: p }] : [{ channel: 'chrome' }, {}]
  for (const t of tries) { try { browser = await chromium.launch(t); break } catch (e) { console.error('states: launch ' + JSON.stringify(t) + ': ' + e.message.split('\n')[0]) } }
} catch {}
if (!browser) bail('no Chrome or Chromium could start (set CHROME_PATH)')

// Runs in the page. Short selector: tag#id, else the path up to the nearest id.
const SEL = (e) => {
  const p = []
  for (; e && e.nodeType === 1 && e !== document.documentElement; e = e.parentElement) {
    if (e.id) { p.unshift(e.localName + '#' + e.id); break }
    const sib = e.parentElement ? [...e.parentElement.children].filter((c) => c.localName === e.localName) : [e]
    p.unshift(e.localName + (sib.length > 1 ? ':nth-of-type(' + (sib.indexOf(e) + 1) + ')' : ''))
  }
  return p.join(' > ')
}

// HTML Standard "find a potential indicated element": id, then a[name], on the raw and
// the decoded fragment; '' and 'top' (any case) always resolve.
const resolves = (frag) => {
  let dec = frag
  try { dec = decodeURIComponent(frag) } catch {}
  if ([frag, dec].some((f) => f === '' || f.toLowerCase() === 'top')) return true
  return [frag, dec].some((f) => document.getElementById(f) || [...document.querySelectorAll('a[name]')].some((n) => n.getAttribute('name') === f))
}

async function load(w) {
  // bypassCSP: the helpers above are passed into the page as source and eval'd there.
  const ctx = await browser.newContext({ viewport: { width: w, height: w < 600 ? 844 : 900 }, bypassCSP: true })
  if (init) await ctx.addInitScript(init + '\n;window.__statesSeedOk = true')
  const page = await ctx.newPage()
  const resp = await page.goto(url, { waitUntil: 'load', timeout: 30000 })
  if (resp && resp.status() >= 400) throw new Error('HTTP ' + resp.status() + ' for ' + url)
  await page.evaluate(() => Promise.race([document.fonts.ready, new Promise((r) => setTimeout(r, 2000))]))
  await page.waitForTimeout(400)
  // A seed that throws is swallowed by the browser; the flag appended above proves it ran to the end.
  if (init && !(await page.evaluate(() => window.__statesSeedOk === true))) {
    let why = 'it threw at run time'; try { new Function(init) } catch (e) { why = e.message } // compile only, never called
    await browser.close(); bail('--init seed did not run to the end: ' + why)
  }
  return { ctx, page }
}

// Check 1. Each unresolved fragment link is clicked in a fresh load. Alive only if the click
// changed what the browser's own hash update would not: the scroll position, the URL beyond
// the fragment (a redirect; an unchanged URL, as after preventDefault, is not one), or a DOM
// mutation on an element that did not also mutate in a matched no-click run (so a clock or
// timer on the page is not mistaken for a router).
// shortcut: mutations are keyed by element selector, so a router re-rendering only an element
// that a timer also rewrites reads as dead; upgrade by keying on node identity plus content.
// shortcut: a link whose href equals the URL's current fragment is alive without a click (a router
// already sits on it); on a static page opened on that fragment a dead link passes, upgrade never.
// An attribute change (class, style, hidden, open, aria-*) counts, so a menu toggle is alive.
const watch = (p) => p.evaluate(([ss]) => {
  const SEL = eval(ss)
  window.__k = new Set()
  new MutationObserver((ms) => { for (const m of ms) window.__k.add(SEL(m.target.nodeType === 1 ? m.target : m.target.parentElement)) })
    .observe(document, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class', 'style', 'hidden', 'open', 'aria-expanded', 'aria-hidden'] })
}, [String(SEL)])

async function deadLinks(page, w) {
  const out = []
  const dead = await page.evaluate(([rs, ss]) => {
    const resolves = eval(rs), SEL = eval(ss)
    return [...document.querySelectorAll('a[href^="#"]')].map((e, i) => ({ i, href: e.getAttribute('href'), sel: SEL(e) }))
      .filter((x) => !resolves(x.href.slice(1)))
  }, [String(resolves), String(SEL)])
  if (!dead.length) return out
  const b = await load(w)   // same timing as a click run, but no click
  await watch(b.page)
  await b.page.waitForTimeout(300)
  const base = new Set(await b.page.evaluate(() => [...window.__k]))
  await b.ctx.close()
  for (const d of dead) {
    const { ctx, page: p } = await load(w)   // fresh load: a router may already sit on this route
    await watch(p)
    if (new URL(p.url()).hash === d.href) { await ctx.close(); continue }
    const y0 = await p.evaluate(() => scrollY)
    const before = p.url()
    await p.locator('a[href^="#"]').nth(d.i).evaluate((e) => e.click())
    await p.waitForTimeout(300)
    const exp = new URL(d.href, before).href
    let alive = p.url() !== before && p.url() !== exp
    try {
      const now = await p.evaluate(() => ({ k: [...window.__k], y: scrollY }))
      alive = alive || now.y !== y0 || now.k.some((k) => !base.has(k))
    } catch { alive = true }   // the page was replaced under us: a navigation happened
    if (!alive) out.push({ kind: 'dead-link', selector: d.sel, href: d.href, width: w })
    await ctx.close()
  }
  return out
}

// Check 2. Scroll one viewport at a time. A temporary high-specificity stylesheet forces
// pointer-events on (elements and ::before/::after) so overlays that ignore the pointer still
// show in document.elementsFromPoint. Each text rect is cut to its ancestors' clip regions
// (overflow, clip, clip-path), then 3 points are sampled; the hit stack is walked from the top
// down to the text's own element, and the first thing that paints at that point is the cover.
// shortcut: an inline "pointer-events:none !important" beats the sheet; a pseudo-element with
// a background counts wherever its host is in the stack; ancestors are assumed to paint below;
// clip-path still clips to the element box, not its path; clip:rect(auto ...) uses the box.
async function covered(page, w) {
  const vh = await page.evaluate(() => innerHeight)
  const max = await page.evaluate(() => document.documentElement.scrollHeight - innerHeight)
  const ys = []
  for (let y = 0; ; y += vh) { ys.push(Math.min(y, Math.max(max, 0))); if (y >= max) break }
  const found = [], seen = new Set()
  let points = 0
  for (const y of ys) {
    await page.evaluate((y) => scrollTo(0, y), y)
    await page.waitForTimeout(120)
    const r = await page.evaluate(([selSrc]) => {
      const SEL = eval(selSrc)
      const st = document.createElement('style')
      const N = ':not(#_s):not(#_s):not(#_s)'
      st.textContent = 'html *' + N + ',html *' + N + '::before,html *' + N + '::after{pointer-events:auto !important}'
      document.documentElement.appendChild(st)
      const faded = (e) => { for (; e && e.nodeType === 1; e = e.parentElement) if (Number(getComputedStyle(e).opacity) === 0) return true; return false }
      const bordered = (c, r, x, y) => [['Left', x - r.left], ['Right', r.right - x], ['Top', y - r.top], ['Bottom', r.bottom - y]]
        .some(([s, d]) => d < parseFloat(c['border' + s + 'Width']) && c['border' + s + 'Style'] !== 'none' && !clear(c['border' + s + 'Color']))
      const pinned = (e) => { for (; e && e.nodeType === 1; e = e.parentElement) if (/fixed|sticky/.test(getComputedStyle(e).position)) return true; return false }
      const clear = (c) => c === 'transparent' || /^rgba\(.*,\s*0(\.0+)?\)$|\/\s*0(\.0+)?%?\)$/.test(c)
      const filled = (c) => !clear(c.backgroundColor) || c.backgroundImage !== 'none'
      const paints = (h, x, y) => {
        if (faded(h) || getComputedStyle(h).visibility === 'hidden') return false
        if (/^(img|video|canvas|svg|iframe|picture|object|embed|input|textarea|select)$/i.test(h.localName)) return true
        const r = h.getBoundingClientRect(), c = getComputedStyle(h)
        if (x >= r.left && x <= r.right && y >= r.top && y <= r.bottom && (filled(c) || bordered(c, r, x, y))) return true   // own box, only at points inside it
        for (const ps of ['::before', '::after']) {
          const c = getComputedStyle(h, ps)
          if (c.content !== 'none' && filled(c)) return true
        }
        for (const t of h.childNodes) {   // its own text, under the point
          if (t.nodeType !== 3 || !t.nodeValue.trim()) continue
          const rg = document.createRange(); rg.selectNodeContents(t)
          for (const rc of rg.getClientRects()) if (x >= rc.left && x <= rc.right && y >= rc.top && y <= rc.bottom) return true
        }
        return false
      }
      const clip = (el, rc) => {   // rc cut to every clipping ancestor; null when nothing is left
        let l = rc.left, t = rc.top, r = rc.right, b = rc.bottom
        for (let a = el; a && a.nodeType === 1 && a !== document.body && a !== document.documentElement; a = a.parentElement) {
          const c = getComputedStyle(a)
          if (c.overflowX === 'visible' && c.overflowY === 'visible' && c.clipPath === 'none' && !(c.clip !== 'auto' && /absolute|fixed/.test(c.position))) continue
          const k = a.getBoundingClientRect()
          const m = c.clip !== 'auto' && /absolute|fixed/.test(c.position) && c.clip.match(/rect\(([^)]*)\)/)
          const [ct, cr, cb, cl] = m ? m[1].split(/[ ,]+/).map(parseFloat) : []   // clip:rect is relative to the box
          const real = [ct, cr, cb, cl].every(Number.isFinite)
          l = Math.max(l, k.left + (real ? cl : 0)); t = Math.max(t, k.top + (real ? ct : 0))
          r = Math.min(r, real ? k.left + cr : k.right); b = Math.min(b, real ? k.top + cb : k.bottom)
        }
        return r - l >= 4 && b - t >= 4 ? { left: l, top: t, width: r - l, height: b - t } : null
      }
      const out = []
      let n = 0
      try {
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
        for (let t; (t = walker.nextNode());) {
          const el = t.parentElement
          if (!el || !t.nodeValue.trim() || /^(script|style|noscript|option)$/i.test(el.localName)) continue
          const cs = getComputedStyle(el)
          if (el.checkVisibility && !el.checkVisibility()) continue   // closed <details>, display:none
          if (cs.visibility !== 'visible' || cs.display === 'none' || faded(el)) continue
          const range = document.createRange()
          range.selectNodeContents(t)
          for (const raw of range.getClientRects()) {
            const rc = clip(el, raw)
            if (!rc) continue
            const related = (h) => h === el || el.contains(h) || h.contains(el)
            for (const fx of [0.25, 0.5, 0.75]) {
              const x = rc.left + rc.width * fx, y = rc.top + rc.height / 2
              if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue
              const stack = document.elementsFromPoint(x, y)
              if (!stack.length) continue
              n++
              let hit = null
              for (const h of stack) {
                if (related(h) || h === document.body || h === document.documentElement) break
                if (scrollY > 0 && pinned(h)) continue   // content under a sticky header is expected
                if (paints(h, x, y)) { hit = h; break }
              }
              if (!hit) continue
              out.push({ kind: 'text-under-element', selector: SEL(el), coveredBy: SEL(hit), text: t.nodeValue.trim().slice(0, 40) })
              break
            }
          }
        }
      } finally { st.remove() }
      return { out, n }
    }, [String(SEL)])
    points += r.n
    for (const f of r.out) {
      const k = f.selector + '|' + f.coveredBy
      if (!seen.has(k)) { seen.add(k); found.push({ ...f, width: w, scrollY: y }) }
    }
  }
  return { found, points }
}

const findings = []
let links = 0, points = 0
try {
  for (const w of o.widths.split(',').map(Number)) {
    const { ctx, page } = await load(w)
    links += await page.evaluate(() => document.querySelectorAll('a[href^="#"]').length)
    findings.push(...(await deadLinks(page, w)))
    const c = await covered(page, w)
    points += c.points
    findings.push(...c.found)
    await ctx.close()
  }
} catch (e) { await browser.close(); bail('page failed: ' + e.message.split('\n')[0]) }
const version = browser.version()
await browser.close()
// Findings always print. Clean exit 0 needs something checked: a link or a sampled text point.
if (!findings.length && !links && !points) bail('no links and no visible text were checked')
console.log(JSON.stringify({ url, browser: version, checked: { links, points }, findings }, null, 1))
process.exit(findings.length ? 1 : 0)
