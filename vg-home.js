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
  // Expire the board even while a local request is still in flight.
  if (screenName === 'home' && resortEntry && !currentResort().fresh) renderResort();
  if (viewedDate && viewedDate !== today() && ['pass','rent','tickets'].includes(screenName) && !kioskPayment.active()) openView('home');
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
    : icon('cloud-off') + '<span>— °C</span>';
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
  if (screenName === 'tickets' && !kioskPayment.active()) {
    if (ticketsOff) openView('home');
    else refreshTickets();
  }
  if (waitingView && !dialog.open) openView(waitingView);
  const ready = ['rates','catalog','limits','rent'].every(key => snapshot[key]);
  setTimeout(syncLocal, ready ? 15000 : 2000);
}

// Do not run the shopping/catalog refresh loop on a resort update. This feed is
// entirely local: one background worker per kiosk contacts the CRM.
const resortMaxAge = 6;
const resortStart = Date.now();
let resortEntry, boardVersion;
function currentResort() {
  const age = Date.now()/1000 - resortEntry?.updated;
  const plan = resortEntry?.data;
  const fresh = !!plan?.enabled && !resortEntry.stale && age >= -1 && age < resortMaxAge && plan.today === today();
  return {plan,fresh};
}

async function syncResort() {
  try {
    const next = await get('/api/vg/snapshot?only=resort',{signal:AbortSignal.timeout(1800),cache:'no-store'});
    // Keep the original timestamp across a missed poll. Honor explicit stale or empty replies.
    if (!next.unavailable) resortEntry = next.resort;
    if (screenName === 'home') renderResort();
  } finally {
    setTimeout(syncResort,600);
  }
}

function renderResort() {
  const board = $('#resortBoard');
  const scheduleOpen = dialog.open && $('#resortSchedule');
  if (board.hidden && !scheduleOpen) return;
  // On a cold start the local service may still be fetching its first map.
  if (!boardVersion && !resortEntry && Date.now()-resortStart < resortMaxAge*1000) return;
  const {plan,fresh} = currentResort();
  const version = JSON.stringify([plan,fresh]);
  if (boardVersion === version) return;
  const group = (key,trail) => {
    const list = $('#resortBoard .'+key+' ul');
    const items = (plan?.[key] || []).slice();
    const label = row => row.title.replace(/^(?:трасса|подъ[её]мник)\s+/iu,'');
    items.sort((a,b)=>label(a).localeCompare(label(b),'ru',{numeric:true}));
    list.style.setProperty('--count',Math.max(1,items.length));
    const markup = items.map(row=>boardRow(row,trail,fresh)).join('') ||
      '<li class="empty">'+(fresh?'Нет объектов':'Нет данных')+'</li>';
    if (list.innerHTML !== markup) list.innerHTML = markup;
  };
  if (!board.hidden) {
    group('trails',true);
    group('lifts',false);
    if (dialog.open && $('#mapStatus')) refreshMapStatus();
  }
  if (scheduleOpen) renderSchedule();
  boardVersion = version;
}

const liftPaths = {
  chair: '<path d="M2 5 22 2M8 4 5 9v5a2 2 0 0 0 2 2h6" /><circle cx="11" cy="7.5" r="1.8" fill="currentColor" stroke="none" /><path d="m10 11-1 2.5h6l3 5M11 21l9-2 2-1" stroke-width="2" />',
  gondola: '<path d="M2 5 22 2M12 3.5V8M5 10 3 16v2a3 3 0 0 0 3 3h12a3 3 0 0 0 3-3v-2l-2-6a3 3 0 0 0-3-2H8a3 3 0 0 0-3 2ZM3 16h18M12 8v8" />',
  surface: '<path d="M2 6 22 2M18 3l-5 10-6 2" /><circle cx="10" cy="7.5" r="1.8" fill="currentColor" stroke="none" /><path d="m9 11-1 4 4 1 1 3M9 11l3 1 3-3M3 22l16-4 2-2" stroke-width="2" />',
  conveyor: '<path d="M3 17.5 19 12a2 2 0 1 1 1.3 3.8L4.4 21.3A2 2 0 0 1 3 17.5ZM7 16.3l1.2 3.6m3.1-5.1 1.2 3.6m3.1-5 1.2 3.4" /><circle cx="9.5" cy="4" r="1.8" fill="currentColor" stroke="none" /><path d="m10 7 1 4-2 2m2-2 3 .6.5 1.4M10 7l3 1 2-2" />',
  other: '<path d="M2 5 22 2M5 8h14M8 4v4m8-5v5M10 8l-2 13h8L14 8M9 15h6" />'
};
function liftIcon(type) {
  const shape = Object.hasOwn(liftPaths,type) ? liftPaths[type] : liftPaths.other;
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+shape+'</svg>';
}

