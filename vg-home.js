'use strict';

const $ = selector => document.querySelector(selector);
const icon = name => '<i data-lucide="' + name + '"></i>';
const esc = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
const rub = n => Number(n).toLocaleString('ru-RU') + ' ₽';
const photo = name => '<img class="photo" alt="" src="/images/vg/centenary-' + name + '.webp">';
const title = (name, tools = '') => '<div class="title"><h1>' + name + '</h1>' + tools + '</div>';
const home = $('#home'), inside = $('#inside'), dialog = $('#dialog');
const clock = opts => new Intl.DateTimeFormat('ru-RU', {timeZone:'Europe/Moscow', ...opts});
const day = clock({weekday:'long', day:'numeric', month:'long'});
const time = clock({hour:'2-digit', minute:'2-digit'});
const localDate = new Intl.DateTimeFormat('sv-SE', {timeZone:'Europe/Moscow', year:'numeric', month:'2-digit', day:'2-digit'});
const today = () => localDate.format(new Date());
const dateLabel = clock({day:'numeric', month:'long'});
const stamp = clock({day:'numeric',month:'numeric',hour:'2-digit',minute:'2-digit'});
const dayNames = {working:'Будний день',weekend:'Выходной день',holiday:'Праздничный день'};
const dateText = value => dateLabel.format(new Date(value+'T12:00:00+03:00'));
function dayType(catalog, date) {
  return catalog?.day_types_calendar?.find(row => row.date === date)?.type;
}
let screenName = 'home', idle, snapshot = {}, waitingView, viewedDate, savedRates;
let selected = 0, limits;

function tick() {
  const now = new Date();
  if (viewedDate && viewedDate !== today() && ['pass','rent'].includes(screenName)) openView('home');
  $('#date').textContent = day.format(now);
  $('#clock time').textContent = time.format(now);
}

async function get(path, options = {}) {
  try {
    const response = await fetch(path, {...options, signal:options.signal || AbortSignal.timeout(12000)});
    if (response.ok) return await response.json();
  } catch { /* Offline state is handled per service. */ }
  return {unavailable:true};
}

async function weather() {
  const data = await get('/api/vg/weather');
  const icons = {clear:'sun', cloudy:'cloud', snow:'cloud-snow', rain:'cloud-rain', partly_cloudy:'cloud-sun'};
  const temp = Math.round(data.degrees);
  $('#weather').innerHTML = Number.isFinite(temp)
    ? icon(Object.hasOwn(icons, data.condition) ? icons[data.condition] : 'cloud') +
      '<span>' + (temp > 0 ? '+' : '') + temp + ' °C</span>'
    : icon('cloud-off') + '<small>Нет данных о погоде</small>';
  lucide.createIcons();
}

// Publish a complete new view between visits. Never change a guest's open cart.
async function syncLocal() {
  const update = await get('/api/vg/snapshot', {signal:AbortSignal.timeout(3000)});
  if (!update.unavailable) snapshot = update;
  else for (const item of Object.values(snapshot)) item.stale = true;
  const ticketsOff = snapshot.catalog?.data.ticket_section_enabled === false ||
    snapshot.tickets?.data.sections.length === 0;
  $('.cards [data-action="tickets"]').hidden = ticketsOff;
  if (screenName === 'tickets') {
    if (ticketsOff) openView('home');
    else refreshTickets();
  }
  if (waitingView && !dialog.open) openView(waitingView);
  if (screenName === 'map') refreshMapStatus();
  const ready = ['rates','catalog','limits','rent'].every(key => snapshot[key]);
  setTimeout(syncLocal, ready ? 15000 : 2000);
}

function showStatus(keys) {
  const stale = keys.map(k=>snapshot[k]).filter(e=>e && (e.stale || Date.now()-e.updated*1000>900000));
  if (stale.length) {
    const oldest = Math.min(...stale.map(e=>e.updated));
    $('#status').textContent = 'Данные на '+stamp.format(new Date(oldest*1000));
  }
}

function modal(head, body, closable=true) {
  dialog.innerHTML = '<div class="row"><h2 id="modalTitle">'+head+'</h2>'+
    (closable ? '<button class="close" data-action="close" aria-label="Закрыть">'+icon('x')+'</button>' : '')+'</div>'+body;
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  lucide.createIcons();
}

