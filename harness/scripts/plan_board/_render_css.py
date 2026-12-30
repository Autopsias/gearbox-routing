"""Self-contained light/dark CSS for the Plan Board wave-card dashboard."""

from __future__ import annotations

BOARD_CSS = r"""
:root {
  --bg: #FAF9F5; --surface: #FFFFFF; --surface-2: #F3EFE6;
  --border: #E2DACB; --border-strong: #C5BBA6;
  --text: #1B1814; --text-muted: #57524A; --text-subtle: #69645B;
  --accent: #C94700; --accent-bg: #FFF1E8;
  --ready: #0E7A22; --ready-bg: #E7F6EA;
  --flight: #1D56B8; --flight-bg: #E8F0FE;
  --harden: #A64B2A; --harden-bg: #F9EAE3;
  --blocked: #B42828; --blocked-bg: #FCEAEA;
  --closeout: #8A5100; --closeout-bg: #FDF3E1;
  --font-sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
  --font-serif: 'Instrument Serif', Georgia, 'Times New Roman', serif;
  --font-mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
  --r-sm: 6px; --r-md: 10px; --r-lg: 14px; --r-pill: 999px;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #14110D; --surface: #1C1813; --surface-2: #252019;
    --border: #383127; --border-strong: #544A3B;
    --text: #FAF9F5; --text-muted: #D1C9B6; --text-subtle: #ABA391;
    --accent: #FF8847; --accent-bg: #352115;
    --ready: #67D17E; --ready-bg: #162E1C;
    --flight: #7DB2FF; --flight-bg: #16253C;
    --harden: #F09C7E; --harden-bg: #341F18;
    --blocked: #F58C8C; --blocked-bg: #381A1A;
    --closeout: #F2B857; --closeout-bg: #332613;
  }
}
:root[data-theme="dark"] {
  --bg: #14110D; --surface: #1C1813; --surface-2: #252019;
  --border: #383127; --border-strong: #544A3B;
  --text: #FAF9F5; --text-muted: #D1C9B6; --text-subtle: #ABA391;
  --accent: #FF8847; --accent-bg: #352115;
  --ready: #67D17E; --ready-bg: #162E1C;
  --flight: #7DB2FF; --flight-bg: #16253C;
  --harden: #F09C7E; --harden-bg: #341F18;
  --blocked: #F58C8C; --blocked-bg: #381A1A;
  --closeout: #F2B857; --closeout-bg: #332613;
}
*, *::before, *::after { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text); font-family: var(--font-sans); font-size: 15px; line-height: 1.5; -webkit-font-smoothing: antialiased; }
.wrap { max-width: 1080px; margin: 0 auto; padding: 28px 24px 64px; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.board-header { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 16px; padding-bottom: 18px; border-bottom: 1px solid var(--border); margin-bottom: 18px; }
.board-title { margin: 0; font-family: var(--font-serif); font-weight: 400; font-size: clamp(32px, 4vw, 44px); line-height: 1.08; letter-spacing: -0.01em; }
.board-sub { margin: 6px 0 0; color: var(--text-muted); font-size: 13.5px; }
.header-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.summary-bar { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
.stat-pill { display: inline-flex; align-items: center; gap: 6px; font-family: var(--font-mono); font-size: 12.5px; font-weight: 600; background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-pill); padding: 5px 12px; color: var(--text); }
.stat-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.stat-dot.in-flight { background: var(--flight); }
.stat-dot.ready { background: var(--ready); }
.stat-dot.harden { background: var(--harden); }
.stat-dot.closeout { background: var(--closeout); }
.stat-dot.closed { background: var(--text-subtle); }
.filter-panel { display: flex; flex-direction: column; gap: 10px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-lg); padding: 12px 16px; margin-bottom: 22px; }
.filter-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.filter-label { font-family: var(--font-mono); font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; color: var(--text-subtle); margin-right: 4px; }
.filter-chip { appearance: none; border: 1px solid var(--border); background: var(--surface-2); color: var(--text); font-family: var(--font-sans); font-size: 12.5px; font-weight: 500; border-radius: var(--r-pill); padding: 5px 12px; min-height: 32px; cursor: pointer; }
.filter-chip:hover { border-color: var(--accent); }
.filter-chip[aria-pressed="true"] { background: var(--text); color: var(--bg); border-color: var(--text); font-weight: 600; }
.banner { border-radius: var(--r-md); padding: 12px 16px; margin-bottom: 18px; font-size: 13.5px; border: 1px solid var(--border); background: var(--surface); }
.banner.warn { background: var(--closeout-bg); border-color: var(--closeout); color: var(--text); }
.banner.danger { background: var(--blocked-bg); border-color: var(--blocked); color: var(--text); }
.banner ul { margin: 6px 0 0; padding-left: 18px; }
.toast { position: sticky; top: 12px; z-index: 20; margin-bottom: 16px; padding: 10px 14px; border-radius: var(--r-md); border: 1px solid var(--ready); background: var(--ready-bg); color: var(--text); font-size: 13.5px; font-weight: 500; }
.toast.error { border-color: var(--blocked); background: var(--blocked-bg); }
.lane { margin-bottom: 28px; }
.lane-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px 14px; margin-bottom: 12px; }
.lane-title { margin: 0; font-family: var(--font-serif); font-size: 26px; font-weight: 400; line-height: 1.15; }
.lane-note { font-size: 13.5px; color: var(--text-muted); }
.sublane-title { margin: 16px 0 8px; font-family: var(--font-mono); font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.08em; color: var(--text-muted); }
.card-list { display: grid; gap: 12px; }
.card { background: var(--surface); border: 1px solid var(--border); border-left-width: 5px; border-radius: var(--r-lg); padding: 14px 18px; display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 10px 16px; align-items: start; }
.card.tone-ready { border-left-color: var(--ready); }
.card.tone-flight { border-left-color: var(--flight); }
.card.tone-harden { border-left-color: var(--harden); }
.card.tone-blocked { border-left-color: var(--blocked); }
.card.tone-closeout { border-left-color: var(--closeout); }
.card-body { min-width: 0; }
.meta-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 6px; }
.step-num { font-family: var(--font-mono); font-size: 12px; font-weight: 700; color: var(--text-subtle); }
.badge { display: inline-flex; align-items: center; padding: 2px 10px; border-radius: var(--r-pill); font-family: var(--font-mono); font-size: 12px; font-weight: 700; line-height: 1.35; }
.badge.tone-ready { background: var(--ready-bg); color: var(--ready); border: 1px solid var(--ready); }
.badge.tone-flight { background: var(--flight-bg); color: var(--flight); border: 1px solid var(--flight); }
.badge.tone-harden { background: var(--harden-bg); color: var(--harden); border: 1px solid var(--harden); }
.badge.tone-blocked { background: var(--blocked-bg); color: var(--blocked); border: 1px solid var(--blocked); }
.badge.tone-closeout { background: var(--closeout-bg); color: var(--closeout); border: 1px solid var(--closeout); }
.chip { display: inline-flex; align-items: center; font-family: var(--font-mono); font-size: 12px; color: var(--text-muted); background: var(--surface-2); border: 1px solid var(--border); padding: 2px 8px; border-radius: var(--r-sm); max-width: 100%; overflow-wrap: anywhere; }
.chip.conflict { background: var(--harden-bg); border-color: var(--harden); color: var(--harden); }
.chip.danger { background: var(--blocked-bg); border-color: var(--blocked); color: var(--blocked); }
.plan-title { margin: 2px 0 4px; font-size: 16.5px; font-weight: 600; line-height: 1.35; overflow-wrap: anywhere; }
.plan-title a { color: var(--text); text-decoration: none; }
.plan-title a:hover { color: var(--accent); text-decoration: underline; }
.progress-track { height: 6px; border-radius: var(--r-pill); background: var(--surface-2); border: 1px solid var(--border); overflow: hidden; max-width: 240px; margin: 6px 0 8px; }
.progress-fill { height: 100%; background: var(--flight); border-radius: var(--r-pill); }
.cmd-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 8px; margin-top: 8px; }
.cmd-box { font-family: var(--font-mono); font-size: 12px; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--r-sm); padding: 6px 10px; color: var(--text); min-width: 0; overflow-x: auto; white-space: nowrap; }
.card-actions { display: flex; flex-direction: column; gap: 8px; align-items: stretch; min-width: 150px; }
.btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; padding: 8px 14px; min-height: 36px; border-radius: var(--r-md); border: 1px solid var(--border-strong); background: var(--surface-2); color: var(--text); font-family: var(--font-sans); font-size: 13px; font-weight: 600; cursor: pointer; text-decoration: none; white-space: nowrap; }
.btn:hover { border-color: var(--accent); color: var(--accent); }
.btn:disabled { opacity: 0.55; cursor: not-allowed; }
.btn.primary { background: var(--ready-bg); border-color: var(--ready); color: var(--ready); }
.btn.primary:hover { background: var(--ready); color: var(--bg); }
.btn.danger { background: var(--blocked-bg); border-color: var(--blocked); color: var(--blocked); }
.btn.danger:hover { background: var(--blocked); color: var(--bg); }
.closed-box { margin-top: 28px; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--r-lg); padding: 14px 18px; }
.closed-box summary { cursor: pointer; font-family: var(--font-mono); font-size: 13px; font-weight: 700; color: var(--text); list-style: none; display: flex; align-items: center; gap: 8px; }
.closed-box summary::before { content: "▸"; font-size: 12px; color: var(--text-subtle); transition: transform 0.15s ease; }
.closed-box[open] summary::before { transform: rotate(90deg); }
.closed-box summary::-webkit-details-marker { display: none; }
.closed-list { display: flex; flex-wrap: wrap; gap: 8px; list-style: none; margin: 12px 0 0; padding: 0; }
.closed-list li { font-family: var(--font-mono); font-size: 12px; color: var(--text-muted); background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-pill); padding: 4px 12px; }
.empty-state { padding: 18px; border: 1px dashed var(--border-strong); border-radius: var(--r-md); color: var(--text-muted); font-size: 14px; }
dialog.action-dialog { width: min(520px, calc(100vw - 24px)); border: 1px solid var(--border-strong); border-radius: var(--r-lg); background: var(--surface); color: var(--text); padding: 20px; }
dialog.action-dialog::backdrop { background: rgba(20, 17, 13, 0.58); }
.dialog-title { margin: 0 0 6px; font-family: var(--font-serif); font-size: 24px; font-weight: 400; }
.dialog-meta { margin: 0 0 14px; font-size: 13px; color: var(--text-muted); overflow-wrap: anywhere; }
.field-label { display: block; font-size: 13px; font-weight: 600; margin: 10px 0 6px; }
.field-input, .field-textarea { width: 100%; font-family: var(--font-sans); font-size: 14px; color: var(--text); background: var(--bg); border: 1px solid var(--border-strong); border-radius: var(--r-sm); padding: 8px 10px; }
.field-textarea { min-height: 80px; resize: vertical; }
.dialog-error { margin-top: 10px; padding: 8px 10px; border-radius: var(--r-sm); border: 1px solid var(--blocked); background: var(--blocked-bg); color: var(--text); font-size: 13px; }
.force-box { margin-top: 12px; padding: 12px; border-radius: var(--r-md); border: 1px solid var(--blocked); background: var(--blocked-bg); }
.force-box ul { margin: 6px 0 10px; padding-left: 18px; font-size: 12.5px; }
.force-check { display: flex; align-items: flex-start; gap: 8px; font-size: 13px; font-weight: 600; cursor: pointer; }
.dialog-actions { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
body[data-mode="static"] .server-only { display: none !important; }
body[data-mode="http"] .static-only { display: none !important; }
[hidden] { display: none !important; }
@media (max-width: 640px) {
  .wrap { padding: 18px 14px 48px; }
  .board-header { flex-direction: column; align-items: stretch; }
  .header-controls { width: 100%; }
  .header-controls .btn { flex: 1 1 auto; min-height: 44px; }
  .filter-chip { min-height: 40px; padding: 8px 12px; }
  .card { grid-template-columns: minmax(0, 1fr); padding: 14px; }
  .card-actions { flex-direction: row; flex-wrap: wrap; min-width: 0; }
  .card-actions .btn { flex: 1 1 140px; min-height: 44px; }
  .cmd-row .btn { min-height: 44px; }
}
""".strip()

