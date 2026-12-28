'use strict';

const kioskPayment = (() => {
  let current;
  const providers = {tinkoff:'Т-Банк', yookassa:'ЮKassa'};
  const titles = {skipass:'Тариф скипасса', wallet:'Пополнение локеров', rent:'Прокат оборудования', tickets:'Канатная дорога'};
  const done = {skipass:'Скипасс пополнен.',wallet:'Баланс для локеров пополнен.',rent:'Заказ на прокат оформлен.',
    tickets:'Билеты готовы. Откройте их на телефоне на странице результата оплаты.'};
  const link = /^https:\/\/vg-admin\.eskimos\.ski\/api\/v1\/terminal-checkout#[1-9]\d{0,17}\.[a-f0-9]{64}$/;
  const homeButton = '<button class="passSecondary" data-action="home">На главную</button>';
  const pending = ['Завершаем предыдущую операцию','clock',
    'Подождите немного. Если вы уже пытались оплатить заказ, не платите повторно и обратитесь в кассу.'];
  const review = ['Нужно проверить оплату','circle-alert','Не платите повторно. Обратитесь в кассу для проверки заказа.'];
  const cardReasons = {
    card_timeout:['Время ожидания карты истекло','Начните новый заказ. Когда на банковском терминале появится сумма, приложите банковскую карту.'],
    insufficient_funds:['Недостаточно средств','Пополните счёт или используйте другую банковскую карту для нового заказа.'],
    wrong_pin:['Неверный ПИН-код','Проверьте ПИН-код перед новой оплатой или используйте другую банковскую карту.'],
    limit:['Превышен лимит карты','Проверьте лимиты в приложении банка или используйте другую банковскую карту.'],
    expired_card:['Срок действия банковской карты истёк','Для нового заказа используйте другую банковскую карту.'],
    declined:['Банк отклонил оплату','Используйте другую банковскую карту или обратитесь в свой банк.'],
    cancelled:['Оплата отменена','Чтобы начать заново, выберите услугу на главном экране.'],
    not_started:['Оплата не началась','Начните новый заказ. Если проблема повторится, обратитесь в кассу.']
  };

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

  function finish(session, state, reason) {
    clearInterval(session.clock);
    clearTimeout(session.poll);
    session.phase='end';
    if (state==='cancelled' && session.mode==='acquiring') {
      const [heading,hint] = typeof reason==='string' && Object.hasOwn(cardReasons,reason)
        ? cardReasons[reason] : ['Оплата не прошла','Вы можете начать новый заказ или обратиться в кассу.'];
      notice(session,heading,'circle-x',hint,'<button class="primary" data-action="home">Новый заказ</button>');
      activity();
      return;
    }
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
      pinpad_unavailable:['Оплата картой недоступна','cloud-off','Банковский терминал не готов. Деньги не списаны. Обратитесь в кассу.'],
      printer_unavailable:['Печать недоступна','printer','Принтер не готов. Деньги не списаны. Обратитесь в кассу.'],
      print_missing:['Проверьте печать','circle-alert',done[session.kind]+' Не удалось подтвердить печать. Не платите повторно. Обратитесь в кассу с номером заказа.'],
      topup_pending:['Оплата получена','circle-alert','Подтверждение пополнения задерживается. Не платите повторно. Покажите номер заказа в кассе.'],
      processing:['Оплата получена','clock','Заказ ещё обрабатывается. Не платите повторно. Если возникнут вопросы, обратитесь в кассу.'],
      payment_pending:pending,
      review
    };
    const actions = state==='card_expired' || state==='wallet_rejected'
      ? '<div class="orderActions">'+homeButton+'<button class="primary" data-checkout="storage">К выбору суммы</button></div>'
      : homeButton;
    notice(session, ...(Object.hasOwn(messages,state) ? messages[state] : review),actions);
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

  function showDelivery(session, index) {
    const row=session.codes[index];
    if (!row) return;
    const rent=session.kind==='rent', count=session.codes.length;
    const label=rent?'Код выдачи':'Билет '+(index+1)+' из '+count;
    const qr=qrcode(0,'M');
    qr.addData(row.code);
    qr.make();
    session.phase='end';
    session.index=index;
    render(session, rent?'Прокат оплачен':'Билеты готовы',
      '<div class="checkoutQR"><img alt="'+label+'" src="'+qr.createDataURL(8,32)+'"></div>'+
      '<div class="deliveryText"><b>'+label+'</b><strong>'+esc(row.title)+'</strong><code>'+
      esc(row.code.replace(/^rent_order:/,''))+'</code><p>'+
      (rent?'Покажите этот код сотруднику проката.':'Каждый билет содержит отдельный код для прохода.')+
      ' Если бумага не вышла, обратитесь в кассу.</p></div>',
      (count>1?'<div class="deliveryNav"><button class="passSecondary" data-checkout="prev" '+(!index?'disabled':'')+'>'+
        icon('chevron-left')+'Назад</button><button class="primary" data-checkout="next" '+(index===count-1?'disabled':'')+
        '>Далее'+icon('chevron-right')+'</button></div>':'')+homeButton);
    activity();
  }

  function offerPrint(session) {
    session.phase='end';
    const rent=session.kind==='rent';
    if (!session.pages) {
      notice(session,'Оплата прошла','circle-check',done[session.kind]+' На бумаге будут данные покупки и ссылка на чек.',
        '<button class="primary" data-checkout="print">'+icon('printer')+'Распечатать QR-код чека</button>'+homeButton);
      activity();
      return;
    }
    notice(session,'Оплата прошла','circle-check',
      (rent?'Заказ на прокат оформлен.':'Билеты готовы.')+' Можно забрать бумажную копию или открыть заказ на телефоне.',
      '<button class="primary" data-checkout="print">'+icon('printer')+(rent?'Распечатать талон':'Распечатать билеты')+'</button>'+homeButton);
    activity();
  }

  async function printOrder(session) {
    if (session.printRequested) return;
    session.printRequested=true;
    session.phase='printing';
    clearInterval(session.clock);
    clearTimeout(session.poll);
    activity();
    const rent=session.kind==='rent', single=session.pages===1;
    const what=!session.pages?'данные покупки':rent?'талон проката':single?'билет':'билеты';
    notice(session,'Печатаем '+what,'printer','Оплата прошла. Дождитесь окончания печати.');
    const result=await send('print',{request_id:session.id},session.pinpadTopup?30000:90000);
    if (current!==session) return;
    session.phase='end';
    const combined=rent && session.purchase && result.sent===1;
    // Keep accepting two sheets while the previous local print service is in use.
    const ok=result.print_state==='queued' && (combined || result.sent===session.pages+Number(session.purchase));
    const receiptHint=result.receipt_pending
      ? 'Чек формируется. Сканируйте QR-код под заголовком «ЧЕК». Страница обновится автоматически.'
      : 'Откройте чек по QR-коду под заголовком «ЧЕК».';
    if (!session.pages) {
      notice(session,ok?'Заберите данные покупки':'Проверьте печать',ok?'printer':'circle-alert',
        done[session.kind]+' '+(ok?receiptHint:'Не платите повторно. Если бумага не вышла, обратитесь в кассу с номером заказа.'),homeButton);
      activity();
      return;
    }
    const hint=ok ? (combined?'Покажите верхний QR-код сотруднику проката.':
      rent?'Покажите QR-код на талоне сотруднику проката.':
      single?'Для прохода поднесите код билета к сканеру турникета.':'Заберите все билеты. Всего — '+session.pages+'. Для прохода используйте код каждого билета.')+
      (session.purchase?' '+receiptHint:' Если бумага не вышла, обратитесь в кассу.') :
      combined?'Покажите талон сотруднику проката. За чеком обратитесь в кассу. Не платите повторно.':
      'Заказ оплачен. Не платите повторно. Если вы получили не все документы, обратитесь в кассу с номером заказа.'+(session.mode==='qr'?' Заказ доступен на телефоне.':'');
    const fallback=session.codes?'<button class="'+(ok?'passSecondary':'primary')+'" data-checkout="codes">'+
      icon('qr-code')+(rent?'Показать код выдачи':'Показать билеты')+'</button>':'';
    notice(session,ok?'Заберите '+what:'Проверьте печать',ok?'printer':'circle-alert',hint,
      fallback+(ok?'<button class="primary" data-action="home">Готово</button>':homeButton));
    activity();
  }

  function deliver(session, rows, print) {
    const pattern=session.kind==='rent'?/^rent_order:RNT-[A-Z0-9]{20}$/:/^[A-Z0-9]{16}$/;
    if (!Array.isArray(rows) || rows.length!==session.count ||
        rows.some(r=>typeof r?.title!=='string' || typeof r.code!=='string' || !pattern.test(r.code)) ||
        new Set(rows.map(r=>r.code)).size!==rows.length) return finish(session,'review');
    session.codes=rows;
    if (print) return printOrder(session);
    try { showDelivery(session,0); } catch { finish(session,'review'); }
  }

  function showTopupProgress(session) {
    // Keep this guest's session until we can print or give a definite handoff.
    const started=Date.now();
    const what=session.kind==='wallet'?'Пополняем баланс локеров':'Пополняем скипасс';
    notice(session,'Оплата получена','loader',what+'…<br>Дождитесь печати. Не платите повторно.');
    const progress=$('.checkoutState [role=status]');
    let delayed=false;
    session.clock=setInterval(()=>{
      if (current!==session || session.phase!=='processing') return;
      const elapsed=Math.floor((Date.now()-started)/1000);
      if (elapsed>=90) return finish(session,'topup_pending');
      if (elapsed>=12 && !delayed) {
        delayed=true;
        progress.innerHTML='Ждём подтверждения пополнения. Затем распечатаем данные покупки.<br>Не платите повторно.';
      }
    },1000);
  }

  function wait(session) {
    const topup=session.pinpadTopup && session.phase==='processing';
    session.poll = setTimeout(async()=>{
      if(current!==session) return;
      const version=session.version;
      const result=await send('status',{request_id:session.id});
      if(current===session && version===session.version && session.phase!=='end') update(session,result);
    },topup?1500:session.phase==='ready'?2500:3500);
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
      if (session.pinpadTopup && previous==='processing') return wait(session);
      if (++session.errors>3) return finish(session,'review');
      return wait(session);
    }
    session.errors=0;
    if (state==='payment_pending' && previous==='starting' && session.mode==='acquiring') return finish(session,state);
    if (['pinpad_unavailable','printer_unavailable'].includes(state) && previous==='starting') return finish(session,state);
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
    session.purchase=result.purchase_print===true && result.print_available===true;
    if (state==='ready') {
      if (session.mode!=='qr' || !link.test(result.url) || !Number.isInteger(result.remaining))
        return finish(session,'review');
      if (previous!=='ready') {
        try { showCode(session,result); } catch { return cancel(session); }
      }
    } else if (state==='fulfilled' && session.purchase && !session.pages) {
      clearInterval(session.clock);
      return session.mode==='acquiring'?printOrder(session):offerPrint(session);
    } else if (state==='fulfilled' && session.pinpadTopup) {
      return finish(session,'print_missing');
    } else if (state==='fulfilled' && session.count) {
      return deliver(session,result.delivery,result.print_available===true);
    } else if (state==='fulfilled' && session.pages && session.mode==='qr' && result.print_available===true) {
      clearInterval(session.clock);
      return offerPrint(session);
    } else if (['pending','processing'].includes(state)) {
      if (previous!==state) {
        clearInterval(session.clock);
        if (session.pinpadTopup && state==='processing') showTopupProgress(session);
        else if (session.count) notice(session,'Оплата получена','clock','Дождитесь оформления заказа. Не платите повторно.');
        else if (state==='pending') notice(session,'Ожидаем оплату','smartphone',
          session.paperOffer?'Завершите оплату на телефоне. Для печати дождитесь подтверждения на этом экране.':
            'Завершите оплату на телефоне. Возврат на главную не отменяет заказ.',homeButton);
        else notice(session,'Оплата получена','clock','Завершаем оформление заказа. Не платите повторно.',homeButton);
      }
    } else return finish(session,state,result.reason);
    if (session.phase!=='cancelling') wait(session);
  }

  async function preview(item, scan_id) {
    const data=snapshot.catalog?.data;
    const mode=data?.payment_mode, provider=data?.payment_provider??null;
    if (!scan_id || !['qr','acquiring'].includes(mode)) return {state:'unchanged'};
    const basket={...item,request_id:crypto.randomUUID(),mode,provider};
    const result=await send('preview',{...basket,scan_id},data.pinpad_enabled?35000:16000);
    if (result.state==='unavailable') {
      return paymentHold(result.reason) || ['pinpad','card_expired'].includes(result.reason)
        ? {state:'unavailable',reason:result.reason} : {state:'unavailable'};
    }
    if (result.state==='unchanged') return {state:'unchanged',basket};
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
      mode==='acquiring' && provider===null && (data.pinpad_enabled===true || !['rent','tickets'].includes(item.kind)))) return false;
    if (item.kind==='rent' && (mode==='acquiring'
      ? !data.rental_card_enabled || !item.name || !item.phone : item.name || item.phone)) return false;
    if (item.request_id && (item.mode!==data.payment_mode || item.provider!==(data.payment_provider??null))) return false;
    const tickets=item.kind==='tickets'?item.tickets.reduce((n,t)=>n+t.quantity,0):0;
    const session=current={id:item.request_id||crypto.randomUUID(),kind:item.kind,amount:item.amount,mode,provider,
      pinpadTopup:mode==='acquiring' && data.pinpad_enabled===true && ['skipass','wallet'].includes(item.kind),
      pages:item.kind==='rent'?1:tickets,
      paperOffer:mode==='qr' && data.guest_printer===true && (item.kind==='rent' || tickets>0 && tickets<=50),
      count:mode==='acquiring'?(item.kind==='rent'?1:tickets):0,
      trip:tickets?dateText(item.visit_date)+' · Билетов — '+tickets:null,
      phase:'starting',deadline:Date.now()+300000,version:0,errors:0};
    activity();
    if (mode==='acquiring') notice(session,'Оплата картой','credit-card',
      'Дождитесь суммы на банковском терминале, проверьте её и приложите банковскую карту.');
    else if (item.offer) notice(session,'Обновляем скипасс','loader','Проверяем данные карты…');
    else notice(session,'Готовим QR-код','qr-code','Проверяем стоимость заказа…');
    send('start',{...item,request_id:session.id,mode,provider},mode==='qr'?16000:160000)
      .then(result=>{ if(current===session) update(session,result); });
    return true;
  }

  document.addEventListener('click',e=>{
    const step=e.target.closest('[data-checkout]')?.dataset.checkout;
    if (current?.phase==='end' && step==='print') return printOrder(current);
    if (current?.phase==='end' && current.codes && step==='codes') return showDelivery(current,0);
    if (current?.phase==='end' && current.codes && ['prev','next'].includes(step)) {
      showDelivery(current,current.index+(step==='prev'?-1:1));
    }
    if (e.target.closest('[data-checkout="storage"]') && current?.kind==='wallet' && current.phase==='end') {
      openView('storage',current.amount);
    }
    if (e.target.closest('[data-checkout="cancel"]')) cancel(current);
  });
  document.addEventListener('cancel',e=>{ if (current) e.preventDefault(); },true);
  function paymentHold(reason) {
    return reason==='payment_review' ? review : reason==='payment_pending' ? pending : null;
  }

  return {preview,start,leave,paymentHold,active:()=>!!current,busy:()=>!!current && current.phase!=='end'};
})();