function paymentNotice(head, details, result) {
  modal(head, '<div class="passPage">'+details+'<div class="passNotice">'+icon('credit-card')+
    '<h2>Оплата на терминале пока недоступна</h2><p>Онлайн-оплата также недоступна. Обратитесь в кассу курорта.</p>'+
    '<p class="subtle">Деньги не списаны. '+result+'</p></div>'+
    '<button data-action="home" class="primary">На главную</button></div>');
}

function table(data) {
  const cell = c => Array.isArray(c) ? rub(c[0])+'<small>'+esc(c[1])+'</small>' : esc(c);
  const cells = (row, tag) => row.map(c => '<'+tag+'>'+cell(c)+'</'+tag+'>').join('');
  return '<table><thead><tr>' + cells(data.headers,'th') + '</tr></thead><tbody>' +
    data.rows.map(row => '<tr>' + cells(row,'td') + '</tr>').join('') + '</tbody></table>';
}

function stepper(n, min, max) {
  return '<div class="stepper"><button data-action="minus" aria-label="Уменьшить" '+(n<=min?'disabled':'')+'>' +
    icon('minus') + '</button><output aria-live="polite">' + rub(n) + '</output>' +
    '<button data-action="plus" aria-label="Увеличить" '+(n>=max?'disabled':'')+'>'+icon('plus')+'</button></div>';
}

function sumControls() {
  const [min,max,step] = limits.bounds;
  const presets = limits.presets.filter(n => n>=min && n<=max && (n-min)%step===0);
  return '<p class="subtle">От '+rub(min)+' до '+rub(max)+' с шагом '+rub(step)+'</p>' +
    stepper(selected,min,min+Math.floor((max-min)/step)*step) + '<div class="presets">' +
    presets.map(n => '<button data-action="sum" data-value="'+n+'" aria-pressed="'+(selected===n)+'">'+rub(n)+'</button>').join('') +
    '</div>';
}

function lockerPrice(data) {
  return rub(data.locker[0]) + ' за ' + data.locker[1] + ' мин';
}

function storageView(data, rules, amount) {
  limits = rules;
  selected = 0;
  if (rules.enabled) {
    const [min,max,step] = rules.bounds;
    selected = amount >= min && amount <= max && (amount-min)%step===0 ? amount : min;
  }
  return title('Хранение') + '<div class="split"><div class="column">'+photo('lockers')+
    '<h2>Локеры</h2>' +
    '<ol><li>Положите вещи в свободную ячейку.</li><li>Закройте дверцу и приложите скипасс.</li>' +
    '<li>Чтобы открыть ячейку, снова приложите тот же скипасс. Баланс должен быть положительным.</li></ol>' +
    '<div class="lockerCost">'+icon('clock-3')+lockerPrice(data)+'</div></div>' +
    '<div class="pane money"><h2>Пополнить скипасс для локера</h2>' +
    (rules.enabled ? '<div class="stack" id="money">'+sumControls()+'</div>' +
      '<button class="primary action" data-action="topup">'+icon('credit-card')+'Пополнить</button>'
      : '<p>Пополнение сейчас недоступно. Обратитесь в кассу курорта.</p>') + '</div></div>';
}

// These owner-approved weekend sessions are informational only. Published rows take priority.
function passRateTable(data) {
  const fullDay = data.rows.findIndex(([label]) => /выходн/i.test(label) && /весь день|10:00.*22:00/i.test(label));
  if (fullDay < 0 || data.headers.length !== 3 || !/взросл/i.test(data.headers[1]) || !/детск/i.test(data.headers[2])) return table(data);
  const sessions = [
    ['Утро', /утр|дневн|(?:10|11):00.*16:00/i, [2700,'11:00–16:00'], [1900,'10:00–16:00']],
    ['Вечер', /вечер|16:00.*(?:22|23):00/i, [2100,'16:00–23:00'], [1500,'16:00–22:00']]
  ];
  const rows = data.rows.slice();
  const extra = sessions.filter(([,match])=>!rows.some(([day])=>/выходн/i.test(day) && match.test(day)))
    .map(([name,,adult,child])=>['Выходные · '+name,adult,child]);
  rows.splice(fullDay,0,...extra);
  return table({headers:data.headers,rows});
}

