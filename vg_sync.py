"""Read-only background synchronization for the VG catalog kiosk.

Only published catalog fields are cached. Per-source atomic files allow a
working catalog to survive a restart, a failed sync or a widget outage.
"""
from datetime import date, timedelta
from http.client import IncompleteRead
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request

import vg_public
from vg_diagnostics import failure

RENT = 'https://stkvg.ru/api/v1/widget/catalog/rent'
QUOTE = 'https://stkvg.ru/api/v1/widget/quote'
RESORT_MAX_AGE = 6
INTERVALS = {'catalog': 120, 'rates': 300, 'limits': 300, 'rent': 600, 'resort': 1, 'tickets': 120, 'hours': 60}


def post(url, payload, headers=None):
    client = urllib.request.build_opener(vg_public.NoRedirect())
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={'Accept': 'application/json', 'Content-Type': 'application/json',
                                          **(headers or {})})
    with client.open(req, timeout=3 if url.endswith('/resort-map') else 10) as response:
        return json.loads(response.read(3_000_000))


def terminal_api(server):
    if server.BACKEND_API_BASE_URL != 'https://vg-admin.eskimos.ski':
        raise ValueError('Different school')
    return server.BACKEND_API_BASE_URL + '/api/v1/tickets/terminal/'


def time_ranges(hours):
    if hours is None:
        return None
    if not isinstance(hours, list) or len(hours) > 24:
        raise ValueError('Invalid intervals')
    windows = []
    previous_end = '00:00'
    for row in hours:
        start, end = row['start'], row['end']
        time.strptime(start, '%H:%M')
        if end != '24:00':
            time.strptime(end, '%H:%M')
        if len(start) != 5 or len(end) != 5 or not previous_end <= start < end:
            raise ValueError('Invalid opening hours')
        windows.append(start + '–' + end)
        previous_end = end
    return windows


def load_hours(server):
    data = post(terminal_api(server) + 'opening-hours', {'terminal_code': server.TERMINAL_CODE})['data']
    today = date.fromisoformat(data['today']).isoformat()
    result = {'today': today}
    for key in ('resort', 'school', 'rent'):
        if key in data['days'][today]:
            intervals = time_ranges(data['days'][today][key])
            result[key] = 'Работает' if intervals is None else ', '.join(intervals) or 'Закрыто'
    return result


def load_resort(server):
    # One response for both the live board and the open calendar. Never combine
    # yesterday's calendar with today's lifts or turn missing days into "open".
    data = post(terminal_api(server) + 'resort-map', {
        'terminal_code': server.TERMINAL_CODE, 'include_schedule': True,
    })['data']
    plan = vg_public.resort(data)
    schedule = data['schedule']
    today = date.fromisoformat(schedule['today'])
    if schedule['timezone'] != 'Europe/Moscow' or len(schedule['days']) != 30:
        raise ValueError('Unexpected resort calendar')
    dates = [(today + timedelta(days=i)).isoformat() for i in range(30)]
    plan['today'] = dates[0]
    plan['days'] = {key: time_ranges(schedule['days'][key]) for key in dates}
    return plan


def load_catalog(server):
    base = server.BACKEND_API_BASE_URL
    data = post(terminal_api(server) + 'categories',
                {'terminal_name': server.TERMINAL_NAME, 'terminal_code': server.TERMINAL_CODE},
                {'Cookie': 'terminal_id=' + str(server.TERMINAL_ID)})
    if data['terminal_name'] != server.TERMINAL_NAME:
        raise ValueError('Different terminal')
    calendar = []
    for row in data['day_types_calendar']:
        if row['type'] not in ('working', 'weekend', 'holiday'):
            raise ValueError('Unknown day')
        calendar.append({'date': date.fromisoformat(row['date']).isoformat(), 'type': row['type']})
    if not calendar or len({d['date'] for d in calendar}) != len(calendar):
        raise ValueError('Invalid calendar')
    buttons = []
    config = data['catalog_config']
    for b in ([] if config is None else config['buttons']):
        if b['type'] not in ('tickets', 'skipass_topups') or b.get('enabled') is False:
            continue
        sections = []
        for s in b['sections']:
            groups = []
            for g in s['groups']:
                items = []
                for item in g['items']:
                    if not item['id'] or not item['name'] or type(item['price']) is not int or item['price'] < 0:
                        raise ValueError('Invalid tariff')
                    clean = {k: item.get(k) for k in ('id', 'name', 'price', 'age', 'day_type',
                                                       'description', 'image_position')}
                    url = server.rewrite_backend_asset_url(item.get('image_url'))
                    if isinstance(url, str) and url.startswith((base + '/storage/', base + '/timeline/')):
                        clean['image_url'] = server.cache_backend_asset_url(url)
                    items.append(clean)
                groups.append({'title': g.get('title'), 'items': items})
            sections.append({'title': s['title'], 'groups': groups})
        buttons.append({'type': b['type'], 'title': b['title'], 'description': b.get('description'),
                        'sections': sections})
    return {'payment_mode': data.get('payment_mode', 'disabled'), 'payment_provider': data.get('payment_provider'),
            'pinpad_enabled': data.get('pinpad_enabled') is True,
            'rental_card_enabled': all(data.get(k) is True for k in (
                'rental_section_enabled', 'rental_create_enabled', 'rental_payment_enabled')),
            'catalog_config': {'buttons': buttons}, 'day_types_calendar': calendar,
            'skipass_topup_section_enabled': data['skipass_topup_section_enabled'] is True,
            'ticket_section_enabled': data['ticket_section_enabled'] is True}


