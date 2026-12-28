'use strict';

// Each section belongs to one CRM button. Do not merge duplicated tariff IDs
// across sections, or substitute the public website's informational price list.
const skipass = (() => {
  let order;
  let sections = [], full = [], currentDay, currentDate, active = 0, choice, scan, pollTimer, reviewing = false;
  const days = {weekday:'Будни', weekend:'Выходные', holiday:'Праздники', universal:'Любой день'};
  const age = {adult:'Взрослый', child:'Детский', universal:'Все возрасты'};
  const text = s => typeof s === 'string' ? s.trim() : '';
  const array = a => Array.isArray(a) ? a : [];
  const label = (map, key) => Object.hasOwn(map,key) ? map[key] : '';
  const normalize = s => text(s).replace(/(\d\d:\d\d)\s*[-–]\s*(\d\d:\d\d)/g,'$1–$2');
  const art = item => {
    const url = text(item.image_url);
    if (!/^\/cache\/assets\/[a-f0-9]{24}\.(webp|jpe?g|png)$/i.test(url)) return '';
    const pos = ['top','bottom','left','right'].includes(item.image_position) ? item.image_position : 'center';
    return '<img src="'+url+'" alt="" style="object-position:'+pos+'">';
  };

  // The directory and the purchase flow read the same published CRM sections.
  function catalogSections(data) {
    if (!data || data.skipass_topup_section_enabled === false) return [];
    const buttons = array(data.catalog_config?.buttons).filter(b => b?.type === 'skipass_topups' && b.enabled !== false);
    return buttons.flatMap(button =>
      array(button.sections).map(section => ({
        title:[buttons.length > 1 ? text(button.title) : '', text(section.title)].filter(Boolean).join(' · '),
        description:text(button.description),
        groups:array(section.groups).map(group => ({
          title:text(group.title),
          items:array(group.items).filter(i => i && text(i.name) && i.id && Number.isSafeInteger(i.price) && i.price >= 0)
        })).filter(group => group.items.length)
      })).filter(section => section.groups.length)
    );
  }

  function show(data, date) {
    currentDay = dayType(data,date);
    currentDate = date;
    const day = currentDay === 'working' ? 'weekday' : currentDay;
    full = catalogSections(data);
    sections = full.map(section=>({...section, groups:section.groups.map(group=>({...group,
      items:group.items.filter(i=>i.age==='adult' && (i.day_type==='universal' || (day && i.day_type===day)))
    })).filter(group=>group.items.length)})).filter(s=>s.groups.length);
    active = 0;
    if (!full.length) {
      inside.innerHTML = title('Скипасс')+'<div class="stack">'+photo('skipass')+'<h2>'+
        (data.unavailable || data.error ? 'Не удалось загрузить тарифы' : 'Нет доступных тарифов')+
        '</h2><p>Попробуйте ещё раз или обратитесь в кассу курорта.</p><button class="primary" data-action="pass">Попробовать ещё раз</button></div>';
      return;
    }
    list();
  }

  function audience(item, group) {
    const name = label(age,item.age);
    if ((item.age==='adult' && /^взрослые$/i.test(group.title)) ||
        (item.age==='child' && /^детские$/i.test(group.title))) return '';
    return name;
  }

  function tariff(item,g,i) {
    const name = normalize(item.name);
    const match = name.match(/^(.+?)\s*\((\d\d:\d\d–\d\d:\d\d)\)$/);
    const subtitle = [label(days,item.day_type),match?.[2],audience(item, sections[active].groups[g])].filter(Boolean);
    return '<button class="passTariff" data-pass="select" data-group="'+g+'" data-item="'+i+'">'+art(item)+
      '<span><strong>'+esc(match?.[1] || name)+'</strong><small>'+esc(subtitle.join(' · '))+'</small>'+
      (text(item.description)?'<small>'+esc(text(item.description))+'</small>':'')+
      '</span><strong>'+rub(item.price)+'</strong><b>'+icon('chevron-right')+'</b></button>';
  }

  function render(content, actions) {
    const body = '<div class="passContent">'+content+'</div><div class="passActions">'+actions+'</div>';
    inside.innerHTML = '<div class="passPage">'+body+'</div>';
    inside.scrollTop = 0;
    lucide.createIcons();
  }

  function list() {
    stop();
    choice = null;
    const section = sections[active];
    const tabs = sections.length > 1 ? '<div class="passCategories">'+sections.map((s,i) =>
      '<button data-pass="category" data-item="'+i+'" aria-pressed="'+(active===i)+'">'+esc(s.title || 'Категория '+(i+1))+'</button>').join('')+'</div>' : '';
    const cards = section ?
      (sections.length===1 && section.title && section.title !== 'Тарифы' ? '<h2>'+esc(section.title)+'</h2>' : '')+
      (section.description ? '<p class="subtle">'+esc(section.description)+'</p>' : '')+
      '<div class="passGroups">'+section.groups.map((group,g) =>
        '<section>'+(group.title ? '<h2>'+esc(group.title)+'</h2>' : '')+
        group.items.map((item,i) => tariff(item,g,i)).join('')+'</section>').join('')+'</div>' :
      '<p class="pane">На сегодня нет доступных взрослых тарифов. Обратитесь в кассу курорта.</p>';
    render('<div class="passBanner"><h1>Скипасс</h1><p>Выберите тариф</p></div>'+
      '<div class="dayStrip">'+icon('calendar-days')+'<strong>Сегодня, '+dateText(currentDate)+'</strong><span>'+
      (dayNames[currentDay] || 'Нет данных календаря')+'</span></div>'+tabs+cards,
      '<button class="passSecondary" data-pass="all">'+icon('list')+'Все тарифы'+icon('chevron-right')+'</button>'+
      '<button class="passSecondary" data-action="storage">'+icon('lock-keyhole')+'Пополнение локеров'+icon('chevron-right')+'</button>');
  }

  function detailedRates(catalog) {
    return catalog.map(section => '<section class="stack">'+
      (section.title && section.title!=='Тарифы' ? '<h2>'+esc(section.title)+'</h2>' : '')+
      section.groups.map(group => (group.title ? '<h3>'+esc(group.title)+'</h3>' : '')+
        table({headers:['Тариф','Дни','Стоимость'], rows:group.items.map(i=>[
          [normalize(i.name),audience(i,group)].filter(Boolean).join(' · '),
          label(days,i.day_type) || '—',rub(i.price)
        ])})).join('')+'</section>').join('');
  }

  function directory(data) {
    if (!data) return '<p class="subtle">Обновляем тарифы на скипассы…</p>';
    const catalog = catalogSections(data);
    if (!catalog.length) return '<p class="subtle">Нет доступных тарифов</p>';

    // Pair prices only for matching sessions. Keep custom CRM groups and
    // ambiguous rows separate using the full directory layout.
    const rows = new Map();
    const [section] = catalog;
    if (catalog.length > 1 || (section.title && section.title !== 'Тарифы')) return detailedRates(catalog);
    for (const group of section.groups) {
      for (const item of group.items) {
        const day = label(days,item.day_type);
        if (!day || !['adult','child'].includes(item.age) || (group.title && audience(item, group))) {
          return detailedRates(catalog);
        }
        const title = day+' · '+normalize(item.name);
        if (!rows.has(title)) rows.set(title, {title});
        const row = rows.get(title);
        if (row[item.age] !== undefined) return detailedRates(catalog);
        row[item.age] = rub(item.price);
      }
    }
    return table({headers:['День и тариф','Взрослый','Детский'],
      rows:Array.from(rows.values(), row => [row.title,row.adult ?? '—',row.child ?? '—'])});
  }

  function allPasses() {
    const groups = detailedRates(full);
    modal('Все тарифы на скипассы','<div class="stack passMatrix"><p>На терминале можно выбрать взрослый тариф на сегодня. Детские тарифы оформляются в кассе.</p>'+
      groups+'<button class="primary" data-action="close">Вернуться к выбору</button></div>');
  }

  function summary() {
    const {item, group} = choice;
    if (choice.storage) return '<div class="passChoice"><h2>Пополнение локеров</h2><b>'+rub(item.price)+'</b></div>';
    const category = sections[active].title;
    const info = [category === 'Тарифы' ? '' : category, group.title, audience(item,group), label(days,item.day_type)].filter(Boolean);
    return '<div class="passChoice"><div><p class="subtle">'+esc(info.join(' · '))+'</p>'+
      '<h2>'+esc(normalize(item.name))+'</h2></div><b>'+rub(item.price)+'</b></div>';
  }

  function topup(amount) {
    choice = {storage:true, item:{price:amount}};
    begin();
  }

  function reader(action, token) {
    return get('/api/vg/reader', {method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action,token}), signal:AbortSignal.timeout(4500)});
  }

  function stop() {
    clearTimeout(pollTimer);
    if (scan) reader('cancel',scan);
    scan = null;
  }

  function leave() {
    order = null;
    stop();
    sections = [];
    full = [];
    choice = null;
    reviewing = false;
  }

  function message(state) {
    const statuses = {
      opening:['loader','Подключаем считыватель…','Подождите, пока считыватель будет готов.'],
      recovering:['loader','Перезапускаем считыватель…','Уберите карту и дождитесь приглашения.'],
      reconnected:['nfc','Приложите скипасс ещё раз','Считыватель снова подключён. Поднесите одну карту курорта и удерживайте до подтверждения.'],
      waiting:['nfc','Приложите скипасс','Поднесите карту курорта к считывателю и удерживайте до подтверждения. Банковская карта сейчас не нужна.'],
      invalid:['circle-alert','Карту не удалось считать','Уберите карту и приложите один скипасс ещё раз.'],
      unavailable:['unplug','Считыватель недоступен','Повторите попытку или обратитесь в кассу курорта.']
    };
    const [image,heading,detail] = statuses[state] || statuses.unavailable;
    const cardHint = (state==='waiting' || state==='reconnected') && !choice.storage
      ? '<p class="cardHint">Если у вас нет карты курорта - приобрести её можно на кассе</p>' : '';
    const retry = !['invalid','unavailable'].includes(state) ? '' :
      '<button class="primary" data-pass="retry">'+icon('refresh-cw')+'Попробовать ещё раз</button>';
    $('#scanBox').innerHTML = '<div class="scanState">'+icon(image)+'<h2>'+heading+'</h2><p>'+detail+'</p>'+cardHint+'</div>'+retry;
    lucide.createIcons();
  }

  function begin() {
    stop();
    const token = scan = crypto.randomUUID();
    activity();
    const change = '<button class="passSecondary" data-pass="list">'+icon('chevron-left')+
      (choice.storage?'Изменить сумму':'Изменить тариф')+'</button>';
    render(title(choice.storage ? 'Хранение' : 'Пополнение скипасса')+summary()+
      '<div id="scanBox" class="stack" aria-live="polite"></div>', change);
    message('opening');
    let shown = 'opening';
    async function check(action) {
      const result = await reader(action, token);
      if (scan !== token) return;
      const state = result.state;
      if (['opening','waiting','recovering'].includes(state)) {
        const next = state === 'waiting' && result.reconnected ? 'reconnected' : state;
        if (shown !== next) {
          shown = next;
          message(next);
        }
        pollTimer = setTimeout(()=>check('poll'),350);
        return;
      }
      if (state === 'expired' || state === 'timeout') {
        // Resume after the page was suspended or the local service restarted.
        pollTimer = setTimeout(begin,500);
        return;
      }
      stop();
      activity();
      if (state === 'read' && typeof result.card_number === 'string' &&
          [8,10,14,16,20].includes(result.card_number.length) && /^[0-9A-F]+$/.test(result.card_number)) {
        review(result.card_number,result.scan_id);
      } else {
        message(state === 'read' || state === 'invalid' ? 'invalid' : 'unavailable');
      }
    }
    check('start');
  }

  async function review(number,scanId) {
    const {item,storage} = choice;
    reviewing = true;
    $('#scanBox').replaceChildren();
    $('.passActions').replaceChildren();
    const service = storage ? 'Пополнение локеров' : normalize(item.name);
    const detail = storage ? '' : [label(days,item.day_type),label(age,item.age)].filter(Boolean).join(' · ');
    const itemData={kind:storage?'wallet':'skipass',card_number:number,amount:item.price,
      ...(storage?{}:{tariff_id:Number(item.id)})};
    order=null;
    const original=choice;
    if (scanId) {
      modal('Проверяем скипасс','<div class="orderReview"><p role="status">Уточняем срок действия карты…</p>'+
        '<button class="passSecondary" data-pass="back">Назад</button></div>',false);
    }
    const result=scanId?await kioskPayment.preview(itemData,scanId).catch(()=>({state:'unavailable'})):{state:'unchanged'};
    if (!reviewing || original!==choice || (scanId && !dialog.open)) return;
    if (!['renewal','rule_change','unchanged'].includes(result.state)) {
      const hold=result.state==='unavailable' && kioskPayment.paymentHold(result.reason);
      if (hold || result.reason==='pinpad') {
        const [heading,,hint]=hold || ['Оплата картой недоступна',null,'Банковский терминал недоступен. Обратитесь в кассу.'];
        modal(heading,'<div class="orderReview"><p role="status">'+hint+'</p>'+
          '<button class="passSecondary" data-pass="back">'+(storage?'К выбору суммы':'К тарифам')+'</button></div>',false);
        return;
      }
      const expired=result.reason==='card_expired';
      modal(expired?'Срок действия скипасса истёк':'Не удалось проверить скипасс',
        '<div class="orderReview"><p>'+(expired?'Для продления этой карты обратитесь в кассу.':'Повторите попытку или обратитесь в кассу.')+
        ' Деньги не списаны.</p><button class="passSecondary" data-pass="back">'+(storage?'К выбору суммы':'К тарифам')+'</button></div>',false);
      return;
    }
    const change=result.state==='rule_change';
    const renew=result.state==='renewal' || (change && result.extend);
    const ruleLine=change?'<div class="ruleChangeLine"><dt>'+icon('credit-card')+
      'Новое правило карты</dt><dd>'+esc(result.target_rule)+'</dd></div>':'';
    const notice=change?(renew?'Правило карты и срок действия изменятся':'Правило карты изменится')+
      ' бесплатно до оплаты. Отмена оплаты не отменит изменения.':
      'Срок действия карты истёк. Продление сохранится, даже если вы отмените оплату.';
    order=result.basket||itemData;
    const payLabel=order.mode==='acquiring' && snapshot.catalog?.data.pinpad_enabled?'Далее'+icon('chevron-right'):change?'Обновить и оплатить':renew?'Продлить и оплатить':
      order.mode==='qr'?icon('qr-code')+'Оплатить по QR':
      order.mode==='acquiring'?icon('credit-card')+'Оплатить картой':icon('credit-card')+'Оплатить';
    const renewal=renew?'<div class="renewalLine"><dt>'+icon('calendar-check')+'Продление до '+esc(result.until.split('-').reverse().join('.'))+
      '</dt><dd>Бесплатно</dd></div>':'';
    modal('Проверьте заказ',
      '<div class="orderReview"><dl>'+
      '<div><dt>'+icon('credit-card')+'Номер скипасса</dt><dd class="orderCard">'+esc(number)+'</dd></div>'+
      '<div><dt>'+icon(storage?'lock-keyhole':'ticket')+(storage?'Услуга':'Тариф')+'</dt>'+
      '<dd>'+esc(service)+(detail?'<small>'+esc(detail)+'</small>':'')+'</dd></div>'+
      ruleLine+renewal+'<div class="orderTotal"><dt>К оплате</dt><dd>'+rub(item.price)+'</dd></div></dl>'+
      (renew||change?'<p class="renewalNote">'+notice+'</p>':'')+
      '<div class="orderActions"><button class="passSecondary" data-pass="back">'+icon('chevron-left')+'Назад</button>'+
      '<button class="primary action" data-pass="pay">'+payLabel+'</button></div></div>', false);
  }

  function back() {
    order = null;
    stop();
    reviewing = false;
    dialog.close();
    dialog.replaceChildren();
    activity();
    if (choice.storage) openView('storage',choice.item.price);
    else list();
  }

  function receiptPhone() {
    const reviewMarkup=dialog.innerHTML;
    const keys=['123','456','789','0'].map(row=>'<div>'+[...row].map(digit=>
      '<button data-digit="'+digit+'">'+digit+'</button>').join('')+
      (row==='0'?'<button data-digit="delete" aria-label="Удалить цифру">⌫</button>':'')+'</div>').join('');
    modal('Телефон','<div class="rentContact passContact">'+
      '<p>Введите 10 цифр, начиная с 9.</p>'+
      '<div class="rentFields"><label><span>+7 <input id="receiptPhone" type="tel" inputmode="none" '+
      'aria-label="Телефон" maxlength="10" autocomplete="off" placeholder="900 000 00 00"></span></label></div>'+
      '<div class="rentKeys digits">'+keys+'</div>'+
      '<div class="orderActions"><button class="passSecondary" data-review>Назад</button>'+
      '<button class="primary" data-confirm-phone disabled>'+icon('credit-card')+'Оплатить картой · '+rub(order.amount)+'</button></div></div>',false);
    const input=$('#receiptPhone'), pay=$('[data-confirm-phone]');
    function validate() {
      input.value=input.value.replace(/\D/g,'').slice(0,10);
      pay.disabled=!/^9\d{9}$/.test(input.value);
      input.setCustomValidity(input.value && !input.value.startsWith('9')?'Введите мобильный номер с цифры 9':'');
    }
    input.oninput=validate;
    $('.passContact .rentKeys').onpointerdown=e=>e.preventDefault();
    $('.passContact .rentKeys').onclick=e=>{
      const digit=e.target.closest('button')?.dataset.digit;
      if (!digit) return;
      input.value=digit==='delete'?input.value.slice(0,-1):input.value+digit;
      validate();
      input.focus();
    };
    $('[data-review]').onclick=()=>{ input.value=''; dialog.innerHTML=reviewMarkup; dialog.scrollTop=0; };
    pay.onclick=()=>{
      if (!input.isConnected || pay.disabled || !order || !/^9\d{9}$/.test(input.value)) return;
      pay.disabled=true;
      const number='+7'+input.value;
      input.value='';
      payment(number);
    };
    input.focus();
  }

  function payment(receipt_phone) {
    if (!reviewing || !choice || !dialog.open || !order) return;
    if (!receipt_phone && !$('.orderReview')) return;
    if (!receipt_phone && order.mode==='acquiring' && snapshot.catalog?.data.pinpad_enabled) return receiptPhone();
    if (kioskPayment.start(receipt_phone?{...order,receipt_phone}:order)) {
      order=null;
      reviewing=false;
      return;
    }
    paymentNotice(choice.storage?'Пополнение локеров':'Оплата скипасса',summary(),'Скипасс не пополнен.');
  }

  dialog.addEventListener('close', () => {
    if (reviewing && !dialog.open) back();
  });

  document.addEventListener('click', event => {
    const button = event.target.closest('button[data-pass]');
    if (!button || !['pass','storage'].includes(screenName)) return;
    const {pass,group,item} = button.dataset;
    if (pass === 'all') return allPasses();
    if (pass === 'category') { active = Number(item); list(); }
    if (pass === 'select') {
      const g = sections[active].groups[group];
      choice = {group:g,item:g.items[item]};
      begin();
    }
    if (pass === 'back' || pass === 'list') return back();
    if (pass === 'retry') begin();
    if (pass === 'pay') payment();
    if (pass === 'close') dialog.close();
  });
  return {show,leave,topup,directory,waiting:()=>!!scan};
})();