function boardRow(item,trail,fresh) {
  const grade = Object.hasOwn(difficulties,item.difficulty) ? item.difficulty : 'unrated';
  const marker = trail ? '<i class="trailDot '+grade+'" role="img" aria-label="'+
    (difficulties[grade] || 'Сложность не указана')+'"></i>' : liftIcon(item.type);
  const title = trail ? item.title : item.title.replace(/^подъ[её]мник\s+(?=\S)/iu,'');
  const kind = !trail && Object.hasOwn(liftKinds,item.type) ? liftKinds[item.type] : '';
  const labels = {open:trail?'Открыта':'Работает',closed:trail?'Закрыта':'Закрыт',planned:'Скоро',maintenance:'Сервис'};
  const state = fresh && Object.hasOwn(labels,item.status) ? item.status : 'unknown';
  const hours = fresh && item.hours ? '<small>'+esc(item.hours)+'</small>' : '';
  return '<li>'+marker+'<div class="objectName"><div>'+esc(title)+
    (kind ? ' <span>'+esc(kind)+'</span>' : '')+'</div>'+hours+'</div><span class="state '+state+'">'+
    (labels[state] || (fresh?'Уточняется':'Нет данных'))+'</span></li>';
}

function renderSchedule() {
  const panel = $('#resortSchedule');
  const {plan,fresh} = currentResort();
  if (!fresh || !plan.days) {
    panel.innerHTML = '<p class="pane">График временно недоступен. Данные обновятся автоматически.</p>';
    return;
  }
  const dates = Object.keys(plan.days).sort();
  const full = clock({day:'numeric',month:'long',year:'numeric'});
  const short = clock({day:'numeric',month:'short'});
  const week = clock({weekday:'short'});
  const noon = key => new Date(key+'T12:00:00+03:00');
  const caption = key => full.format(noon(key)).replace(/\s*г\.$/,'');
  const rows = dates.map((key,i)=>{
    const date = noon(key), windows = plan.days[key];
    const weekend = [0,6].includes(date.getUTCDay());
    const hours = windows === null ? 'Работает' : windows.map(esc).join('<br>') || 'Закрыто';
    const style = windows === null ? 'untimed' : !windows.length ? 'closed' : windows.length>1 ? 'splitHours' : '';
    return '<li class="resortDay'+(weekend?' weekend':'')+'"'+(!i?' aria-current="date"':'')+'>'+
      '<span class="dow">'+week.format(date)+'</span><time datetime="'+esc(key)+'">'+
      (i ? short.format(date).replace(/\.$/,'') : 'Сегодня')+'</time><b class="'+style+'">'+hours+'</b></li>';
  });
  panel.innerHTML = '<div class="resortRange">'+icon('calendar-days')+caption(dates[0])+' — '+
    caption(dates[dates.length-1])+'<small>Время московское</small></div><div class="resortDays"><ul>'+
    rows.slice(0,15).join('')+'</ul><ul>'+rows.slice(15).join('')+'</ul></div>';
  lucide.createIcons();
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

function allRates(data, catalog) {
  const group = (name, html) => '<div class="stack"><h2>'+name+'</h2>'+html+'</div>';
  const passes = group('Скипассы',skipass.directory(catalog));
  if (!data) return title('Тарифы')+passes;
  const prices = key => group(key,table(data.tables[key]));
  return title('Тарифы') + '<div class="summary"><div class="stack">' + passes + prices('Прокат') +
    '</div><div class="stack">' + prices('Инструкторы') +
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
  const marker = trail ? '<i class="trailDot '+(grade || '')+'"></i>' : liftIcon(item.type);
  return '<li><div class="mapName">'+marker+esc(name)+'</div><span class="state '+state+'">'+
    (labels[state] || (fresh?'Уточняется':'Нет данных'))+'</span>'+
    (detail ? '<p>'+esc(detail)+'</p>' : '')+'</li>';
}

function refreshMapStatus() {
  const target = $('#mapStatus');
  if (!target) return;
  const {plan,fresh} = currentResort();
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
  const details = $('#resortBoard').hidden ? '' :
    '<details class="mapDetails"><summary>Трассы и подъёмники</summary><div id="mapStatus" aria-live="polite"></div></details>';
  modal('Карта курорта',
    '<div id="mapCanvas"><img src="/images/vg/resort-map.webp" draggable="false" alt="Схема трасс и объектов курорта Воробьёвы горы"></div>'+
    '<div class="tools">'+icon('hand')+'<span>Разведите два пальца,<br>чтобы приблизить карту</span>'+
    '<button id="reset">'+icon('maximize')+' Вся карта</button><button id="out" aria-label="Отдалить">'+icon('minus')+'</button>'+
    '<output id="mapPercent" aria-label="Масштаб">100%</output><button id="in" aria-label="Приблизить">'+icon('plus')+'</button></div>'+
    details);
  if (details) refreshMapStatus();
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
    $('#mapPercent').textContent = Math.round(100*zoom)+'%';
  }
  function step(next) {
    const ratio = scale(next)/zoom;
    x *= ratio; y *= ratio; zoom = scale(next);
    paint();
  }
  $('#in').onclick = () => step(zoom+.5);
  $('#out').onclick = () => step(zoom-.5);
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
  box.onwheel = e => {
    e.preventDefault();
    step(zoom*Math.exp(-e.deltaY*.003));
  };
  img.onload = () => { if (box.isConnected) paint(); };
  paint();
}