function allRates(data) {
  const group = key => '<div class="stack"><h2>'+key+'</h2>'+
    (key==='Скипассы' ? passRateTable(data.tables[key]) : table(data.tables[key]))+'</div>';
  return title('Тарифы') + '<div class="summary"><div class="stack">' + group('Скипассы') + group('Прокат') +
    '</div><div class="stack">' + group('Инструкторы') +
    '<div class="stack"><h2>Локеры</h2><div class="lockerCost">'+icon('clock-3')+lockerPrice(data)+'</div></div></div></div>';
}

const liftKinds = {chair:'Кресельный',surface:'Бугельный',conveyor:'Ленточный',gondola:'Гондольный'};
const difficulties = {green:'Учебная',blue:'Лёгкая',red:'Сложная',black:'Очень сложная'};
function mapRow(item, trail, fresh) {
  const name = item.title.trim();
  const grade = Object.hasOwn(difficulties,item.difficulty) ? item.difficulty : '';
  const kind = Object.hasOwn(liftKinds,item.type) ? liftKinds[item.type] : '';
  const category = trail ? difficulties[grade] : kind;
  const metric = trail ? (item.vertical_drop_m != null && 'Перепад '+item.vertical_drop_m+' м')
    : (item.capacity_per_hour != null && item.capacity_per_hour+' чел./ч');
  const detail = [item.description, category, item.length ? item.length+' м' : '', metric, fresh && item.hours]
    .filter(Boolean).join(' · ');
  const labels = {open:trail?'Открыта':'Открыт',closed:trail?'Закрыта':'Закрыт',planned:'Планируется',maintenance:'Обслуживание'};
  const state = fresh && Object.hasOwn(labels,item.status) ? item.status : 'unknown';
  const marker = trail ? '<i class="trailDot '+(grade || '')+'"></i>' : icon('cable-car');
  return '<li><div class="mapName">'+marker+esc(name)+'</div><span class="state '+state+'">'+
    (labels[state] || (fresh?'Уточняется':'Нет данных'))+'</span>'+
    (detail ? '<p>'+esc(detail)+'</p>' : '')+'</li>';
}

function refreshMapStatus() {
  const target = $('#mapStatus');
  if (!target) return;
  const entry = snapshot.resort, plan = entry?.data;
  const age = Date.now()/1000 - entry?.updated;
  const fresh = !!entry && !entry.stale && age >= -60 && age < 180 && localDate.format(new Date(entry.updated*1000))===today();
  const version = String(entry?.updated)+'/'+fresh;
  if (target.dataset.version === version) return;
  target.dataset.version = version;
  if (!plan?.enabled || !(plan.trails.length || plan.lifts.length)) {
    target.innerHTML = '<p class="pane">Статусы трасс и подъёмников пока недоступны.</p>';
    return;
  }
  const group = (name,items,trail) => items.length ? '<section style="--rows:'+(items.length+1)+'"><h2>'+name+'</h2><ul>'+
    items.map(row=>mapRow(row,trail,fresh)).join('')+'</ul></section>' : '';
  const notice = fresh ? '' : '<div class="mapNews">'+icon('info')+'<p>Свежих статусов нет.</p></div>';
  target.innerHTML = notice+'<div class="mapLists">'+group('Трассы',plan.trails,true)+group('Подъёмники',plan.lifts,false)+'</div>';
  lucide.createIcons();
}

