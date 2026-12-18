/* Dashboard page: polls the REST API every 5 seconds, updates the summary
   cards, the filterable herd table, three Chart.js charts and the live alerts
   panel without reloading the page. */
(function () {
  'use strict';

  const C = window.CowApp;
  const REFRESH_MS = 5000;
  const CHART_OK = typeof window.Chart !== 'undefined';

  const state = {
    cows: [],
    summary: null,
    alerts: [],
    chartData: { temp: null, milk: null, status: null },
    charts: { temp: null, status: null, milk: null },
    filters: { search: '', status: '', pen: '' },
    inFlight: false,
    loadedOnce: false
  };

  const els = {};
  const STATUS_ORDER = ['Healthy', 'Watch', 'At Risk', 'Critical', 'No Data'];

  document.addEventListener('DOMContentLoaded', function () {
    els.total = C.$('#sum-total'); els.totalSub = C.$('#sum-total-sub');
    els.healthy = C.$('#sum-healthy'); els.healthySub = C.$('#sum-healthy-sub');
    els.atRisk = C.$('#sum-at-risk'); els.atRiskSub = C.$('#sum-at-risk-sub');
    els.critAlerts = C.$('#sum-critical-alerts'); els.critAlertsSub = C.$('#sum-critical-alerts-sub');
    els.temp = C.$('#sum-temp'); els.tempUnit = C.$('#sum-temp-unit'); els.tempSub = C.$('#sum-temp-sub');
    els.milk = C.$('#sum-milk'); els.milkUnit = C.$('#sum-milk-unit'); els.milkSub = C.$('#sum-milk-sub');
    els.error = C.$('#dashboard-error'); els.errorText = C.$('#dashboard-error-text');
    els.hint = C.$('#hint-banner'); els.hintText = C.$('#hint-banner-text');
    els.search = C.$('#herd-search'); els.filterStatus = C.$('#filter-status');
    els.filterPen = C.$('#filter-pen'); els.clear = C.$('#herd-clear');
    els.herdBody = C.$('#herd-body'); els.herdCount = C.$('#herd-count');
    els.liveAlerts = C.$('#live-alerts'); els.liveAlertCount = C.$('#live-alert-count');

    bindFilters();
    initChartPlaceholders();
    refresh();
    window.setInterval(refresh, REFRESH_MS);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) refresh(); });
    document.addEventListener('cow:alert-resolved', function () { refresh(); });
    document.addEventListener('cow:themechange', function () { rebuildCharts(); });
  });

  // ---------- filters ----------
  function bindFilters() {
    els.search.addEventListener('input', function () {
      state.filters.search = els.search.value.trim().toLowerCase();
      renderHerd();
    });
    els.filterStatus.addEventListener('change', function () {
      state.filters.status = els.filterStatus.value;
      renderHerd();
    });
    els.filterPen.addEventListener('change', function () {
      state.filters.pen = els.filterPen.value;
      renderHerd();
    });
    els.clear.addEventListener('click', function () {
      els.search.value = ''; els.filterStatus.value = ''; els.filterPen.value = '';
      state.filters = { search: '', status: '', pen: '' };
      renderHerd();
    });
  }

  // ---------- polling ----------
  async function refresh() {
    if (state.inFlight) return;
    state.inFlight = true;
    const results = await Promise.allSettled([
      C.api('/api/summary'),
      C.api('/api/cows'),
      C.api('/api/alerts?resolved=0&limit=8'),
      C.api('/api/charts/temperature?hours=24'),
      C.api('/api/charts/milk?hours=24&bucket_hours=2')
    ]);
    state.inFlight = false;

    const [summary, cows, alerts, tempSeries, milkSeries] = results;
    const failed = results.filter(function (r) { return r.status === 'rejected'; });

    if (summary.status === 'fulfilled') {
      state.summary = summary.value;
      renderSummary(state.summary);
    }
    if (cows.status === 'fulfilled') {
      state.cows = cows.value.cows;
      renderHerd();
    }
    if (alerts.status === 'fulfilled') {
      state.alerts = alerts.value.alerts;
      renderAlerts();
    }
    if (tempSeries.status === 'fulfilled') {
      state.chartData.temp = tempSeries.value;
      updateTempChart();
    }
    if (milkSeries.status === 'fulfilled') {
      state.chartData.milk = milkSeries.value;
      updateMilkChart();
    }
    if (cows.status === 'fulfilled') updateStatusChart();

    if (failed.length) {
      const first = failed[0].reason || {};
      els.errorText.textContent = (first.message || 'Could not refresh data.') +
        ' Retrying every ' + (REFRESH_MS / 1000) + ' seconds…';
      els.error.hidden = false;
      C.setLive('error', 'Reconnecting…');
      if (tempSeries.status === 'rejected') setChartOverlay('temp', 'error');
      if (milkSeries.status === 'rejected') setChartOverlay('milk', 'error');
      if (cows.status === 'rejected') setChartOverlay('status', 'error');
    } else {
      els.error.hidden = true;
      const stamp = state.summary && state.summary.server_time ? state.summary.server_time : new Date().toISOString();
      C.setLive('live', 'Live · ' + C.fmtTime(stamp));
    }
    state.loadedOnce = true;
  }

  // ---------- summary cards ----------
  function renderSummary(s) {
    els.total.textContent = s.total_cows;
    els.totalSub.textContent = s.cows_reporting + ' reporting in the last 15 min';

    els.healthy.textContent = s.healthy_count;
    els.healthySub.textContent = 'of ' + s.total_cows + ' cows · ' + s.watch_count + ' on watch';

    els.atRisk.textContent = s.at_risk_count;
    els.atRiskSub.textContent = s.at_risk_only + ' At Risk · ' + s.critical_cows + ' Critical';

    els.critAlerts.textContent = s.critical_alerts;
    els.critAlertsSub.textContent = s.open_alerts + ' unresolved alert' + (s.open_alerts === 1 ? '' : 's') + ' in total';
    C.setAlertBadge(s.open_alerts);

    if (C.isNum(s.avg_body_temp)) {
      els.temp.textContent = C.fmt(s.avg_body_temp, 2);
      els.tempUnit.textContent = '°C';
      els.tempSub.textContent = 'Normal 38.0–39.3 °C';
    } else {
      els.temp.textContent = '—'; els.tempUnit.textContent = '';
      els.tempSub.textContent = 'No temperature readings yet';
    }
    if (C.isNum(s.total_milk_today)) {
      els.milk.textContent = C.fmt(s.total_milk_today, 1);
      els.milkUnit.textContent = 'L';
      els.milkSub.textContent = 'Sum of latest daily yields per cow';
    } else {
      els.milk.textContent = '—'; els.milkUnit.textContent = '';
      els.milkSub.textContent = 'No milk yield readings yet';
    }

    syncPenOptions(s.pens || []);

    // Helpful hint when nothing is reporting (e.g. simulator off and no devices).
    if (s.total_cows > 0 && s.cows_reporting === 0) {
      els.hintText.textContent = s.use_simulator
        ? 'No readings in the last 15 minutes. The simulator is on and generates readings for cows without a device within 5 seconds.'
        : 'No live readings arrived in the last 15 minutes. Assign a device to a cow on the Devices page, or restart with USE_SIMULATOR=1 to simulate cows that have no device.';
      els.hint.hidden = false;
    } else {
      els.hint.hidden = true;
    }
  }

  function syncPenOptions(pens) {
    const key = pens.join('|');
    if (els.filterPen.dataset.key === key) return;
    els.filterPen.dataset.key = key;
    const current = state.filters.pen;
    els.filterPen.innerHTML = '<option value="">All pens</option>' +
      pens.map(function (p) { return '<option value="' + C.esc(p) + '">' + C.esc(p) + '</option>'; }).join('');
    if (pens.indexOf(current) !== -1) els.filterPen.value = current;
    else { els.filterPen.value = ''; state.filters.pen = ''; }
  }

  // ---------- herd table ----------
  function filteredCows() {
    const f = state.filters;
    return state.cows.filter(function (c) {
      if (f.status && c.status !== f.status) return false;
      if (f.pen && c.pen !== f.pen) return false;
      if (f.search) {
        const haystack = (c.tag_number + ' ' + c.name + ' ' + c.breed + ' ' + c.pen).toLowerCase();
        if (haystack.indexOf(f.search) === -1) return false;
      }
      return true;
    });
  }

  function scoreCellHtml(cow) {
    if (!C.isNum(cow.health_score)) {
      return '<div class="score-cell"><span class="score-bar" role="img" aria-label="No health score yet">' +
        '<span class="score-fill fill-nodata" style="width:0%"></span></span>' +
        '<span class="score-num dash">—</span></div>';
    }
    const score = Math.round(Number(cow.health_score) * 10) / 10;
    const width = Math.max(0, Math.min(100, score));
    return '<div class="score-cell"><span class="score-bar" role="img" aria-label="Health score ' + score +
      ' out of 100, status ' + C.esc(cow.status) + '">' +
      '<span class="score-fill ' + C.fillClass(cow.status) + '" style="width:' + width + '%"></span></span>' +
      '<span class="score-num">' + score + '</span></div>';
  }

  function cowRowHtml(cow) {
    const latest = cow.latest;
    const has = !!latest;

    // Temperature
    let tempHtml = '<span class="dash">—</span>';
    if (has && C.isNum(latest.body_temp_c)) {
      const abnormal = latest.body_temp_c >= 39.5 || latest.body_temp_c < 37.5;
      tempHtml = '<span class="cell-main' + (abnormal ? ' text-warn' : '') + '">' + C.fmt(latest.body_temp_c, 1) + '</span>';
    }

    // Heart rate (invalid / low-quality samples are stored as NULL)
    let hrHtml = '<span class="dash">—</span>';
    if (has && C.isNum(latest.heart_rate_bpm)) {
      hrHtml = '<span class="cell-main">' + C.fmtInt(latest.heart_rate_bpm) + '</span><span class="cell-sub">bpm</span>';
    } else if (has && latest.hr_valid === false) {
      hrHtml = '<span class="dash" title="Heart-rate signal quality too low — skipped in scoring">—</span>' +
        '<span class="cell-sub">low signal</span>';
    }

    // Activity
    let actHtml = '<span class="dash">—</span>';
    if (has && C.isNum(latest.activity_steps_per_hr)) {
      const abnormal = latest.activity_steps_per_hr < 25 || latest.activity_steps_per_hr > 300;
      actHtml = '<span class="cell-main' + (abnormal ? ' text-amber' : '') + '">' + C.fmtInt(latest.activity_steps_per_hr) + '</span>' +
        '<span class="cell-sub">steps/hr' + (latest.activity_level ? ' · ' + C.esc(latest.activity_level) : '') + '</span>';
    }

    const updatedHtml = cow.reading_ts
      ? '<time datetime="' + C.esc(cow.reading_ts) + '" title="' + C.esc(C.fmtDateTime(cow.reading_ts)) + '">' +
        C.esc(C.timeAgo(cow.reading_ts)) + '</time>'
      : '<span class="dash">no data</span>';

    return '<tr>' +
      '<td><a class="cow-link" href="/cows/' + cow.id + '">' + C.avatarHtml(cow) +
        '<span class="cow-cell"><span class="cow-name">' + C.esc(cow.name) + '</span>' +
        '<span class="cow-meta">' + C.esc(cow.tag_number) + ' · ' + C.esc(cow.breed) + '</span></span></a></td>' +
      '<td class="col-pen">' + C.esc(cow.pen) + '</td>' +
      '<td>' + C.badgeHtml(cow.status) + '</td>' +
      '<td>' + scoreCellHtml(cow) + '</td>' +
      '<td>' + tempHtml + '</td>' +
      '<td>' + hrHtml + '</td>' +
      '<td class="col-activity">' + actHtml + '</td>' +
      '<td class="col-updated">' + updatedHtml + '</td>' +
      '<td><a class="btn btn-ghost btn-sm" href="/cows/' + cow.id + '" aria-label="Open details for ' +
        C.esc(cow.name) + '">Details</a></td>' +
      '</tr>';
  }

  function renderHerd() {
    const total = state.cows.length;
    const rows = filteredCows();
    const filtering = !!(state.filters.search || state.filters.status || state.filters.pen);
    els.clear.hidden = !filtering;
    els.herdCount.textContent = filtering
      ? 'Showing ' + rows.length + ' of ' + total + ' cows'
      : total + ' cow' + (total === 1 ? '' : 's');

    if (!total) {
      els.herdBody.innerHTML = '<tr><td colspan="9">' +
        C.emptyHtml('No cows yet', 'Add your first cow to start monitoring.', 'i-plus') + '</td></tr>';
      return;
    }
    if (!rows.length) {
      els.herdBody.innerHTML = '<tr><td colspan="9">' +
        C.emptyHtml('No cows match your filters', 'Try a different search, status or pen.', 'i-search') + '</td></tr>';
      return;
    }
    els.herdBody.innerHTML = rows.map(cowRowHtml).join('');
  }

  // ---------- live alerts ----------
  function renderAlerts() {
    const alerts = state.alerts;
    if (!alerts.length) {
      els.liveAlertCount.hidden = true;
      els.liveAlerts.innerHTML = C.emptyHtml('No active alerts', 'The herd looks good right now. New alerts appear here automatically.', 'i-check');
      return;
    }
    els.liveAlertCount.hidden = false;
    els.liveAlertCount.textContent = alerts.length;
    els.liveAlerts.innerHTML = alerts.map(function (a) { return C.alertItemHtml(a); }).join('');
  }

  // ---------- charts ----------
  function setChartOverlay(name, mode) {
    const overlay = document.getElementById('chart-' + name + '-overlay');
    const empty = document.getElementById('chart-' + name + '-empty');
    if (!overlay) return;
    if (mode === 'loading') {
      overlay.hidden = false;
      overlay.innerHTML = '<span class="spinner spinner-lg" aria-hidden="true"></span>';
      if (empty) empty.hidden = true;
    } else if (mode === 'error') {
      overlay.hidden = false;
      overlay.innerHTML = '<span class="chart-fallback-text">Could not load this chart. Retrying…</span>';
      if (empty) empty.hidden = true;
    } else {
      overlay.hidden = true;
      if (empty) empty.hidden = mode !== 'empty';
    }
  }

  function initChartPlaceholders() {
    if (CHART_OK) return;
    ['temp', 'status', 'milk'].forEach(function (name) {
      const overlay = document.getElementById('chart-' + name + '-overlay');
      const canvas = document.getElementById('chart-' + name);
      if (canvas) canvas.hidden = true;
      if (overlay) {
        overlay.hidden = false;
        overlay.innerHTML = '<span class="chart-fallback-text">Charts could not load because Chart.js (CDN) is unreachable. ' +
          'Check your internet connection and reload the page — all other panels still work.</span>';
      }
    });
  }

  function baseScales(theme, yOptions) {
    return {
      x: {
        grid: { display: false },
        border: { color: theme.grid },
        ticks: { color: theme.text, font: { size: 11 }, maxRotation: 0, autoSkip: true, maxTicksLimit: 9 }
      },
      y: Object.assign({
        grid: { color: theme.grid },
        border: { display: false },
        ticks: { color: theme.text, font: { size: 11 }, padding: 6 }
      }, yOptions || {})
    };
  }

  function updateTempChart() {
    if (!CHART_OK) return;
    const data = state.chartData.temp;
    if (!data) return;
    if (!data.labels.length) {
      if (state.charts.temp) { state.charts.temp.destroy(); state.charts.temp = null; }
      setChartOverlay('temp', 'empty');
      return;
    }
    setChartOverlay('temp', 'ready');
    const labels = data.labels.map(function (l) { return C.bucketLabel(l, 1); });
    if (!state.charts.temp) {
      const theme = C.chartTheme();
      state.charts.temp = new Chart(document.getElementById('chart-temp'), {
        type: 'line',
        data: {
          labels: labels,
          datasets: [{
            label: 'Average body temp',
            data: data.values,
            borderColor: theme.green,
            backgroundColor: 'rgba(63, 174, 109, 0.12)',
            borderWidth: 2.5, pointRadius: 0, pointHoverRadius: 4, tension: 0.35,
            fill: true, spanGaps: true
          }]
        },
        options: {
          responsive: true, maintainAspectRatio: false, animation: { duration: 250 },
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: { display: false },
            tooltip: Object.assign(C.tooltipStyle(theme), {
              callbacks: {
                title: function (items) { return items[0].label + ' – next hour'; },
                label: function (ctx) { return ' ' + Number(ctx.parsed.y).toFixed(2) + ' °C'; }
              }
            })
          },
          scales: baseScales(theme, {
            suggestedMin: 37.6, suggestedMax: 40.0,
            ticks: { color: theme.text, font: { size: 11 }, padding: 6, callback: function (v) { return v + '°'; } }
          })
        }
      });
    } else {
      state.charts.temp.data.labels = labels;
      state.charts.temp.data.datasets[0].data = data.values;
      state.charts.temp.update('none');
    }
  }

  function updateMilkChart() {
    if (!CHART_OK) return;
    const data = state.chartData.milk;
    if (!data) return;
    if (!data.labels.length) {
      if (state.charts.milk) { state.charts.milk.destroy(); state.charts.milk = null; }
      setChartOverlay('milk', 'empty');
      return;
    }
    setChartOverlay('milk', 'ready');
    const bucketHours = data.bucket_hours || 2;
    const step = bucketHours * 3600000;
    const labels = data.labels.map(function (l) {
      const start = new Date(new Date(l).getTime() + step / 2);
      const hh = String(start.getHours()).padStart(2, '0');
      const next = new Date(new Date(l).getTime() + step + step / 2);
      return hh + ':00–' + String(next.getHours()).padStart(2, '0') + ':00';
    });
    if (!state.charts.milk) {
      const theme = C.chartTheme();
      const values = data.values.filter(C.isNum);
      const min = Math.min.apply(null, values);
      const max = Math.max.apply(null, values);
      state.charts.milk = new Chart(document.getElementById('chart-milk'), {
        type: 'bar',
        data: {
          labels: labels,
          datasets: [{
            label: 'Average milk yield',
            data: data.values,
            backgroundColor: theme.primary,
            hoverBackgroundColor: theme.green,
            borderRadius: 6, maxBarThickness: 34
          }]
        },
        options: {
          responsive: true, maintainAspectRatio: false, animation: { duration: 250 },
          plugins: {
            legend: { display: false },
            tooltip: Object.assign(C.tooltipStyle(theme), {
              callbacks: { label: function (ctx) { return ' ' + Number(ctx.parsed.y).toFixed(1) + ' L/day'; } }
            })
          },
          scales: baseScales(theme, {
            suggestedMin: Math.max(0, Math.floor(min - 3)),
            suggestedMax: Math.ceil(max + 2),
            ticks: { color: theme.text, font: { size: 11 }, padding: 6, callback: function (v) { return v + ' L'; } }
          })
        }
      });
    } else {
      state.charts.milk.data.labels = labels;
      state.charts.milk.data.datasets[0].data = data.values;
      state.charts.milk.update('none');
    }
  }

  function updateStatusChart() {
    if (!CHART_OK) return;
    const counts = {};
    STATUS_ORDER.forEach(function (s) { counts[s] = 0; });
    state.cows.forEach(function (c) { counts[c.status] = (counts[c.status] || 0) + 1; });
    const entries = STATUS_ORDER.filter(function (s) { return counts[s] > 0; });
    state.chartData.status = entries.map(function (s) { return { status: s, count: counts[s] }; });

    if (!entries.length) {
      if (state.charts.status) { state.charts.status.destroy(); state.charts.status = null; }
      setChartOverlay('status', 'empty');
      return;
    }
    setChartOverlay('status', 'ready');
    const theme = C.chartTheme();
    const colors = {
      'Healthy': theme.green, 'Watch': theme.amber, 'At Risk': theme.orange,
      'Critical': theme.red, 'No Data': C.cssVar('--gray')
    };
    const total = entries.reduce(function (sum, s) { return sum + counts[s]; }, 0);
    if (!state.charts.status) {
      state.charts.status = new Chart(document.getElementById('chart-status'), {
        type: 'doughnut',
        data: {
          labels: entries,
          datasets: [{
            data: entries.map(function (s) { return counts[s]; }),
            backgroundColor: entries.map(function (s) { return colors[s]; }),
            borderColor: theme.surface, borderWidth: 2, hoverOffset: 5
          }]
        },
        options: {
          responsive: true, maintainAspectRatio: false, cutout: '62%',
          layout: { padding: { bottom: 2 } },
          plugins: {
            legend: {
              position: 'bottom',
              labels: {
                color: theme.text2, usePointStyle: true, pointStyle: 'circle',
                boxWidth: 8, boxHeight: 8, padding: 12, font: { size: 11.5 }
              }
            },
            tooltip: Object.assign(C.tooltipStyle(theme), {
              callbacks: {
                label: function (ctx) {
                  const count = ctx.parsed;
                  return ' ' + count + ' cow' + (count === 1 ? '' : 's') + ' (' + Math.round((count / total) * 100) + '%)';
                }
              }
            })
          }
        }
      });
    } else {
      const chart = state.charts.status;
      chart.data.labels = entries;
      chart.data.datasets[0].data = entries.map(function (s) { return counts[s]; });
      chart.data.datasets[0].backgroundColor = entries.map(function (s) { return colors[s]; });
      chart.update('none');
    }
  }

  function rebuildCharts() {
    if (!CHART_OK) return;
    Object.keys(state.charts).forEach(function (key) {
      if (state.charts[key]) { state.charts[key].destroy(); state.charts[key] = null; }
    });
    if (!state.loadedOnce) return;
    updateTempChart();
    updateMilkChart();
    updateStatusChart();
  }
})();
