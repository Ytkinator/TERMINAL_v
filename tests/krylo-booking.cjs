'use strict';

const {chromium} = require('playwright');
const assert = require('node:assert/strict');

(async () => {
  const b = await chromium.launch();
  try {
    const origin = 'http://127.0.0.1:' + process.argv[2];
    const page = await b.newPage({viewport: {width:1920,height:1080}, hasTouch:true});
    page.setDefaultTimeout(4500);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => {
      if (!r.url().startsWith(origin + '/') || (r.postData() || '').includes('ABO-')) errors.push('unsafe request');
    });
    const tap = selector => page.locator(selector).first().tap();
    const text = label => page.getByRole('button', {name:label, exact:true}).tap();
    await page.goto(origin + '/');
    const invalid = await page.request.post(origin + '/lessons/confirm',
      {headers: {Origin:'https://example.test'}, data:{ticket:'fake'}});
    assert.equal(invalid.status(),403);
    for (const kind of ['individual','group']) {
      if (kind === 'individual') {
        await tap('#portraits button');
        await tap('#book-profile');
        await tap('.book-trainers button');
        await text('Ребёнок');
        await text('2');
        await text('10:00');
        assert.equal(await page.getByRole('button', {name:'11:30', exact:true}).count(),1);
        await tap('#book-footer button');
      } else {
        await tap('[data-kind=group]');
        await page.waitForSelector('.book-groups');
        assert.equal(await page.locator('.book-groups button:disabled').count(),1);
        await tap('.book-groups button:enabled');
      }
      await tap('#book-footer .primary');
      await tap('.pay-options button:first-child');
      await page.waitForSelector('#booking canvas');
      await tap('#book-back');
      await tap('#book-footer .primary');
      await page.waitForSelector('.pay-options');
      if (kind === 'group' && process.env.KRYLO_BOOKING_PREVIEW) {
        await page.screenshot({path:process.env.KRYLO_BOOKING_PREVIEW});
      }
      await tap('.pay-options button:last-child');
      await text('Записаться и списать');
      await page.waitForSelector('#book-title:text("Вы записаны")');
      await text('Готово');
      assert(!await page.locator('#booking').isVisible());
    }
    await tap('[data-kind=individual]');
    await tap('.book-trainers button');
    await text('10:00');
    await tap('#book-footer button');
    await tap('#book-footer .primary');
    await tap('.pay-options button:last-child');
    await page.waitForSelector('#book-title:text("Код считан")');
    await tap('#book-home');
    assert(!await page.locator('#booking').isVisible());
    assert.deepEqual(errors, []);
  } finally { await b.close(); }
})().catch(err=>{console.error(err); process.exitCode = 1;});