function mapView() {
  inside.innerHTML = '<div class="mapView">'+title('Карта курорта',
    '<div class="tools"><button id="out" aria-label="Отдалить">'+icon('minus')+'</button>' +
    '<button id="reset" aria-label="Вся карта">'+icon('maximize')+'</button>' +
    '<button id="in" aria-label="Приблизить">'+icon('plus')+'</button></div>') +
    '<div id="mapCanvas"><img src="/images/vg/resort-map.webp" alt="Схема трасс и объектов курорта Воробьёвы горы"></div>' +
    '<div id="mapStatus" aria-live="polite"></div></div>';
  refreshMapStatus();
  const box = $('#mapCanvas'), img = $('#mapCanvas img');
  const pointers = new Map();
  let zoom = 1, x = 0, y = 0;
  const scale = value => Math.min(4,Math.max(1,value));
  function paint() {
    const clamp = (v,m) => Math.min(m,Math.max(-m,v));
    x = clamp(x,box.clientWidth*(zoom-1)/2);
    y = clamp(y,box.clientHeight*(zoom-1)/2);
    img.style.transform = 'translate('+x+'px,'+y+'px) scale('+zoom+')';
    $('#out').disabled = $('#reset').disabled = zoom === 1;
    $('#in').disabled = zoom >= 4;
  }
  $('#in').onclick = () => { zoom = scale(zoom+.5); paint(); };
  $('#out').onclick = () => { zoom = scale(zoom-.5); paint(); };
  $('#reset').onclick = () => { zoom = 1; paint(); };

  function focus() {
    const [a,b=a] = pointers.values();
    return {x:(a.x+b.x)/2, y:(a.y+b.y)/2, spread:Math.hypot(a.x-b.x,a.y-b.y)};
  }
  box.onpointerdown = e => {
    if (pointers.size >= 2 || e.button !== 0) return;
    box.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  };
  box.onpointermove = e => {
    if (!pointers.has(e.pointerId)) return;
    const before = focus();
    pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
    const after = focus();
    // Keep the map point under the moving midpoint, including off-centre pinches.
    const next = before.spread > 1 ? scale(zoom * after.spread / before.spread) : zoom;
    const rect = box.getBoundingClientRect();
    const cx = rect.left+rect.width/2, cy = rect.top+rect.height/2;
    x = after.x-cx - (before.x-cx-x)*next/zoom;
    y = after.y-cy - (before.y-cy-y)*next/zoom;
    zoom = next;
    paint();
  };
  box.onpointerup = box.onpointercancel = box.onlostpointercapture = e => pointers.delete(e.pointerId);
  img.onload = () => { if (box.isConnected) paint(); };
  paint();
}

function ticketRow(item, section) {
  const prefix = '['+section+'] ';
  const raw = item.title.startsWith(prefix) ? item.title.slice(prefix.length) : item.title;
  const name = raw.replace(/туда\s*[-–—]\s*обратно/iu, (_,index)=>index ? 'туда и обратно' : 'Туда и обратно');
  const info = item.informational ? item.information_text || 'Онлайн-продажа пока недоступна' : '';
  return '<div class="cableRow"><div><strong>'+esc(name)+'</strong>'+
    (item.description ? '<p>'+esc(item.description)+'</p>' : '')+
    (info ? '<p class="cableInfo">'+icon('info')+esc(info)+'</p>' :
      item.requires_visit_date ? '<p>'+icon('calendar-days')+'С выбором даты</p>' : '')+
    '</div><b>'+rub(item.price)+'</b></div>';
}

function refreshTickets() {
  const entry = snapshot.tickets;
  const sections = entry?.data.sections;
  const current = $('#cableTickets');
  const ready = snapshot.catalog?.data.ticket_section_enabled === true && sections?.length;
  const version = [ready,entry?.updated,entry?.stale].join('/');
  if (current?.dataset.version === version) return;
  const previous = $('#cableTabs [aria-pressed=true]')?.textContent;
  $('#status').textContent = '';
  showStatus(['tickets']);
  if (!ready) {
    inside.innerHTML = title('Канатная дорога')+
      '<div class="pane"><h2>Тарифы пока недоступны</h2><p>Раздел обновится автоматически, когда появится связь с курортом.</p>'+
      '<button class="primary" data-action="home">На главную</button></div>';
    return;
  }
  inside.innerHTML = '<div id="cableTickets"><div class="cableHeading"><span>'+icon('ticket')+'Билеты</span>'+
    '<h1>Канатная дорога</h1></div><div class="cableCatalog">'+
    '<div id="cableTabs" role="group" aria-label="Категории билетов">'+
    sections.map(s=>'<button>'+esc(s.title)+'</button>').join('')+
    '</div><div id="cablePrices" aria-live="polite"></div></div><div class="cableBuy"></div></div>';
  $('#cableTickets').dataset.version = version;
  const tabs = [...document.querySelectorAll('#cableTabs button')];
  const buy = $('.cableBuy');
  function choose(index) {
    tabs.forEach((tab,i) => tab.setAttribute('aria-pressed',String(i===index)));
    const section = sections[index];
    $('#cablePrices').innerHTML = section.groups.map(group =>
      '<section>'+(group.title ? '<h2>'+esc(group.title)+'</h2>' : '')+
      group.items.map(item=>ticketRow(item,section.title)).join('')+'</section>').join('');
    if (entry.data.online && section.groups.some(group=>group.items.some(item=>!item.informational))) {
      // The public page handles dates, quantities and payment. Never encode a URL from a tariff.
      if (!buy.querySelector('img')) {
        const code = qrcode(0,'M');
        code.addData('https://vg.eskimos.ski/app/tickets?button=tickets');
        code.make();
        buy.innerHTML = '<img alt="QR-код для перехода к билетам" src="'+code.createDataURL(10,40)+'">'+
          '<div><h2>Купить билеты на телефоне</h2><p>Наведите камеру на QR-код. Выберите билеты и оплатите их на сайте курорта.</p></div>';
      }
    } else {
      buy.innerHTML = '<p>Онлайн-продажа этих билетов пока недоступна. Обратитесь в кассу курорта.</p>';
    }
    lucide.createIcons();
  }
  tabs.forEach((tab,i) => { tab.onclick = () => choose(i); });
  choose(Math.max(0,sections.findIndex(s=>s.title===previous)));
}

