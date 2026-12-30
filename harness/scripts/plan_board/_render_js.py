"""Safe client-side JS (dataset/textContent only, no innerHTML) for Plan Board."""

from __future__ import annotations

BOARD_JS = r"""
'use strict';
(function () {
  var body = document.body;
  var isHttp = body.dataset.mode === 'http' && window.location.protocol !== 'file:';
  if (!isHttp) { body.dataset.mode = 'static'; }
  var csrfToken = isHttp ? (body.dataset.csrfToken || '') : '';
  var toastEl = document.getElementById('board-toast');
  var activeRepo = 'all';
  var activeLane = 'all';

  function showToast(message, isError) {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.classList.toggle('error', Boolean(isError));
    toastEl.hidden = false;
  }

  function applyTheme(theme) {
    if (theme === 'dark' || theme === 'light') {
      document.documentElement.setAttribute('data-theme', theme);
    } else {
      document.documentElement.removeAttribute('data-theme');
    }
    var toggle = document.getElementById('theme-toggle');
    if (toggle) {
      var darkNow = theme === 'dark' || (!theme && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
      toggle.textContent = darkNow ? 'Light mode' : 'Dark mode';
    }
  }

  try { applyTheme(window.localStorage.getItem('plan-board-theme') || ''); } catch (_) { applyTheme(''); }

  var themeBtn = document.getElementById('theme-toggle');
  if (themeBtn) {
    themeBtn.addEventListener('click', function () {
      var cur = document.documentElement.getAttribute('data-theme');
      var darkNow = cur === 'dark' || (!cur && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
      var next = darkNow ? 'light' : 'dark';
      applyTheme(next);
      try { window.localStorage.setItem('plan-board-theme', next); } catch (_) {}
    });
  }

  function applyFilters() {
    var cards = Array.prototype.slice.call(document.querySelectorAll('.card[data-repo]'));
    var visibleCount = 0;
    cards.forEach(function (card) {
      var show = (activeRepo === 'all' || card.dataset.repo === activeRepo)
        && (activeLane === 'all' || card.dataset.lane === activeLane);
      card.hidden = !show;
      if (show) visibleCount += 1;
    });
    document.querySelectorAll('.sublane-group').forEach(function (group) {
      group.hidden = !group.querySelector('.card:not([hidden])');
    });
    document.querySelectorAll('section.lane[data-lane-section]').forEach(function (sec) {
      sec.hidden = !sec.querySelector('.card:not([hidden])');
    });
    var closedBox = document.getElementById('closed-section');
    if (closedBox) {
      var closedVisible = 0;
      closedBox.querySelectorAll('li[data-repo]').forEach(function (li) {
        var ok = (activeRepo === 'all' || li.dataset.repo === activeRepo)
          && (activeLane === 'all' || activeLane === 'closed');
        li.hidden = !ok;
        if (ok) closedVisible += 1;
      });
      closedBox.hidden = closedVisible === 0;
    }
    var emptyFilter = document.getElementById('filter-empty');
    if (emptyFilter) {
      emptyFilter.hidden = visibleCount > 0 || (activeLane === 'closed' && closedBox && !closedBox.hidden);
    }
  }

  document.querySelectorAll('[data-filter-repo]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      activeRepo = btn.dataset.filterRepo || 'all';
      document.querySelectorAll('[data-filter-repo]').forEach(function (b) {
        b.setAttribute('aria-pressed', b === btn ? 'true' : 'false');
      });
      applyFilters();
    });
  });

  document.querySelectorAll('[data-filter-lane]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      activeLane = btn.dataset.filterLane || 'all';
      document.querySelectorAll('[data-filter-lane]').forEach(function (b) {
        b.setAttribute('aria-pressed', b === btn ? 'true' : 'false');
      });
      applyFilters();
    });
  });

  document.querySelectorAll('[data-copy-cmd]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var cmd = btn.dataset.copyCmd || '';
      if (!cmd) return;
      var orig = btn.textContent;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(cmd).then(function () {
          btn.textContent = 'Copied';
          window.setTimeout(function () { btn.textContent = orig; }, 1200);
        }).catch(function () {
          showToast('Copy failed; select the command manually.', true);
        });
      } else {
        showToast('Clipboard API unavailable; select the command manually.', true);
      }
    });
  });

  function postJson(url, payload) {
    return window.fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-Plan-Board-Token': csrfToken },
      body: JSON.stringify(payload || {})
    }).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        return { ok: resp.ok, status: resp.status, data: data };
      });
    });
  }

  function wireSimpleAction(btnId, endpoint, busyLabel, doneLabel) {
    var btn = document.getElementById(btnId);
    if (!btn || !isHttp) return;
    btn.addEventListener('click', function () {
      var orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = busyLabel;
      postJson(endpoint, {}).then(function (res) {
        if (!res.ok) {
          showToast((res.data && res.data.error) || ('Request failed (' + res.status + ')'), true);
          btn.disabled = false;
          btn.textContent = orig;
          return;
        }
        showToast(doneLabel, false);
        window.location.reload();
      }).catch(function (err) {
        showToast('Network error: ' + String(err), true);
        btn.disabled = false;
        btn.textContent = orig;
      });
    });
  }

  wireSimpleAction('refresh-btn', '/api/refresh', 'Refreshing...', 'Board refreshed.');
  wireSimpleAction('reconcile-btn', '/api/reconcile', 'Reconciling...', 'Git reconciliation complete.');

  function setupActionDialog(cfg) {
    var dlg = document.getElementById(cfg.dialogId);
    if (!dlg || !isHttp) return;
    var metaEl = document.getElementById(cfg.metaId);
    var reasonEl = document.getElementById(cfg.reasonId);
    var successorEl = cfg.successorId ? document.getElementById(cfg.successorId) : null;
    var errEl = document.getElementById(cfg.errorId);
    var forcePanel = document.getElementById(cfg.forcePanelId);
    var forceList = document.getElementById(cfg.forceListId);
    var forceCheck = document.getElementById(cfg.forceCheckId);
    var submitBtn = document.getElementById(cfg.submitId);
    var cancelBtn = document.getElementById(cfg.cancelId);
    var currentPlanDir = '';
    var pendingForce = false;

    function resetForce() {
      pendingForce = false;
      if (forcePanel) forcePanel.hidden = true;
      if (forceCheck) forceCheck.checked = false;
      if (forceList) { while (forceList.firstChild) forceList.removeChild(forceList.firstChild); }
      if (submitBtn) submitBtn.textContent = cfg.defaultSubmitLabel;
    }

    function setError(msg) {
      if (!errEl) return;
      errEl.textContent = msg || '';
      errEl.hidden = !msg;
    }

    document.querySelectorAll(cfg.triggerSelector).forEach(function (btn) {
      btn.addEventListener('click', function () {
        currentPlanDir = btn.dataset.planDir || '';
        if (metaEl) metaEl.textContent = (btn.dataset.planRepo || '') + ' / ' + (btn.dataset.planTitle || '');
        if (reasonEl) reasonEl.value = '';
        if (successorEl) successorEl.value = '';
        setError('');
        resetForce();
        if (typeof dlg.showModal === 'function') dlg.showModal();
      });
    });

    if (cancelBtn) cancelBtn.addEventListener('click', function () { dlg.close(); });

    if (submitBtn) {
      submitBtn.addEventListener('click', function () {
        setError('');
        var reason = reasonEl ? reasonEl.value.trim() : '';
        if (!reason) { setError('A non-empty reason is required.'); return; }
        var payload = { plan_dir: currentPlanDir, reason: reason, force: false };
        if (successorEl) {
          var successor = successorEl.value.trim();
          if (!successor) { setError('A successor reference (replaced_by) is required.'); return; }
          payload.replaced_by = successor;
        }
        if (pendingForce) {
          if (!forceCheck || !forceCheck.checked) { setError('Confirm the force checkbox before proceeding.'); return; }
          payload.force = true;
        }
        submitBtn.disabled = true;
        postJson(cfg.endpoint, payload).then(function (res) {
          submitBtn.disabled = false;
          if (res.status === 409 && res.data && res.data.requires_force) {
            pendingForce = true;
            if (forceList) {
              while (forceList.firstChild) forceList.removeChild(forceList.firstChild);
              var reasons = Array.isArray(res.data.reasons) && res.data.reasons.length
                ? res.data.reasons
                : [res.data.error || 'Unmerged or dirty worktree detected.'];
              reasons.forEach(function (r) {
                var li = document.createElement('li');
                li.textContent = String(r);
                forceList.appendChild(li);
              });
            }
            if (forcePanel) forcePanel.hidden = false;
            submitBtn.textContent = cfg.forceSubmitLabel;
            return;
          }
          if (!res.ok) { setError((res.data && res.data.error) || ('Action failed (' + res.status + ')')); return; }
          dlg.close();
          showToast(cfg.successMessage, false);
          window.location.reload();
        }).catch(function (err) {
          submitBtn.disabled = false;
          setError('Network error: ' + String(err));
        });
      });
    }
  }

  setupActionDialog({
    dialogId: 'close-dialog', metaId: 'close-dialog-meta', reasonId: 'close-reason',
    successorId: null, errorId: 'close-error', forcePanelId: 'close-force-panel',
    forceListId: 'close-force-reasons', forceCheckId: 'close-force-confirm',
    submitId: 'close-submit', cancelId: 'close-cancel', triggerSelector: '.action-close-btn',
    endpoint: '/api/close', defaultSubmitLabel: 'Close plan',
    forceSubmitLabel: 'Confirm Force Close', successMessage: 'Plan closed.'
  });
  setupActionDialog({
    dialogId: 'supersede-dialog', metaId: 'supersede-dialog-meta', reasonId: 'supersede-reason',
    successorId: 'supersede-replaced-by', errorId: 'supersede-error',
    forcePanelId: 'supersede-force-panel', forceListId: 'supersede-force-reasons',
    forceCheckId: 'supersede-force-confirm', submitId: 'supersede-submit',
    cancelId: 'supersede-cancel', triggerSelector: '.action-supersede-btn',
    endpoint: '/api/supersede', defaultSubmitLabel: 'Supersede plan',
    forceSubmitLabel: 'Confirm Force Supersede', successMessage: 'Plan superseded.'
  });
})();
""".strip()
