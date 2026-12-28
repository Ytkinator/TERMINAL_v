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
    const errors=[], starts=[],cancels=[],prints=[];
    let provider='tinkoff', mode='qr', state, order, remaining=179;
    let change=false, renew=false, refused=false, walletError=null, card='000AB123';
    let configured=false, deviceOffline=false, previewId, partial=false, printError=false;
    let previewReason, bankReply, polls=0, statusFailures=0;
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
        tickets:entry({online:mode==='qr',sections}),
        catalog:entry({catalog_config,ticket_section_enabled:true,payment_mode:mode,payment_provider:provider,pinpad_enabled:configured&&mode==='acquiring',
          rental_card_enabled:true,skipass_topup_section_enabled:true,day_types_calendar:[{date,type:'working'}]})}});
      if(file==='/api/vg/reader') return route.fulfill({json:{state:'read',card_number:card,...(renew||configured?{scan_id:'test'}:{})}});
      if(file==='/api/vg/checkout/preview' && refused) {
        previewId=req.postDataJSON().request_id;
        return route.fulfill({json:{state:'changed'}});
      }
      if(file==='/api/vg/checkout/preview' && configured) {
        previewId=req.postDataJSON().request_id;
        if(previewReason) return route.fulfill({json:{state:'unavailable',reason:previewReason}});
        if(deviceOffline) return route.fulfill({json:{state:'unavailable',reason:'pinpad'}});
        return route.fulfill({json:{state:'unchanged'}});
      }
      if(file==='/api/vg/checkout/preview') return route.fulfill({json:{state:change?'rule_change':'renewal',target_rule:'skipass 26\\27',extend:change==='extend',until:'2027-12-15',offer:'test-offer'}});
      if(file==='/api/vg/checkout/print') {
        const request=req.postDataJSON();
        assert.deepEqual(request,{request_id:starts.at(-1).request_id});
        prints.push(request.request_id);
        const last=starts.at(-1);
        const sent=last.kind==='rent'?1:(last.tickets||[]).reduce((n,t)=>n+t.quantity,0)+(order.purchase_print?1:0);
        return route.fulfill({json:printError?{print_state:'check'}:{print_state:'queued',sent,receipt_pending:order.purchase_print===true}});
      }
      if(file==='/api/vg/checkout/start'){
        const data=req.postDataJSON();
        starts.push(data);
        if(configured && data.mode==='acquiring') {
          if (bankReply) return route.fulfill({json:bankReply});
          if (['rent','tickets'].includes(data.kind)) {
            if (deviceOffline) return route.fulfill({json:{state:'pinpad_unavailable'}});
            const delivery=data.kind==='rent'?[{title:'Прокат № 15',code:'rent_order:RNT-'+'A'.repeat(20)}]:
              ['A','B'].map(v=>({title:'В одну сторону',code:v.repeat(16)}));
            if (partial) delivery.pop();
            order={mode,provider,amount:data.amount,reference:129,delivery,print_available:true,purchase_print:true};
            state='fulfilled';
            return route.fulfill({json:data.kind==='rent'?{...order,state}:{...order,state:'processing',delivery:undefined}});
          }
          return route.fulfill({json:{state:'review',mode:'acquiring',provider:null,amount:data.amount,reference:128}});
        }
        if(data.kind==='wallet' && walletError) return route.fulfill({json:walletError});
        order={mode,provider,amount:data.amount,reference:127,remaining,print_available:configured && ['tickets','rent'].includes(data.kind)};
        state=mode==='qr'?'ready':'fulfilled';
        return route.fulfill({json:{...order,state,...(mode==='qr'?{url}:{})}});
      }
      if(file==='/api/vg/checkout/status'){
        polls++;
        const request=req.postDataJSON();
        if (request.request_id!==starts.at(-1).request_id) errors.push('wrong id');
        if (statusFailures>0) {statusFailures--;return route.abort();}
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
    renew=refused=true;
    await tap('[data-action=pass]');
    await tap('[data-pass=select]');
    const refusal=page.locator('dialog[open]');
    await refusal.getByText('Не удалось проверить скипасс',{exact:true}).waitFor();
    assert.match(previewId,/^[0-9a-f-]{36}$/);
    assert.match(await refusal.innerText(),/Деньги не списаны/);
    assert.equal(await page.locator('[data-pass=pay]').count(),0);
    assert.equal(starts.length,0);
    await tap('[data-pass=back]');
    await page.locator('[data-pass=select]').first().waitFor();
    renew=refused=false;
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
    configured=true; renew=false;
    const enterReceiptPhone=async()=>{
      await page.locator('#receiptPhone').waitFor();
      assert.equal(await page.innerText('#modalTitle'),'Телефон');
      assert.doesNotMatch(await page.innerText('dialog'),/чек/i);
      assert(await page.isDisabled('[data-confirm-phone]'));
      assert(await fits());
      await page.locator('#receiptPhone').fill('9000000000');
      await tap('[data-confirm-phone]');
    };
    for (const viewport of [{width:1080,height:1920},{width:1366,height:768}]) {
      await page.setViewportSize(viewport);
      mode='qr'; provider='tinkoff';
      await page.goto(base,{waitUntil:'networkidle'});
      await tap('[data-action=storage]');
      await tap('[data-value="1000"]');
      await tap('[data-action=topup]');
      const pay=page.locator('[data-pass=pay]');
      await pay.waitFor();
      assert.equal(await pay.count(),1);
      assert.match(await pay.innerText(),/Оплатить по QR/);
      assert(await fits());
      await capture(page.locator('dialog'),'qr-'+viewport.width);
      await pay.tap();
      await code.waitFor();
      assert.equal(starts.at(-1).request_id,previewId);
      assert.equal(starts.at(-1).mode,'qr');
      assert.equal(starts.at(-1).provider,'tinkoff');
      assert.equal(starts.at(-1).kind,'wallet');
      const beforeSummary=prints.length;
      order={...order,print_available:true,purchase_print:true};
      state='fulfilled';
      await page.clock.fastForward(3100);
      await page.locator('[data-checkout=print]').waitFor();
      assert.equal(prints.length,beforeSummary);
      assert(await fits());
      await tap('[data-checkout=print]');
      await page.getByText('Заберите данные покупки').waitFor();
      assert.match(await page.innerText('dialog'),/Чек формируется/);
      assert.equal(prints.length,beforeSummary+1);
      await tap('dialog [data-action=home]');
      await tap('[data-action=tickets]');
      await tap('[data-trip=more]');
      await tap('[data-trip=pay]');
      await code.waitFor();
      const beforePrint=prints.length;
      state='fulfilled';
      await page.clock.fastForward(3100);
      const ask=page.locator('[data-checkout=print]');
      await ask.waitFor();
      assert.equal(prints.length,beforePrint);
      assert(await fits());
      await capture(page.locator('dialog'),'paper-qr-'+viewport.width);
      await ask.evaluate(b=>{b.click(); b.click();});
      await page.getByText('Заберите билет',{exact:true}).waitFor();
      assert.equal(prints.length,beforePrint+1);
      await tap('dialog [data-action=home]');
      mode='acquiring'; provider=null;
      await page.goto(base,{waitUntil:'networkidle'});
      await tap('[data-action=pass]');
      await tap('[data-pass=select]');
      await pay.waitFor();
      assert.equal(await pay.count(),1);
      assert.match(await pay.innerText(),/Далее/);
      assert(await fits());
      assert(await page.locator('.orderActions button').evaluateAll(nodes=>nodes.length===2&&
        nodes.every(n=>n.scrollWidth<=n.clientWidth+1&&n.scrollHeight<=n.clientHeight+1)));
      await capture(page.locator('dialog'),'sber-'+viewport.width);
      const count=starts.length;
      await pay.evaluate(b=>{b.click(); b.click();});
      assert.equal(starts.length,count);
      await page.locator('#receiptPhone').waitFor();
      assert.equal(await page.innerText('#modalTitle'),'Телефон');
      assert.doesNotMatch(await page.innerText('dialog'),/чек/i);
      await page.locator('#receiptPhone').fill('1234567890');
      assert(await page.isDisabled('[data-confirm-phone]'));
      await tap('[data-review]');
      await pay.tap();
      assert.equal(await page.inputValue('#receiptPhone'),'');
      assert(await fits());
      await capture(page.locator('dialog'),'receipt-'+viewport.width);
      for (const digit of ['9','1','delete',...'00000000']) await tap('[data-digit="'+digit+'"]');
      assert(await page.isDisabled('[data-confirm-phone]'));
      await tap('[data-digit="0"]');
      assert(await page.isEnabled('[data-confirm-phone]'));
      await page.locator('[data-confirm-phone]').evaluate(b=>{b.click();b.click();});
      await page.getByText('Нужно проверить оплату').waitFor();
      assert.equal(starts.at(-1).receipt_phone,'+79000000000');
      assert.equal(await page.locator('#receiptPhone').count(),0);
      assert(!await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]).includes('9000000000')));
      assert.equal(starts.length,count+1);
      assert.equal(starts.at(-1).request_id,previewId);
      assert.equal(starts.at(-1).mode,'acquiring');
      assert.equal(starts.at(-1).provider,null);
      assert.equal(await code.count(),0);
      assert.match(await page.innerText('dialog'),/Не платите повторно/);
      await tap('dialog [data-action=home]');
      await tap('[data-action=storage]');
      await tap('[data-value="1000"]');
      await tap('[data-action=topup]');
      await pay.tap();
      await enterReceiptPhone();
      await page.getByText('Нужно проверить оплату').waitFor();
      assert.equal(starts.at(-1).kind,'wallet');
      assert.equal(starts.at(-1).receipt_phone,'+79000000000');
      await tap('dialog [data-action=home]');
      await tap('[data-action=tickets]');
      await tap('[data-trip=more]');
      await tap('[data-trip=more]');
      assert.match(await page.innerText('[data-trip=pay]'),/Оплатить картой/);
      assert(await page.locator('.tripHint').isVisible());
      assert(await page.locator('[data-trip=pay]').evaluate(b=>b.getBoundingClientRect().bottom<=innerHeight && b.scrollWidth<=b.clientWidth+1));
      await page.locator('[data-trip=pay]').evaluate(b=>{b.click(); b.click();});
      await page.getByText('Оплата получена').waitFor();
      assert.equal(await code.count(),0);
      await page.clock.fastForward(4000);
      await page.getByText('Заберите билеты',{exact:true}).waitFor();
      assert.equal(prints.length,beforePrint+2);
      assert.equal(await code.count(),0);
      assert(await fits());
      assert.match(await page.innerText('dialog'),/Чек формируется/);
      await capture(page.locator('dialog'),'paper-tickets-'+viewport.width);
      await tap('[data-checkout=codes]');
      await code.waitFor();
      assert.equal(starts.length,count+3);
      assert.equal(starts.at(-1).amount,1600);
      assert(await fits());
      await capture(page.locator('dialog'),'tickets-'+viewport.width);
      const first=await code.getAttribute('src');
      await tap('[data-checkout=next]');
      assert.notEqual(await code.getAttribute('src'),first);
      assert.match(await page.innerText('dialog'),/Билет 2 из 2/);
      await tap('[data-checkout=prev]');
      assert.equal(await code.getAttribute('src'),first);
      await tap('dialog [data-action=home]');
      assert.equal(await code.count(),0);
      await tap('[data-action=rent]');
      await tap('[data-rent=more][data-id="0"]');
      await tap('[data-rent=review]');
      await tap('[data-rent=pay]');
      assert(await page.isDisabled('[data-rent=card]'));
      assert(await fits());
      await capture(page.locator('dialog'),'name-'+viewport.width);
      for (const key of ['А','Н','Н','А','phone',...'9000000000']) await tap('[data-key="'+key+'"]');
      await capture(page.locator('dialog'),'phone-'+viewport.width);
      assert(await fits());
      assert(await page.isEnabled('[data-rent=card]'));
      await page.locator('[data-rent=card]').evaluate(b=>{b.click(); b.click();});
      await page.getByText('Заберите талон проката',{exact:true}).waitFor();
      assert.match(await page.innerText('dialog'),/верхний QR-код сотруднику проката.*«ЧЕК»/s);
      assert.equal(starts.at(-1).receipt_phone,starts.at(-1).phone);
      assert.equal(prints.length,beforePrint+3);
      assert(await fits());
      await capture(page.locator('dialog'),'paper-rent-'+viewport.width);
      await tap('[data-checkout=codes]');
      await code.waitFor();
      assert.equal(starts.at(-1).name,'АННА');
      assert.equal(starts.at(-1).phone,'+79000000000');
      assert.equal(starts.length,count+4);
      assert.equal(await page.locator('#guestPhone').count(),0);
      assert(await fits());
      await capture(page.locator('dialog'),'rental-'+viewport.width);
      await page.clock.fastForward(91000);
      await page.locator('#home').waitFor();
      assert.equal(await code.count(),0);
    }
    partial=true;
    const printed=prints.length;
    await tap('[data-action=tickets]');
    await tap('[data-trip=more]');
    await tap('[data-trip=more]');
    await tap('[data-trip=pay]');
    await page.getByText('Оплата получена').waitFor();
    await page.clock.fastForward(4000);
    await page.getByText('Нужно проверить оплату').waitFor();
    assert.equal(await code.count(),0);
    assert.equal(prints.length,printed);
    await tap('dialog [data-action=home]');
    partial=false;
    printError=true;
    await tap('[data-action=tickets]');
    await tap('[data-trip=more]');
    await tap('[data-trip=more]');
    await tap('[data-trip=pay]');
    await page.getByText('Оплата получена').waitFor();
    await page.clock.fastForward(4000);
    await page.getByText('Проверьте печать').waitFor();
    assert.equal(prints.length,printed+1);
    assert.match(await page.innerText('dialog'),/Не платите повторно/);
    assert.equal(await page.locator('[data-checkout=print]').count(),0);
    await tap('[data-checkout=codes]');
    await code.waitFor();
    await tap('dialog [data-action=home]');
    const pendingTitle='Завершаем предыдущую операцию';
    const blockedTitle='Нужно проверить оплату';
    const badReason='<img id="unsafe-reason" src="x">';
    for (const [reason,title] of [['payment_review',blockedTitle],['payment_pending',pendingTitle],
                                  [badReason,'Не удалось проверить скипасс']]) {
      previewReason=reason;
      const count=starts.length;
      await tap('[data-action=pass]');
      await tap('[data-pass=select]');
      await page.getByText(title,{exact:true}).waitFor();
      const text=await page.innerText('dialog');
      if (reason!==badReason) {
        assert.match(text,/не платите повторно/i);
        assert.match(text,/кассу/);
        assert.doesNotMatch(text,/Деньги не списаны|Банковский терминал/);
      }
      assert.equal(await page.locator('#unsafe-reason,[data-pass=pay]').count(),0);
      assert.equal(starts.length,count);
      assert(await fits());
      await tap('[data-pass=back]');
      await tap('#back');
    }
    previewReason=null;
    for (const [reason,title] of [
      ['payment_pending',pendingTitle],['card_timeout','Время ожидания карты истекло'],
      ['insufficient_funds','Недостаточно средств'],['wrong_pin','Неверный ПИН-код'],
      ['limit','Превышен лимит карты'],['expired_card','Срок действия банковской карты истёк'],
      ['declined','Банк отклонил оплату'],['cancelled','Оплата отменена'],['not_started','Оплата не началась'],
      [undefined,'Оплата не прошла'],['__proto__','Оплата не прошла'],[badReason,'Оплата не прошла']
    ]) {
      const held=reason==='payment_pending';
      bankReply=held?{state:'payment_pending'}:{state:'cancelled',reason,mode,provider,amount:1200,reference:130};
      const count=starts.length, beforePoll=polls;
      await tap('[data-action=pass]');
      await tap('[data-pass=select]');
      await tap('[data-pass=pay]'); await enterReceiptPhone();
      await page.getByText(title,{exact:true}).waitFor();
      const text=await page.innerText('dialog');
      if (held) {
        assert.match(text,/не платите повторно/i);
        assert.doesNotMatch(text,/Деньги не списаны|Банковский терминал|Новый заказ/);
      } else {
        assert.match(text,/Новый заказ/);
        assert.doesNotMatch(text,/Нужно проверить оплату|не платите повторно/i);
      }
      assert.equal(await page.locator('#unsafe-reason,[data-pass=pay],[data-checkout=cancel]').count(),0);
      assert(!text.includes(card) && !text.includes('unsafe-reason'));
      assert(await fits());
      await page.clock.fastForward(5000);
      await tap('dialog [data-action=home]');
      await page.locator('#home').waitFor();
      assert.equal(starts.length,count+1);
      assert.notEqual(starts.at(-1).request_id,starts.at(-2).request_id);
      assert.equal(polls,beforePoll);
    }
    printError=false;
    const topup=async(kind)=>{
      if (kind==='wallet') {
        await tap('[data-action=storage]');
        await tap('[data-value="1000"]');
        await tap('[data-action=topup]');
      } else {
        await tap('[data-action=pass]');
        await tap('[data-pass=select]');
      }
      await tap('[data-pass=pay]');
      await enterReceiptPhone();
    };
    for (const kind of ['wallet','skipass']) {
      await page.setViewportSize(kind==='wallet'?{width:1080,height:1920}:{width:1366,height:768});
      const count=starts.length, beforePrint=prints.length;
      state='processing';
      order={mode,provider,amount:kind==='wallet'?1000:1200,reference:134};
      bankReply={...order,state};
      await topup(kind);
      const progress=page.locator('dialog .lucide-loader');
      await progress.waitFor();
      assert.equal(await progress.evaluate(el=>getComputedStyle(el).animationName),'checkoutSpin');
      assert.match(await page.innerText('dialog'),kind==='wallet'?/Пополняем баланс локеров/:/Пополняем скипасс/);
      await page.keyboard.press('Escape');
      assert.equal(await page.locator('dialog button').count(),0);
      assert(await fits());
      await capture(page.locator('dialog'),'processing-'+kind);
      statusFailures=1;
      await page.clock.fastForward(14000);
      await page.getByText(/Ждём подтверждения/).waitFor();
      await page.clock.fastForward(27000);
      assert.equal(prints.length,beforePrint);
      assert(await fits());
      order={...order,purchase_print:true,print_available:true};
      state='fulfilled';
      await page.getByText('Заберите данные покупки').waitFor();
      assert.match(await page.innerText('dialog'),kind==='wallet'?/Баланс для локеров пополнен/:/Скипасс пополнен/);
      assert.equal(starts.length,count+1);
      assert.equal(starts.at(-1).kind,kind);
      await page.clock.fastForward(5000);
      assert.deepEqual(prints.slice(beforePrint),[starts.at(-1).request_id]);
      await tap('dialog [data-action=home]');
    }
    const beforeTimeout=prints.length;
    state='processing';
    order={mode,provider,amount:1000,reference:136};
    bankReply={...order,state};
    await topup('wallet');
    await page.locator('.checkoutState .lucide-loader').waitFor();
    await page.clock.fastForward(92000);
    await page.getByText(/Покажите номер заказа в кассе/).waitFor();
    state='fulfilled';
    await page.clock.fastForward(5000);
    assert.equal(prints.length,beforeTimeout);
    await tap('dialog [data-action=home]');
    bankReply={...order,state};
    await topup('wallet');
    await page.getByText('Проверьте печать').waitFor();
    assert.equal(prints.length,beforeTimeout);
    await tap('dialog [data-action=home]');
    printError=true;
    order=bankReply={...order,state,print_available:true,purchase_print:true};
    await topup('wallet');
    await page.getByText('Проверьте печать').waitFor();
    assert.equal(prints.length,beforeTimeout+1);
    assert.equal(await page.locator('[data-checkout=print]').count(),0);
    await tap('dialog [data-action=home]');
    printError=false;
    const previousPrints=prints.length;
    order=bankReply={state:'fulfilled',mode,provider,amount:1200,reference:135,print_available:true,purchase_print:true};
    await tap('[data-action=pass]');
    await tap('[data-pass=select]');
    await tap('[data-pass=pay]'); await enterReceiptPhone();
    await page.getByText('Заберите данные покупки').waitFor();
    assert.match(await page.innerText('dialog'),/Скипасс пополнен.*Чек формируется/);
    assert.equal(prints.length,previousPrints+1);
    assert(await fits());
    await tap('dialog [data-action=home]');
    bankReply=null;
    deviceOffline=true;
    await tap('[data-action=tickets]');
    await tap('[data-trip=more]');
    await tap('[data-trip=pay]');
    await page.getByText('Оплата картой недоступна').waitFor();
    assert.match(await page.innerText('dialog'),/Деньги не списаны/);
    await tap('dialog [data-action=home]');
    const before=starts.length;
    await tap('[data-action=pass]');
    await tap('[data-pass=select]');
    await page.getByText('Оплата картой недоступна').waitFor();
    assert.equal(starts.length,before);
    assert.equal(await code.count(),0);
    assert.deepEqual(errors,[]);
    console.log('VG checkout passed: QR, TTL, submit once, claim, fulfillment, cancel, expiry, wallet, rent, POS.');
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
