"""Public VG widget data. Only fixed, read-only URLs, no CRM credentials."""
from datetime import datetime, timezone
from html import unescape
from http.client import HTTPException
import json
import re
import threading
import time
import urllib.request

WEATHER = 'https://stkvg.ru/api/v1/widget/weather'
SCHOOL = 'https://vg.eskimos.ski/api/v1/school'
PASSES = 'https://stkvg.ru/api/v1/widget/catalog/skipass_topups'
SERVICES = 'https://vg.eskimos.ski/api/v1/widget/services'
TICKETS = 'https://vg.eskimos.ski/api/v1/widget/catalog/tickets'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read(url):
    client = urllib.request.build_opener(NoRedirect())
    with client.open(urllib.request.Request(url, headers={'Accept': 'application/json'}), timeout=6) as response:
        return json.loads(response.read(3_000_000))


def weather():
    point = next(i for i in read(WEATHER)['items']
                 if i['id'] == 'weather_34abe2d2-b0b9-4282-be95-824fcd391a4b')
    temp = point['temperature_c']
    stamp = datetime.fromisoformat(point['forecast_at'].replace('Z', '+00:00'))
    age = (datetime.now(timezone.utc) - stamp).total_seconds()
    if type(temp) not in (int, float) or not -60 <= temp <= 60 or not -3600 <= age < 10800 or point.get('status') != 'ok':
        raise ValueError('No current weather')
    return {'degrees': temp, 'condition': point.get('condition')}


def resort(plan):
    """Only the terminal API can provide resort objects and their statuses."""
    if not all(isinstance(plan[group], list) for group in ('trails', 'lifts')):
        raise ValueError('Invalid CRM map')

    def clean(value, size=120):
        if not isinstance(value, str):
            return ''
        text = ' '.join(unescape(re.sub('<[^>]+>', ' ', value)).split())
        return text if len(text) <= size else text[:size-1] + '…'

    def items(group):
        result = []
        for item in plan[group]:
            if type(item.get('enabled')) is not bool:
                raise ValueError('Invalid publication flag')
            if not item['enabled']:
                continue
            title = clean(item['title'], 80)
            if not title:
                continue
            status = item.get('status')
            row = {'title': title,
                   'status': status if status in ('open', 'closed', 'planned', 'maintenance') else 'unknown',
                   'description': clean(item.get('description'), 90),
                   'hours': clean(item.get('working_hours'), 55)}
            if group == 'trails':
                row['difficulty'] = clean(item.get('difficulty'), 16)
            else:
                row['type'] = clean(item.get('type'), 16)
            metric = 'vertical_drop_m' if group == 'trails' else 'capacity_per_hour'
            value = item.get(metric)
            if type(value) is int and 0 <= value <= (10000 if group == 'trails' else 100000):
                row[metric] = value
            length = item.get('length_m')
            if type(length) is int and 0 < length <= 100000:
                row['length'] = length
            result.append(row)
        return result

    return {'enabled': True, 'source': 'crm', 'trails': items('trails'), 'lifts': items('lifts')}


