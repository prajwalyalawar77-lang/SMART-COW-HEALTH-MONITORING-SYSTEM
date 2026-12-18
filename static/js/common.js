/* Shared helpers used by every page: API wrapper, formatting, theme toggle,
   mobile sidebar, toasts, live indicator, alert rendering and chart theming. */
(function () {
  'use strict';

  const STATUS_CLASS = {
    'Healthy': 'healthy', 'Watch': 'watch', 'At Risk': 'risk',
    'Critical': 'critical', 'No Data': 'nodata'
  };
  const SEVERITY_LABEL = { info: 'Info', warning: 'Warning', critical: 'Critical' };
  const TYPE_LABEL = {
    fever: 'Fever', low_temperature: 'Low temperature', mastitis: 'Mastitis', lameness: 'Lameness',
    heat_stress: 'Heat stress', estrus: 'Estrus', low_rumination: 'Low rumination', heart_rate: 'Heart rate'
  };
  const METRIC_LABEL = {
    body_temp_c: 'Body temperature', heart_rate_bpm: 'Heart rate', respiration_rate: 'Respiration',
    rumination_min_per_hr: 'Rumination', activity_steps_per_hr: 'Activity', lying_time_hr: 'Lying time',
    milk_yield_l: 'Milk yield'
  };

  // ---------- tiny DOM helpers ----------
  function $(selector, root) { return (root || document).querySelector(selector); }
  function $all(selector, root) { return Array.from((root || document).querySelectorAll(selector)); }
  function esc(value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  // ---------- fetch wrapper ----------
  /** Calls a JSON API. Resolves with parsed JSON; rejects with Error carrying
      .status / .data / .network so pages can show useful messages. */
  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    if (opts.body !== undefined && typeof opts.body !== 'string') {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }
    opts.headers['Accept'] = 'application/json';
    let response;
    try {
      response = await fetch(path, opts);
    } catch (networkError) {
      const err = new Error('Cannot reach the server. Is python app.py still running?');
      err.network = true;
      throw err;
    }
    let data = null;
    try { data = await response.json(); } catch (parseError) { data = null; }
    if (!response.ok) {
      const err = new Error((data && data.error) || ('Request failed with status ' + response.status));
      err.status = response.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  // ---------- number / time formatting ----------
  function isNum(value) { return value !== null && value !== undefined && value !== '' && !Number.isNaN(Number(value)); }
  function fmt(value, digits) {
    if (!isNum(value)) return '—';
    return Number(value).toFixed(digits === undefined ? 1 : digits);
  }
  function fmtInt(value) { return isNum(value) ? String(Math.round(Number(value))) : '—'; }

  function timeAgo(iso) {
    if (!iso) return '—';
    const then = new Date(iso).getTime();
    if (Number.isNaN(then)) return '—';
    const seconds = Math.max(0, Math.round((Date.now() - then) / 1000));
    if (seconds < 5) return 'just now';
    if (seconds < 60) return seconds + 's ago';
    if (seconds < 3600) return Math.round(seconds / 60) + ' min ago';
    if (seconds < 86400) return Math.round(seconds / 3600) + ' h ago';
    return Math.round(seconds / 86400) + ' d ago';
  }
  function fmtTime(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '—';
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  function fmtDateTime(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '—';
    return d.toLocaleDateString([], { day: '2-digit', month: 'short' }) + ', ' + fmtTime(iso);
  }
  function fmtDate(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '—';
    return d.toLocaleDateString([], { day: '2-digit', month: 'short', year: 'numeric' });
  }
  /** Axis label for a time bucket: the local whole hour nearest the bucket's middle. */
  function bucketLabel(iso, bucketHours) {
    const d = new Date(new Date(iso).getTime() + ((bucketHours || 1) * 3600000) / 2);
    if (Number.isNaN(d.getTime())) return '';
    const hh = String(d.getHours()).padStart(2, '0');
    return hh + ':00';
  }

  // ---------- status / badge helpers ----------
  function statusClass(status) { return STATUS_CLASS[status] || 'nodata'; }
  function badgeHtml(status) {
    return '<span class="badge badge-' + statusClass(status) + '"><span class="badge-dot" aria-hidden="true"></span>' +
      esc(status) + '</span>';
  }
  function fillClass(status) { return 'fill-' + statusClass(status); }
  function typeLabel(type) { return TYPE_LABEL[type] || type; }
  function metricLabel(key) { return METRIC_LABEL[key] || key; }

  const AVATAR_COLORS = [
    ['#2f8f5b', '#1f6b43'], ['#2b7a9b', '#1d5b78'], ['#8a6a2f', '#6b4f1f'], ['#5b6bb0', '#3f4d8c'],
    ['#a0527a', '#7b3a5c'], ['#3d8f8a', '#2a6b67'], ['#b0652f', '#8a4a1d']
  ];
  function avatarStyle(seed) {
    let hash = 0;
    const text = String(seed || 'cow');
    for (let i = 0; i < text.length; i++) hash = (hash * 31 + text.charCodeAt(i)) >>> 0;
    const pair = AVATAR_COLORS[hash % AVATAR_COLORS.length];
    return '--av-a:' + pair[0] + ';--av-b:' + pair[1];
  }
  function avatarHtml(cow, extraClass) {
    return '<span class="cow-avatar ' + (extraClass || '') + '" style="' + avatarStyle(cow.tag_number) +
      '" aria-hidden="true">' + esc(String(cow.name || '?').trim().charAt(0).toUpperCase()) + '</span>';
  }

  // ---------- empty state + alerts rendering ----------
  function emptyHtml(title, text, icon) {
    return '<div class="empty-state">' +
      '<span class="empty-icon" aria-hidden="true"><svg class="icon"><use href="#' + (icon || 'i-info') + '"></use></svg></span>' +
      '<strong>' + esc(title) + '</strong>' +
      (text ? '<span>' + esc(text) + '</span>' : '') +
      '</div>';
  }

  /** One alert card. opts.hideCow hides the cow link (cow detail page). */
  function alertItemHtml(alert, opts) {
    opts = opts || {};
    const severity = alert.severity;
    const resolved = !!alert.resolved;
    const label = typeLabel(alert.type);
    return '<article class="alert-item sev-' + esc(severity) + (resolved ? ' is-resolved' : '') + '">' +
      '<span class="badge badge-' + esc(severity) + '"><span class="badge-dot" aria-hidden="true"></span>' +
        esc(SEVERITY_LABEL[severity] || severity) + '</span>' +
      '<div class="alert-body">' +
        '<p class="alert-msg">' + esc(alert.message) + '</p>' +
        '<p class="alert-meta">' +
          (opts.hideCow ? '' :
            '<a class="cow-inline" href="/cows/' + alert.cow_id + '">' + esc(alert.tag_number) + ' · ' + esc(alert.cow_name) + '</a>') +
          '<span class="alert-type">' + esc(label) + '</span>' +
          '<time datetime="' + esc(alert.timestamp) + '" title="' + esc(fmtDateTime(alert.timestamp)) + '">' +
            esc(timeAgo(alert.timestamp)) + '</time>' +
          (resolved ? '<span class="badge badge-resolved"><span class="badge-dot" aria-hidden="true"></span>Resolved</span>' : '') +
        '</p>' +
      '</div>' +
      '<div class="alert-actions">' +
        (resolved ? '' :
          '<button class="btn btn-ghost btn-sm js-resolve" type="button" data-alert-id="' + alert.id +
          '" aria-label="Resolve alert: ' + esc(label) + ' for ' + esc(alert.tag_number) + '">Resolve</button>') +
      '</div>' +
    '</article>';
  }

  // Resolve buttons work everywhere: one delegated listener posts and notifies the page.
  document.addEventListener('click', async function (event) {
    const button = event.target.closest('.js-resolve');
    if (!button) return;
    event.preventDefault();
    const original = button.textContent;
    button.disabled = true;
    button.textContent = 'Resolving…';
    try {
      const data = await api('/api/alerts/' + button.dataset.alertId + '/resolve', { method: 'POST' });
      showToast('Alert resolved.', 'success');
      document.dispatchEvent(new CustomEvent('cow:alert-resolved', { detail: data.alert }));
    } catch (err) {
      showToast(err.message || 'Could not resolve the alert.', 'error');
      button.disabled = false;
      button.textContent = original;
    }
  });

  // ---------- toasts ----------
  function showToast(message, type) {
    const root = $('#toast-root');
    if (!root) return;
    const kind = type === 'error' ? 'error' : (type === 'success' ? 'success' : 'info');
    const icon = kind === 'error' ? 'i-alert' : (kind === 'success' ? 'i-check' : 'i-info');
    const toast = document.createElement('div');
    toast.className = 'toast toast-' + kind;
    toast.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    toast.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#' + icon + '"></use></svg><span>' + esc(message) + '</span>';
    root.appendChild(toast);
    window.setTimeout(function () {
      toast.classList.add('leaving');
      window.setTimeout(function () { toast.remove(); }, 260);
    }, 4200);
  }

  // ---------- live indicator + nav alert badge ----------
  function setLive(state, text) {
    const pill = $('#live-indicator');
    if (!pill) return;
    pill.dataset.state = state;
    const label = $('#live-text');
    if (label) label.textContent = text;
  }
  function setAlertBadge(count) {
    const badge = $('#nav-alert-badge');
    if (!badge) return;
    if (count > 0) { badge.textContent = count > 99 ? '99+' : String(count); badge.hidden = false; }
    else { badge.hidden = true; }
  }

  // ---------- theme ----------
  function currentTheme() {
    return document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  }
  function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    try { localStorage.setItem('cow-theme', theme); } catch (e) { /* ignore */ }
    const button = $('#theme-toggle');
    if (button) {
      const next = theme === 'dark' ? 'light' : 'dark';
      const label = 'Switch to ' + next + ' mode';
      button.setAttribute('aria-label', label);
      button.title = label;
    }
    document.dispatchEvent(new CustomEvent('cow:themechange', { detail: { theme: theme } }));
  }
  function initTheme() {
    const button = $('#theme-toggle');
    if (!button) return;
    applyTheme(currentTheme());
    button.addEventListener('click', function () {
      applyTheme(currentTheme() === 'dark' ? 'light' : 'dark');
    });
  }

  // ---------- mobile sidebar ----------
  function initSidebar() {
    const sidebar = $('#sidebar');
    const backdrop = $('#sidebar-backdrop');
    const toggle = $('#menu-toggle');
    if (!sidebar || !backdrop || !toggle) return;
    function setOpen(open) {
      sidebar.classList.toggle('open', open);
      backdrop.hidden = !open;
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
    toggle.addEventListener('click', function () { setOpen(!sidebar.classList.contains('open')); });
    backdrop.addEventListener('click', function () { setOpen(false); });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && sidebar.classList.contains('open')) { setOpen(false); toggle.focus(); }
    });
    // Close the drawer when the viewport grows back to desktop width.
    window.addEventListener('resize', function () { if (window.innerWidth > 960) setOpen(false); });
  }

  // ---------- chart theming helpers ----------
  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }
  function chartTheme() {
    const dark = currentTheme() === 'dark';
    return {
      text: cssVar('--muted'),
      grid: cssVar('--border'),
      tooltipBg: dark ? '#24362d' : '#17251d',
      tooltipText: '#f2f7f4',
      green: cssVar('--green'), amber: cssVar('--amber'), orange: cssVar('--orange'),
      red: cssVar('--red'), blue: cssVar('--blue'), primary: cssVar('--primary'),
      surface: cssVar('--surface'), border: cssVar('--border'), text2: cssVar('--text-2')
    };
  }
  function tooltipStyle(theme) {
    return {
      backgroundColor: theme.tooltipBg, titleColor: theme.tooltipText, bodyColor: theme.tooltipText,
      padding: 10, cornerRadius: 8, displayColors: false,
      titleFont: { weight: '600', size: 12 }, bodyFont: { size: 12 }
    };
  }

  // ---------- init on every page ----------
  document.addEventListener('DOMContentLoaded', function () {
    initTheme();
    initSidebar();
  });

  window.CowApp = {
    $: $, $all: $all, esc: esc, api: api,
    isNum: isNum, fmt: fmt, fmtInt: fmtInt,
    timeAgo: timeAgo, fmtTime: fmtTime, fmtDateTime: fmtDateTime, fmtDate: fmtDate, bucketLabel: bucketLabel,
    statusClass: statusClass, badgeHtml: badgeHtml, fillClass: fillClass,
    typeLabel: typeLabel, metricLabel: metricLabel,
    avatarStyle: avatarStyle, avatarHtml: avatarHtml,
    emptyHtml: emptyHtml, alertItemHtml: alertItemHtml,
    showToast: showToast, setLive: setLive, setAlertBadge: setAlertBadge,
    currentTheme: currentTheme, cssVar: cssVar, chartTheme: chartTheme, tooltipStyle: tooltipStyle
  };
})();
