/* Devices page: register ESP32 collars, assign them to cows, copy or rotate
   API keys, and watch online/offline status (online = data in the last 2 min). */
(function () {
  'use strict';

  const C = window.CowApp;
  const REFRESH_MS = 5000;
  const DEVICE_ID_RE = /^[A-Z0-9][A-Z0-9_-]{2,31}$/;
  const OFFLINE_AFTER_MS = 120000;

  const state = {
    cows: [],
    devices: [],
    devicesSignature: '',
    prevOnline: {},
    loaded: false,
    submitting: false,
    inFlightPromise: null
  };
  const els = {};

  document.addEventListener('DOMContentLoaded', function () {
    els.form = C.$('#device-form');
    els.input = C.$('#new-device-id');
    els.inputError = C.$('#new-device-id-error');
    els.cowSelect = C.$('#new-device-cow');
    els.submit = C.$('#device-submit');
    els.spinner = els.submit ? els.submit.querySelector('.btn-spinner') : null;
    els.count = C.$('#devices-count');
    els.error = C.$('#devices-error');
    els.errorText = C.$('#devices-error-text');
    els.list = C.$('#devices-list');

    els.input.addEventListener('input', clearInputError);
    els.form.addEventListener('submit', onRegister);
    els.list.addEventListener('change', onListChange);
    els.list.addEventListener('click', onListClick);

    loadCows().then(refreshDevices);
    window.setInterval(function () {
      if (document.hidden) return;
      refreshDevices();
    }, REFRESH_MS);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) refreshDevices(); });
  });

  // ---------- data loading ----------
  async function loadCows() {
    try {
      const data = await C.api('/api/cows');
      state.cows = data.cows || [];
    } catch (err) {
      state.cows = state.cows || [];
    }
    fillCowSelect(els.cowSelect, null);
    return state.cows;
  }

  function cowOptionsHtml(selectedId) {
    return '<option value="">Unassigned</option>' + state.cows.map(function (c) {
      const selected = selectedId !== null && selectedId !== undefined && String(c.id) === String(selectedId) ? ' selected' : '';
      return '<option value="' + c.id + '"' + selected + '>' +
        C.esc(c.tag_number + ' · ' + c.name + ' (' + c.pen + ')') + '</option>';
    }).join('');
  }

  function fillCowSelect(select, selectedId) {
    if (!select) return;
    select.innerHTML = cowOptionsHtml(selectedId);
    if (selectedId !== null && selectedId !== undefined) select.value = String(selectedId);
    else select.value = '';
  }

  async function refreshDevices() {
    // If a poll is already running, wait for it and then fetch fresh data so
    // callers that just changed something (register/assign/remove) see the result.
    if (state.inFlightPromise) {
      try { await state.inFlightPromise; } catch (err) { /* reported by that call */ }
    }
    state.inFlightPromise = doRefreshDevices();
    try {
      return await state.inFlightPromise;
    } finally {
      state.inFlightPromise = null;
    }
  }

  async function doRefreshDevices() {
    let data;
    try {
      data = await C.api('/api/devices');
    } catch (err) {
      els.errorText.textContent = (err.message || 'Could not load devices.') + ' Retrying…';
      els.error.hidden = false;
      C.setLive('error', 'Reconnecting…');
      if (!state.loaded) {
        els.count.textContent = '';
        els.list.innerHTML = C.emptyHtml('Devices unavailable', 'The server did not answer. Is python app.py still running?', 'i-alert');
      }
      return;
    }
    els.error.hidden = true;
    state.loaded = true;
    C.setLive('live', 'Live · ' + C.fmtTime(data.server_time || new Date().toISOString()));
    applyDevices(data.devices || [], data.offline_after_seconds);
  }

  function applyDevices(devices, offlineAfterSeconds) {
    const timeoutMs = (offlineAfterSeconds || 120) * 1000;
    // Edge transitions: toast when a collar comes online.
    devices.forEach(function (d) {
      const was = state.prevOnline[d.id];
      if (was === false && d.online) C.showToast(d.device_id + ' is online — data is flowing.', 'success');
      state.prevOnline[d.id] = d.online;
    });

    const online = devices.filter(function (d) { return d.online; }).length;
    els.count.textContent = devices.length
      ? online + ' online · ' + devices.length + ' total'
      : 'No devices yet';

    state.devices = devices;
    const signature = devices.map(function (d) {
      return [d.id, d.device_id, d.cow_id, d.api_key].join(':');
    }).join('|');

    if (signature !== state.devicesSignature) {
      state.devicesSignature = signature;
      renderList(devices);
    }
    C.$all('.device-card', els.list).forEach(function (card) {
      const device = devices.find(function (d) { return String(d.id) === card.dataset.pk; });
      if (device) applyDynamic(card, device, timeoutMs);
    });
  }

  // ---------- rendering ----------
  function renderList(devices) {
    if (!devices.length) {
      els.list.innerHTML = C.emptyHtml(
        'No devices registered yet',
        'Register your first ESP32 collar with the form — an API key is generated for you.',
        'i-chip');
      return;
    }
    els.list.innerHTML = devices.map(cardHtml).join('');
  }

  function cardHtml(d) {
    return '<article class="device-card is-offline" data-pk="' + d.id + '">' +
      '<div class="device-head">' +
        '<div class="device-title">' +
          '<span class="device-id">' + C.esc(d.device_id) + '</span>' +
          '<span class="pill-offline js-pill"><span class="pill-dot" aria-hidden="true"></span>Offline</span>' +
        '</div>' +
        '<span class="device-sub js-last-seen">Last seen —</span>' +
      '</div>' +
      '<div class="device-grid">' +
        '<label class="device-field">' +
          '<span>Assigned cow</span>' +
          '<select class="js-assign" aria-label="Assign ' + C.esc(d.device_id) + ' to a cow">' +
            cowOptionsHtml(d.cow_id) +
          '</select>' +
        '</label>' +
        '<div class="device-field">' +
          '<span>Battery</span>' +
          '<span class="battery js-battery">—</span>' +
        '</div>' +
      '</div>' +
      '<div class="key-box">' +
        '<code>' + C.esc(d.api_key) + '</code>' +
        '<button class="btn btn-ghost btn-sm js-copy" type="button" data-pk="' + d.id + '">' +
          '<svg class="icon" aria-hidden="true"><use href="#i-copy"></use></svg>Copy</button>' +
        '<button class="btn btn-ghost btn-sm js-regen" type="button" data-pk="' + d.id + '">New key</button>' +
      '</div>' +
      '<div class="device-actions">' +
        '<button class="btn btn-danger btn-sm js-remove" type="button" data-pk="' + d.id + '">' +
          '<svg class="icon" aria-hidden="true"><use href="#i-trash"></use></svg>Remove device</button>' +
        '<span class="muted small">Registered ' + C.esc(C.fmtDate(d.created_at)) + '</span>' +
      '</div>' +
    '</article>';
  }

  function batteryHtml(pct) {
    if (!C.isNum(pct)) return '<span class="muted">Not reported</span>';
    const value = Math.max(0, Math.min(100, Number(pct)));
    const cls = value < 20 ? ' low' : (value < 50 ? ' mid' : '');
    return '<span class="battery-bar" aria-hidden="true"><span class="battery-fill' + cls + '" style="width:' + value + '%"></span></span>' +
      '<span>' + C.fmtInt(value) + '%</span>';
  }

  function applyDynamic(card, d, timeoutMs) {
    card.classList.toggle('is-online', !!d.online);
    card.classList.toggle('is-offline', !d.online);
    const pill = card.querySelector('.js-pill');
    if (pill) {
      pill.className = (d.online ? 'pill-online' : 'pill-offline') + ' js-pill';
      pill.innerHTML = '<span class="pill-dot" aria-hidden="true"></span>' + (d.online ? 'Online' : 'Offline');
    }
    const seen = card.querySelector('.js-last-seen');
    if (seen) {
      if (!d.last_seen) {
        seen.textContent = 'Never sent data';
        seen.title = 'No packet received from this device yet';
      } else {
        const ageMs = Date.now() - new Date(d.last_seen).getTime();
        const stale = ageMs > timeoutMs;
        seen.textContent = 'Last seen ' + C.timeAgo(d.last_seen) + (stale ? ' (' + C.fmtDateTime(d.last_seen) + ')' : '');
        seen.title = C.fmtDateTime(d.last_seen);
      }
    }
    const battery = card.querySelector('.js-battery');
    if (battery) battery.innerHTML = batteryHtml(d.battery_pct);
  }

  // ---------- register form ----------
  function clearInputError() {
    els.inputError.hidden = true;
    els.inputError.textContent = '';
    els.input.removeAttribute('aria-invalid');
  }

  function showInputError(message) {
    els.inputError.textContent = message;
    els.inputError.hidden = false;
    els.input.setAttribute('aria-invalid', 'true');
    els.input.focus();
  }

  function setSubmitting(busy) {
    state.submitting = busy;
    els.submit.disabled = busy;
    if (els.spinner) els.spinner.hidden = !busy;
    els.submit.setAttribute('aria-busy', busy ? 'true' : 'false');
  }

  async function onRegister(event) {
    event.preventDefault();
    if (state.submitting) return;
    const deviceId = els.input.value.trim().toUpperCase();
    if (!deviceId) { showInputError('Enter a device ID, for example COW-001.'); return; }
    if (!DEVICE_ID_RE.test(deviceId)) {
      showInputError('Use 3–32 characters: letters, digits, “-” or “_” (for example COW-001).');
      return;
    }
    clearInputError();
    const cowRaw = els.cowSelect.value;
    const payload = { device_id: deviceId, cow_id: cowRaw ? Number(cowRaw) : null };
    setSubmitting(true);
    try {
      const data = await C.api('/api/devices', { method: 'POST', body: payload });
      const device = data.device;
      C.showToast('Device ' + device.device_id + ' registered — API key generated below.', 'success');
      els.form.reset();
      els.input.value = '';
      fillCowSelect(els.cowSelect, null);
      await refreshDevices();
      const first = els.list.querySelector('.device-card .js-copy');
      if (first) first.focus();
    } catch (err) {
      const details = err.data && err.data.details;
      if (err.status === 409) {
        showInputError('Device “' + deviceId + '” already exists. Use a different ID or assign the existing one below.');
      } else if (details && details.device_id) {
        showInputError(details.device_id);
      } else if (details && details.cow_id) {
        C.showToast(details.cow_id + '. Pick another cow.', 'error');
      } else {
        C.showToast(err.message || 'Could not register the device.', 'error');
      }
    } finally {
      setSubmitting(false);
    }
  }

  // ---------- per-device actions ----------
  function findDevice(pk) {
    return state.devices.find(function (d) { return String(d.id) === String(pk); });
  }

  async function onListChange(event) {
    const select = event.target.closest('.js-assign');
    if (!select) return;
    const card = select.closest('.device-card');
    const device = findDevice(card.dataset.pk);
    if (!device) return;
    const value = select.value;
    select.disabled = true;
    try {
      const data = await C.api('/api/devices/' + device.id + '/assign', {
        method: 'POST',
        body: { cow_id: value ? Number(value) : null }
      });
      const updated = data.device;
      if (updated && updated.cow_id) {
        const cow = state.cows.find(function (c) { return Number(c.id) === Number(updated.cow_id); });
        C.showToast(updated.device_id + ' assigned to ' + (cow ? cow.tag_number + ' · ' + cow.name : 'cow #' + updated.cow_id) + '.', 'success');
      } else {
        C.showToast(device.device_id + ' is now unassigned.', 'info');
      }
    } catch (err) {
      C.showToast(err.message || 'Could not update the assignment.', 'error');
    } finally {
      select.disabled = false;
      await refreshDevices();
    }
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    // Fallback for plain http:// on a LAN address (not a secure context).
    return new Promise(function (resolve, reject) {
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      try {
        const ok = document.execCommand('copy');
        area.remove();
        if (ok) resolve(); else reject(new Error('Copy failed'));
      } catch (err) {
        area.remove();
        reject(err);
      }
    });
  }

  async function onListClick(event) {
    const copyBtn = event.target.closest('.js-copy');
    const regenBtn = event.target.closest('.js-regen');
    const removeBtn = event.target.closest('.js-remove');
    if (!copyBtn && !regenBtn && !removeBtn) return;

    if (copyBtn) {
      const device = findDevice(copyBtn.dataset.pk);
      if (!device) return;
      try {
        await copyText(device.api_key);
        C.showToast('API key copied to the clipboard.', 'success');
      } catch (err) {
        C.showToast('Could not copy automatically — select the key text and copy it manually.', 'error');
      }
      return;
    }

    if (regenBtn) {
      const device = findDevice(regenBtn.dataset.pk);
      if (!device) return;
      const ok = window.confirm('Generate a new API key for ' + device.device_id + '?\n\nThe old key stops working immediately, so the collar must be updated with the new key before it can send data again.');
      if (!ok) return;
      regenBtn.disabled = true;
      try {
        await C.api('/api/devices/' + device.id + '/regenerate_key', { method: 'POST' });
        C.showToast('New API key generated for ' + device.device_id + '.', 'success');
      } catch (err) {
        C.showToast(err.message || 'Could not regenerate the key.', 'error');
      } finally {
        await refreshDevices();
      }
      return;
    }

    if (removeBtn) {
      const device = findDevice(removeBtn.dataset.pk);
      if (!device) return;
      const ok = window.confirm('Remove device ' + device.device_id + '?\n\nIts readings and alerts are kept, and the cow becomes unassigned. Packets from this device will be rejected until it is registered again.');
      if (!ok) return;
      removeBtn.disabled = true;
      try {
        await C.api('/api/devices/' + device.id, { method: 'DELETE' });
        C.showToast('Device ' + device.device_id + ' removed.', 'success');
        delete state.prevOnline[device.id];
      } catch (err) {
        C.showToast(err.message || 'Could not remove the device.', 'error');
      } finally {
        await refreshDevices();
      }
    }
  }
})();