let trip;
const cableDay = offset => new Date(Date.parse(today()+'T12:00:00Z')+offset*86400000).toISOString().slice(0,10);
const cableName = (item, section) => item.title.replace('['+section+'] ', '')
  .replace(/туда\s*[-–—]\s*обратно/iu, (_,index)=>index ? 'туда и обратно' : 'Туда и обратно');
const cableItems = section => section.groups.flatMap(group=>group.items);

function refreshTickets() {
  if (kioskPayment.busy()) return;
  const entry = snapshot.tickets, device = snapshot.catalog;
  const sections = entry?.data.sections;
  $('#status').textContent = '';
  showStatus(['catalog','tickets']);
  if (!device?.data.ticket_section_enabled || !sections?.length) {
    trip = null;
    inside.innerHTML = title('Канатная дорога')+'<div class="pane"><h2>Обновляем каталог</h2><p>Билеты появятся после синхронизации.</p></div>';
    return;
  }
  const allowed = new Map(device.data.catalog_config.buttons.filter(b=>b.type==='tickets')
    .flatMap(b=>b.sections.flatMap(cableItems)).map(item=>[Number(item.id),item.price]));
  const card = device.data.payment_mode==='acquiring' && device.data.pinpad_enabled===true;
  const qr = entry.data.online && device.data.payment_mode==='qr' && ['tinkoff','yookassa'].includes(device.data.payment_provider);
  const online = (card || qr) && ![device,entry].some(e=>e.stale || Date.now()-e.updated*1000>900000);
  const version = JSON.stringify([sections,[...allowed],online,card]);
  if (trip?.version===version) return;
  const previous = trip?.sections[trip.tab].title;
  const changed = trip?.counts.size && (card!==trip.card || JSON.stringify([sections,[...allowed]])!==trip.terms);
  const counts = changed ? new Map() : trip?.counts || new Map();
  if (changed && dialog.open) dialog.close();
  const sale = sections.flatMap(cableItems).filter(i=>!i.informational && i.price && allowed.get(i.tariff_id)===i.price);
  const last = sale.length && sale.every(i=>i.validity_days)
    ? cableDay(Math.max(...sale.map(i=>i.validity_days))-1) : '2037-12-31';
  trip = {version,sections,allowed,online,card,counts,last,terms:JSON.stringify([sections,[...allowed]]),
    day:trip && trip.day<=last ? trip.day : today(), tab:Math.max(0,sections.findIndex(s=>s.title===previous)),changed};
  inside.innerHTML = '<div id="cableTickets"><div class="cableHeading"><span>'+icon('ticket')+'Билеты</span>'+
    '<h1>Канатная дорога</h1></div><div class="cableDate"><h2>Дата поездки</h2>'+
    '<button data-trip="today">Сегодня</button><button data-trip="tomorrow">Завтра</button>'+
    '<button data-trip="calendar"></button></div><div class="cableCatalog">'+
    '<div id="cableTabs" role="group" aria-label="Категории билетов">'+
    sections.map((s,i)=>'<button data-trip="tab" data-index="'+i+'">'+esc(s.title)+'</button>').join('')+
    '</div><div id="cablePrices"></div></div><div class="cableBuy" aria-live="polite"></div></div>';
  renderTrip();
}

