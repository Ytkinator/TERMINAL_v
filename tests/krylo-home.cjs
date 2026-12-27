'use strict';

const { chromium } = require('playwright');
const assert = require('node:assert/strict');

const origin = 'http://127.0.0.1:19997';
const names = ['Индивидуальные занятия', 'Группы', 'Абонементы', 'Сертификаты'];
const people = Array.from({ length: 12 }, (_, i) => ({
  name: 'Инструктор Номер' + (i + 1),
  sports: i ? ['Сноуборд'] : ['Горные лыжи', 'Сноуборд'],
  description: i ? '<img src="https://invalid.test/">Текст' : 'Учимся кататься на лыжах.\n'.repeat(50),
  senior: i === 0, kids: i === 0,
}));

async function swipe(page, selector, dx, dy) {
  const session = await page.context().newCDPSession(page);
  const r = await page.locator(selector).boundingBox();
  const x = r.x + r.width * .7;
  const y = r.y + r.height * .7;
  const touch = (type, touchPoints) => session.send('Input.dispatchTouchEvent', {type, touchPoints});
  await touch('touchStart', [{x, y}]);
  for (let i = 1; i <= 8; i++) {
    await touch('touchMove', [{x: x + dx * i / 8, y: y + dy * i / 8}]);
  }
  await touch('touchEnd', []);
  await session.detach();
}

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ hasTouch: true });
    const unexpected = [];
    page.on('pageerror', err => unexpected.push(err.message));
    page.on('request', req => {
      if (!req.url().startsWith(origin + '/') || req.method() !== 'GET') unexpected.push(req.url());
    });
    let directory = people;
    await page.route('**/team.json', route => route.fulfill({ json: directory }));
    await page.route('**/team/*.jpg', route => route.fulfill({
      path: require.resolve('../krylo/web/groups.jpg'), contentType: 'image/jpeg',
    }));
    await page.clock.install();
    await page.goto(origin + '/');
    await page.waitForSelector('#team');
    await page.evaluate(() => Promise.all([document.fonts.ready, ...[...document.images].map(img => img.decode())]));
    const cards = page.locator('nav button');
    const strip = page.locator('#portraits');
    const portraits = strip.locator('button');
    const profile = page.locator('#profile');
    const service = page.locator('#service');
    const position = () => strip.evaluate(el => el.scrollLeft);
    const back = () => page.getByRole('button', {name:'На главную'}).tap();
    assert.deepEqual(await cards.allTextContents(), names);
    assert.equal(await portraits.count(), people.length);
    await page.locator('#rotate').tap();
    await page.clock.fastForward(7000);
    assert.equal(await position(), 0, 'paused');
    for (const [width, height] of [[1920,1080], [1536,864], [1280,720], [1024,768], [720,1280], [390,844]]) {
      await page.setViewportSize({ width, height });
      const fit = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
        document.documentElement.scrollHeight <= innerHeight &&
        [...document.querySelectorAll('nav button, #portraits button, .controls button')].every(el => {
          const r = el.getBoundingClientRect();
          return r.top >= 0 && r.bottom <= innerHeight && r.height >= 44 &&
            el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1;
        }));
      assert(fit, 'geometry ' + width + 'x' + height);
      if (width === 1920 && process.env.KRYLO_PREVIEW) {
        await page.screenshot({path: process.env.KRYLO_PREVIEW});
      }
      for (const [i, name] of names.entries()) {
        if (i < 2) continue; // Covered by the booking flow with the isolated widget.
        await cards.nth(i).tap();
        assert.equal(await service.getByRole('heading').textContent(), name);
        await back();
        assert(!await service.isVisible());
      }
      await portraits.first().tap();
      assert.equal(await profile.locator('h1').textContent(), people[0].name);
      assert.equal(await profile.locator('#photo img').getAttribute('src'), '/team/0.jpg');
      assert.deepEqual(await profile.locator('#disciplines span').allTextContents(), [...people[0].sports, 'Детские секции']);
      assert(await profile.evaluate(el => el.scrollHeight <= el.clientHeight + 1 && el.scrollWidth <= el.clientWidth + 1));
      await back();
    }
    await page.setViewportSize({width:1920,height:1080});
    await cards.last().tap();
    await page.clock.fastForward(12500);
    assert(!await service.isVisible());
    await page.locator('#rotate').tap();
    await page.clock.fastForward(6000);
    await page.waitForFunction(() => document.getElementById('portraits').scrollLeft > 10);
    await page.locator('#rotate').tap();
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.locator('#team .next').tap();
    assert(await position() >= await strip.evaluate(el => el.clientWidth - 1));
    await page.locator('#team .next').tap();
    await page.locator('#team .next').tap();
    assert.equal(await position(), 0, 'wrap to start');
    await page.locator('#team .prev').tap();
    assert(await strip.evaluate(el => Math.abs(el.scrollLeft + el.clientWidth - el.scrollWidth) < 1));
    await page.locator('#team .next').tap();
    await swipe(page, '#portraits', -360, 0);
    await page.waitForFunction(() => document.getElementById('portraits').scrollLeft > 50);
    assert(!await profile.isVisible(), 'swiping does not select a portrait');
    await portraits.first().tap();
    await swipe(page, '#bio', 0, -180);
    await page.waitForFunction(() => document.getElementById('bio').scrollTop > 10);
    await profile.locator('.next').tap();
    assert.equal(await profile.locator('#bio').textContent(), people[1].description);
    assert.equal(await profile.locator('#bio img').count(), 0);
    assert.equal(await profile.locator('#role').textContent(), 'Инструктор');
    await profile.locator('.prev').tap();
    await profile.locator('.prev').tap();
    assert.equal(await profile.locator('h1').textContent(), people.at(-1).name);
    await page.keyboard.press('Escape');
    assert(!await profile.isVisible());
    await page.locator('#rotate').tap();
    await portraits.nth(1).tap();
    const before = await position();
    await page.clock.fastForward(40000);
    assert(await profile.isVisible());
    assert.equal(await position(), before, 'rotation stops when a profile is open');
    await profile.locator('.next').tap();
    await page.clock.fastForward(8000);
    assert(await profile.isVisible(), 'interaction restarts idle timeout');
    await page.clock.fastForward(46000);
    assert(!await profile.isVisible());
    assert.equal(page.url(), origin + '/');
    directory = [];
    await page.reload();
    await page.waitForLoadState('networkidle');
    assert(!await page.locator('#team').isVisible());
    await cards.last().tap();
    await back();
    assert.deepEqual(unexpected, []);
    for (const path of ['/server.py', '/.env', '/web/', '/api/version', '/%2e%2e/.env', '/?cmd=test',
                        '/team/profiles.json', '/team/0.jpg?x', '/team/999.jpg', '/build_team.py']) {
      assert.equal((await page.request.get(origin + path)).status(), 404);
    }
    assert.equal((await page.request.post(origin + '/')).status(), 404);
    assert.equal((await page.request.post(origin + '/lessons/arm', {data:{}})).status(), 403);
    assert.equal((await page.request.get(origin + '/', {headers: {Host:'other.invalid'}})).status(), 403);
    console.log('Krylo home OK: six viewports, four actions, tap, swipe, rotation, profiles, timers, fallback and local-only resources');
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
