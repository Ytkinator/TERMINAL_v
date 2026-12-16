import unittest
from unittest.mock import patch
import vg_public as public


class WidgetTests(unittest.TestCase):
    def setUp(self):
        public._cache.clear()
        self.addCleanup(public._cache.clear)

    @patch.object(public, 'read', side_effect=TimeoutError)
    def test_unavailable_cached(self, read):
        for _ in range(2):
            self.assertEqual(public.get('/api/vg/weather'), {'unavailable': True})
        read.assert_called_once_with(public.WEATHER)
        with self.assertRaises(KeyError):
            public.get('/api/vg/weather?redirect=example.org')

    @patch.object(public, 'read')
    def test_stale_forecast(self, read):
        read.return_value = {'items': [{
            'id': 'weather_34abe2d2-b0b9-4282-be95-824fcd391a4b', 'status': 'ok',
            'temperature_c': -4, 'forecast_at': '2020-12-01T04:30:00Z'}]}
        self.assertTrue(public.get('/api/vg/weather')['unavailable'])

    @patch.object(public, 'read')
    def test_storage_limits(self, read):
        money = {'money_topup': {
            'enabled': True, 'currency': 'RUB', 'min_amount_minor': 10000,
            'max_amount_minor': 2000000, 'step_amount_minor': 10000,
            'preset_amounts_minor': [50000, 100000]}}
        school = {'widget_service_buttons': [
            {'code': 'skipass_topups_2', 'enabled': True, 'skipass_include_money_topup': True}]}
        read.side_effect = [money, school]
        self.assertEqual(public.limits(), {'enabled': True, 'bounds': [100, 20000, 100],
                                           'presets': [500, 1000]})
        school['widget_service_buttons'][0]['enabled'] = False
        read.side_effect = [money, school]
        self.assertEqual(public.limits(), {'enabled': False})
        money['money_topup']['step_amount_minor'] = 1
        read.side_effect = [money]
        with self.assertRaises(ValueError):
            public.limits()

    @patch.object(public, 'read')
    def test_school_specific_storage(self, read):
        columns = [[{'type': 'text', 'html': '<h2>' + name + '</h2>'},
                    {'type': 'table', 'headers': ['name'], 'rows': [['example']]}]
                   for name in ['Прокат', 'Скипассы', 'Инструкторы']]
        read.return_value = {'widget_service_buttons': [
            {'enabled': True, 'code': 'custom_page_1', 'page_content': {'blocks': [
                {'type': 'columns', 'columns': columns}]}},
            {'enabled': True, 'code': 'skipass_topups_2', 'skipass_include_money_topup': True,
             'skipass_money_topup_description': '<b>100&nbsp;₽ за 30 минут</b>'}]}
        self.assertEqual(public.rates()['locker'], [100, 30])
        columns[0][1]['rows'] = []
        with self.assertRaises(ValueError):
            public.rates()

    @patch.object(public, 'read')
    def test_map_only_published_rows_and_no_inferred_status(self, read):
        crm = {'trails': [
                {'title': 'Hidden', 'enabled': False, 'status': 'open'},
                {'title': 'Трасса 2', 'enabled': True, 'status': 'none', 'difficulty': 'blue',
                 'description': '  Для  <b>начинающих</b>', 'private': 'hidden', 'length_m': 250}],
                'lifts': [{'title': 'К4', 'enabled': True, 'type': 'conveyor', 'status': 'closed', 'capacity_per_hour': 450}]}
        read.return_value = {'resort_map': {'enabled': False}, 'widget_announcement_bar': {'enabled': True, 'items': [{'text': 'Открыты трассы 2 и 3'}]}}
        plan = public.resort(crm)
        read.assert_not_called()
        self.assertEqual(len(plan['trails']), 1)
        self.assertNotIn('private', plan['trails'][0])
        self.assertEqual(plan['trails'][0]['status'], 'unknown')
        self.assertEqual(plan['trails'][0]['description'], 'Для начинающих')
        self.assertEqual(plan['lifts'][0]['status'], 'closed')
        self.assertNotIn('bulletin', plan)
        self.assertEqual(plan['lifts'][0]['capacity_per_hour'], 450)
