// Test checkout from the touch menu. No traffic can leave the browser.
const {chromium} = require('@playwright/test');
const assert = require('node:assert/strict');
const path = require('node:path');
const base = 'http://localhost:19998';
const mobile = 'https://vg-admin.eskimos.ski/api/v1/terminal-checkout';
const url = mobile+'#127.'+'a'.repeat(64);
const date='2026-12-15';
const out = process.env.QA_DIR;
const capture = async (target,file)=>{ if(out) await target.screenshot({path:path.join(out,file+'.png')}); };
(async()=>{
  const browser=await chromium.launch();
  try {
    const page=await browser.newPage({viewport:{width:1080,height:1920},hasTouch:true});
    const errors=[], starts=[],cancels=[];
    let provider='tinkoff', mode='qr', state, order, remaining=179;
    let change=false, renew=false, walletError=null, card='000AB123';
    const entry=data=>({data,stale:false,updated:Date.parse(date+'T12:00Z')/1000});
    const tariff = {id:'26',name:'Дневной (10:00 - 16:00)',price:1200,day_type:'weekday',age:'adult'};
    const catalog_config={buttons:[{type:'skipass_topups',title:'Скипасс',
      sections:[{title:'Будни',groups:[{title:'Для взрослых',items:[tariff]}]}]}]};
    const sections=['Взрослый','Детский'].map((title,i)=>({title,groups:[{items:[{
      title:'В одну сторону',id:String(i+1),tariff_id:i+1,price:i?600:800,requires_visit_date:!i,validity_days:i?7:0
    }]}]}));
    catalog_config.buttons.push({type:'tickets',sections});
    page.on('pageerror', e=>errors.push(e.message));
    page.setDefaultTimeout(7000);
    await page.route('**/*',async route=>{
      const req=route.request(), uri=new URL(req.url()), file=uri.pathname;
      if(uri.origin!==base){errors.push('external');return route.abort()}
      if(req.method()==='GET'&&!file.startsWith('/api/')) return route.fulfill({path:path.join(__dirname,'..',file==='/'?'vg-home.html':file)});
      if(file==='/api/vg/weather')return route.fulfill({json:{degrees:-3,condition:'cloudy'}});
      if(file==='/api/vg/snapshot')return route.fulfill({json:{
        rates:entry(require('../vg-rates.json')),limits:entry({enabled:true,bounds:[500,1500,100],presets:[500,1000,1500]}),
        rent:entry({enabled:true,dates:[date],minutes:[60,90],
          offers:[{id:7,kind:'kit',title:'Лыжи',prices:{0:[2500,3000]}}]}),
        tickets:entry({online:true,sections}),
        catalog:entry({catalog_config,ticket_section_enabled:true,payment_mode:mode,payment_provider:provider,
          skipass_topup_section_enabled:true,day_types_calendar:[{date,type:'working'}]})}});
      if(file==='/api/vg/reader') return route.fulfill({json:{state:'read',card_number:card,...(renew?{scan_id:'test'}:{})}});
      if(file==='/api/vg/checkout/preview') return route.fulfill({json:{state:change?'rule_change':'renewal',target_rule:'skipass 26\\27',extend:change==='extend',until:'2027-12-15',offer:'test-offer'}});
      if(file==='/api/vg/checkout/start'){
        const data=req.postDataJSON();
        starts.push(data);
        if(data.kind==='wallet' && walletError) return route.fulfill({json:walletError});
        order={mode,provider,amount:data.amount,reference:127,remaining};
        state=mode==='qr'?'ready':'fulfilled';
        return route.fulfill({json:{...order,state,...(mode==='qr'?{url}:{})}});
      }
      if(file==='/api/vg/checkout/status'){
        const request=req.postDataJSON();
        if (request.request_id!==starts.at(-1).request_id) errors.push('wrong id');
        if (request.cancel && state==='ready') {cancels.push(request.request_id); state='cancelled';}
        return route.fulfill({json:{...order,state,...(state==='ready'?{url}:{})}});
      }
      errors.push(file);
      return route.abort();
    });
    const tap=sel=>page.locator(sel).first().tap();
    const start=async()=>{
      await page.goto(base,{waitUntil:'networkidle'});
      await tap('[data-action=pass]');
      await tap('[data-pass=select]');
      await page.locator('[data-pass=pay]').evaluate(b=>{b.click(); b.click();});
    };
    const fits=()=>page.locator('dialog').evaluate(el=>el.scrollHeight<=el.clientHeight+1 && el.scrollWidth<=el.clientWidth+1);
    const code=page.locator('.checkoutQR img');
    await page.clock.install({time:new Date(date+'T12:00:00Z')});
    await page.goto(base,{waitUntil:'networkidle'});
    await tap('[data-action=tickets]');
    assert(await page.isDisabled('[data-trip=pay]'));
    await tap('[data-trip=tomorrow]');
    await tap('[data-trip=more]');
    await tap('[data-trip=more]');
    await tap('[data-trip=tab][data-index="1"]');
    await tap('[data-trip=more]');
    await tap('[data-trip=calendar]');
    assert(await page.isDisabled('[data-date="2026-12-14"]'));
    await tap('[data-date="2026-12-22"]');
    assert(await page.isDisabled('[data-trip=pay]'));
    await tap('[data-trip=calendar]');
    await tap('[data-date="2026-12-17"]');
    assert.equal(starts.length,0);
    await page.locator('[data-trip=pay]').evaluate(b=>{b.click(); b.click();});
    await code.waitFor();
    assert.equal(starts.length,1);
    assert.deepEqual(starts[0],{kind:'tickets',mode,provider,visit_date:'2026-12-17',amount:2200,request_id:starts[0].request_id,
      tickets:[{tariff_id:1,quantity:2,unit_price:800,requires_visit_date:true,validity_days:0},
               {tariff_id:2,quantity:1,unit_price:600,requires_visit_date:false,validity_days:7}]});
    assert(await fits());
    await capture(page,'cable-qr');
    await tap('[data-checkout=cancel]');
    await page.locator('#home').waitFor();
    await tap('[data-action=tickets]');
    assert(await page.isDisabled('[data-trip=pay]'));
    starts.length=cancels.length=0;
    await start();
    await code.waitFor();
    assert.equal(starts.length,1);
    assert.deepEqual(starts[0],{kind:'skipass',card_number:'000AB123',tariff_id:26,mode,provider,amount:1200,request_id:starts[0].request_id});
    assert.doesNotMatch(await page.innerText('dialog'),/000AB123/);
    assert.match(await page.innerText('dialog'),/Т-Банк/);
    assert(await fits());
    await capture(page,'kiosk-qr');
    await capture(code,'code');
    await page.clock.fastForward(95000);
    assert(await code.isVisible());
    state='pending';
    await page.getByText('Ожидаем оплату').waitFor();
    assert.equal(await code.count(),0);
    assert.equal(await page.locator('[data-checkout=cancel]').count(),0);
    state='fulfilled';
    await page.getByText('Оплата прошла').waitFor();
    await capture(page.locator('dialog'),'paid');
    await tap('dialog [data-action=home]');
    provider='yookassa';
    await page.setViewportSize({width:1366,height:768});
    await page.goto(base,{waitUntil:'networkidle'});
    await tap('[data-action=storage]');
    await tap('[data-value="1000"]');
    await tap('[data-action=topup]');
    await tap('[data-pass=pay]');
    await code.waitFor();
    assert(await fits());
    assert.match(await page.innerText('dialog'),/ЮKassa/);
    assert.deepEqual(starts[1],{kind:'wallet',amount:1000,card_number:'000AB123',provider,mode,request_id:starts[1].request_id});
    await capture(page,'wallet');
    await tap('[data-checkout=cancel]');
    await page.locator('#home').waitFor();
    assert.deepEqual(cancels,[starts[1].request_id]);
    remaining=2;
    await tap('[data-action=rent]');
    await tap('[data-rent=more][data-id="0"]');
    await tap('[data-rent=review]');
    await tap('[data-rent=pay]');
    await code.waitFor();
    assert.deepEqual(starts[2],{kind:'rent',amount:2500,mode,provider,pickup_date:date,duration_minutes:60,
      selection:[{kind:'kit',id:7,quantity:1}],request_id:starts[2].request_id});
    await page.getByText('Время оплаты истекло').waitFor();
    assert.equal(await code.count(),0);
    provider=null; mode='acquiring';
    await start();
    await page.getByText('Оплата прошла').waitFor();
    assert.equal(await code.count(),0);
    assert.equal(starts.length,4);
    assert.equal(starts[3].mode,mode);
    provider='tinkoff'; mode='qr'; remaining=179;
    await page.setViewportSize({width:1080,height:1920});
    await page.goto(base,{waitUntil:'networkidle'});
    await tap('[data-action=storage]');
    await tap('[data-value="1000"]');
    for (const reason of ['card_expired',undefined]) {
      walletError={state:'changed',reason};
      await tap('[data-action=topup]');
      await tap('[data-pass=pay]');
      await page.getByText(reason?'Срок действия скипасса истёк':'Не удалось подтвердить пополнение').waitFor();
      assert.equal(await code.count(),0);
      assert.doesNotMatch(await page.innerText('dialog'),/000AB123|Условия заказа изменились/);
      assert(await fits());
      if(reason) await capture(page.locator('dialog'),'expired-card');
      await tap('[data-checkout=storage]');
      assert.equal(await page.locator('[data-value="1000"]').getAttribute('aria-pressed'),'true');
    }
    walletError=null;
    card='E002000000000022';
    await tap('[data-action=topup]');
    await tap('[data-pass=pay]');
    await code.waitFor();
    assert.equal(starts.at(-1).card_number,card);
    assert.equal(starts.at(-1).amount,1000);
    assert.notEqual(starts.at(-1).request_id,starts.at(-2).request_id);
    await tap('[data-checkout=cancel]');
    await page.locator('#home').waitFor();
    renew=true;
    for (const kind of ['wallet','skipass']) {
      const n=starts.length;
      await tap(kind==='wallet'?'[data-action=storage]':'[data-action=pass]');
      await tap(kind==='wallet'?'[data-action=topup]':'[data-pass=select]');
      await page.getByText('Продлить и оплатить').waitFor();
      assert.equal(starts.length,n);
      assert(await fits());
      assert.match(await page.innerText('dialog'),/15.12.2027/);
      await capture(page.locator('dialog'),'renew-'+kind);
      await tap('[data-pass=pay]');
      await code.waitFor();
      assert.equal(starts.at(-1).offer,'test-offer');
      assert.equal(starts.at(-1).kind,kind);
      await tap('[data-checkout=cancel]');
      await page.locator('#home').waitFor();
    }
    for (change of ['extend','keep']) {
      const n=starts.length;
      await tap('[data-action=pass]');
      await tap('[data-pass=select]');
      await page.getByText('Обновить и оплатить').waitFor();
      assert.equal(starts.length,n);
      assert(await fits());
      assert((await page.innerText('dialog')).includes('skipass 26\\27'));
      assert.equal((await page.innerText('dialog')).includes('15.12.2027'),change==='extend');
      await capture(page.locator('dialog'),'rule-'+change);
      await tap('[data-pass=pay]');
      await code.waitFor();
      assert.equal(starts.at(-1).offer,'test-offer');
      assert(!('target_rule' in starts.at(-1)));
      await tap('[data-checkout=cancel]');
      await page.locator('#home').waitFor();
    }
    assert.deepEqual(errors,[]);
    console.log('VG checkout passed: QR, TTL, submit once, claim, fulfillment, cancel, expiry, wallet, rent, POS.');
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
