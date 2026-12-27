'use strict';

(() => {
  const box = document.getElementById('booking');
  const body = document.getElementById('book-body');
  const footer = document.getElementById('book-footer');
  const back = document.getElementById('book-back');
  const home = document.getElementById('book-home');
  const title = document.getElementById('book-title');
  const errors = {
    offline: 'Нет связи со школой. Попробуйте ещё раз чуть позже.',
    changed: 'Расписание или условия оплаты изменились. Выберите занятие заново.',
    unavailable: 'Запись на это занятие сейчас недоступна. Выберите другое время.',
    expired: 'Время ожидания истекло. Выберите занятие снова.',
    invalid_scan: 'Не удалось прочитать абонемент. Нужен QR-код абонемента школы.',
    reader: 'Считыватель недоступен. Обратитесь к администратору.',
    declined: 'Школа не подтвердила запись по абонементу. Проверьте срок действия, тип занятия и остаток у администратора.',
    duplicate: 'По этому абонементу уже есть запись в группу. Дополнительное место не оформлено.',
    uncertain: 'Ответ об оплате не получен. Не сканируйте абонемент повторно. Проверьте запись у администратора.',
    busy: 'Предыдущая оплата ещё обрабатывается. Подождите немного.',
  };
  let context, ticket, idle, poll, generation = 0, paying = false;
  const money = n => new Intl.NumberFormat('ru-RU').format(n) + ' ₽';
  const dateLabel = value => new Date(value + 'T12:00:00').toLocaleDateString('ru-RU',
    {weekday: 'short', day: 'numeric', month: 'short'});
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function button(text, fn, cls = '') {
    const b = el('button', text, cls);
    b.type = 'button';
    b.onclick = fn;
    return b;
  }
  function portrait(index) {
    const img = new Image();
    img.alt = '';
    img.src = '/team/' + index + '.jpg';
    return img;
  }
  function options(values, selection, text, action, cls = '') {
    const row = el('div', '', 'choices ' + cls);
    for (const value of values) {
      const item = button(text(value), () => action(value));
      item.setAttribute('aria-pressed', String(value === selection));
      row.append(item);
    }
    return row;
  }

  async function api(action, data) {
    const response = await fetch('/lessons/' + action, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
      signal: AbortSignal.timeout(action === 'confirm' ? 20000 : 45000),
    });
    const result = await response.json();
    if (!response.ok || result.error) throw new Error(result.error || 'offline');
    return result;
  }

  function cancelTicket() {
    if (ticket) api('cancel', {ticket}).catch(() => {});
    ticket = null;
  }
  function reset() {
    clearTimeout(idle);
    if (box.open && !paying) idle = setTimeout(() => box.close(), 75000);
  }
  function screen(caption, previous) {
    generation++;
    clearTimeout(poll);
    poll = null;
    title.textContent = caption;
    box.classList.remove('compact');
    back.hidden = !previous;
    back.onclick = previous || null;
    home.disabled = paying;
    body.replaceChildren();
    footer.replaceChildren();
    body.scrollTop = 0;
    reset();
    return generation;
  }
  function message(text, cls = 'book-note') { body.append(el('p', text, cls)); }
  function problem(error, retry) {
    cancelTicket();
    const code = error.message;
    screen(code === 'uncertain' ? 'Проверьте запись' : 'Запись не подтверждена');
    box.classList.add('compact');
    message(errors[code] || errors.unavailable, 'book-result');
    if (retry && !['uncertain', 'duplicate', 'declined'].includes(code)) {
      footer.append(button('Вернуться к выбору', retry, 'primary'));
    }
    footer.append(button('Закрыть', () => box.close()));
  }
  async function load(caption, previous, action, input, render, retry = previous) {
    const stamp = screen(caption, previous);
    message('Загружаем данные школы…', 'book-result');
    try {
      const response = await api(action, input);
      if (stamp === generation && box.open) render(response);
    } catch (e) {
      if (stamp === generation && box.open) problem(e, retry);
    }
  }

  function begin(kind, photo = null) {
    context = {kind, photo};
    if (profile.open) profile.close();
    box.showModal();
    scheduleRotation();
    catalog();
  }

  function catalog(date = context.date) {
    cancelTicket();
    const {kind} = context;
    const caption = kind === 'group' ? 'Групповые занятия' : 'Индивидуальные занятия';
    const list = () => catalog(date);
    load(caption, null, 'catalog', {kind, date}, data => {
      context.date = data.date;
      context.dates = data.dates;
      const draw = () => {
        screen(caption);
        if (context.photo != null) {
          const chosen = el('div', '', 'chosen');
          chosen.append(portrait(context.photo), el('strong', profiles[context.photo].name),
            button('Все инструкторы', () => { context.photo = null; draw(); }));
          body.append(chosen);
        }
        const tabs = ['individual', 'group'];
        body.append(options(tabs, kind, v => v === 'individual' ? 'Индивидуально' : 'В группе', value => {
          if (value !== kind) { context.kind = value; context.date = null; catalog(); }
        }, 'tabs'));
        if (!data.dates.length) return message('Сейчас школа не предлагает занятий этого вида.');
        body.append(el('h2', 'Дата занятия'), options(data.dates, data.date, dateLabel, v => catalog(v), 'days'));
        const items = data.items.filter(item => context.photo == null || item.photo === context.photo);
        body.append(el('h2', kind === 'group' ? 'Выберите группу' : 'Выберите инструктора'));
        if (!items.length) return message('На эту дату нет доступных занятий. Выберите другую дату или инструктора.');
        const grid = el('div', '', kind === 'group' ? 'book-groups' : 'book-trainers');
        for (const item of items) {
          if (kind === 'individual') {
            const b = button('', () => lesson(item));
            if (item.photo != null) b.append(portrait(item.photo));
            b.append(el('span', item.name));
            grid.append(b);
          } else {
            const b = button('', () => quote({kind, id: item.id, date: data.date, start: item.time,
              trainerId: item.trainerId}, () => catalog()));
            b.disabled = item.full || item.free;
            const detail = el('div');
            detail.append(el('strong', item.title), el('small', [item.trainer, item.sport,
              item.duration + ' мин'].filter(Boolean).join(' · ')));
            b.append(el('strong', item.time), detail, el('span', item.full ? 'Мест нет' : item.free ?
              'У администратора' : item.places == null ? 'Выбрать' : 'Мест: ' + item.places));
            grid.append(b);
          }
        }
        body.append(grid);
      };
      draw();
    }, list);
  }

  function lesson(item) {
    const choice = {id: item.id, date: context.date, kind: 'individual', child: false, count: 1};
    const list = () => catalog();
    load('Время занятия', list, 'options', choice, info => {
      if (info.trainer !== item.name) return problem(new Error('changed'), list);
      const draw = () => {
        const y = body.scrollTop;
        screen('Время занятия', list);
        const head = el('div', '', 'chosen');
        if (item.photo != null) head.append(portrait(item.photo));
        head.append(el('strong', item.name), el('span', dateLabel(choice.date)));
        body.append(head, options(context.dates, choice.date, dateLabel, v => {
          context.date = v;
          lesson(item);
        }, 'days'));
        const starts = Object.keys(info.slots);
        if (!info.sports.length || !starts.length) return message('Свободного времени нет. Выберите другую дату или инструктора.');
        const sport = info.sports.find(s => s.id === choice.sport) || info.sports[0];
        const style = sport.styles.find(s => s.value === choice.style) || sport.styles[0];
        Object.assign(choice, {sport: sport.id, style: style.value});
        const fields = el('div', '', 'book-fields');
        function field(name, controls) {
          const fieldBox = el('div');
          fieldBox.append(el('h2', name), controls);
          fields.append(fieldBox);
        }
        field('Снаряжение', options(info.sports, sport, v => v.title, v => {
          choice.sport = v.id; choice.style = null; draw();
        }));
        if (sport.styles.length > 1) field('Вид занятия', options(sport.styles, style, v => v.label, v => {
          choice.style = v.value; draw();
        }));
        field('Возраст', options([false, true], choice.child, v => v ? 'Ребёнок' : 'Взрослый',
          v => { choice.child = v; draw(); }));
        if (info.maxStudents > 1) field('Количество учеников', options(
          Array.from({length: info.maxStudents}, (_, i) => i + 1), choice.count, String,
          v => { choice.count = v; draw(); }));
        body.append(fields, el('h2', 'Начало занятия'), options(starts, choice.start, String, v => {
          choice.start = v; choice.end = info.slots[v][0]; draw();
        }));
        if (choice.start) {
          body.append(el('h2', 'До какого времени'), options(info.slots[choice.start], choice.end, String,
            v => { choice.end = v; draw(); }));
        }
        if (info.note) message(info.note);
        const next = button(choice.end ? 'Далее · ' + choice.start + ' – ' + choice.end : 'Выберите время начала',
          () => quote(choice, draw), 'primary');
        next.disabled = !choice.end;
        footer.append(next);
        body.scrollTop = y;
      };
      draw();
    });
  }

  function summary(data) {
    const card = el('div', '', 'book-summary');
    card.append(el('h2', data.title || data.trainer),
      el('strong', dateLabel(data.date) + ' в ' + data.start + ' · ' + data.duration + ' мин'),
      el('div', [data.title && data.trainer, data.sport, data.style,
        data.count && (data.child ? 'Ребёнок' : 'Взрослый'), data.count && 'Учеников: ' + data.count]
        .filter(Boolean).join(' · ')));
    body.append(card);
  }
  function quote(choice, previous) {
    cancelTicket();
    load('Проверьте занятие', previous, 'quote', choice, data => {
      ticket = data.ticket;
      screen('Проверьте занятие', previous);
      box.classList.add('compact');
      summary(data);
      if (data.description) message(data.description);
      if (data.note) message(data.note);
      footer.append(button('Записаться · ' + money(data.amount), () => methods(data, choice, previous), 'primary'));
    });
  }
  function methods(data, choice, previous) {
    const refresh = () => quote(choice, previous);
    screen('Как хотите оплатить?', refresh);
    box.classList.add('compact');
    summary(data);
    const list = el('div', '', 'pay-options');
    if (data.methods.includes('online')) {
      const online = button('По QR-коду', () => qr(data, refresh), 'pay-qr');
      online.append(el('small', 'Завершить запись на телефоне · ' + money(data.amount)));
      list.append(online);
    }
    if (data.methods.includes('abonement')) {
      const pass = button('Абонементом', () => scan(data, refresh), 'pay-card');
      pass.append(el('small', 'Поднести QR-код к считывателю'));
      list.append(pass);
    }
    body.append(list);
    message('Запись появится после подтверждения оплаты школой.');
  }
  function qr(data, refresh) {
    cancelTicket();
    screen('Оплата по QR-коду', refresh);
    summary(data);
    const code = qrcode(0, 'M');
    code.addData(data.url);
    code.make();
    const canvas = el('canvas');
    const n = code.getModuleCount();
    canvas.width = canvas.height = (n + 8) * 8;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = 'white';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = '#122e58';
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
      if (code.isDark(y, x)) ctx.fillRect((x + 4) * 8, (y + 4) * 8, 8, 8);
    }
    body.append(canvas);
    message('Наведите камеру телефона на код. Откроется запись на сайте школы. ' +
      (data.kind === 'individual' ? 'Проверьте вид занятия, возраст и число учеников. ' : '') +
      'Введите контакты и оплатите на телефоне. Место пока не забронировано.');
  }
  function scan(data, refresh) {
    load('Оплата абонементом', refresh, 'arm', {ticket}, () => {
      const stamp = screen('Оплата абонементом', refresh);
      box.classList.add('compact');
      summary(data);
      message('Поднесите QR-код абонемента к считывателю терминала', 'book-result');
      message('После считывания подтвердите запись на экране. До подтверждения списания не будет.');
      const read = async () => {
        if (stamp !== generation || !box.open) return;
        try {
          const result = await api('read', {ticket});
          if (stamp !== generation || !box.open) return;
          if (result.test) {
            ticket = null;
            screen('Считыватель работает');
            box.classList.add('compact');
            message('Тестовый код прочитан. Записи и списания не было.', 'book-result');
            footer.append(button('Готово', () => box.close(), 'primary'));
            return;
          }
          if (!result.scanned) { poll = setTimeout(read, 320); return; }
          screen('Код считан', refresh);
          box.classList.add('compact');
          summary(data);
          message('Школа проверит абонемент. Если он подходит, спишется одно занятие или ' +
            data.duration + ' мин по условиям абонемента.');
          footer.append(button('Записаться и списать', () => confirmBooking(data), 'primary'));
          clearTimeout(idle);
          idle = setTimeout(() => box.close(), 22000);
        } catch (e) {
          if (stamp === generation && box.open) problem(e, refresh);
        }
      };
      read();
    });
  }
  async function confirmBooking(data) {
    if (paying || !ticket) return;
    const current = ticket;
    ticket = null;
    paying = true;
    screen('Проверяем абонемент');
    message('Дождитесь ответа школы…', 'book-result');
    try {
      const result = await api('confirm', {ticket: current});
      if (result.booked !== true) throw new Error('uncertain');
      paying = false;
      screen('Вы записаны');
      box.classList.add('compact');
      summary(data);
      message('Школа подтвердила оплату абонементом.', 'book-result');
      footer.append(button('Готово', () => box.close(), 'primary'));
      clearTimeout(idle);
      idle = setTimeout(() => box.close(), 15000);
    } catch (e) {
      paying = false;
      problem(errors[e.message] ? e : new Error('uncertain'));
    }
  }

  for (const b of document.querySelectorAll('nav [data-kind]')) b.onclick = () => begin(b.dataset.kind);
  document.getElementById('book-profile').onclick = () => begin('individual', selected);
  home.onclick = () => box.close();
  box.addEventListener('cancel', event => { if (paying) event.preventDefault(); });
  box.addEventListener('pointerdown', () => { if (!poll && !ticket) reset(); });
  body.addEventListener('scroll', () => { if (!poll && !ticket && back.onclick) reset(); });
  box.addEventListener('close', () => {
    generation++;
    clearTimeout(idle);
    clearTimeout(poll);
    cancelTicket();
    context = null;
    body.replaceChildren();
    footer.replaceChildren();
    back.onclick = null;
    scheduleRotation();
  });
})();
