/* Cow detail page: health score gauge, score breakdown, recommendations,
   five 24-hour metric charts with threshold bands, and the alert history.
   Refreshes every 5 seconds. */
(function () {
  'use strict';

  const C = window.CowApp;
  const REFRESH_MS = 5000;
  const CHART_OK = typeof window.Chart !== 'undefined';
  const idMatch = window.location.pathname.match(/\/cows\/(\d+)/);
  const cowId = idMatch ? Number(idMatch[1]) : null;

  // Display helpers per metric (metric keys match both API fields and thresholds).
  const DIGITS = {
    body_temp_c: 1, heart_rate_bpm: 0, respiration_rate: 0, rumination_min_per_hr: 0,
    activity_steps_per_hr: 0, lying_time_hr: 1, milk_yield_l: 1
  };
  const SHORT_UNIT = {
    body_temp_c: '°C', heart_rate_bpm: 'bpm', respiration_rate: '/min',
    rumination_min_per_hr: 'min/hr', activity_steps_per_hr: 'steps/hr',
    lying_time_hr: 'hr/day', milk_yield_l: 'L/day'
  };
  const STATUS_COLOR_VAR = {
    healthy: '--green', watch: '--amber', risk: '--orange', critical: '--red', nodata: '--gray'
  };
  const CHARTS = [
    { key: 'temp', metric: 'body_temp_c', canvasId: 'chart-detail-temp', latestId: 'latest-temp', axisMin: 36.5, axisMax: 41.0, tick: function (v) { return v + '°'; } },
    { key: 'hr', metric: 'heart_rate_bpm', canvasId: 'chart-detail-hr', latestId: 'latest-hr', axisMin: 25, axisMax: 135, tick: function (v) { return v; } },
    { key: 'rum', metric: 'rumination_min_per_hr', canvasId: 'chart-detail-rum', latestId: 'latest-rum', axisMin: 5, axisMax: 52, tick: function (v) { return v; } },
    { key: 'act', metric: 'activity_steps_per_hr', canvasId: 'chart-detail-act', latestId: 'latest-act', axisMin: 0, axisMax: 470, tick: function (v) { return v; } },
    { key: 'milk', metric: 'milk_yield_l', canvasId: 'chart-detail-milk', latestId: 'latest-milk', axisMin: 5, axisMax: 40, tick: function (v) { return v; } }
  ];

  const state = {
    cow: null, readings: [], alerts: [],
    readingsLoaded: false, charts: {}, gaugeChart: null, inFlight: false
  };
  const els = {};

  // ---------- Chart.js threshold band plugin ----------
  /* Fills horizontal coloured zones between two y-values before the line is drawn. */
  const bandPlugin = {
    id: 'cowBands',
    beforeDatasetsDraw: function (chart) {
      const cfg = chart.options.plugins && chart.options.plugins.cowBands;
      const area = chart.chartArea;
      const yScale = chart.scales && chart.scales.y;
      if (!cfg || !cfg.bands || !area || !yScale) return;
      const ctx = chart.ctx;
      ctx.save();
      ctx.beginPath();
      ctx.rect(area.left, area.top, area.right - area.left, area.bottom - area.top);
      ctx.clip();
      cfg.bands.forEach(function (band) {
        const top = yScale.getPixelForValue(band.to);
        const bottom = yScale.getPixelForValue(band.from);
        if (!isFinite(top) || !isFinite(bottom)) return;
        ctx.globalAlpha = band.alpha;
        ctx.fillStyle = band.color;
        ctx.fillRect(area.left, Math.min(top, bottom), area.right - area.left, Math.abs(bottom - top));
      });
      ctx.restore();
    }
  };
  if (CHART_OK) Chart.register(bandPlugin);

  document.addEventListener('DOMContentLoaded', function () {
    cacheElements();
    if (!cowId) {
      showError('No cow id in the page address.');
      return;
    }
    addBandLegends();
    initChartPlaceholders();
    refresh();
    window.setInterval(refresh, REFRESH_MS);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) refresh(); });
    document.addEventListener('cow:alert-resolved', function () { refresh(); });
    document.addEventListener('cow:themechange', function () { rebuildAllCharts(); });
  });

  function cacheElements() {
    els.error = C.$('#detail-error'); els.errorText = C.$('#detail-error-text');
    els.avatar = C.$('#profile-avatar'); els.name = C.$('#profile-name');
    els.status = C.$('#profile-status'); els.tag = C.$('#profile-tag');
    els.breed = C.$('#profile-breed'); els.pen = C.$('#profile-pen');
    els.age = C.$('#profile-age'); els.weight = C.$('#profile-weight');
    els.created = C.$('#profile-created'); els.device = C.$('#profile-device');
    els.updated = C.$('#profile-updated'); els.export = C.$('#export-csv');
    els.gaugeScore = C.$('#gauge-score'); els.gaugeStatus = C.$('#gauge-status');
    els.breakdown = C.$('#score-breakdown');
    els.recs = C.$('#recommendations'); els.recsUpdated = C.$('#recs-updated');
    els.history = C.$('#alert-history'); els.historyCount = C.$('#history-count');
  }

  function showError(message) {
    els.errorText.textContent = message;
    els.error.hidden = false;
  }

  function addBandLegends() {
    C.$all('.charts-grid-detail .chart-card').forEach(function (card) {
      const box = card.querySelector('.chart-box');
      if (!box || card.querySelector('.band-legend')) return;
      const legend = document.createElement('div');
      legend.className = 'band-legend';
      legend.setAttribute('aria-hidden', 'true');
      legend.innerHTML =
        '<span><i style="background:var(--green)"></i>Normal</span>' +
        '<span><i style="background:var(--amber)"></i>Warning band</span>' +
        '<span><i style="background:var(--red)"></i>Critical band</span>';
      box.insertAdjacentElement('afterend', legend);
    });
  }

  function initChartPlaceholders() {
    if (CHART_OK) return;
    CHARTS.forEach(function (def) {
      const overlay = document.getElementById('overlay-' + def.key);
      const canvas = document.getElementById(def.canvasId);
      if (canvas) canvas.hidden = true;
      if (overlay) {
        overlay.hidden = false;
        overlay.innerHTML = '<span class="chart-fallback-text">Charts could not load because Chart.js (CDN) is unreachable. ' +
          'Check your internet connection and reload the page.</span>';
      }
    });
    const gaugeCanvas = document.getElementById('score-gauge');
    if (gaugeCanvas) gaugeCanvas.hidden = true;
  }

  // ---------- polling ----------
  async function refresh() {
    if (state.inFlight || !cowId) return;
    state.inFlight = true;
    const results = await Promise.allSettled([
      C.api('/api/cows/' + cowId),
      C.api('/api/cows/' + cowId + '/readings?hours=24'),
      C.api('/api/alerts?cow_id=' + cowId + '&resolved=all&limit=100')
    ]);
    state.inFlight = false;
    const cowRes = results[0], readRes = results[1], alertRes = results[2];
    const failed = results.filter(function (r) { return r.status === 'rejected'; });

    if (cowRes.status === 'fulfilled') {
      state.cow = cowRes.value;
      renderProfile();
      renderGauge(state.cow.evaluation);
      renderBreakdown();
      renderRecommendations();
      renderLatestChips();
    } else {
      showError('Cow details: ' + (cowRes.reason && cowRes.reason.message ? cowRes.reason.message : 'could not load.'));
    }
    if (readRes.status === 'fulfilled') {
      state.readings = readRes.value.readings;
      state.readingsLoaded = true;
      renderCharts();
    }
    if (alertRes.status === 'fulfilled') {
      state.alerts = alertRes.value.alerts;
      renderAlertHistory();
    }
    if (failed.length) {
      const first = failed[0].reason || {};
      if (els.error.hidden) showError((first.message || 'Could not refresh data.') + ' Retrying…');
      C.setLive('error', 'Reconnecting…');
    } else {
      els.error.hidden = true;
      const stamp = state.cow ? state.cow.status_updated_at : null;
      C.setLive('live', 'Live · ' + C.fmtTime(stamp || new Date().toISOString()));
    }
  }

  // ---------- profile ----------
  function renderProfile() {
    const cow = state.cow;
    els.avatar.textContent = String(cow.name || '?').trim().charAt(0).toUpperCase();
    els.avatar.setAttribute('style', C.avatarStyle(cow.tag_number));
    els.name.textContent = cow.name;
    els.status.outerHTML = C.badgeHtml(cow.status).replace('<span class="badge', '<span id="profile-status" class="badge');
    els.status = C.$('#profile-status');
    els.tag.textContent = cow.tag_number;
    els.breed.textContent = cow.breed;
    els.pen.textContent = cow.pen;
    els.age.textContent = cow.age_years;
    els.weight.textContent = cow.weight_kg;
    els.created.textContent = C.fmtDate(cow.created_at);
    els.export.href = '/api/cows/' + cow.id + '/export.csv?hours=24';

    if (cow.device) {
      const seen = cow.device.last_seen ? new Date(cow.device.last_seen).getTime() : 0;
      const online = seen > 0 && (Date.now() - seen) <= 120000;
      const battery = C.isNum(cow.device.battery_pct) ? ' · battery ' + C.fmtInt(cow.device.battery_pct) + '%' : '';
      els.device.innerHTML = 'Device <strong>' + C.esc(cow.device.device_id) + '</strong> · ' +
        (online ? 'online' : 'offline (' + C.esc(C.timeAgo(cow.device.last_seen)) + ')') + C.esc(battery);
    } else if (cow.latest && cow.latest.source === 'simulator') {
      els.device.innerHTML = 'Device: none <span class="muted">(simulated data)</span>';
    } else {
      els.device.textContent = 'Device: none assigned';
    }

    els.updated.textContent = cow.reading_ts
      ? 'Last reading ' + C.timeAgo(cow.reading_ts) + ' (' + C.fmtDateTime(cow.reading_ts) + ')'
      : 'No readings yet';
  }

  // ---------- gauge ----------
  function renderGauge(ev) {
    const score = C.isNum(ev.score) ? Math.round(Number(ev.score) * 10) / 10 : null;
    els.gaugeScore.textContent = score === null ? '—' : String(score);
    els.gaugeStatus.textContent = ev.status;
    els.gaugeStatus.className = 'gauge-label gauge-' + C.statusClass(ev.status);
    if (!CHART_OK) return;
    const canvas = document.getElementById('score-gauge');
    if (!canvas) return;
    const color = C.cssVar(STATUS_COLOR_VAR[C.statusClass(ev.status)] || '--gray');
    const track = C.cssVar('--surface-3');
    const data = score === null ? [0, 100] : [score, Math.max(0, 100 - score)];
    const colors = score === null ? [track, track] : [color, track];
    if (!state.gaugeChart) {
      state.gaugeChart = new Chart(canvas, {
        type: 'doughnut',
        data: {
          labels: ['Score', 'Remaining'],
          datasets: [{ data: data, backgroundColor: colors, borderWidth: 0, borderRadius: 8 }]
        },
        options: {
          responsive: true, maintainAspectRatio: false, cutout: '80%', rotation: -90, circumference: 360,
          animation: { duration: 500 }, events: [],
          plugins: { legend: { display: false }, tooltip: { enabled: false } }
        }
      });
    } else {
      state.gaugeChart.data.datasets[0].data = data;
      state.gaugeChart.data.datasets[0].backgroundColor = colors;
      state.gaugeChart.update('none');
    }
  }

  // ---------- score breakdown ----------
  function renderBreakdown() {
    const cow = state.cow;
    const ev = cow.evaluation;
    const latest = cow.latest;
    const keys = Object.keys(cow.thresholds);
    els.breakdown.innerHTML = keys.map(function (metric) {
      const t = cow.thresholds[metric];
      const sub = ev.subscores[metric];
      const value = latest ? latest[metric] : null;
      const skipped = ev.skipped.indexOf(metric) !== -1;
      const digits = DIGITS[metric] !== undefined ? DIGITS[metric] : 1;
      const unit = SHORT_UNIT[metric] || t.unit;
      const weightPct = Math.round(t.weight * 100);

      let valueText, scoreText, fill, width, rowClass = '', aria;
      if (C.isNum(sub)) {
        valueText = C.fmt(value, digits) + ' ' + unit;
        scoreText = String(Math.round(sub));
        fill = sub >= 85 ? 'fill-healthy' : (sub >= 60 ? 'fill-watch' : (sub >= 40 ? 'fill-risk' : 'fill-critical'));
        width = Math.max(0, Math.min(100, sub));
        aria = t.label + ' sub-score ' + Math.round(sub) + ' of 100';
      } else {
        rowClass = ' is-skipped';
        fill = 'fill-nodata';
        width = 0;
        scoreText = '—';
        if (metric === 'heart_rate_bpm' && latest && latest.hr_valid === false) {
          valueText = 'low signal — skipped';
        } else {
          valueText = 'no data';
        }
        aria = t.label + ' not scored';
      }
      return '<li class="breakdown-row' + rowClass + '" title="Weight ' + weightPct + '% of the score">' +
        '<span class="bd-name">' + C.esc(t.label) + '</span>' +
        '<span class="bd-bar" role="img" aria-label="' + C.esc(aria) + '">' +
          '<span class="score-fill ' + fill + '" style="width:' + width + '%"></span></span>' +
        '<span class="bd-value">' + C.esc(valueText) + '</span>' +
        '<span class="bd-score">' + scoreText + '</span>' +
        '</li>';
    }).join('');
  }

  // ---------- recommendations ----------
  function renderRecommendations() {
    const cow = state.cow;
    const recs = cow.evaluation.recommendations || [];
    els.recs.innerHTML = recs.map(function (rec) {
      const kind = rec.severity === 'ok' ? 'ok' : (rec.severity === 'critical' ? 'critical' : (rec.severity === 'warning' ? 'warning' : 'info'));
      const icon = kind === 'ok' ? 'i-check' : (kind === 'info' ? 'i-info' : 'i-alert');
      return '<div class="rec-item rec-' + kind + '">' +
        '<span class="rec-icon" aria-hidden="true"><svg class="icon"><use href="#' + icon + '"></use></svg></span>' +
        '<p>' + C.esc(rec.text) + '</p></div>';
    }).join('');
    els.recsUpdated.textContent = cow.reading_ts ? 'Latest reading ' + C.timeAgo(cow.reading_ts) : '';
  }

  // ---------- latest value chips in the chart headers ----------
  function renderLatestChips() {
    const cow = state.cow;
    const latest = cow.latest;
    CHARTS.forEach(function (def) {
      const chip = document.getElementById(def.latestId);
      if (!chip) return;
      const t = cow.thresholds[def.metric];
      const value = latest ? latest[def.metric] : null;
      const digits = DIGITS[def.metric];
      chip.className = 'latest-chip';
      if (!C.isNum(value)) {
        if (def.metric === 'heart_rate_bpm' && latest && latest.hr_valid === false) {
          chip.innerHTML = '— <small>low signal</small>';
          chip.title = 'Heart-rate signal quality was too low — skipped in scoring';
        } else {
          chip.textContent = '—';
        }
        return;
      }
      chip.innerHTML = C.fmt(value, digits) + ' <small>' + C.esc(SHORT_UNIT[def.metric]) + '</small>';
      if (value < t.warn_low || value > t.warn_high) chip.classList.add('chip-bad');
      else if (value < t.low || value > t.high) chip.classList.add('chip-warn');
    });
  }

  // ---------- metric charts ----------
  function setChartState(key, mode) {
    const overlay = document.getElementById('overlay-' + key);
    const empty = document.getElementById('empty-' + key);
    if (!overlay) return;
    if (mode === 'loading') {
      overlay.hidden = false;
      overlay.innerHTML = '<span class="spinner spinner-lg" aria-hidden="true"></span>';
      if (empty) empty.hidden = true;
    } else if (mode === 'empty') {
      overlay.hidden = true;
      if (empty) empty.hidden = false;
    } else {
      overlay.hidden = true;
      if (empty) empty.hidden = true;
    }
  }

  function chartBounds(def, values) {
    const nums = values.filter(C.isNum);
    let yMin = def.axisMin, yMax = def.axisMax;
    if (nums.length) {
      const pad = (def.axisMax - def.axisMin) * 0.04;
      yMin = Math.min(def.axisMin, Math.min.apply(null, nums) - pad);
      yMax = Math.max(def.axisMax, Math.max.apply(null, nums) + pad);
    }
    return { yMin: yMin, yMax: yMax };
  }

  function buildBands(t, yMin, yMax, theme) {
    return [
      { from: yMin, to: t.warn_low, color: theme.red, alpha: 0.14 },
      { from: t.warn_low, to: t.low, color: theme.amber, alpha: 0.17 },
      { from: t.low, to: t.high, color: theme.green, alpha: 0.14 },
      { from: t.high, to: t.warn_high, color: theme.amber, alpha: 0.17 },
      { from: t.warn_high, to: yMax, color: theme.red, alpha: 0.14 }
    ];
  }

  function tooltipConfig(def, t, theme) {
    return Object.assign(C.tooltipStyle(theme), {
      callbacks: {
        title: function (items) { return C.fmtDateTime(items[0].label); },
        label: function (ctx) {
          const v = ctx.parsed.y;
          if (v === null || v === undefined) return ' No valid reading';
          return ' ' + t.label + ': ' + Number(v).toFixed(DIGITS[def.metric]) + ' ' + t.unit;
        }
      }
    });
  }

  function buildMetricChart(def, labels, values, thresholds, bounds) {
    const theme = C.chartTheme();
    const t = thresholds[def.metric];
    return new Chart(document.getElementById(def.canvasId), {
      type: 'line',
      data: {
        labels: labels,
        datasets: [{
          label: t.label, data: values,
          borderColor: theme.primary, backgroundColor: theme.primary,
          borderWidth: 2.3, pointRadius: 0, pointHoverRadius: 4, pointHoverBorderWidth: 0,
          pointHoverBackgroundColor: theme.primary, tension: 0.3, fill: false, spanGaps: false
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false, animation: { duration: 250 },
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { display: false },
          cowBands: { bands: buildBands(t, bounds.yMin, bounds.yMax, theme) },
          tooltip: tooltipConfig(def, t, theme)
        },
        scales: {
          x: {
            grid: { display: false }, border: { color: theme.grid },
            ticks: {
              color: theme.text, font: { size: 11 }, maxRotation: 0, autoSkip: true, maxTicksLimit: 8,
              callback: function (value) { return C.fmtTime(this.getLabelForValue(value)); }
            }
          },
          y: {
            min: bounds.yMin, max: bounds.yMax, grid: { color: theme.grid }, border: { display: false },
            ticks: {
              color: theme.text, font: { size: 11 }, padding: 6, maxTicksLimit: 6,
              callback: function (v) { return String(def.tick(v)); }
            }
          }
        }
      }
    });
  }

  function renderCharts() {
    if (!state.cow) return;  // thresholds arrive with the cow payload
    const thresholds = state.cow.thresholds;
    const readings = state.readings;
    CHARTS.forEach(function (def) {
      if (!CHART_OK) return;
      const values = readings.map(function (r) { return r[def.metric]; });
      if (!readings.length || !values.some(C.isNum)) {
        if (state.charts[def.key]) { state.charts[def.key].destroy(); state.charts[def.key] = null; }
        setChartState(def.key, 'empty');
        return;
      }
      setChartState(def.key, 'ready');
      const labels = readings.map(function (r) { return r.timestamp; });
      const bounds = chartBounds(def, values);
      const t = thresholds[def.metric];
      const existing = state.charts[def.key];
      if (!existing) {
        state.charts[def.key] = buildMetricChart(def, labels, values, thresholds, bounds);
      } else {
        const theme = C.chartTheme();
        existing.data.labels = labels;
        existing.data.datasets[0].data = values;
        existing.options.scales.y.min = bounds.yMin;
        existing.options.scales.y.max = bounds.yMax;
        existing.options.plugins.cowBands.bands = buildBands(t, bounds.yMin, bounds.yMax, theme);
        existing.update('none');
      }
    });
  }

  // Destroy + recreate everything (used after a light/dark theme switch).
  function rebuildAllCharts() {
    if (!CHART_OK) return;
    Object.keys(state.charts).forEach(function (key) {
      if (state.charts[key]) { state.charts[key].destroy(); state.charts[key] = null; }
    });
    if (state.gaugeChart) { state.gaugeChart.destroy(); state.gaugeChart = null; }
    if (!state.cow) return;
    renderGauge(state.cow.evaluation);
    if (state.readingsLoaded) renderCharts();
  }

  // ---------- alert history ----------
  function renderAlertHistory() {
    const alerts = state.alerts;
    const open = alerts.filter(function (a) { return !a.resolved; });
    els.historyCount.textContent = alerts.length
      ? open.length + ' unresolved · ' + alerts.length + ' total'
      : '';
    if (!alerts.length) {
      els.history.innerHTML = C.emptyHtml('No alerts yet', 'Alerts for this cow appear here whenever a rule fires.', 'i-check');
      return;
    }
    // Unresolved first (API already sorts), then newest first.
    els.history.innerHTML = alerts.map(function (a) {
      return C.alertItemHtml(a, { hideCow: true });
    }).join('');
  }
})();
