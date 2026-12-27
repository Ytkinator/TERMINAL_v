"""Public school widget adapter. The widget and CRM own prices, availability and debit."""
import html
import json
import re
import secrets
import threading
import time
from collections import Counter
from datetime import date
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request

SHOP = 'https://shop.skischool.club'


class Problem(Exception):
    """Fixed public error code, never a provider message or scan."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def widget(path, params=None, payload=None):
    url = SHOP + '/api/v1/' + path
    if params:
        url += '?' + urlencode(params)
    writing = payload is not None
    request = Request(url, data=json.dumps(payload).encode() if writing else None,
                      headers={'Accept': 'application/json', 'Content-Type': 'application/json'})
    # A missing response to a write can mean the debit committed. Never resend.
    for attempt in range(1 if writing else 2):
        try:
            with build_opener(NoRedirect).open(request, timeout=9) as response:
                if response.status != 200 or response.headers.get_content_type() != 'application/json':
                    raise ValueError
                result = json.loads(response.read(2_000_000))
                if not isinstance(result, dict):
                    raise ValueError
                if result.get('error') or result.get('warning') or result.get('status') in ('error', 'warning'):
                    raise Problem('uncertain' if writing else 'unavailable')
                return result
        except HTTPError as error:
            with error:
                # The widget also uses 422 for internal failures. Only treat
                # known business rejections as definitive, never display raw text.
                body = error.read(8192) if writing and error.code == 422 else b''
            if error.code == 409:
                raise Problem('changed') from None
            if error.code == 422:
                if writing:
                    try:
                        reason = json.loads(body).get('error')
                    except (ValueError, AttributeError):
                        reason = None
                    if not isinstance(reason, str) or not re.search(
                            r'абонемент (?:закончился|не |уже |ещё )|срок действия абонемента|'
                            r'нет доступных|занято|уже записан|абонемента недостаточно|'
                            r'не подходит|несовместим|недостаточно (?:занятий|минут)|нет свободных мест', reason, re.I):
                        raise Problem('uncertain') from None
                raise Problem('declined' if writing else 'unavailable') from None
            raise Problem('uncertain' if writing else 'offline') from None
        except (HTTPException, OSError, ValueError):
            if writing or attempt:
                raise Problem('uncertain' if writing else 'offline') from None


def label(value, limit=90):
    return ' '.join(html.unescape(re.sub(r'<[^>]*>', ' ', str(value or ''))).split())[:limit]


def person(name):
    return tuple(sorted(label(name).casefold().replace('ё', 'е').split()))


def number(value):
    if type(value) is not int or not 1 <= value <= 2147483647:
        raise Problem('invalid')
    return value


def day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise Problem('invalid')
    return value


def minutes(value):
    if not re.fullmatch(r'(?:[01]?\d|2[0-3]):[0-5]\d|24:00', value):
        raise ValueError
    h, m = map(int, value.split(':'))
    return h * 60 + m


def clock(value):
    return '%02d:%02d' % divmod(value, 60)


def slots(info):
    first, last = minutes(info['start']), minutes(info['end'])
    step = number(int(info['interval_minutes']))
    minimum = number(int(info['min_duration_minutes']))
    maximum = number(int(info['max_duration_minutes'] or 1440))
    busy = [(minutes(b['start']), int(b['duration_minutes'])) for b in info.get('blocks', [])]
    windows = info.get('school_hours', [info])
    result = {}
    for window in windows:
        until = min(last, minutes(window['end']))
        for start in range(minutes(window['start']), until - minimum + 1, step):
            if start < first:
                continue
            ends = [clock(end) for end in range(start + minimum, min(start + maximum, until) + 1, step)
                    if not any(start < t + duration and end > t for t, duration in busy)]
            if ends:
                result[clock(start)] = ends
    return result


def group_data(row):
    total = int(row.get('group_size_total') or 0)
    used = int(row.get('occupied_count') or 0)
    return {
        'title': label(row['title']), 'trainer': label((row.get('instructor') or {}).get('name')),
        'trainerId': (row.get('instructor') or {}).get('id'),
        'sport': label((row.get('implement') or {}).get('title')),
        'duration': int(row['duration_minutes']), 'full': bool(row.get('is_full') or (total and used >= total)),
        'places': max(0, total - used) if total else None, 'free': bool(row.get('free')),
    }


class School:
    def __init__(self, team, fetch=widget):
        self.fetch = fetch
        keys = [person(item['name']) for item in team]
        counts = Counter(keys)
        self.photos = {key: i for i, key in enumerate(keys) if counts[key] == 1 and len(key) >= 2}

    def catalog(self, data):
        kind = data['kind']
        if kind not in ('individual', 'group'):
            raise Problem('invalid')
        params = {'button': kind}
        if data.get('date'):
            params['date'] = day(data['date'])
        response = self.fetch(kind + 's', params)
        days = [day(d['date']) for d in response['dates'] if kind != 'group' or d.get('has_groups', True)]
        if not days:
            return {'dates': [], 'items': []}
        current = params.get('date', days[0])
        if 'date' not in params and current != response['dates'][0]['date']:
            return self.catalog({'kind': kind, 'date': current})
        if current not in days:
            raise Problem('unavailable')
        if kind == 'individual':
            people = response['instructors']
            counts = Counter(person(p['name']) for p in people)
            items = [{'id': number(p['id']), 'name': label(p['name']),
                      'photo': self.photos.get(person(p['name'])) if counts[person(p['name'])] == 1 else None}
                     for p in people]
            items.sort(key=lambda i: i['name'])
        else:
            items = [dict(group_data(g), id=number(g['id']), time=clock(minutes(g['time'])))
                     for g in response['groups']]
            counts = {}
            for item in items:
                counts.setdefault(person(item['trainer']), set()).add(item['trainerId'])
            for item in items:
                key = person(item['trainer'])
                item['photo'] = self.photos.get(key) if len(counts[key]) == 1 else None
        return {'date': current, 'dates': days, 'items': items}

    def options(self, data):
        trainer, selected = number(data['id']), day(data['date'])
        result = self.fetch('individual', {'instructor_id': trainer, 'date': selected, 'button': 'individual'})
        if trainer != result['instructor']['id'] or selected not in [d['date'] for d in result['dates']]:
            raise Problem('changed')
        sports = [{'id': number(s['id']), 'title': label(s['title']),
                   'styles': [{'label': label(v['title']), 'value': v['value']} for v in s['subtypes']]}
                  for s in result['implements'] if s.get('subtypes')]
        return {'trainer': label(result['instructor']['name']), 'sports': sports,
                'slots': slots(result['time']), 'maxStudents': min(50, number(int(result['max_students'] or 1))),
                'note': label(result.get('important_text'), 450)}

    def quote(self, data):
        item, selected, kind = number(data['id']), day(data['date']), data['kind']
        if kind == 'group':
            result = self.fetch('group/' + str(item), {'button': 'group'})
            summary = group_data(result)
            if summary['full'] or summary['free']:
                raise Problem('unavailable')
            when, start = result['start'].split()
            if when != selected or start != data['start'] or summary['trainerId'] != data['trainerId']:
                raise Problem('changed')
            summary.update(start=start, note=label(result.get('important_text'), 450),
                           description=label(result.get('description'), 700))
            booking = {'button': 'group', 'id': item}
            handoff = '/group/%d?button=group' % item
        elif kind == 'individual':
            options = self.options(data)
            start, end = data['start'], data['end']
            sport = next((s for s in options['sports'] if s['id'] == data['sport']), None)
            style = next((v for v in sport['styles'] if v['value'] == data['style']), None) if sport else None
            count = number(data['count'])
            if (not style or end not in options['slots'].get(start, []) or type(data['child']) is not bool
                    or count > options['maxStudents']):
                raise Problem('unavailable')
            booking = dict(instructor_id=item, button='individual', date=selected, start=start, end=end,
                           implement_id=sport['id'], implement_subtype=style['value'],
                           students_count=count, is_child=int(data['child']))
            result = self.fetch('individual/price', booking)
            handoff = '/individual/%d?' % item + urlencode(dict(
                date=selected, start=start, end=end, implement=sport['id'], button='individual'))
            summary = dict(trainer=options['trainer'], sport=sport['title'], style=style['label'],
                           count=count, child=data['child'], start=start, duration=minutes(end) - minutes(start),
                           note=options['note'])
        else:
            raise Problem('invalid')
        allowed = [m for m in ['online', 'abonement'] if m in result.get('pay_types', [])]
        quote_hash = result.get('quote_hash')
        if not allowed or not isinstance(quote_hash, str) or not quote_hash:
            raise Problem('unavailable')
        booking['expected_quote_hash'] = quote_hash
        summary.update(kind=kind, date=selected, amount=number(result['price']), methods=allowed)
        if 'online' in allowed:
            summary['url'] = SHOP + '/app' + handoff
        return summary, booking

    def redeem(self, booking, code):
        payload = dict(booking, abonement_code=code, utm_source='krylo_kiosk')
        if payload['button'] == 'group':
            path = 'group/pay/abonement/' + str(payload.pop('id'))
            payload['check_repeat'] = True
            prefix = 'orgrchc_'
        else:
            path = 'individual/pay/abonement'
            prefix = 'oric_'
        result = self.fetch(path, payload=payload)
        if result.get('repeat_token'):
            raise Problem('duplicate')
        if not re.fullmatch(prefix + r'[0-9a-fA-F-]{36}', str(result.get('hash', ''))):
            raise Problem('uncertain')


class Desk:
    """One physical reader, one short-lived attempt. The browser never receives a pass code."""
    def __init__(self, school, reader):
        self.school = school
        self.reader = reader
        self.lock = threading.Lock()
        self.token = None
        self.scanner = None
        self.timer = None
        self.attempt = None
        self.code = None
        self.busy = False
        self.deadline = 0

    def _clear(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.token = self.code = self.attempt = None
        if self.scanner:
            self.scanner.close()
            self.scanner = None

    def _expire(self, token):
        with self.lock:
            if token == self.token:
                self._clear()

    def _limit(self, seconds):
        self.deadline = time.monotonic() + seconds
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(seconds, self._expire, (self.token,))
        self.timer.daemon = True
        self.timer.start()

    def handle(self, action, data):
        if action == 'catalog':
            return self.school.catalog(data)
        if action == 'options':
            return self.school.options(data)
        if action == 'quote':
            summary, booking = self.school.quote(data)
            with self.lock:
                if self.busy:
                    raise Problem('busy')
                self._clear()
                if 'abonement' in summary['methods']:
                    self.token = secrets.token_urlsafe(24)
                    self.attempt = booking
                    self._limit(120)
                    summary['ticket'] = self.token
                return summary

        with self.lock:
            if not self.token or data.get('ticket') != self.token or self.deadline <= time.monotonic():
                raise Problem('expired')
            if action == 'cancel':
                self._clear()
                return {}
            try:
                if action == 'arm' and not self.scanner and not self.code:
                    self.scanner = self.reader()
                    self._limit(45)
                    return {}
                if action == 'read' and self.scanner:
                    self.code = self.scanner.read()
                    if self.code == 'test':
                        self._clear()
                        return {'test': True}
                    if self.code:
                        self.scanner.close()
                        self.scanner = None
                        self._limit(25)
                    return {'scanned': bool(self.code)}
            except (OSError, ValueError) as error:
                self._clear()
                raise Problem('invalid_scan' if isinstance(error, ValueError) else 'reader') from None
            if action != 'confirm' or not self.code:
                raise Problem('invalid')
            booking, code = self.attempt, self.code
            self._clear()
            self.busy = True
        try:
            self.school.redeem(booking, code)
            return {'booked': True}
        finally:
            with self.lock:
                self.busy = False
