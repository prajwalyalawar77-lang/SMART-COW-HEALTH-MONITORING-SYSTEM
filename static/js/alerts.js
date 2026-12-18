/* Alerts page: filterable alert list with resolve buttons and 5-second refresh. */
(function () {
  'use strict';

  const C = window.CowApp;
  const REFRESH_MS = 5000;
  const state = { loaded: false, inFlight: false, cowOptionsSignature: '' };
  const els = {};

  document.addEventListener('DOMContentLoaded', function () {
    els.error = C.$('#alerts-error'); els.errorText = C.$('#alerts-error-text');
    els.count = C.$('#alerts-count'); els.list = C.$('#alerts-list');
    els.severity = C.$('#filter-severity'); els.resolved = C.$('#filter-resolved');
    els.cow = C.$('#filter-cow'); els.refresh = C.$('#alerts-refresh');

    [els.severity, els.resolved, els.cow].forEach(function (select) {
      select.addEventListener('change', function () { refresh(); });
    });
    els.refresh.addEventListener('click', function () {
      els.refresh.disabled = true;
      refresh().finally(function () { els.refresh.disabled = false; });
    });
    document.addEventListener('visibilitychange', function () { if (!document.hidden) refresh(); });
    document.addEventListener('cow:alert-resolved', function () { refresh(); });

    loadCowOptions();
    refresh();
    window.setInterval(function () { if (!document.hidden) { refresh(); loadCowOptions(); } }, REFRESH_MS);
  });

  function currentFilters() {
    return {
      severity: els.severity.value,
      resolved: els.resolved.value,
      cow_id: els.cow.value
    };
  }

  /** Fill the cow filter from /api/cows; only rebuilds the options when the herd changes. */
  async function loadCowOptions() {
    try {
      const data = await C.api('/api/cows');
      const cows = data.cows || [];
      const signature = cows.map(function (c) { return c.id + ':' + c.name + ':' + c.tag_number; }).join('|');
      if (signature === state.cowOptionsSignature) return;
      state.cowOptionsSignature = signature;
      const previous = els.cow.value;
      els.cow.innerHTML = '<option value="">All cows</option>' + cows.map(function (c) {
        return '<option value="' + c.id + '">' + C.esc(c.tag_number + ' · ' + c.name) + '</option>';
      }).join('');
      if (previous && cows.some(function (c) { return String(c.id) === previous; })) els.cow.value = previous;
    } catch (err) {
      /* the cow filter is optional; the main refresh reports connectivity problems */
    }
  }

  async function refresh() {
    if (state.inFlight) return;
    state.inFlight = true;
    const filters = currentFilters();
    const params = new URLSearchParams();
    if (filters.severity) params.set('severity', filters.severity);
    if (filters.cow_id) params.set('cow_id', filters.cow_id);
    params.set('resolved', filters.resolved);
    params.set('limit', '200');
    const badgeParams = new URLSearchParams({ resolved: '0', limit: '500' });

    const results = await Promise.allSettled([
      C.api('/api/alerts?' + params.toString()),
      C.api('/api/alerts?' + badgeParams.toString())
    ]);
    state.inFlight = false;
    const listRes = results[0], badgeRes = results[1];

    if (badgeRes.status === 'fulfilled') {
      C.setAlertBadge((badgeRes.value.alerts || []).length);
    }
    if (listRes.status === 'rejected') {
      const reason = listRes.reason || {};
      els.errorText.textContent = (reason.message || 'Could not load alerts.') + ' Retrying…';
      els.error.hidden = false;
      C.setLive('error', 'Reconnecting…');
      if (!state.loaded) {
        els.count.textContent = '';
        els.list.innerHTML = C.emptyHtml('Alerts unavailable', 'The server did not answer. Is python app.py still running?', 'i-alert');
      }
      return;
    }

    els.error.hidden = true;
    state.loaded = true;
    C.setLive('live', 'Live · ' + C.fmtTime(new Date().toISOString()));
    render(listRes.value.alerts || [], filters, badgeRes.status === 'fulfilled' ? (badgeRes.value.alerts || []).length : null);
  }

  function render(alerts, filters, openTotal) {
    const filtered = Boolean(filters.severity || filters.cow_id || filters.resolved !== '0');
    let countText = alerts.length + (alerts.length === 1 ? ' alert' : ' alerts');
    if (!filtered) {
      countText = alerts.length
        ? alerts.length + ' unresolved'
        : 'No unresolved alerts';
    } else if (openTotal !== null) {
      countText += ' shown · ' + openTotal + ' unresolved in total';
    }
    els.count.textContent = countText;

    if (!alerts.length) {
      const isOpenView = filters.resolved === '0';
      if (isOpenView && !filters.severity && !filters.cow_id) {
        els.list.innerHTML = C.emptyHtml('All clear', 'No unresolved alerts for this herd right now. New alerts appear here automatically.', 'i-check');
      } else {
        els.list.innerHTML = C.emptyHtml('No matching alerts', 'Try a different severity, status or cow filter.', 'i-bell');
      }
      return;
    }
    els.list.innerHTML = alerts.map(function (a) { return C.alertItemHtml(a); }).join('');
  }
})();
