const {chromium} = require('@playwright/test');
const assert = require('node:assert/strict');
const path = require('node:path');
const base='http://localhost:19998';
(async()=>{
  const browser=await chromium.launch();
  try {
    const page=await browser.newPage({viewport:{width:1080,height:1920},hasTouch:true});
    const errors=[], sessions=[];
    page.on('pageerror', e=>errors.push(e.message));
    page.setDefaultTimeout(5000);
    const tariff = {id:'26',name:'Дневной (10:00 - 16:00)',price:1200,day_type:'weekday',age:'adult'};
    const button={type:'skipass_topups',title:'Скипасс', sections:[
      {title:'Будни',groups:[{title:'Для взрослых',items:[tariff]}, {title:'',items:[{...tariff,id:'27',price:1800,name:'Вечерний'}]}]},
      {title:'Семья',groups:[{title:'Детские',items:[{...tariff,age:'child',name:'Тариф <тест>',price:700,description:'<img onerror=alert()> Семейный'}]}]}
    ]};
    let state='waiting', enabled=true,dayType='working';
    button.sections.push({title:'Другие тарифы',groups:[{title:'',items:[
      {...tariff,id:'32',day_type:'weekend',name:'На выходной'},
      {...tariff,id:'33',day_type:'holiday',name:'Праздничный'},
      {...tariff,id:'34',day_type:'universal',name:'Каждый день'}
    ]}]});
    await page.route('**/*',route=>{
      const req=route.request(), url=new URL(req.url()), file=url.pathname;
      if(url.origin!==base){errors.push('external');return route.abort()}
      if(req.method()==='GET'&&!file.startsWith('/api/')) return route.fulfill({path:path.join(__dirname,'..',file==='/'?'vg-home.html':file)});
      if(file==='/api/vg/weather')return route.fulfill({json:{unavailable:true}});
      if(file==='/api/vg/snapshot')return route.fulfill({json:{catalog:{data:{
        skipass_topup_section_enabled:enabled,catalog_config:{buttons:[button]},
        day_types_calendar:[{date:'2026-12-15',type:dayType}]}}}});
      if(file==='/api/vg/reader'){
        const {action,token}=req.postDataJSON();
        assert.equal(req.method(),'POST');
        if(action==='start')sessions.push(token);
        return route.fulfill({json:state==='read' ? {state,card_number:'000AB123'} :
          state==='bad-read' ? {state:'read'} : state==='reconnected' ? {state:'waiting',reconnected:true} : {state}});
      }
      errors.push(file);
      return route.abort();
    });
    const tap=sel=>page.locator(sel).first().tap();
    const open=()=>tap('[data-action=pass]');
    const step=name=>tap('[data-pass="'+name+'"]');
    const checkActions=async names=>{
      assert.deepEqual(await page.locator('.passActions button').allTextContents(),names);
      const {bottom,buttons}=await page.locator('#inside').evaluate(panel=>{
        const bounds=panel.getBoundingClientRect(), style=getComputedStyle(panel);
        return {
          bottom:bounds.bottom-parseFloat(style.paddingBottom)-parseFloat(style.borderBottomWidth),
          buttons:[...panel.querySelectorAll('.passActions button')].map(b=>b.getBoundingClientRect().toJSON())
        };
      });
      for (const b of buttons) {
        assert.ok(Math.abs(b.bottom-bottom)<1);
        assert.equal(b.top,buttons[0].top);
        assert.ok(b.height>=60);
      }
      if(buttons.length===2) assert.ok(buttons[0].right<buttons[1].left);
    };
    const listActions=['Все тарифы','Пополнение локеров'];
    await page.clock.install({time:new Date('2026-12-15T12:00:00Z')});
    await page.goto(base,{waitUntil:'networkidle'});
    await open();
    assert.equal(await page.locator('.passSteps').count(),0);
    await checkActions(listActions);
    assert.equal(await page.locator('.passGroups h2').count(),1);
    assert.equal(await page.locator('.passTariff').count(),2);
    assert.doesNotMatch(await page.innerText('#inside'),/Детские|На выходной|Праздничный/);
    await step('all');
    assert.match(await page.innerText('dialog'),/Тариф <тест>/);
    assert.equal(await page.locator('dialog .passTariff').count(),0);
    assert.equal(await page.locator('dialog tbody tr').count(),6);
    await tap('dialog .close');
    await tap('[data-pass=category][data-item="1"]');
    assert.match(await page.innerText('.passGroups'),/Каждый день/);
    await tap('[data-pass=category][data-item="0"]');
    await step('select');
    await page.getByText('Приложите скипасс').waitFor();
    const cardHint = page.getByText('Если у вас нет карты курорта - приобрести её можно на кассе',{exact:true});
    assert(await cardHint.isVisible());
    await checkActions(['Изменить тариф']);
    assert.equal(await page.locator('[data-pass=pay]').count(),0);
    assert.equal(await page.locator('.passSteps').count(),0);
    await page.clock.fastForward(181000);
    assert(await page.getByText('Приложите скипасс').isVisible());
    const starts = sessions.length;
    state='recovering';
    await page.getByText('Перезапускаем считыватель…').waitFor();
    assert.equal(await page.locator('[data-pass=retry]').count(),0);
    assert(await cardHint.isHidden());
    state='reconnected';
    await page.getByText('Приложите скипасс ещё раз').waitFor();
    assert(await cardHint.isVisible());
    assert.equal(sessions.length,starts);
    await step('list');
    await page.clock.fastForward(91000);
    await page.locator('#home').waitFor();
    await open();
    state='unavailable';
    await step('select');
    await page.getByText('Считыватель недоступен').waitFor();
    assert(await cardHint.isHidden());
    for(const code of ['invalid','bad-read']){
      state=code;
      await step('retry');
      await page.getByText('Карту не удалось считать').waitFor();
      await checkActions(['Изменить тариф']);
      assert.equal(await page.locator('dialog[open]').count(),0);
    }
    state='read';
    await step('retry');
    const order=async()=>{
      await page.getByText('Проверьте заказ').waitFor();
      assert.match(await page.innerText('dialog'),/000AB123/);
      assert.match(await page.innerText('dialog'),/Дневной/);
      assert.match((await page.innerText('dialog')).replace(/\s/g,''),/1200₽/);
      assert.deepEqual(await page.locator('dialog button').allTextContents(),['Назад','Оплатить']);
      assert.doesNotMatch(await page.innerText('body'),/Карта считана|Считать другую карту|Изменить тариф/);
      assert.equal(await page.locator('.passSteps').count(),0);
    };
    await order();
    await step('back');
    await checkActions(listActions);
    assert.doesNotMatch(await page.textContent('body'),/000AB123/);
    await step('select');
    await order();
    await step('pay');
    await page.getByText('Оплата на терминале пока недоступна').waitFor();
    assert.match(await page.innerText('dialog'),/200/);
    assert.match(await page.innerText('dialog'),/Деньги не списаны/);
    assert.doesNotMatch(await page.textContent('body'),/000AB123/);
    await tap('dialog .close');
    await page.locator('.passTariff').first().waitFor();
    await step('select');
    await order();
    await page.keyboard.press('Escape');
    await page.locator('.passTariff').first().waitFor();
    await step('select');
    await order();
    assert.equal(new Set(sessions).size,sessions.length);
    await page.clock.fastForward(91000);
    await page.locator('#home').waitFor();
    assert.doesNotMatch(await page.textContent('body'),/000AB123/);
    button.sections[0].groups[0].items[0].price=1350;
    const refresh=async()=>{
      const updated=page.waitForResponse('**/api/vg/snapshot');
      await page.clock.fastForward(17000);
      await updated;
      await page.waitForTimeout(100);
    };
    await refresh();
    await open();
    assert.match((await page.innerText('.passGroups')).replace(/\s/g,''),/1350/);
    await tap('#back');
    for(const [type,match] of [['weekend',/На выходной/],['holiday',/Праздничный/]]) {
      dayType=type;
      await refresh();
      await open();
      assert.match(await page.innerText('.passGroups'),match);
      assert.doesNotMatch(await page.innerText('.passGroups'),/Дневной|Вечерний|Детские/);
      await tap('#back');
    }
    button.sections[0].groups[0].items=Array.from({length:18},(_,i)=>({...tariff,id:String(100+i)}));
    dayType='working';
    await refresh();
    await open();
    await checkActions(listActions);
    await page.locator('.passTariff').last().scrollIntoViewIfNeeded();
    assert.ok(await page.locator('.passContent').evaluate(e=>e.scrollTop>0));
    await checkActions(listActions);
    await step('all');
    await tap('dialog .close');
    await tap('#back');
    enabled=false;
    await refresh();
    await open();
    await page.getByText('Нет доступных тарифов').waitFor();
    assert.equal(await page.locator('.passTariff').count(),0);
    assert.deepEqual(errors,[]);
    console.log('VG pass OK. CRM sections, groups, fresh prices, stop/retry, payment notice, no bank requests.');
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
