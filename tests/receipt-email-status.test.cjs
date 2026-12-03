const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'app.js'), 'utf8');
const handler = source.slice(source.indexOf('var receiptEmailSending = false;'), source.indexOf('function goToMainFromSuccess()'));

function browser() {
  const alerts = [];
  const requests = [];
  const email = { value: 'customer@example.test' };
  const send = { disabled: false, textContent: 'SEND' };
  const back = { disabled: false };
  const form = { querySelectorAll: () => [send, back] };
  let navigations = 0;
  const context = vm.createContext({
    document: { getElementById: (id) => ({ 'receipt-email-input': email, 'receipt-send-button': send, 'success-receipt-email': form })[id] },
    LOCAL_SERVER: 'http://127.0.0.1:0', lastPaymentCode: 'synthetic-payment',
    t: (key, values) => key + (values ? ':' + values.email : ''),
    showAlert: (text) => alerts.push(text),
    goToMainFromSuccess: () => { navigations += 1; },
    XMLHttpRequest: class {
      constructor() { requests.push(this); }
      open(method, url) { this.method = method; this.url = url; }
      setRequestHeader() {}
      send(body) { this.body = JSON.parse(body); }
    },
  });
  vm.runInContext(handler, context);
  return { context, alerts, requests, email, send, back, navigations: () => navigations };
}

test('sending waits for confirmation and ignores duplicate taps', () => {
  const state = browser();
  state.context.receiptSendEmail();
  state.context.receiptSendEmail();
  assert.equal(state.requests.length, 1);
  assert.equal(state.alerts.length, 0);
  assert.equal(state.navigations(), 0);
  assert.equal(state.send.disabled, true);
  assert.equal(state.back.disabled, true);
  assert.deepEqual(state.requests[0].body, { terminal_payment_code: 'synthetic-payment', payers_email: 'customer@example.test' });
});

for (const [name, response, expected] of [
  ['sent', { status: 'ok', delivery_status: 'sent' }, 'alerts.receipt_sent'],
  ['legacy sent', { status: 'ok' }, 'alerts.receipt_sent'],
  ['pending direct OFD link', { status: 'ok', delivery_status: 'pending' }, 'alerts.receipt_pending'],
]) {
  test(name + ' response acknowledges the actual delivery state', () => {
    const state = browser();
    state.context.receiptSendEmail();
    const request = state.requests[0];
    request.status = 200;
    request.responseText = JSON.stringify(response);
    request.onload();
    assert.deepEqual(state.alerts, [expected + ':customer@example.test']);
    assert.equal(state.navigations(), 1);
    assert.equal(state.send.disabled, false);
    assert.equal(state.back.disabled, false);
    request.onerror();
    assert.equal(state.alerts.length, 1);
  });
}

for (const name of ['HTTP failure', 'server failure', 'malformed response', 'unknown delivery status', 'network', 'timeout', 'abort']) {
  test(name + ' keeps email available for retry without claiming success', () => {
    const state = browser();
    state.context.receiptSendEmail();
    const request = state.requests[0];
    request.status = name === 'HTTP failure' ? 502 : 200;
    request.responseText = name === 'malformed response' ? '{broken' : JSON.stringify(name === 'server failure'
      ? { status: 'error' } : { status: 'ok', delivery_status: name === 'unknown delivery status' ? 'failed' : 'sent' });
    if (name === 'network') request.onerror();
    else if (name === 'timeout') request.ontimeout();
    else if (name === 'abort') request.onabort();
    else request.onload();
    assert.deepEqual(state.alerts, ['alerts.receipt_send_failed']);
    assert.equal(state.navigations(), 0);
    assert.equal(state.email.value, 'customer@example.test');
    assert.equal(state.send.disabled, false);
    assert.equal(state.back.disabled, false);
    state.context.receiptSendEmail();
    assert.equal(state.requests.length, 2);
  });
}

test('invalid email and missing payment never send a request', () => {
  const invalid = browser();
  invalid.email.value = 'invalid';
  invalid.context.receiptSendEmail();
  assert.equal(invalid.requests.length, 0);
  assert.deepEqual(invalid.alerts, ['alerts.invalid_email']);
  const missing = browser();
  missing.context.lastPaymentCode = '';
  missing.context.receiptSendEmail();
  assert.equal(missing.requests.length, 0);
  assert.deepEqual(missing.alerts, ['alerts.receipt_send_failed']);
});

test('all kiosk languages describe pending and failed delivery', () => {
  for (const language of ['ru', 'en', 'ar', 'zh']) {
    const translations = JSON.parse(fs.readFileSync(path.join(root, 'lang', language + '.json'), 'utf8'));
    assert.ok(translations.success.sending);
    assert.ok(translations.alerts.receipt_pending.includes('{email}'));
    assert.ok(translations.alerts.receipt_send_failed);
  }
  assert.ok(fs.readFileSync(path.join(root, 'index.html'), 'utf8').includes('id="receipt-send-button"'));
});
