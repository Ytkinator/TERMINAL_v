'use strict';

const kioskPayment = (() => {
  let current;
  const providers = {tinkoff:'Т-Банк', yookassa:'ЮKassa'};
  const titles = {skipass:'Тариф скипасса', wallet:'Пополнение локеров', rent:'Прокат оборудования', tickets:'Канатная дорога'};
  const done = {skipass:'Скипасс пополнен.',wallet:'Баланс для локеров пополнен.',rent:'Заказ на прокат оформлен.',
    tickets:'Билеты готовы. Откройте их на телефоне на странице результата оплаты.'};
  const link = /^https:\/\/vg-admin\.eskimos\.ski\/api\/v1\/terminal-checkout#[1-9]\d{0,17}\.[a-f0-9]{64}$/;
  const homeButton = '<button class="passSecondary" data-action="home">На главную</button>';

  function send(action, body, timeout=16000) {
    return get('/api/vg/checkout/'+action, {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body), signal:AbortSignal.timeout(timeout)});
  }

  function leave() {
    if (!current) return;
    clearTimeout(current.poll);
    clearInterval(current.clock);
    if (current.phase==='ready') send('status', {request_id:current.id,cancel:true});
    current = null;
  }

  function render(session, heading, body, button='') {
    modal(heading,'<div class="checkout"><div class="checkoutTotal"><span>'+titles[session.kind]+
      (session.trip?'<small>'+esc(session.trip)+'</small>':'')+
      (session.ref?'<small>Заказ № '+session.ref+'</small>':'')+'</span><strong>'+rub(session.amount)+
      '</strong></div>'+body+button+'</div>', false);
  }

  function notice(session, heading, glyph, hint, button='') {
    render(session, heading,'<div class="checkoutState">'+icon(glyph)+'<p role="status">'+hint+'</p></div>',button);
  }

  function finish(session, state) {
    clearInterval(session.clock);
    clearTimeout(session.poll);
    session.phase='end';
    const messages = {
      fulfilled:['Оплата прошла','circle-check',done[session.kind]],
      cancelled:['Оплата отменена','circle-x','Для нового заказа выберите услугу на главном экране.'],
      expired:['Время оплаты истекло','clock','Если вы уже оплатили заказ, обратитесь в кассу.'],
      card_expired:['Срок действия скипасса истёк','circle-alert','Для продления обратитесь в кассу. Вы можете пополнить другой действующий скипасс. Деньги не списаны.'],
      wallet_rejected:['Не удалось подтвердить пополнение','circle-alert','Проверьте сумму и скипасс. Если ошибка повторится, обратитесь в кассу.'],
      changed:['Условия заказа изменились','refresh-cw','Проверьте тариф и сумму перед новым заказом.'],
      conflict:['Настройки изменились','refresh-cw','Выберите услугу заново через пару минут.'],
      failed:['Не удалось завершить заказ','circle-alert','Если деньги списаны, не платите повторно. Обратитесь в кассу.'],
      unavailable:['Оплата недоступна','cloud-off','Не удалось получить ссылку. Попробуйте позже или обратитесь в кассу.'],
      processing:['Оплата получена','clock','Заказ ещё обрабатывается. Не платите повторно. Если возникнут вопросы, обратитесь в кассу.'],
      review:['Нужно проверить оплату','circle-alert','Не платите повторно. Обратитесь в кассу для проверки заказа.']
    };
    const actions = state==='card_expired' || state==='wallet_rejected'
      ? '<div class="orderActions">'+homeButton+'<button class="primary" data-checkout="storage">К выбору суммы</button></div>'
      : homeButton;
    notice(session, ...(messages[state] || messages.review),actions);
    activity();
  }

  function showCode(session, result) {
    const qr = qrcode(0,'M');
    qr.addData(result.url);
    qr.make();
    render(session,'Оплата по QR-коду',
      '<p>Наведите камеру телефона на код и&nbsp;завершите оплату на&nbsp;телефоне.</p>'+
      '<div class="checkoutQR"><img alt="QR-код для оплаты" src="'+qr.createDataURL(8,32)+'"></div>'+
      '<div class="checkoutProvider"><b>'+providers[session.provider]+'</b><span>'+icon('timer')+
      '<time></time></span></div>',
      '<button class="passSecondary" data-checkout="cancel">Отменить заказ</button>');
    session.until=Date.now()+Math.min(result.remaining,180)*1000;
    const tick=()=>{
      if (current!==session || session.phase!=='ready') return;
      const seconds=Math.max(0,Math.ceil((session.until-Date.now())/1000));
      if (!seconds) return cancel(session,true);
      $('.checkoutProvider time').textContent=Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0');
    };
    session.clock=setInterval(tick,500);
    tick();
  }

  function wait(session) {
    session.poll = setTimeout(async()=>{
      if(current!==session) return;
      const version=session.version;
      const result=await send('status',{request_id:session.id});
      if(current===session && version===session.version) update(session,result);
    },session.phase==='ready'?2500:3500);
  }

  async function cancel(session, expired=false) {
    if (session?.phase!=='ready') return;
    session.version++;
    session.phase='cancelling';
    clearInterval(session.clock);
    clearTimeout(session.poll);
    notice(session,'Проверяем заказ','loader','Одну минуту…');
    const result=await send('status',{request_id:session.id,cancel:true});
    if (session!==current) return;
    if (result.state==='cancelled') return expired?finish(session,'expired'):openView('home');
    if (!result.state || result.state==='ready') return finish(session,'review');
    update(session,result);
  }

  function update(session, result) {
    const state=result.state;
    const previous=session.phase;
    if (Date.now()>session.deadline) return finish(session,previous==='processing'?'processing':'review');
    if (['unavailable',undefined].includes(state)) {
      if (previous==='starting' && session.mode==='qr') return finish(session,'unavailable');
      if (++session.errors>3) return finish(session,'review');
      return wait(session);
    }
    session.errors=0;
    if (state==='changed' && previous==='starting' && result.reason==='card_expired') return finish(session,'card_expired');
    if (state==='changed' && previous==='starting' && session.kind==='wallet') {
      return finish(session,result.reason==='card_expired'?'card_expired':'wallet_rejected');
    }
    if (['changed','conflict'].includes(state)) return finish(session,previous==='starting'?state:'review');
    if (result.amount!==session.amount || result.mode!==session.mode ||
        (result.provider??null)!==session.provider || !Number.isSafeInteger(result.reference) ||
        (session.ref && session.ref!==result.reference)) return finish(session,'review');
    session.ref=result.reference;
    session.phase=state;
    if (state==='ready') {
      if (session.mode!=='qr' || !link.test(result.url) || !Number.isInteger(result.remaining))
        return finish(session,'review');
      if (previous!=='ready') {
        try { showCode(session,result); } catch { return cancel(session); }
      }
    } else if (['pending','processing'].includes(state)) {
      clearInterval(session.clock);
      if (previous!==state) {
        if (state==='pending') notice(session,'Ожидаем оплату','smartphone',
          'Завершите оплату на телефоне. Возврат на главную не отменяет заказ.',homeButton);
        else notice(session,'Оплата получена','clock','Завершаем оформление заказа. Не платите повторно.',homeButton);
      }
    } else return finish(session,state);
    if (session.phase!=='cancelling') wait(session);
  }

  async function preview(item, scan_id) {
    const data=snapshot.catalog?.data;
    const mode=data?.payment_mode, provider=data?.payment_provider??null;
    if (!scan_id || !['qr','acquiring'].includes(mode)) return {state:'unchanged'};
    const basket={...item,request_id:crypto.randomUUID(),mode,provider};
    const result=await send('preview',{...basket,scan_id});
    if (['renewal','rule_change'].includes(result.state) && /^\d{4}-\d{2}-\d{2}$/.test(result.until) && result.offer) {
      return {...result, basket:{...basket,offer:result.offer}};
    }
    return ['renewal','rule_change'].includes(result.state)?{state:'unavailable'}:result;
  }

  function start(item) {
    if (current) return true;
    const data=snapshot.catalog?.data;
    const mode=data?.payment_mode, provider=data?.payment_provider??null;
    if (snapshot.catalog?.stale || !(mode==='qr' && Object.hasOwn(providers,provider) ||
      mode==='acquiring' && provider===null && !['rent','tickets'].includes(item.kind))) return false;
    if (item.offer && (item.mode!==mode || item.provider!==provider)) return false;
    const session=current={id:item.request_id||crypto.randomUUID(),kind:item.kind,amount:item.amount,mode,provider,
      trip:item.kind==='tickets'?dateText(item.visit_date)+' · Билетов — '+item.tickets.reduce((n,t)=>n+t.quantity,0):null,
      phase:'starting',deadline:Date.now()+300000,version:0,errors:0};
    activity();
    if (item.offer) notice(session,'Обновляем скипасс','loader','Проверяем данные карты…');
    else if (mode==='qr') notice(session,'Готовим QR-код','qr-code','Проверяем стоимость заказа…');
    else notice(session,'Оплата картой','credit-card','Следуйте инструкциям на банковском терминале.');
    send('start',{...item,request_id:session.id,mode,provider},mode==='qr'?16000:80000)
      .then(result=>{ if(current===session) update(session,result); });
    return true;
  }

  document.addEventListener('click',e=>{
    if (e.target.closest('[data-checkout="storage"]') && current?.kind==='wallet' && current.phase==='end') {
      openView('storage',current.amount);
    }
    if (e.target.closest('[data-checkout="cancel"]')) cancel(current);
  });
  document.addEventListener('cancel',e=>{ if (current) e.preventDefault(); },true);
  return {preview,start,leave,busy:()=>!!current && current.phase!=='end'};
})();
