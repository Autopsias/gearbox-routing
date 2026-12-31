#!/usr/bin/env node
// How long a page takes to open after nobody used it for a while.
// node open_time.mjs <url>... [--pause 150] [--limit 1000]
// It waits --pause seconds once, opens each address in the order given, and does that again 10 seconds later: one look can
// come just after the server read its data. It prints when the largest content appeared (ms), in the slower of the two. Put the changed page first: the pages before it can warm the server. The pause must be longer than the
// caches of the server, or a slow first load stays hidden.
// Run from the ui-craft stage work copy (scripts/stage.sh). Exit 0 = all within --limit, 1 = one is over, 2 = not checked.
import { createRequire } from 'node:module'; import { pathToFileURL } from 'node:url'

const o = { pause: 150, limit: 1000 }, urls = []
const bail = (msg) => { console.error('open_time: not checked: ' + msg); process.exit(2) }
const a = process.argv.slice(2)
for (let i = 0; i < a.length; i++) {
  if (a[i] === '--pause' || a[i] === '--limit') { const k = a[i].slice(2), v = a[++i]; if (!/^\d+(\.\d+)?$/.test(v ?? '')) bail('--' + k + ' needs a number'); o[k] = Number(v) }
  else if (/^https?:\/\//.test(a[i])) urls.push(a[i])
  else bail('no http address: ' + a[i])
}
if (!urls.length) bail('usage: node open_time.mjs <url>... [--pause 150] [--limit 1000]')

let chromium
try {
  const mod = await import(pathToFileURL(createRequire(pathToFileURL(process.cwd() + '/')).resolve('playwright-core')).href)
  chromium = mod.chromium ?? mod.default.chromium
} catch { bail('playwright-core not found from ' + process.cwd() + ' (run from the stage work copy)') }
let browser
for (const t of process.env.CHROME_PATH ? [{ executablePath: process.env.CHROME_PATH }] : [{ channel: 'chrome' }, {}]) {
  try { browser = await chromium.launch(t); break } catch (e) { console.error('open_time: launch ' + JSON.stringify(t) + ': ' + e.message.split('\n')[0]) }
}
if (!browser) bail('no Chrome or Chromium could start (set CHROME_PATH)')

const sleep = (ms) => new Promise((r) => setTimeout(r, ms)), CAP = 30000, QUIET = 1000
async function open(url) {
  const ctx = await browser.newContext({ viewport: { width: 1366, height: 900 }, bypassCSP: true }), page = await ctx.newPage()
  await page.addInitScript(() => { window.__lcp = 0; new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__lcp = e.startTime }).observe({ type: 'largest-contentful-paint', buffered: true }) })
  const pending = new Set()
  let busy = Date.now()
  page.on('request', (r) => { if (!/eventsource|websocket/.test(r.resourceType())) { pending.add(r); busy = Date.now() } })
  for (const end of ['requestfinished', 'requestfailed']) page.on(end, (r) => { pending.delete(r); busy = Date.now() })
  const from = Date.now()
  try {
    const answer = await page.goto(url, { waitUntil: 'load', timeout: CAP })
    if (!answer || answer.status() >= 400) return { url, problem: 'HTTP ' + answer?.status() }
    while ((pending.size || Date.now() - busy < QUIET) && Date.now() - from < CAP) await sleep(50)     // late data counts: an empty frame is no open page
    if (pending.size) return { url, content: CAP, over: true }
    const [server, content] = await page.evaluate(() => [performance.getEntriesByType('navigation')[0].responseStart, window.__lcp])
    return content ? { url, server: Math.round(server), content: Math.round(content), over: content > o.limit } : { url, problem: 'no content appeared' }
  } catch (e) {
    return /Timeout/.test(e.message) ? { url, content: CAP, over: true } : { url, problem: e.message.split('\n')[0] }
  } finally { await ctx.close() }
}

await sleep(o.pause * 1000)
const pages = []
for (const url of urls) pages.push(await open(url))
await sleep(Math.min(o.pause, 10) * 1000)
for (const [i, url] of urls.entries()) {
  const next = await open(url)
  if (next.problem || !pages[i].problem && next.content > pages[i].content) pages[i] = next
}
await browser.close()
console.log(JSON.stringify({ pause_s: o.pause, limit_ms: o.limit, pages }, null, 1))
process.exit(pages.some((p) => p.over) ? 1 : pages.some((p) => p.problem) ? 2 : 0)
