'use strict';

// Catalog and price grids are fixed for the duration of this guest's selection.
const rental = (() => {
  let model;
  const typeIndex = {working:0,weekend:1,holiday:2};
  const titles = new Map([
    ['ГЛ Комплект Взрослый','Горные лыжи · взрослый комплект'],
    ['Сноуборд Комплект Взрослый','Сноуборд · взрослый комплект'],
    ['Шлем Взр','Взрослый шлем'],['Шлем Дет','Детский шлем']
  ]);
  const offerName = item => titles.get(item.title) || item.title;
  const key = item => item.kind+':'+item.id;
  const quantity = item => model.counts.get(key(item)) || 0;
  const count = () => [...model.counts.values()].reduce((a,b)=>a+b,0);
  const dayIndex = date => typeIndex[dayType(model.catalog,date)];
  const price = item => item.prices[dayIndex(model.date)]?.[model.period];
  const selected = () => model.data.offers.filter(item=>quantity(item));
  const total = () => selected().reduce((sum,item)=>sum+price(item)*quantity(item),0);
  const minutes = () => model.data.minutes[model.period];
  const duration = m => [m>=60 ? Math.floor(m/60)+' ч' : '', m%60 ? m%60+' мин' : ''].filter(Boolean).join(' ');
  const weekday = new Intl.DateTimeFormat('ru-RU',{weekday:'short',timeZone:'Europe/Moscow'});

  function show(data,catalog,today) {
    model = {catalog,data,today,date:today,counts:new Map(),period:0};
    if (!data.enabled) {
      inside.innerHTML = title('Прокат')+'<p>Прокат сейчас недоступен. Обратитесь в кассу курорта.</p>';
      return;
    }
    model.dates=data.dates.filter(date=>date>=today && dayIndex(date)!==undefined);
    if (!model.dates.length) {
      inside.innerHTML=title('Прокат')+'<p>Нет доступных дат проката. Обратитесь в кассу курорта.</p>';
      return;
    }
    model.date=model.dates[0];
    draw();
  }

  function adjuster(id, value, min, max, name, shown=value) {
    return '<div class="stepper"><button data-rent="less" data-id="'+id+'" aria-label="Уменьшить '+name+'" '+(value<=min?'disabled':'')+'>'+
      icon('minus')+'</button><output>'+shown+'</output><button data-rent="more" data-id="'+id+'" aria-label="Увеличить '+name+'" '+
      (value>=max?'disabled':'')+'>'+icon('plus')+'</button></div>';
  }

  function group(kind, heading) {
    const rows=model.data.offers.map((item,index)=>{
      if(item.kind!==kind) return '';
      const q=quantity(item), available=Number.isSafeInteger(price(item));
      const name=esc(offerName(item));
      return '<div class="rentLine'+(q?' chosen':'')+'"><div><strong>'+name+'</strong>'+
        (item.description ? '<p class="subtle">'+esc(item.description)+'</p>' : '')+
        '<b>'+(available ? rub(price(item))+(q>1?' × '+q+' = '+rub(price(item)*q):'') : 'Нет тарифа на эту дату')+'</b></div>'+
        (available ? adjuster(index,q,0,Math.min(50,q+100-count()),name.replaceAll('"','&quot;')) : '')+'</div>';
    }).join('');
    return rows ? '<section><h2>'+heading+'</h2>'+rows+'</section>' : '';
  }

  function draw() {
    const date=model.date;
    const label=(date===model.today?'Сегодня, ':'')+dateText(date);
    const n=count();
    inside.innerHTML='<div class="rentPage"><div class="passBanner"><h1>Прокат</h1><p>Выберите снаряжение</p></div>'+
      '<div class="rentSettings"><div><h3>Дата получения</h3><button data-rent="dates">'+icon('calendar-days')+label+icon('chevron-down')+'</button></div>'+
      '<div><h3>Срок проката</h3>'+adjuster('time',model.period,0,model.data.minutes.length-1,'срок проката',duration(minutes()))+
      '</div></div>'+
      '<div class="rentItems">'+group('kit','Комплекты')+group('category','Оборудование')+'</div>'+
      '<div class="rentTotal"><div class="row"><h2>Итого</h2><strong class="price" aria-live="polite">'+rub(total())+'</strong></div>'+
      '<button class="primary action" data-rent="review" '+(!n?'disabled':'')+'>Оформить прокат'+icon('chevron-right')+'</button></div></div>';
    lucide.createIcons();
  }

  function dates() {
    modal('Дата получения','<div class="rentDates">'+model.dates.map((date,i)=>{
      const idx=dayIndex(date);
      const possible=model.data.offers.some(item=>item.prices[idx]) && selected().every(item=>item.prices[idx]);
      return '<button data-rent="date" data-id="'+i+'" aria-pressed="'+(date===model.date)+'" '+(possible?'':'disabled')+'>'+
        weekday.format(new Date(date+'T12:00:00+03:00'))+', '+dateText(date)+'<small>'+dayNames[dayType(model.catalog,date)]+'</small></button>';
    }).join('')+'</div>');
  }

  function recap() {
    return '<div class="stack"><div class="dayStrip">'+icon('calendar-days')+dateText(model.date)+'<span>'+duration(minutes())+'</span></div>'+
      '<table class="rentRecap"><thead><tr><th>Снаряжение</th><th>Кол-во</th><th>Сумма</th></tr></thead><tbody>'+
      selected().map(item=>'<tr><td>'+esc(offerName(item))+'</td><td>'+quantity(item)+'</td><td>'+rub(quantity(item)*price(item))+'</td></tr>').join('')+
      '</tbody></table><div class="row"><h2>Итого</h2><b class="price">'+rub(total())+'</b></div></div>';
  }

  function contacts() {
    modal('Кто получит снаряжение?', '<div class="rentContact">'+
      '<p>По имени и телефону сотрудник найдёт ваш заказ. После оплаты заберите талон с кодом выдачи.</p>'+
      '<div class="rentFields"><label>Имя<input id="guestName" placeholder="Ваше имя" autocomplete="off" '+
      'inputmode="none" maxlength="100" spellcheck="false"></label><label>Телефон<span>+7 '+
      '<input id="guestPhone" type="tel" placeholder="900 000 00 00" maxlength="10" inputmode="none" autocomplete="off"></span></label></div>'+
      '<div class="rentKeys"></div><div class="orderActions"><button class="passSecondary" data-rent="review">К заказу</button>'+
      '<button class="primary" data-rent="card" disabled>'+icon('credit-card')+'Оплатить картой · '+rub(total())+'</button></div></div>');
    const name=$('#guestName'), phone=$('#guestPhone'), keys=$('.rentKeys'), pay=$('[data-rent=card]');
    let active=name, latin=false;
    const key=(value,caption=value)=>'<button data-key="'+value+'">'+caption+'</button>';
    function keyboard(input) {
      active=input;
      const rows=active===phone?['123','456','789','0']:latin
        ? ['QWERTYUIOP','ASDFGHJKL','ZXCVBNM'] : ['ЙЦУКЕНГШЩЗХЪ','ФЫВАПРОЛДЖЭ','ЯЧСМИТЬБЮЁ'];
      keys.classList.toggle('digits',active===phone);
      keys.innerHTML=rows.map((row,i)=>'<div>'+[...row].map(c=>key(c)).join('')+
        (active===phone && i===3?key('delete','⌫'):'')+'</div>').join('')+
        (active===name?'<div>'+key('switch',latin?'АБВ':'ABC')+key('-')+key(' ','Пробел')+
        key('delete','⌫')+key('phone','К телефону')+'</div>':'');
    }
    function validate() {
      phone.value=phone.value.replace(/\D/g,'').slice(0,10);
      pay.disabled=!/^\p{L}[\p{L} ’'-]*$/u.test(name.value.trim()) || !/^\d{10}$/.test(phone.value);
    }
    for (const field of [name,phone]) {
      field.onfocus=()=>keyboard(field);
      field.oninput=validate;
    }
    keys.onpointerdown=e=>e.preventDefault();
    keys.onclick=e=>{
      const value=e.target.closest('button')?.dataset.key;
      if (!value) return;
      if (value==='phone') return phone.focus();
      if (value==='switch') { latin=!latin; return keyboard(name); }
      if (value==='delete') active.value=active.value.slice(0,-1);
      else if (active.value.length<active.maxLength) active.value+=value;
      validate();
      active.focus();
    };
    name.focus();
  }

  document.addEventListener('close',event=>{
    if (event.target===dialog && !dialog.open && dialog.querySelector('.rentContact')) dialog.replaceChildren();
  },true);

  document.addEventListener('click',event=>{
    const button=event.target.closest('button[data-rent]');
    if (!model || !button || button.disabled || screenName!=='rent') return;
    const {rent,id}=button.dataset;
    if (rent==='dates') return dates();
    if (rent==='date') {
      model.date=model.dates[Number(id)];
      dialog.close();
      draw();
    }
    if (rent==='more' || rent==='less') {
      const by=rent==='more'?1:-1;
      if (id==='time') model.period+=by;
      else {
        const item=model.data.offers[Number(id)];
        model.counts.set(key(item),quantity(item)+by);
      }
      draw();
    }
    if (rent==='review' && count()) {
      modal('Проверьте заказ','<div class="stack">'+recap()+
        '<button class="primary action" data-rent="pay">'+icon('credit-card')+
        (model.catalog.pinpad_enabled?'Далее':'К оплате')+' · '+rub(total())+'</button>'+
        '<button class="passSecondary" data-action="close">Изменить заказ</button></div>');
    }
    if (['pay','card'].includes(rent) && count()) {
      const device=snapshot.catalog?.data;
      const card=device?.payment_mode==='acquiring' && device.pinpad_enabled && device.rental_card_enabled;
      if (device && !snapshot.catalog.stale && model.catalog.payment_mode===device.payment_mode &&
          model.catalog.payment_provider===device?.payment_provider && (card || (device.payment_mode==='qr' && rent==='pay'))) {
        if (card && rent==='pay') return contacts();
        const guest=card?{name:$('#guestName').value.trim(),phone:'+7'+$('#guestPhone').value,receipt_phone:'+7'+$('#guestPhone').value}:{};
        if (kioskPayment.start({kind:'rent',amount:total(),pickup_date:model.date,duration_minutes:minutes(),...guest,
          selection:selected().map(item=>({kind:item.kind,id:item.id,quantity:quantity(item)}))})) return;
      }
      paymentNotice('Оплата проката',recap(),'Снаряжение не забронировано.');
    }
  });
  return {show,leave:()=>{model=null;}};
})();
