// Run with the isolated vg_kiosk.py (no --live). No requests to the actual payment bridge.
const { chromium } = require('@playwright/test');
const assert = require('node:assert/strict');

(async () => {
  const browser = await chromium.launch({headless: true});
  const base = 'http://localhost:19999';
  try {
    for (const outcome of ['approved', 'declined', 'disconnected']) {
      const page = await browser.newPage({viewport: {width: 1080, height: 1920}, hasTouch: true});
      const errors = [], payments = [], orders = [], prints = [];
      page.setDefaultTimeout(7500);
      page.on('pageerror', e => errors.push(e.message));
      await page.route('**/*', async route => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin !== base) {
          errors.push('Unexpected request: ' + url.origin);
          return route.abort();
        }
        if (url.pathname === '/api/pay') {
          payments.push(request.postDataJSON().amount);
          if (outcome === 'disconnected') return route.abort();
          if (outcome === 'declined') return route.fulfill({ json: { success: false, message: 'НЕ ОДОБРЕНО' } });
        }
        if (url.pathname === '/api/tickets/create') orders.push(request.postDataJSON().transaction.sum);
        if (url.pathname === '/print') prints.push(request.postDataJSON().pdf.startsWith('data:application/pdf;base64,'));
        return route.continue();
      });
      await page.goto(base);
      await page.locator('body[data-rehearsal] #screen-splash.active').tap();
      await page.locator('#terminal-custom-catalog-grid button').tap();
      await page.locator('#screen-catalog-tickets .tkt-counter-btn--plus').tap();
      await page.locator('#screen-catalog-tickets .tkt-pay-btn').evaluate(btn => { btn.click(); btn.click(); });
      if (outcome === 'disconnected') {
        await page.locator('#screen-registration-error.active').waitFor();
        assert.match(await page.locator('#terminal-registration-error-code').innerText(), /^VG-/);
      } else if (outcome === 'declined') {
        await page.getByText('НЕ ОДОБРЕНО').waitFor();
        await page.locator('#screen-catalog-tickets.active').waitFor();
      } else {
        await page.locator('#screen-success.active').waitFor();
      }
      assert.deepEqual(errors, []);
      assert.deepEqual(payments, [10000]);
      assert.deepEqual(orders, outcome === 'approved' ? ['100'] : []);
      assert.deepEqual(prints, outcome === 'approved' ? [true] : []);
      console.log(outcome, {payments, orders, prints});
      await page.close();
    }
  } finally {
    await browser.close();
  }
})().catch(err => {console.error(err); process.exitCode = 1;});