def tickets():
    """Same independent button, section order and nested groups as the VG ticket page."""
    services = read(SERVICES)['services']
    if not isinstance(services, list):
        raise ValueError('Invalid widget services')
    service = next((s for s in services if s['code'] == 'tickets'), None)
    if not service or service['enabled'] is not True:
        return {'sections': [], 'online': False}
    # Never substitute the general catalog (it includes unrelated attractions).
    catalog = read(TICKETS)['button_catalogs']['tickets']
    if catalog['layout_version'] != 2 or not isinstance(catalog['sections'], list):
        raise ValueError('Invalid ticket catalog')

    def label(value):
        if value is not None and not isinstance(value, str):
            raise ValueError('Invalid ticket text')
        return ' '.join(unescape(re.sub('<[^>]+>', ' ', value or '')).split())

    sections = []
    for section in catalog['sections']:
        groups = []
        for group in section['categories']:
            items = []
            for item in group['items']:
                price = item['price']
                title = label(item['title'])
                info = item.get('informational', False)
                dated = item.get('requires_visit_date', False)
                days = item.get('validity_days', 0)
                ident = item['id']
                if (type(price) is not int or price < 0 or not title or
                        type(ident) is not int or ident <= 0 or type(days) is not int or not 0 <= days <= 3650 or (dated and days) or
                        type(info) is not bool or type(dated) is not bool):
                    raise ValueError('Invalid cableway tariff')
                items.append({'title': title, 'price': price, 'description': label(item.get('description')),
                              'tariff_id': ident, 'validity_days': days,
                              'requires_visit_date': dated, 'informational': info,
                              'information_text': label(item.get('information_text')) if info else ''})
            if items:
                groups.append({'title': label(group.get('title')), 'items': items})
        if groups:
            sections.append({'title': label(section.get('title')) or f'Раздел {len(sections)+1}',
                             'groups': groups})
    return {'sections': sections, 'online': service['payment_types']['online'] is True}


def rates():
    buttons = {b['code']: b for b in read(SCHOOL)['widget_service_buttons'] if b['enabled']}
    blocks = buttons['custom_page_1']['page_content']['blocks']
    tables = {}
    for pair in blocks:
        if pair.get('type') != 'columns':
            continue
        for col in pair['columns']:
            name = ''
            for part in col:
                if part['type'] == 'text':
                    heading = re.search(r'<h2>([^<]+)</h2>', part['html'])
                    if heading:
                        name = heading[1]
                if part['type'] == 'table' and name in ('Скипассы', 'Прокат', 'Инструкторы'):
                    tables[name] = {k: part[k] for k in ('headers', 'rows')}
    if len(tables) != 3 or any(
        not t['rows'] or not t['headers'] or
        any(not isinstance(row, list) or len(row) != len(t['headers']) or
            not all(isinstance(cell, str) for cell in row)
            for row in [t['headers'], *t['rows']]) for t in tables.values()
    ):
        raise ValueError('Unexpected VG tariffs')
    # The site-specific storage button supersedes the global top-up description.
    button = buttons['skipass_topups_2']
    desc = unescape(re.sub('<[^>]+>', ' ', button['skipass_money_topup_description']))
    rate = re.search(r'(\d+)\s*₽\s*за\s*(\d+)\s*мин', desc)
    if not rate or not button['skipass_include_money_topup']:
        raise ValueError('Unexpected storage terms')
    return {'tables': tables, 'locker': [int(rate[1]), int(rate[2])]}


def limits():
    money = read(PASSES)['money_topup']
    if not money['enabled'] or money['currency'] != 'RUB':
        return {'enabled': False}
    values = [money[k] for k in ('min_amount_minor', 'max_amount_minor', 'step_amount_minor')]
    if not all(type(v) is int and v > 0 and v % 100 == 0 for v in values) or values[0] > values[1]:
        raise ValueError('Unknown top-up rules')
    enabled = any(b['code'] == 'skipass_topups_2' and b['enabled'] and b.get('skipass_include_money_topup')
                  for b in read(SCHOOL)['widget_service_buttons'])
    if not enabled:
        return {'enabled': False}
    return {'enabled': True, 'bounds': [v // 100 for v in values],
            'presets': [x // 100 for x in money['preset_amounts_minor'] if type(x) is int and x % 100 == 0][:4]}


SOURCES = {'/api/vg/weather': (weather, 600), '/api/vg/rates': (rates, 900),
           '/api/vg/limits': (limits, 600)}
_cache = {}
_locks = {k: threading.Lock() for k in SOURCES}


def get(path):
    with _locks[path]:
        now = time.monotonic()
        valid_until, data = _cache.get(path, (0, None))
        if now >= valid_until:
            source, ttl = SOURCES[path]
            try:
                data = source()
            except (OSError, HTTPException, ValueError, LookupError, TypeError, StopIteration, AttributeError):
                data, ttl = {'unavailable': True}, 45
            _cache[path] = (now + ttl, data)
        return data
