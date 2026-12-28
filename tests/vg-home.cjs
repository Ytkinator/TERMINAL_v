// Synthetic widget and CRM. No network, kiosk server or connected devices required.
const {chromium} = require('@playwright/test');
const assert = require('node:assert/strict');
const path = require('node:path');
const staticRates = require('../vg-rates.json');
const base = 'http://localhost:19998';
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:1080,height:1920},hasTouch:true});
    const errors = [];
    let offline = false, reading = false, ticketsEnabled = true, ticketsOnline = true;
    const resort={enabled:true,bulletin:'Сегодня на горе <проверка>',
      trails:[{title:'Трасса 2',difficulty:'blue',status:'open',length:120,vertical_drop_m:25}],
      lifts:[{title:'Подъёмник К4',type:'conveyor',description:'С галереей',capacity_per_hour:450,status:'closed'},
        {title:'К5',type:'chair',status:'unknown',description:'<img onerror=alert()>'}]};
    const date='2026-12-15', weekend='2026-12-16';
    resort.today = date;
    resort.days = Object.fromEntries(Array.from({length:30},(_,i)=>[
      new Date(Date.parse(date)+86400000*i).toISOString().slice(0,10),i ? null : ['09:00–16:30','17:00–23:00']
    ]));
    resort.days[weekend] = [];
    let now=Date.parse('2026-12-15T12:00:00Z')/1000;
    const entry=data=>({data,updated:now,stale:offline});
    const fakeItem = {id:'1',name:'Тест', price:125, day_type:'weekday', age:'adult'};
    const catalog_config = {buttons:['tickets','skipass_topups'].map(type => ({type, sections:[
      {groups:[{items:type==='tickets'?[0,1,2].map(n=>({id:String(n+1),price:800+n})):[fakeItem, {...fakeItem,age:'child',price:100}]}]}
    ]}))};
    page.on('pageerror', e => errors.push(e.message));
    page.setDefaultTimeout(4500);
    await page.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      const file = url.pathname;
      if (url.origin !== base || (req.method() !== 'GET' && file !== '/api/vg/reader')) {
        errors.push(file);
        return route.abort();
      }
      if (!file.startsWith('/api/')) {
        return route.fulfill({path:path.join(__dirname,'..',file === '/' ? 'vg-home.html' : file)});
      }
      if (file==='/api/vg/snapshot') now=await page.evaluate(()=>Date.now()/1000);
      const endpoints = {
        '/api/vg/weather':{degrees:-3.8,condition:'cloudy'},
        '/api/vg/reader':reading ? {state:'read',card_number:'0000ABCD'} : {state:'waiting'},
        '/api/vg/snapshot':{
          hours:entry({today:date,resort:'09:00–16:30, 17:00–23:00',school:'10:00–19:00',rent:'Закрыто'}),
          limits:entry({enabled:true,bounds:[100,300,100],presets:[100,200,300,500]}),
          rates:entry(staticRates),resort:entry(resort),
          catalog:entry({catalog_config,ticket_section_enabled:ticketsEnabled,day_types_calendar:[{date,type:'working'},{date:weekend,type:'weekend'}]}),
          tickets:entry({online:ticketsOnline,sections:['Взрослый','Детский','Премиум'].map((title,i)=>({
            title,groups:[{title:'',items:[{tariff_id:i+1,title:'['+title+'] Проезд',price:800+i,requires_visit_date:i!==1},
              {title:'Парк <img>',price:900,informational:true,information_text:'Только в кассе'}]}]
          }))}),
          rent:entry({enabled:true,dates:[date,weekend],minutes:[60,90],
            offers:[{id:1,kind:'kit',title:'Лыжи',prices:{0:[2500,3000],1:[3000,3500]}},
              {id:1,kind:'category',title:'Шлем',prices:{0:[500,500],1:[600,600]}}]})
        }
      };
      if (!endpoints[file]) errors.push(file);
      return route.fulfill({json:endpoints[file] || {}});
    });
    const tap = selector => page.locator(selector).first().tap();
    const action = name => tap('[data-action="'+name+'"]:visible');
    await page.clock.install({time:new Date('2026-12-15T12:00:00Z')});
    await page.goto(base);
    await page.locator('#weather span').filter({hasText:'-4 °C'}).waitFor();
    assert.match(await page.innerText('#clock'),/\d\d:\d\d/);
    const checkHome = async () => {
      assert.deepEqual(await page.locator('#resortPanel button:visible').allTextContents(),['Часы работы','Карта курорта']);
      assert.doesNotMatch(await page.innerText('#home'),/Трассы|Подъёмники|Трасса 2|Подъёмник К4/);
      assert.equal(await page.locator('#resortBoard :is(.state,.objectName)').count(),0);
      await action('map');
      await page.locator('#mapCanvas img').evaluate(image => image.decode());
      assert.equal(await page.locator('#mapStatus,.mapDetails').count(),0);
      assert.doesNotMatch(await page.innerText('#dialog'),/Трассы|Подъёмники|Трасса 2|Подъёмник К4/);
      if (!offline && !ticketsEnabled && process.env.VG_PREVIEW) {
        await page.screenshot({path:path.join(process.env.VG_PREVIEW,'map.png')});
      }
      await tap('#in');
      await page.clock.fastForward(1100);
      assert.equal(await page.innerText('#mapPercent'),'150%');
      assert.equal(await page.locator('#mapStatus,.mapDetails').count(),0);
      await tap('#reset');
      assert.equal(await page.innerText('#mapPercent'),'100%');
      await action('close');
      for (const [width,height] of [[768,1366],[1366,768],[1080,1920]]) {
        await page.setViewportSize({width,height});
        assert(await page.locator('#home button:visible').evaluateAll((buttons,count) =>
          buttons.length === count && buttons.every(button => {
            const box = button.getBoundingClientRect();
            return box.left >= 0 && box.right <= innerWidth && box.top >= 0 && box.bottom <= innerHeight &&
              box.height >= 48 && button.scrollWidth <= button.clientWidth + 1;
          }), ticketsEnabled ? 7 : 6));
        if (!offline && process.env.VG_PREVIEW) await page.screenshot({path:path.join(process.env.VG_PREVIEW,
          'home-'+width+'-'+(ticketsEnabled?'five':'four')+'.png')});
      }
    };
    await checkHome();
    ticketsEnabled=false;
    await page.clock.fastForward(16000);
    await page.locator('.cards [data-action=tickets]').waitFor({state:'hidden'});
    await checkHome();
    ticketsEnabled=true;
    await page.clock.fastForward(16000);
    await page.locator('.cards [data-action=tickets]').waitFor();
    await action('hours');
    await page.locator('.resortDay').first().waitFor();
    assert.equal(await page.locator('.resortDay').count(),30);
    assert.match(await page.innerText('#dialog'), /09:00–16:30\s+17:00–23:00/);
    assert.match(await page.innerText('#dialog'), /Закрыто/);
    resort.days[weekend] = ['08:30–24:00'];
    await page.locator('.resortDay').filter({hasText:'08:30–24:00'}).waitFor();
    assert.equal(await page.locator('.resortDay time').last().getAttribute('datetime'),'2027-01-13');
    await action('close');
    assert.equal(await page.locator('.cards [data-action="tickets"]').count(),1);
    assert.match(await page.innerText('footer'),/Система автоматизации Eskimos.ski/);
    assert.doesNotMatch(await page.innerText('footer'),/Оплата|Воробьёвы горы/);
    assert(await page.locator('.byline img').evaluate(i=>i.naturalWidth>0));
    assert(await page.locator('.hero img').evaluate(i=>i.naturalHeight>=i.clientHeight));
    const photos = page.locator('.cards button img');
    assert.equal(await photos.count(),5);
    await photos.evaluateAll(images => Promise.all(images.map(image => image.decode())));
    assert(await photos.evaluateAll(images => images.every(i => i.naturalWidth && i.clientWidth && i.clientHeight)));
    // Also cover the optional layout with the full snow report.
    const showResortPanel = () => page.locator('#resortBoard').evaluate(board => { board.hidden = false; });
    for (const name of ['pass','storage','rent','tickets','map','rates']) {
      if (name==='map') await showResortPanel();
      await action(name);
      await page.locator(name==='map'?'dialog[open] #modalTitle':'h1').waitFor();
      assert(await page.locator('#inside').evaluate(el => el.scrollHeight===el.clientHeight && el.scrollWidth===el.clientWidth));
      if (name==='pass') assert.match(await page.innerText('.passGroups'),/125/);
      if (name==='tickets') {
        assert.deepEqual(await page.locator('#cableTabs button').allTextContents(),['Взрослый','Детский','Премиум']);
        assert(await page.isDisabled('[data-trip=pay]'));
        for (let i=0;i<3;i++) {
          await page.locator('#cableTabs button').nth(i).tap();
          assert.match(await page.innerText('#cablePrices'),new RegExp(800+i+'\\s*₽'));
          assert.equal(await page.locator('#cablePrices img').count(),0);
          assert.match(await page.innerText('#cablePrices'),/Только в кассе/);
          assert.equal((await page.innerText('#cablePrices')).includes('На выбранную дату'),i!==1);
        }
      }
      if (name==='storage') {
        assert.equal(await page.locator('ol li').count(),3);
        assert.equal(await page.locator('ol + .lockerCost').count(),1);
        assert.doesNotMatch(await page.innerText('#inside'),/Длительное хранение|Выберите сумму|следующем шаге/);
        assert(await page.isDisabled('[data-action=minus]'));
        assert.equal(await page.locator('[data-value="500"]').count(),0);
        await tap('[data-value="200"]');
        await action('plus');
        assert(await page.isDisabled('[data-action=plus]'));
        await action('minus');
        assert.match(await page.innerText('output'),/200/);
      }
      if(name==='storage'){
        await action('topup');
        await page.getByText('Приложите скипасс').waitFor();
        assert(await page.getByText('Если у вас нет карты курорта').isHidden());
        assert.equal(await page.locator('.passSteps').count(),0);
        const change=page.getByRole('button',{name:'Изменить сумму'});
        assert((await change.boundingBox()).y>1650);
        await page.clock.fastForward(125000);
        await change.tap();
        assert.match(await page.innerText('#money output'),/200/);
        reading=true;
        await action('topup');
        await page.getByText('Проверьте заказ').waitFor();
        assert.match(await page.innerText('dialog'),/0000ABCD/);
        assert.match(await page.innerText('dialog'),/Пополнение локеров/);
        assert.match(await page.innerText('dialog'),/200/);
        assert.doesNotMatch(await page.innerText('body'),/Карта считана|Считать другую карту|Изменить сумму/);
        await tap('[data-pass=back]');
        assert.match(await page.innerText('#money output'),/200/);
        await action('topup');
        await tap('[data-pass=pay]');
        assert.match(await page.innerText('dialog'),/200/);
        assert.equal(await page.locator('.qr').count(),0);
        await tap('.close');
        assert.match(await page.innerText('#money output'),/200/);
      }
      if(name==='rent'){
        const total=async n=>assert.equal((await page.innerText('.rentTotal .price')).replace(/\D/g,''),String(n));
        assert.equal(await page.locator('.rentSettings p,.rentTotal p').count(),0);
        assert(await page.isDisabled('[data-rent=review]'));
        await tap('[data-rent=more][data-id="0"]');
        await tap('[data-rent=more][data-id="1"]');
        await total(3000);
        assert.equal(await page.locator('.rentTotal p').count(),0);
        await tap('[data-rent=more][data-id=time]');
        await total(3500);
        assert(await page.isDisabled('[data-rent=more][data-id=time]'));
        await tap('[data-rent=dates]');
        await tap('[data-rent=date][data-id="1"]');
        await total(4100);
        await tap('[data-rent=review]');
        assert.equal(await page.locator('.rentRecap tbody tr').count(),2);
        await tap('dialog .close');
        await tap('[data-rent=less][data-id="1"]');
        await total(3500);
        await tap('[data-rent=review]');
        await tap('[data-rent=pay]');
        assert.match(await page.innerText('dialog'),/не забронировано/);
        await tap('.close');
      }
      if (name==='map') {
        await tap('.mapDetails summary');
        assert.equal(await page.locator('[data-point],.mapLinks').count(),0);
        await page.locator('#mapCanvas img').evaluate(image => image.decode());
        assert(await page.locator('#mapCanvas').evaluate(el=>Math.abs(el.clientHeight-el.querySelector('img').clientHeight)<2));
        assert.doesNotMatch(await page.innerText('#mapStatus'),/Сегодня на горе/);
        assert.match(await page.innerText('#mapStatus'),/Открыта/);
        assert.match(await page.innerText('#mapStatus'),/Закрыт/);
        assert.match(await page.innerText('#mapStatus'),/Лёгкая · 120 м · Перепад 25 м/);
        assert.match(await page.innerText('#mapStatus'),/С галереей · Ленточный · 450 чел/);
        assert.equal(await page.locator('#mapStatus img').count(),0);
        assert.match(await page.innerText('#mapStatus'),/Уточняется/);
        assert.doesNotMatch(await page.innerText('#mapStatus'),/получены|МСК/);
        const heights = await page.locator('.mapLists li').evaluateAll(nodes=>nodes.map(el=>el.getBoundingClientRect().height));
        assert(Math.max(...heights)-Math.min(...heights)<1);
        // Use the Chromium touch pipeline. Do not call the map's event handlers directly.
        const cdp=await page.context().newCDPSession(page);
        const b=await page.locator('#mapCanvas').boundingBox();
        const cx=b.x+b.width*.4, cy=b.y+b.height*.5;
        const fingers=(type,spread)=>cdp.send('Input.dispatchTouchEvent',{type,
          touchPoints:spread?[{x:cx-spread,y:cy,id:1},{x:cx+spread,y:cy,id:2}]:[]});
        const scale=()=>page.locator('#mapCanvas img').evaluate(img=>img.getBoundingClientRect().width/img.clientWidth);
        await fingers('touchStart',80);
        await fingers('touchMove',160);
        await page.waitForFunction(()=>document.querySelector('#mapCanvas img').getBoundingClientRect().width>1500);
        const large=await scale();
        assert(Math.abs(large-2)<.02);
        const offset=await page.locator('#mapCanvas img').evaluate(el=>new DOMMatrix(getComputedStyle(el).transform).m41);
        assert(Math.abs(offset-b.width*.1)<2);
        await fingers('touchMove',105);
        await fingers('touchEnd',0);
        assert((await scale())<large && (await scale())>1);
        await tap('#reset');
        assert(Math.abs((await scale())-1)<.01);
        await cdp.detach();
        await tap('#in');
        assert.match(await page.locator('#mapCanvas img').evaluate(el=>el.style.transform), /scale\(1.5\)/);
        resort.trails[0].status = 'closed';
        await page.locator('.mapLists .state').first().filter({hasText:'Закрыта'}).waitFor();
        assert.match(await page.locator('#mapCanvas img').evaluate(el=>el.style.transform), /scale\(1.5\)/);
        await tap('#reset');
        assert(await page.isDisabled('#out'));
      }
      if(name==='rates'){
        const rows=page.locator('.summary table').first().locator('tbody tr');
        assert.equal(await rows.count(),1);
        assert.equal(await rows.first().evaluate(el=>el.innerText.replace(/\s/g,'')), 'Будни·Тест125₽100₽');
        assert.equal(await page.locator('.summary h2 + .lockerCost').count(),1);
        assert.equal(await page.locator('.summary button').count(),0);
        const cases = await page.evaluate(item=>{
          const button = items => ({type:'skipass_topups',sections:[{groups:[{items}]}]});
          const rates = (...buttons) => skipass.directory({catalog_config:{buttons}});
          const child = {...item,age:'child',price:500};
          const holiday = {...item,day_type:'holiday',name:'Дневной (10:00 - 16:00)'};
          const weekend = {...holiday,day_type:'weekend',price:3200};
          return {
            disabled:skipass.directory({skipass_topup_section_enabled:false,catalog_config:{buttons:[button([item])]}}),
            missing:allRates(snapshot.rates.data,null),
            days:rates(button([holiday,weekend,{...child,name:weekend.name,day_type:'weekend'}])),
            duplicate:rates(button([item,{...item,price:999}])),
            hidden:rates({...button([child]),enabled:false},button([item])),
            categories:rates(button([item]),button([{...item,name:'<img>',price:0,age:'universal'}]))
          };
        },fakeItem);
        assert.doesNotMatch(cases.disabled,/125/);
        assert.match(cases.missing,/Обновляем тарифы на скипассы/);
        assert.doesNotMatch(cases.missing,/Будни,|Выходные,/);
        assert.match(cases.days,/Праздники · Дневной \(10:00–16:00\).*125.*—/);
        assert.match(cases.days.replace(/\s/g,''),/Выходные·Дневной\(10:00–16:00\).*3200₽.*500₽/);
        assert.match(cases.duplicate,/125.*999/);
        assert.doesNotMatch(cases.hidden,/500/);
        assert.match(cases.categories,/125.*&lt;img&gt;.*Все возрасты.*0/);
        assert.doesNotMatch(cases.categories,/<img>/);
        fakeItem.price=175;
        await page.evaluate(()=>syncLocal());
        assert.match(await rows.innerText(),/125/);
        await tap('#back');
        await action('rates');
        assert.match(await rows.innerText(),/175/);
        fakeItem.price=125;
      }
      await tap(name==='map'?'dialog .close':'#back');
    }
    await action('storage');
    assert.match(await page.innerText('output'),/100/);
    await action('topup');
    await tap('[data-pass=pay]');
    await page.clock.fastForward(91000);
    assert(await page.isVisible('#home') && !await page.isVisible('dialog'));
    offline=true;
    await page.reload({waitUntil:'networkidle'});
    await checkHome();
    await action('hours');
    await page.locator('#resortSchedule .pane').waitFor();
    await action('close');
    await showResortPanel();
    await action('map');
    await tap('.mapDetails summary');
    assert.doesNotMatch(await page.innerText('#mapStatus'),/Открыта|Закрыт|Сегодня на горе/);
    assert.match(await page.innerText('#mapStatus'),/Свежих статусов нет/);
    await action('close');
    await action('storage');
    assert.match(await page.innerText('#status'),/Данные на/);
    await tap('#back');
    await action('rent');
    assert(await page.isDisabled('[data-rent=review]'));
    await tap('#back');
    await action('tickets');
    assert.match(await page.innerText('#status'),/Данные на/);
    await page.locator('#cableTabs button').nth(1).tap();
    ticketsOnline=false;
    await page.clock.fastForward(16000);
    assert(await page.isDisabled('[data-trip=pay]'));
    assert.equal(await page.innerText('#cableTabs [aria-pressed=true]'),'Детский');
    ticketsEnabled=false;
    await page.clock.fastForward(16000);
    await page.locator('#home').waitFor();
    assert(!await page.isVisible('.cards [data-action=tickets]'));
    ticketsEnabled=true;
    await page.clock.fastForward(16000);
    await page.locator('.cards [data-action=tickets]').waitFor();
    // Recover on the same screen, including the 5 + 4 portrait layout.
    assert.equal(await page.locator('#resortBoard .open').count(),0);
    offline=false;
    resort.trails=['1А','1В','3','3А','3В'].map((id,i)=>({
      title:'Трасса '+id, status:'open', difficulty:['black','green','red','black','green'][i]
    }));
    resort.lifts=['chair','conveyor','surface','gondola'].map((type,i)=>({
      title:'Подъёмник К'+(i+1),status:'open',type,hours:'10:00–18:00'
    }));
    await page.locator('#resortBoard .lifts .open').nth(3).waitFor();
    assert.equal(await page.locator('#resortBoard .green').count(),2);
    assert.equal(await page.locator('#resortBoard .lifts li svg').count(),4);
    for(const viewport of [{width:768,height:1366},{width:1080,height:1920}]){
      await page.setViewportSize(viewport);
      assert(await page.locator('#resortBoard ul,#resortPanel nav button').evaluateAll(nodes=>
        nodes.length===4 && nodes.every(n=>n.scrollWidth<=n.clientWidth+1 && n.scrollHeight<=n.clientHeight+1)));
    }
    const gondola=page.locator('#resortBoard .lifts li').filter({hasText:'Гондольный'});
    resort.lifts[3].status='closed';
    resort.lifts[3].hours='09:00–11:00';
    await gondola.locator('.closed').waitFor();
    assert.match(await gondola.innerText(),/09:00–11:00/);
    const resortUrl = '**/api/vg/snapshot?only=resort';
    await page.route(resortUrl,route=>route.abort());
    await page.waitForEvent('requestfailed',req=>req.url().endsWith('?only=resort'));
    await page.clock.fastForward(1000);
    assert(await gondola.locator('.closed').isVisible());
    assert.equal(await page.locator('#resortBoard .trails .open').count(),5);
    assert.match(await gondola.innerText(),/09:00–11:00/);
    await page.clock.fastForward(6000);
    await gondola.locator('.unknown').waitFor();
    assert.equal(await page.locator('#resortBoard .open').count(),0);
    await page.unroute(resortUrl);
    resort.lifts[3].status='open';
    await gondola.locator('.open').waitFor();
    resort.today=weekend;
    await gondola.locator('.unknown').waitFor();
    resort.today=date;
    await gondola.locator('.open').waitFor();
    await page.route('**/api/**',route=>route.abort());
    await page.clock.fastForward(7000);
    await gondola.locator('.unknown').waitFor();
    assert.doesNotMatch(await gondola.innerText(),/09:00–11:00/);
    for (const name of ['pass','storage','rent','tickets','rates','map']) {
      await page.evaluate(n=>document.querySelector('#home [data-action="'+n+'"]').click(),name);
      if (name==='map') {
        assert(await page.isVisible('dialog #mapCanvas'));
        await action('close');
        continue;
      }
      assert(await page.isVisible('#inside h1'));
      assert(!await page.isVisible('#inside .loading'));
      await tap('#back');
    }
    assert.deepEqual(errors,[]);
    console.log('VG catalog OK. Six sections, bounds, local checkout, reset, offline fallback, no sales.');
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