function ticketRow(item, section) {
  const name = cableName(item, section);
  const qty = trip.counts.get(item.tariff_id) || 0;
  const info = item.informational ? item.information_text || 'Только в кассе' :
    (!item.price || trip.allowed.get(item.tariff_id)!==item.price ? 'Недоступно на терминале' : '');
  const validity = item.requires_visit_date ? 'На выбранную дату' :
    item.validity_days ? item.validity_days+' дн. со дня оплаты' : 'Без привязки к дате';
  const late = item.validity_days && trip.day>=cableDay(item.validity_days);
  return '<div class="cableRow" data-ticket="'+item.tariff_id+'"><div><strong>'+esc(name)+'</strong>'+
    (item.description ? '<p>'+esc(item.description)+'</p>' : '')+
    (info ? '<p class="cableInfo">'+icon('info')+esc(info)+'</p>' :
      '<p>'+validity+'</p>'+(late?'<p class="tripWarning">Выберите более раннюю дату</p>':''))+
    '</div><b>'+rub(item.price)+'</b>'+(info?'':'<div class="tripCount">'+
    '<button data-trip="less" aria-label="Убрать билет" '+(!qty?'disabled':'')+'>'+icon('minus')+'</button>'+
    '<strong>'+qty+'</strong><button data-trip="more" aria-label="Добавить билет" '+(qty>=50||late?'disabled':'')+'>'+icon('plus')+'</button></div>')+'</div>';
}

function renderTrip() {
  const {sections,tab,day,counts,online} = trip;
  const section = sections[tab], tomorrow = cableDay(1);
  for (const [action,value] of [['today',today()],['tomorrow',tomorrow]]) {
    const button = $('[data-trip="'+action+'"]');
    button.disabled = value>trip.last;
    button.setAttribute('aria-pressed',String(day===value));
  }
  const calendar = $('[data-trip="calendar"]');
  calendar.setAttribute('aria-pressed',String(day!==today() && day!==tomorrow));
  calendar.innerHTML = icon('calendar-days')+dateText(day)+(day.slice(0,4)!==today().slice(0,4)?' '+day.slice(0,4):'')+icon('chevron-down');
  document.querySelectorAll('#cableTabs button').forEach((button,i)=>{
    const qty = cableItems(sections[i]).reduce((sum,item)=>sum+(counts.get(item.tariff_id)||0),0);
    button.setAttribute('aria-pressed',String(i===tab));
    button.innerHTML = esc(sections[i].title)+(qty?'<small>'+qty+'</small>':'');
  });
  $('#cablePrices').innerHTML = section.groups.map(group =>
    '<section>'+(group.title ? '<h2>'+esc(group.title)+'</h2>' : '')+
    group.items.map(item=>ticketRow(item,section.title)).join('')+'</section>').join('');
  const tickets = [], lines = [], seen = new Set();
  let amount = 0, count = 0, late = false;
  for (const s of sections) for (const item of cableItems(s)) {
    const {tariff_id,requires_visit_date,validity_days,price} = item;
    const quantity = counts.get(tariff_id);
    if (!quantity || seen.has(tariff_id)) continue;
    seen.add(tariff_id);
    if (validity_days && day>=cableDay(validity_days)) late = true;
    amount += price*quantity;
    count += quantity;
    tickets.push({tariff_id,quantity,unit_price:price,requires_visit_date,validity_days});
    lines.push('<div><span>'+esc(s.title+' · '+cableName(item,s.title))+'</span><b>'+quantity+' × '+rub(price)+'</b></div>');
  }
  const warning = !online ? 'Оплата временно недоступна' :
    trip.changed ? 'Условия изменились. Выберите билеты заново.' :
    trip.card && count>50 ? 'За один раз можно оплатить до 50 билетов' :
    late ? 'Срок действия билетов закончится до поездки. Измените дату.' :
    amount>10000000 || tickets.length>50 ? 'Уменьшите количество билетов' : '';
  trip.order = !warning && count ? {kind:'tickets',visit_date:day,amount,tickets} : null;
  $('.cableBuy').innerHTML = '<div class="tripLines">'+lines.join('')+'</div>'+
    (warning?'<p class="tripWarning">'+warning+'</p>':'')+
    (trip.card && trip.order?'<p class="tripHint">После оплаты заберите билеты у принтера. У каждого билета свой код для прохода.</p>':'')+
    '<div class="tripTotal"><div><p>Билетов — '+count+'</p><strong>'+rub(amount)+'</strong></div>'+
    '<button data-trip="pay" '+(trip.order?'':'disabled')+'>'+
    (trip.card?icon('credit-card')+'Оплатить картой':icon('qr-code')+'Оплатить')+'</button></div>';
  lucide.createIcons();
}