def price_grid(line, minutes, day):
    # Mirror RentalWidgetPricing::price only for the published legacy model.
    # Do not infer the price of an unsupported session/calendar tariff.
    t = line['tariff']
    if t['pricing_model'] != 'legacy' or t['day_type'] not in (day, 3):
        return None
    base = t['base_price']
    included = max(1, math.floor(float(t['duration_hours']) * 60 + .5))
    step = t.get('overtime_division_minutes') or 0
    extra = t.get('overtime_division_price') or 0
    if any(type(n) is not int or n < 0 for n in (base, step, extra)):
        raise ValueError('Invalid rental tariff')
    prices = []
    for duration in minutes:
        periods = math.ceil(max(0, duration-included)/step) if t.get('has_overtime_charge') and step else 0
        prices.append(base + periods*extra)
    if prices[0] != line['unit_price']:
        raise ValueError('Unexpected rental quote')
    return prices


def quote_lines(pickup_date, minutes, selection):
    # Same non-reserving quote as the public rental form. Never call order or payment routes.
    try:
        answer = post(QUOTE, {'items': [{'type': 'rent', 'mode': 'new', 'pickup_date': pickup_date,
                                        'duration_minutes': minutes, 'selection': selection}]})
    except urllib.error.HTTPError as error:
        if error.code != 422:
            raise
        # A missing size/category must not hide unrelated items.
        if len(selection) == 1:
            return []
        return [line for entry in selection for line in quote_lines(pickup_date, minutes, [entry])]
    if answer['currency'] != 'RUB':
        raise ValueError('Unexpected currency')
    lines = answer['items'][0]['payload']['lines']
    if {(l['kind'], l['id']) for l in lines} != {(s['kind'], s['id']) for s in selection}:
        raise ValueError('Incomplete quote')
    return lines


