import json
import tempfile
from datetime import date, timedelta
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import vg_sync as sync


def profile(name='Test'):
    return SimpleNamespace(TERMINAL_NAME=name, TERMINAL_ID='2', TERMINAL_CODE='do-not-store',
                           BACKEND_API_BASE_URL='https://vg-admin.eskimos.ski',
                           rewrite_backend_asset_url=lambda url: url)


class LocalCatalog(unittest.TestCase):
    @patch.object(sync, 'post')
    def test_hours_only_publish_todays_intervals(self, post):
        post.return_value = {'data': {'today': '2030-01-02', 'days': {'2030-01-02': {
            'resort': None, 'school': [{'start': '09:00', 'end': '16:30'}, {'start': '17:00', 'end': '23:00'}],
            'rent': [], 'internal': 'ignore'}}}}
        self.assertEqual(sync.load_hours(profile()), {
            'today': '2030-01-02', 'resort': 'Работает', 'school': '09:00–16:30, 17:00–23:00', 'rent': 'Закрыто'})
        post.assert_called_once_with('https://vg-admin.eskimos.ski/api/v1/tickets/terminal/opening-hours',
                                     {'terminal_code': 'do-not-store'})

    @patch.object(sync.vg_public, 'read')
    def test_widget_ticket_sections_are_isolated_and_survive_restart(self, read):
        service = {'code': 'tickets', 'enabled': True, 'payment_types': {'online': True}}
        services = {'services': [service]}
        row = {'id': 42, 'title': 'Туда', 'price': 850, 'requires_visit_date': True, 'private': 'ignore'}
        group = {'title': '', 'items': [row, {'id': 21, 'title': 'Парк', 'price': 1000, 'informational': True,
                                            'information_text': '<b>Только в кассе</b>'}]}
        section = {'title': 'Взрослый', 'categories': [group, {'items': []}]}
        catalog = {'layout_version': 2, 'sections': [section, {'title': 'Детский', 'categories': []}]}
        response = {'items': [{'title': 'Другой билет'}],
                    'button_catalogs': {'tickets': catalog, 'tickets_2': {'sections': []}}}
        read.side_effect = [services, response]
        self.service.refresh('tickets')
        saved = sync.Snapshot(profile(), self.directory).view()['tickets']['data']
        self.assertTrue(saved['online'])
        self.assertEqual([s['title'] for s in saved['sections']], ['Взрослый'])
        groups = saved['sections'][0]['groups']
        self.assertEqual(len(groups), 1)
        first, second = groups[0]['items']
        self.assertTrue(first['requires_visit_date'])
        self.assertEqual(first['tariff_id'], 42)
        self.assertEqual(first['price'], 850)
        self.assertNotIn('private', first)
        self.assertEqual(second['information_text'], 'Только в кассе')
        row['price'] = -1
        read.side_effect = [services, response]
        self.assertRaises(ValueError, self.service.refresh, 'tickets')
        self.assertEqual(self.service.view()['tickets']['data'], saved)
        service['enabled'] = False
        read.side_effect = [services]
        self.service.refresh('tickets')
        self.assertEqual(self.service.view()['tickets']['data'], {'sections': [], 'online': False})

    @patch.object(sync.vg_public, 'read')
    def test_no_fallback_to_unrelated_ticket_buttons(self, read):
        read.side_effect = [{'services': [{'code':'tickets', 'enabled':True}]},
                            {'items': [{'title':'Тест'}], 'button_catalogs':{'tickets_2':{}}}]
        self.assertRaises(KeyError, self.service.refresh, 'tickets')
        self.assertNotIn('tickets', self.service.view())

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.service = sync.Snapshot(profile(), self.directory)

    def schedule(self):
        today = date(2026, 12, 25)
        return {'today': today.isoformat(), 'timezone': 'Europe/Moscow',
                'days': {(today + timedelta(days=n)).isoformat(): None for n in range(30)}}

    @patch.object(sync, 'post')
    def test_calendar_changes_reach_memory_and_disk_together(self, post):
        days = self.schedule()
        entry = {'schedule': days, 'trails': [], 'lifts': [
            {'title': 'Канатная дорога', 'enabled': True, 'type': 'gondola', 'status': 'open'}]}
        post.return_value = {'data': entry}
        days['days']['2026-12-26'] = []
        days['days']['2026-12-27'] = [{'start': '10:00', 'end': '24:00'}]
        self.service.refresh('resort')
        view = self.service.view()['resort']['data']
        self.assertIsNone(view['days']['2026-12-25'])
        self.assertEqual(view['days']['2026-12-26'], [])
        self.assertEqual(view['days']['2026-12-27'], ['10:00–24:00'])
        self.assertIn('2027-01-23', view['days'])
        with patch.object(sync.os, 'replace') as write:
            self.service.refresh('resort')
            write.assert_not_called()
        entry['lifts'][0]['status'] = 'closed'
        days['days']['2026-12-27'] = []
        self.service.refresh('resort')
        current = sync.Snapshot(profile(), self.directory).view()['resort']['data']
        self.assertEqual(current['days']['2026-12-27'], [])
        self.assertEqual(current['lifts'][0]['status'], 'closed')
        days['days'].pop('2027-01-23')
        self.assertRaises(ValueError, self.service.refresh, 'resort')
        self.assertEqual(self.service.view()['resort']['data'], current)
        with patch.object(sync.time, 'time', return_value=sync.time.time()+10):
            self.assertTrue(self.service.view()['resort']['stale'])
        entry.pop('schedule')
        self.assertRaises(KeyError, self.service.refresh, 'resort')

    @patch.object(sync.vg_public, 'read', side_effect=TimeoutError())
    @patch.object(sync, 'post')
    def test_resort_uses_crm_and_clears_an_empty_map(self, post, read):
        post.return_value = {'data': {'schedule': self.schedule(), 'trails': [{'enabled': True, 'title': 'А', 'vertical_drop_m': 50}], 'lifts': []}}
        self.service.refresh('resort')
        post.assert_called_once_with('https://vg-admin.eskimos.ski/api/v1/tickets/terminal/resort-map',
                                     {'terminal_code': profile().TERMINAL_CODE, 'include_schedule': True})
        self.assertEqual(self.service.view()['resort']['data']['trails'][0]['vertical_drop_m'], 50)
        self.assertNotIn(profile().TERMINAL_CODE, self.service.path('resort').read_text())
        post.return_value = {'data': {'schedule': self.schedule(), 'trails': [], 'lifts': []}}
        self.service.refresh('resort')
        self.assertEqual(self.service.view()['resort']['data']['trails'], [])
        other = profile()
        other.BACKEND_API_BASE_URL = 'https://example.test'
        with self.assertRaises(ValueError):
            sync.load_resort(other)
        self.assertEqual(post.call_count, 2)

    def test_persistent_scoped_and_corruption(self):
        self.service.loaders['rates'] = lambda: {'locker':[100,30]}
        self.service.refresh('rates')
        self.assertEqual(self.service.view(), sync.Snapshot(profile(), self.directory).view())
        self.assertFalse(sync.Snapshot(profile('different'), self.directory).view())
        path = self.service.path('rates')
        path.write_text(path.read_text().replace('100', '999', 1))
        self.assertFalse(sync.Snapshot(profile(), self.directory).view())

    def test_failure_retains_last_data_and_recovery(self):
        self.service.loaders['rent'] = lambda: {'enabled': True}
        self.service.refresh('rent')
        def outage():
            self.service.stop.set()
            raise TimeoutError()
        self.service.loaders['rent'] = outage
        self.service.run('rent')
        self.assertTrue(self.service.view()['rent']['stale'])
        self.assertTrue(self.service.view()['rent']['data']['enabled'])
        self.service.loaders['rent'] = lambda: {'enabled': False}
        self.service.refresh('rent')
        self.assertFalse(self.service.view()['rent']['stale'])
        self.assertFalse(self.service.view()['rent']['data']['enabled'])

    def test_atomic_write(self):
        self.service.loaders['limits'] = lambda: {'enabled': True}
        self.service.refresh('limits')
        with patch.object(sync.os, 'replace', side_effect=OSError):
            self.service.loaders['limits'] = lambda: {'enabled': False}
            self.assertRaises(OSError, self.service.refresh, 'limits')
        self.assertTrue(sync.Snapshot(profile(), self.directory).view()['limits']['data']['enabled'])

    def test_resort_retries_preserve_only_recent_confirmed_statuses(self):
        service = self.service

        def http(code):
            return sync.urllib.error.HTTPError('test', code, '', {}, None)

        with patch.object(sync.time, 'time', return_value=1000) as now:
            service.loaders['resort'] = lambda: {'status': 'open'}
            service.refresh('resort')
            attempts = [TimeoutError(), http(503), ConnectionResetError(), {'status': 'closed'},
                        http(403), TimeoutError(), {'status': 'open'}, ValueError()]
            timestamps = iter([1002, 1005, 1006, 1007, 1008, 1009, 1010, 1011])
            seen = []

            def wait(seconds):
                entry = service.view()['resort']
                seen.append((seconds, entry['updated'], entry['stale'], entry['data']['status']))
                now.return_value = next(timestamps, None)
                if now.return_value is None:
                    service.stop.set()

            now.return_value = next(timestamps)
            with patch.dict(service.loaders, resort=Mock(side_effect=attempts)), patch.object(service.stop, 'wait', wait):
                service.run('resort')
            self.assertEqual(seen, [
                (1, 1000, False, 'open'), (2, 1000, False, 'open'), (5, 1000, True, 'open'),
                (1, 1007, False, 'closed'), (1, 1007, True, 'closed'), (2, 1007, True, 'closed'),
                (1, 1010, False, 'open'), (1, 1010, True, 'open')])

    def test_quick_crm_recovery_does_not_enable_a_stale_catalog(self):
        service = self.service
        service.loaders['catalog'] = lambda: {'payment_mode': 'qr'}
        service.refresh('catalog')
        attempts = iter([TimeoutError(), ConnectionResetError(), TimeoutError(),
                         {'payment_mode': 'disabled'}, sync.urllib.error.URLError('offline')])
        seen = []

        def load():
            result = next(attempts)
            if isinstance(result, Exception):
                raise result
            return result

        def wait(seconds):
            entry = service.view()['catalog']
            seen.append((seconds, entry['stale'], entry['data']['payment_mode']))
            if len(seen) == 5:
                service.stop.set()

        service.loaders['catalog'] = load
        with patch.object(service.stop, 'wait', wait):
            service.run('catalog')
        self.assertEqual(seen, [(2, True, 'qr'), (8, True, 'qr'), (45, True, 'qr'),
                                (120, False, 'disabled'), (2, True, 'disabled')])

    def test_quick_retries_exclude_http_errors_invalid_data_and_rent_quotes(self):
        for key, error in [('catalog', sync.urllib.error.HTTPError('test', 429, '', {}, None)),
                           ('catalog', ValueError()), ('rent', TimeoutError())]:
            with self.subTest(key=key):
                service = sync.Snapshot(profile(), self.directory)
                with patch.object(service, 'refresh', side_effect=error), patch.object(
                        service.stop, 'wait', side_effect=lambda _: service.stop.set()) as wait:
                    service.run(key)
                wait.assert_called_once_with(45)

    def test_read_while_upstream_blocked(self):
        self.service.loaders['rent'] = lambda: {'enabled': True}
        self.service.refresh('rent')
        started, release = threading.Event(), threading.Event()
        def slow():
            started.set()
            release.wait(5)
            return {'enabled':False}
        self.service.loaders['rent'] = slow
        task = threading.Thread(target=self.service.refresh, args=('rent',))
        task.start()
        self.assertTrue(started.wait(1))
        self.assertTrue(self.service.view()['rent']['data']['enabled'])
        release.set()
        task.join()
        self.assertFalse(self.service.view()['rent']['data']['enabled'])

    @patch.object(sync, 'post')
    def test_catalog_allowlist(self, post):
        source = {'terminal_name':'Test','terminal_code':'do-not-store', 'private':'hidden',
                  'day_types_calendar':[{'date':'2026-12-15','type':'weekend'}],
                  'catalog_config':{'buttons':[]},'ticket_section_enabled':False,
                  'skipass_topup_section_enabled':False}
        post.return_value = source
        self.service.refresh('catalog')
        saved = self.service.path('catalog').read_text()
        self.assertNotIn('do-not-store',saved)
        self.assertNotIn('hidden',saved)
        self.assertEqual(json.loads(saved)['data']['day_types_calendar'][0]['type'],'weekend')
        source['terminal_name'] = 'another'
        with self.assertRaises(ValueError):
            self.service.refresh('catalog')
        self.assertEqual(saved, self.service.path('catalog').read_text())

    def test_price_grid_matches_minimum_and_overtime(self):
        line = {'unit_price':2500, 'tariff':{'day_type':0,'pricing_model':'legacy',
                'duration_hours':1, 'base_price':2500, 'has_overtime_charge':True,
                'overtime_division_minutes':30,'overtime_division_price':500}}
        self.assertEqual(sync.price_grid(line,[60,90,120],0), [2500,3000,3500])
        self.assertIsNone(sync.price_grid(line,[60],1))
        line['unit_price'] = 1
        self.assertRaises(ValueError,sync.price_grid,line,[60],0)
        line['tariff']['pricing_model'] = 'calendar'
        self.assertIsNone(sync.price_grid(line,[60],0))

    @patch.object(sync.vg_public,'read')
    @patch.object(sync,'post')
    def test_rent_read_only_per_day_type(self, post, read):
        read.return_value = {'items':{'enabled':True, 'today':'2026-12-15','last_date':'2026-12-17',
            'offers':[{'id':7,'kind':'category','title':'Шлем'}],
            'duration':{'min_minutes':60,'max_minutes':90,'step_minutes':30},
            'day_types':{'2026-12-15':0,'2026-12-16':0,'2026-12-17':1}}}
        def quote(url, payload):
            self.assertEqual(url,sync.QUOTE)
            self.assertEqual(list(payload),['items'])
            item = payload['items'][0]
            self.assertEqual(item['mode'],'new')
            self.assertEqual(item['selection'],[{'quantity':1,'kind':'category','id':7}])
            line = {'id':7,'kind':'category','unit_price':500,
                    'tariff':{'day_type':3,'pricing_model':'legacy','duration_hours':12,'base_price':500}}
            return {'currency':'RUB','items':[{'payload':{'lines':[line]}}]}
        post.side_effect = quote
        self.assertEqual(sync.load_rent()['offers'][0]['prices'],{'0':[500,500],'1':[500,500]})
        self.assertEqual(post.call_count,2)
