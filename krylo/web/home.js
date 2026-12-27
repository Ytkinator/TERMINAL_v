'use strict';

const service = document.getElementById('service');
const heading = document.getElementById('section');
const profile = document.getElementById('profile');
const team = document.getElementById('team');
const strip = document.getElementById('portraits');
const rotate = document.getElementById('rotate');
const bio = document.getElementById('bio');
let profiles = [];
let selected = 0;
let idleTimer;
let rotationTimer;
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
let paused = reducedMotion.matches;
let touching = false;

function resetIdle() {
  clearTimeout(idleTimer);
  if (profile.open) idleTimer = setTimeout(() => profile.close(), 45000);
  if (service.open) idleTimer = setTimeout(() => service.close(), 12000);
}

function scheduleRotation() {
  clearTimeout(rotationTimer);
  if (paused || touching || team.hidden || document.hidden || document.querySelector('dialog[open]')) return;
  if (strip.scrollWidth > strip.clientWidth) {
    rotationTimer = setTimeout(() => move(strip.firstElementChild.getBoundingClientRect().width), 5500);
  }
}

function move(distance) {
  const last = strip.scrollWidth - strip.clientWidth;
  const wrap = distance > 0 ? strip.scrollLeft >= last - 1 : strip.scrollLeft <= 1;
  strip.scrollTo({
    left: wrap ? (distance > 0 ? 0 : last) : strip.scrollLeft + distance,
    behavior: wrap || reducedMotion.matches ? 'instant' : 'smooth',
  });
  scheduleRotation();
}

function setPaused(value) {
  paused = value;
  rotate.classList.toggle('paused', paused);
  rotate.setAttribute('aria-label', paused ? 'Включить прокрутку' : 'Приостановить прокрутку');
  scheduleRotation();
}

function updateControls() {
  team.querySelector('.controls').hidden = strip.scrollWidth <= strip.clientWidth;
  scheduleRotation();
}

function openProfile(index) {
  selected = (index + profiles.length) % profiles.length;
  const person = profiles[selected];
  const photo = strip.children[selected].querySelector('img').cloneNode();
  document.getElementById('photo').replaceChildren(photo);
  document.getElementById('role').textContent = person.senior ? 'Старший инструктор' : 'Инструктор';
  document.getElementById('name').textContent = person.name;
  const labels = person.kids ? [...person.sports, 'Детские секции'] : person.sports;
  document.getElementById('disciplines').replaceChildren(...labels.map(label => {
    const tag = document.createElement('span');
    tag.textContent = label;
    return tag;
  }));
  bio.textContent = person.description;
  if (!profile.open) profile.showModal();
  bio.scrollTop = 0;
  strip.children[selected].scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
  scheduleRotation();
  resetIdle();
}

function renderTeam(people) {
  if (!people.length) return;
  profiles = people;
  for (const [index, person] of people.entries()) {
    const button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-label', person.name);
    const image = new Image();
    image.alt = '';
    image.src = '/team/' + index + '.jpg';
    const [first, ...rest] = person.name.split(' ');
    const title = document.createElement('strong');
    const subtitle = document.createElement('span');
    title.textContent = first;
    subtitle.textContent = rest.join(' ');
    button.append(image, title, subtitle);
    button.addEventListener('click', () => openProfile(index));
    strip.append(button);
  }
  team.hidden = false;
  profile.querySelectorAll('.prev,.next').forEach(button => button.hidden = people.length < 2);
  setPaused(paused);
  new ResizeObserver(updateControls).observe(strip);
}

for (const button of document.querySelectorAll('nav button:not([data-kind])')) {
  button.addEventListener('click', () => {
    heading.textContent = button.textContent;
    service.showModal();
    scheduleRotation();
    resetIdle();
  });
}

for (const dialog of [service, profile]) {
  dialog.addEventListener('close', () => {
    resetIdle();
    scheduleRotation();
  });
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });
}

profile.addEventListener('pointerdown', resetIdle);
profile.addEventListener('keydown', resetIdle);
bio.addEventListener('scroll', resetIdle);
profile.querySelector('.prev').onclick = () => openProfile(selected - 1);
profile.querySelector('.next').onclick = () => openProfile(selected + 1);
team.querySelector('.prev').onclick = () => move(-strip.clientWidth);
team.querySelector('.next').onclick = () => move(strip.clientWidth);
rotate.onclick = () => setPaused(!paused);
strip.addEventListener('scroll', scheduleRotation);
strip.addEventListener('pointerdown', () => { touching = true; scheduleRotation(); });
for (const event of ['pointerup', 'pointercancel']) {
  document.addEventListener(event, () => { touching = false; scheduleRotation(); });
}
document.addEventListener('visibilitychange', scheduleRotation);
document.addEventListener('contextmenu', event => event.preventDefault());
document.addEventListener('dragstart', event => event.preventDefault());

fetch('/team.json').then(response => response.json()).then(renderTeam).catch(() => {
  // The four services remain usable without a local directory.
  team.hidden = true;
});