DIALOGS_HTML = (
    '<dialog id="close-dialog" class="action-dialog" aria-labelledby="close-dialog-title">'
    '<h2 id="close-dialog-title" class="dialog-title">Close Plan</h2>'
    '<p id="close-dialog-meta" class="dialog-meta"></p>'
    '<label class="field-label" for="close-reason">Closeout reason (required)</label>'
    '<textarea id="close-reason" class="field-textarea" placeholder="Why is this plan being closed?"></textarea>'
    '<div id="close-error" class="dialog-error" hidden></div>'
    '<div id="close-force-panel" class="force-box" hidden>'
    "<strong>Unmerged or dirty work detected</strong>"
    '<ul id="close-force-reasons"></ul>'
    '<label class="force-check"><input type="checkbox" id="close-force-confirm">'
    "<span>I understand this plan has unmerged or dirty work and want to force close.</span></label>"
    "</div>"
    '<div class="dialog-actions">'
    '<button type="button" id="close-cancel" class="btn">Cancel</button>'
    '<button type="button" id="close-submit" class="btn primary">Close plan</button>'
    "</div></dialog>"
    '<dialog id="supersede-dialog" class="action-dialog" aria-labelledby="supersede-dialog-title">'
    '<h2 id="supersede-dialog-title" class="dialog-title">Supersede Plan</h2>'
    '<p id="supersede-dialog-meta" class="dialog-meta"></p>'
    '<label class="field-label" for="supersede-replaced-by">Replaced by (required successor slug, path, or PR)</label>'
    '<input id="supersede-replaced-by" class="field-input" type="text" placeholder="e.g. new-plan-2026-12-01">'
    '<label class="field-label" for="supersede-reason">Reason for superseding (required)</label>'
    '<textarea id="supersede-reason" class="field-textarea" placeholder="Why is this plan superseded?"></textarea>'
    '<div id="supersede-error" class="dialog-error" hidden></div>'
    '<div id="supersede-force-panel" class="force-box" hidden>'
    "<strong>Unmerged or dirty work detected</strong>"
    '<ul id="supersede-force-reasons"></ul>'
    '<label class="force-check"><input type="checkbox" id="supersede-force-confirm">'
    "<span>I understand this plan has unmerged or dirty work and want to force supersede.</span></label>"
    "</div>"
    '<div class="dialog-actions">'
    '<button type="button" id="supersede-cancel" class="btn">Cancel</button>'
    '<button type="button" id="supersede-submit" class="btn danger">Supersede plan</button>'
    "</div></dialog>"
)