const needed = {pass:['catalog'],rent:['catalog','rent'],storage:['rates','limits'],rates:['rates']};
function openView(name, amount) {
  kioskPayment.leave();
  skipass.leave();
  rental.leave();
  waitingView = null;
  viewedDate = today();
  screenName = name;
  dialog.close();
  dialog.replaceChildren();
  inside.replaceChildren();
  selected = 0;
  const start = name === 'home';
  home.hidden = $('#date').hidden = !start;
  inside.hidden = $('#back').hidden = start;
  $('#status').textContent = '';
  if (start) {
    clearTimeout(idle);
    return;
  }
  inside.scrollTop = 0;
  const catalog = snapshot.catalog?.data;
  const data = snapshot.rates?.data;
  showStatus(needed[name] || []);
  if (name === 'map') {
    mapView();
  } else if (name === 'tickets') {
    refreshTickets();
  } else if (needed[name].some(k=>!snapshot[k])) {
    waitingView = name;
    if (name==='rates' && savedRates?.tables) {
      $('#status').textContent = 'Сохранённые тарифы на '+savedRates.asOf;
      inside.innerHTML = allRates(savedRates);
    } else {
      inside.innerHTML = '<div class="pane"><h2>Обновляем каталог</h2><p>Раздел откроется автоматически, когда данные поступят на терминал.</p>'+
        '<button class="primary" data-action="home">На главную</button></div>';
    }
  } else if (name === 'pass') {
    skipass.show(catalog, viewedDate);
  } else if (name === 'rent') {
    rental.show(snapshot.rent.data, catalog, viewedDate);
  } else if (name === 'storage') {
    inside.innerHTML = storageView(data,snapshot.limits.data,amount);
  } else if (name === 'rates') {
    inside.innerHTML = allRates(data);
  }
  lucide.createIcons();
}

document.addEventListener('click', event => {
  const button = event.target.closest('button[data-action]');
  if (!button || button.disabled) return;
  const {action,value} = button.dataset;
  if (action === 'close') return dialog.close();
  if (action === 'topup' && screenName==='storage' && selected) return skipass.topup(selected);
  if (['sum','plus','minus'].includes(action)) {
    const direction = action === 'plus' ? 1 : -1;
    if (screenName !== 'storage') return;
    selected = action === 'sum' ? Number(value) : selected + direction * limits.bounds[2];
    $('#money').innerHTML = sumControls();
    lucide.createIcons();
    return;
  }
  openView(action);
});

function activity() {
  clearTimeout(idle);
  if (!skipass.waiting() && !kioskPayment.busy()) idle = setTimeout(() => openView('home'),90000);
}
document.addEventListener('pointerdown',activity);
document.addEventListener('keydown', e => {
  activity();
  if (e.key === 'Escape' && !dialog.open) openView('home');
});
tick();
setInterval(tick,1000);
syncLocal();
get('/vg-rates.json').then(data => { savedRates = data; });
weather();
setInterval(weather,600000);
openView('home');
lucide.createIcons();

document.documentElement.dataset.kioskReady = 'true';
