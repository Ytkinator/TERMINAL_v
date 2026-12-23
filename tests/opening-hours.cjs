// The page, its API and assets are served entirely from test fixtures.
const {chromium} = require('@playwright/test');
const assert = require('node:assert/strict');
const path = require('node:path');
const root = path.join(__dirname, '..');
const base = 'http://localhost:19998';
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:1080,height:1920}, hasTouch:true});
    page.setDefaultTimeout(6000);
    const windows = [{start:'09:00',end:'16:30'}, {start:'17:00',end:'23:00'}];
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== base) return route.abort();
      if (url.pathname === '/api/opening-hours') {
        assert.equal(route.request().method(), 'POST');
        assert.equal(route.request().postData(), '{}');
        return route.fulfill({json:{data:{today:'d',days:{d:{resort:windows,school:windows,rent:[]}}}}});
      }
      if (url.pathname === '/api/categories') return route.fulfill({json:require('./vg_catalog.json')});
      if (url.pathname.startsWith('/api/')) return route.fulfill({json:{}});
      return route.fulfill({path:path.join(root, url.pathname === '/' ? 'index.html' : url.pathname)}).catch(()=>route.abort());
    });
    await page.goto(base);
    await page.locator('#screen-splash').tap();
    await page.locator('#opening-toggle').tap();
    const text = await page.innerText('#opening-dialog');
    assert.match(text, /09:00–16:30, 17:00–23:00/);
    assert.match(text, /Закрыто/);
    await page.locator('#opening-dialog button').tap();
    const actual = await page.evaluate(hours => {
      loadedInstructorCatalog = {school_hours: hours};
      return [inSchoolWindow('16:00','17:00'), inSchoolWindow('15:30','16:30'),
        inSchoolWindow('17:00','23:00'), getPreferredInstructorEndTime('16:30',['16:30','17:00','17:30'])];
    }, windows);
    assert.deepEqual(actual, [false,true,true,'']);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