def load_rent():
    data = vg_public.read(RENT)['items']
    if not data['enabled'] or not data['offers']:
        return {'enabled': False}
    duration = data['duration']
    lo, hi, step = [duration[k] for k in ('min_minutes', 'max_minutes', 'step_minutes')]
    if not (0 < lo <= hi and step > 0 and (hi-lo)//step <= 500):
        raise ValueError('Unknown rental duration')
    minutes = list(range(lo, hi+1, step))
    dates = {date.fromisoformat(d).isoformat(): day for d, day in data['day_types'].items()
             if day in (0, 1, 2) and data['today'] <= d <= data['last_date']}
    if data['today'] not in dates:
        raise ValueError('Missing rental dates')
    offers = {}
    for item in data['offers']:
        kind, ident = item['kind'], item['id']
        if kind not in ('kit', 'category') or type(ident) is not int or ident <= 0 or not item['title']:
            raise ValueError('Invalid rental item')
        offers[kind, ident] = {'kind': kind, 'id': ident, 'title': item['title'],
                               'description': item.get('description'), 'prices': {}}
    if len(offers) > 50:
        raise ValueError('Unexpected catalog size')
    selection = [{'kind': kind, 'id': ident, 'quantity': 1} for kind, ident in offers]
    for day in sorted(set(dates.values())):
        pickup = min(d for d, value in dates.items() if value == day)
        for line in quote_lines(pickup, lo, selection):
            grid = price_grid(line, minutes, day)
            if grid:
                offers[line['kind'], line['id']]['prices'][str(day)] = grid
    return {'enabled': True, 'minutes': minutes, 'dates': sorted(dates), 'offers': list(offers.values())}


def temporary_resort_error(error):
    if isinstance(error, urllib.error.HTTPError):
        return error.code in (408, 429) or 500 <= error.code < 600
    return isinstance(error, (TimeoutError, ConnectionError, urllib.error.URLError, IncompleteRead))


class Snapshot:
    def __init__(self, server, directory):
        identity = [server.BACKEND_API_BASE_URL, server.TERMINAL_ID, server.TERMINAL_NAME]
        self.scope = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:20]
        self.directory = Path(directory)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.entries = {}
        self.failed = set()
        self.loaders = {'catalog': lambda: load_catalog(server), 'rates': vg_public.rates,
                        'limits': vg_public.limits, 'rent': load_rent, 'resort': lambda: load_resort(server),
                        'tickets': vg_public.tickets, 'hours': lambda: load_hours(server)}
        for key in INTERVALS:
            try:
                entry = json.loads(self.path(key).read_bytes())
                raw = json.dumps(entry['data'], sort_keys=True).encode()
                if (entry['scope'] == self.scope and entry['key'] == key and
                        entry['checksum'] == hashlib.sha256(raw).hexdigest() and
                        0 < entry['updated'] <= time.time()+60 and isinstance(entry['data'], dict)):
                    self.entries[key] = entry
            except (OSError, KeyError, TypeError, ValueError):
                continue

    def path(self, key):
        version = 2 if key in ('resort', 'tickets') else 1
        return self.directory / f'vg-v{version}-{self.scope}-{key}.json'

    def refresh(self, key):
        data = self.loaders[key]()
        raw = json.dumps(data, sort_keys=True).encode()
        now = time.time()
        entry = {'data': data, 'key': key, 'scope': self.scope, 'updated': now if key == 'resort' else int(now),
                 'checksum': hashlib.sha256(raw).hexdigest()}
        # Heartbeats only refresh memory. Persist a changed map, not a file per second.
        with self.lock:
            if key == 'resort' and self.entries.get(key, {}).get('checksum') == entry['checksum']:
                self.entries[key] = entry
                self.failed.discard(key)
                return
        self.directory.mkdir(exist_ok=True, parents=True)
        path = self.path(key)
        tmp = path.with_suffix('.tmp')
        with tmp.open('w', encoding='utf-8') as out:
            json.dump(entry, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        with self.lock:
            self.entries[key] = entry
            self.failed.discard(key)

    def view(self):
        now = time.time()
        result = {}
        with self.lock:
            for key, entry in self.entries.items():
                age = now - entry['updated']
                expired = age >= RESORT_MAX_AGE if key == 'resort' else age > INTERVALS[key]+60
                result[key] = {'data': entry['data'], 'updated': entry['updated'],
                               'stale': key in self.failed or age < -1 or expired}
        return result

    def run(self, key):
        failures = 0
        while not self.stop.is_set():
            try:
                self.refresh(key)
                failures = 0
                wait = INTERVALS[key]
            except Exception as error:
                # Record the incident once, even when the resort feed polls every second.
                if failures == 0:
                    failure(key, 'refresh_failed', error=error)
                # A failed source must neither replace a good snapshot nor stop the worker.
                # A missed poll does not invalidate a recent map or extend its lifetime.
                if key != 'resort' or not temporary_resort_error(error):
                    with self.lock:
                        self.failed.add(key)
                wait = 45
                # Retry only read-only CRM feeds on transport failures. Keep checkout
                # disabled until a fresh catalog passes validation and is saved.
                if (key in ('catalog', 'hours')
                        and isinstance(error, (TimeoutError, ConnectionError, urllib.error.URLError))
                        and not isinstance(error, urllib.error.HTTPError)):
                    wait = (2, 8, 45)[min(failures, 2)]
                if key == 'resort':
                    wait = (1, 2, 5, 10)[min(failures, 3)]
                failures += 1
            self.stop.wait(wait)

    def start(self):
        for key in INTERVALS:
            threading.Thread(target=self.run, args=(key,), daemon=True, name='vg-'+key).start()
