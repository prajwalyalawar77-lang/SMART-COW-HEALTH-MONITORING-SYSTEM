/* Add-cow form: client-side validation mirroring the server, then POST /api/cows
   and redirect to the new cow's detail page. */
(function () {
  'use strict';

  const C = window.CowApp;
  const FIELDS = ['tag_number', 'name', 'breed', 'pen', 'age_years', 'weight_kg'];
  const TAG_RE = /^[A-Z0-9][A-Z0-9 _-]*$/;

  const els = {};
  let submitting = false;

  document.addEventListener('DOMContentLoaded', function () {
    els.form = C.$('#add-cow-form');
    els.submit = C.$('#submit-btn');
    els.spinner = els.submit.querySelector('.btn-spinner');
    els.submitLabel = C.$('#submit-label');
    els.formError = C.$('#form-error');
    els.formErrorText = C.$('#form-error-text');

    FIELDS.forEach(function (name) {
      const input = document.getElementById(name);
      input.addEventListener('input', function () {
        clearFieldError(name);
        // Once the user edits, surface the server's overall message only if fields remain invalid.
      });
    });
    els.form.addEventListener('submit', onSubmit);
  });

  function clearFieldError(name) {
    const error = document.getElementById('err-' + name);
    const input = document.getElementById(name);
    if (error) { error.hidden = true; error.textContent = ''; }
    if (input) input.removeAttribute('aria-invalid');
  }

  function setFieldError(name, message) {
    const error = document.getElementById('err-' + name);
    const input = document.getElementById(name);
    if (error) { error.textContent = message; error.hidden = false; }
    if (input) input.setAttribute('aria-invalid', 'true');
  }

  function showBanner(message) {
    els.formErrorText.textContent = message;
    els.formError.hidden = false;
  }

  function hideBanner() {
    els.formError.hidden = true;
  }

  function cleanText(value) { return String(value === null || value === undefined ? '' : value).trim().replace(/\s+/g, ' '); }

  /** Returns {values, errors}. */
  function collect() {
    const values = {};
    const errors = {};

    const tag = cleanText(document.getElementById('tag_number').value).toUpperCase();
    if (!tag) errors.tag_number = 'Tag number is required';
    else if (tag.length < 2 || tag.length > 20) errors.tag_number = 'Tag number must be 2–20 characters';
    else if (!TAG_RE.test(tag)) errors.tag_number = "Use letters, digits, spaces, '-' and '_' only (start with a letter or digit)";
    else values.tag_number = tag;

    const name = cleanText(document.getElementById('name').value);
    if (!name) errors.name = 'Name is required';
    else if (name.length > 40) errors.name = 'Name must be 40 characters or fewer';
    else values.name = name;

    const breed = cleanText(document.getElementById('breed').value);
    if (!breed) errors.breed = 'Breed is required';
    else if (breed.length < 2 || breed.length > 40) errors.breed = 'Breed must be 2–40 characters';
    else values.breed = breed;

    const pen = cleanText(document.getElementById('pen').value);
    if (!pen) errors.pen = 'Pen is required';
    else if (pen.length > 24) errors.pen = 'Pen must be 24 characters or fewer';
    else values.pen = pen;

    const ageRaw = document.getElementById('age_years').value.trim();
    const age = Number(ageRaw);
    if (ageRaw === '') errors.age_years = 'Age is required';
    else if (!Number.isFinite(age)) errors.age_years = 'Age must be a number';
    else if (age < 0.1 || age > 25) errors.age_years = 'Age must be between 0.1 and 25 years';
    else values.age_years = Math.round(age * 10) / 10;

    const weightRaw = document.getElementById('weight_kg').value.trim();
    const weight = Number(weightRaw);
    if (weightRaw === '') errors.weight_kg = 'Weight is required';
    else if (!Number.isFinite(weight)) errors.weight_kg = 'Weight must be a number';
    else if (weight < 25 || weight > 1500) errors.weight_kg = 'Weight must be between 25 and 1500 kg';
    else values.weight_kg = Math.round(weight * 10) / 10;

    return { values: values, errors: errors };
  }

  function showErrors(errors) {
    let first = null;
    FIELDS.forEach(function (name) {
      clearFieldError(name);
      if (errors[name]) {
        setFieldError(name, errors[name]);
        if (!first) first = name;
      }
    });
    if (first) {
      const input = document.getElementById(first);
      input.focus();
      if (input.scrollIntoView) input.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
    return Boolean(first);
  }

  function setSubmitting(busy) {
    submitting = busy;
    els.submit.disabled = busy;
    els.spinner.hidden = !busy;
    els.submitLabel.textContent = busy ? 'Adding cow…' : 'Add cow';
    els.submit.setAttribute('aria-busy', busy ? 'true' : 'false');
  }

  async function onSubmit(event) {
    event.preventDefault();
    if (submitting) return;
    const result = collect();
    if (showErrors(result.errors)) {
      showBanner('Please fix the highlighted fields.');
      return;
    }
    hideBanner();
    setSubmitting(true);
    try {
      const data = await C.api('/api/cows', { method: 'POST', body: result.values });
      C.showToast(data.cow.name + ' (' + data.cow.tag_number + ') added to the herd.', 'success');
      window.location.href = '/cows/' + data.cow.id;
    } catch (err) {
      const details = err.data && err.data.details;
      if (details && typeof details === 'object' && showErrors(details)) {
        showBanner(err.message || 'Please fix the highlighted fields.');
      } else if (err.status === 409) {
        setFieldError('tag_number', 'This tag number is already registered');
        document.getElementById('tag_number').focus();
        showBanner('Tag number already exists — choose a different one.');
      } else {
        showBanner(err.message || 'Could not add the cow. Is python app.py still running?');
      }
      setSubmitting(false);
    }
  }
})();