function tripCalendar(month) {
  const first = new Date(month+'-01T12:00:00Z');
  const shift = n => new Date(Date.UTC(first.getUTCFullYear(),first.getUTCMonth()+n,1)).toISOString().slice(0,7);
  const count = new Date(Date.UTC(first.getUTCFullYear(),first.getUTCMonth()+1,0)).getUTCDate();
  const nav = (n,label,disabled) => '<button data-trip="month" data-month="'+shift(n)+'" '+(disabled?'disabled':'')+' aria-label="'+
    label+'">'+icon(n<0?'chevron-left':'chevron-right')+'</button>';
  modal('Дата поездки','<div class="tripMonth">'+nav(-1,'Предыдущий месяц',month<=today().slice(0,7))+
    '<strong>'+clock({month:'long',year:'numeric'}).format(first)+'</strong>'+nav(1,'Следующий месяц',month>=trip.last.slice(0,7))+
    '</div><div class="tripDays">'+['Пн','Вт','Ср','Чт','Пт','Сб','Вс'].map(d=>'<b>'+d+'</b>').join('')+
    Array.from({length:count},(_,i)=>{
      const date=month+'-'+String(i+1).padStart(2,'0');
      return '<button data-trip="day" data-date="'+date+'" aria-pressed="'+(date===trip.day)+'" '+
        (date<today()||date>trip.last?'disabled':'')+(!i?' style="grid-column:'+((first.getUTCDay()+6)%7+1)+'"':'')+'>'+(i+1)+'</button>';
    }).join('')+'</div>');
}

document.addEventListener('click',event=>{
  const button = event.target.closest('button[data-trip]');
  if (!button || button.disabled || !trip || kioskPayment.busy()) return;
  const {trip:action,index,month,date} = button.dataset;
  if (action==='calendar' || action==='month') return tripCalendar(month || trip.day.slice(0,7));
  if (action==='pay') {
    refreshTickets();
    if (trip?.order && !kioskPayment.start(trip.order)) {
      modal('Оплата недоступна','<p>Попробуйте ещё раз позже.</p>');
    }
    return;
  }
  if (action==='tab') {
    trip.tab = Number(index);
    $('#cablePrices').scrollTop = 0;
  } else if (action==='more' || action==='less') {
    const id = Number(button.closest('[data-ticket]').dataset.ticket);
    const qty = (trip.counts.get(id)||0)+(action==='more'?1:-1);
    if (qty) trip.counts.set(id,qty);
    else trip.counts.delete(id);
    trip.changed = false;
  } else {
    if (action==='day') dialog.close();
    trip.day = date || cableDay(action==='today'?0:1);
  }
  renderTrip();
});

const needed = {pass:['catalog'],rent:['catalog','rent'],storage:['rates','limits'],rates:['catalog','rates']};
function openView(name, amount) {
  kioskPayment.leave();
  skipass.leave();
  rental.leave();
  trip = null;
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
    renderResort();
    clearTimeout(idle);
    return;
  }
  inside.scrollTop = 0;
  const catalog = snapshot.catalog?.data;
  const data = snapshot.rates?.data;
  showStatus(needed[name] || []);
  if (name === 'tickets') {
    refreshTickets();
  } else if (name === 'rates') {
    if (!catalog || !data) waitingView = name;
    const fallback = !data && savedRates?.tables ? savedRates : null;
    if (fallback) $('#status').textContent = 'Прокат, инструкторы и локеры на '+fallback.asOf;
    inside.innerHTML = allRates(data || fallback,catalog);
  } else if (needed[name].some(k=>!snapshot[k])) {
    waitingView = name;
    inside.innerHTML = '<div class="pane"><h2>Обновляем каталог</h2><p>Раздел откроется автоматически, когда данные поступят на терминал.</p>'+
      '<button class="primary" data-action="home">На главную</button></div>';
  } else if (name === 'pass') {
    skipass.show(catalog, viewedDate);
  } else if (name === 'rent') {
    rental.show(snapshot.rent.data, catalog, viewedDate);
  } else if (name === 'storage') {
    inside.innerHTML = storageView(data,snapshot.limits.data,amount);
  }
  lucide.createIcons();
}

document.addEventListener('click', event => {
  const button = event.target.closest('button[data-action]');
  if (!button || button.disabled) return;
  const {action,value} = button.dataset;
  if (action === 'hours') {
    modal('Часы работы курорта','<section id="resortSchedule"></section>');
    renderSchedule();
    return;
  }
  if (action === 'map') return mapView();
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
syncResort();
get('/vg-rates.json').then(data => { savedRates = data; });
weather();
setInterval(weather,600000);
openView('home');
lucide.createIcons();

document.documentElement.dataset.kioskReady = 'true';
