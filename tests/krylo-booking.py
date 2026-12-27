"""No network beyond loopback. Simulate both the reader and the school."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "krylo"))
from server import Kiosk
from lessons import Desk, Problem, School, slots, widget
from scanner import Scanner

DAY = '2027-01-03'
DATES = [{'date': DAY, 'has_groups': True}, {'date': '2027-01-04', 'has_groups': True}]
GROUP = dict(id=14, kind='group', date=DAY, trainerId=9, start='11:00')
LESSON = dict(id=9, kind='individual', date=DAY, start='10:00', end='11:00',
              sport=1, style='standard', count=1, child=False)
NAME = 'Тест Инструктор'
TEAM = [dict(name=NAME, sports=['Горные лыжи'], kids=True, senior=False, description='Тестовый профиль')]


class Reader:
    def read(self):
        return 'ABO-TESTTEST'

    def close(self):
        pass


class FakeWidget:
    def __init__(self):
        self.writes = []
        self.failure = None

    def __call__(self, path, params=None, payload=None):
        trainer = {'id': 9, 'name': NAME, 'phone': 'private'}
        group = dict(id=14, title='Группа для начинающих', instructor=trainer,
                     start=DAY + ' 11:00', time='11:00', duration_minutes=60, group_size_total=5,
                     occupied_count=2, is_full=False, implement={'title': 'Лыжи'}, free=False)
        quote = dict(price=4500, pay_types=['abonement', 'online'], quote_hash='test-hash')
        if path == 'groups':
            return dict(groups=[group, dict(group, is_full=True, id=15)], dates=DATES)
        if path == 'individuals':
            return dict(instructors=[trainer], dates=DATES)
        if path == 'individual':
            return dict(instructor=trainer, dates=DATES, max_students=3, implements=[
                {'title': 'Лыжи', 'id': 1, 'subtypes': [{'title': 'Обычное', 'value': 'standard'}]}],
                time=dict(start='10:00', end='13:00', interval_minutes=30, min_duration_minutes=60,
                          max_duration_minutes=120, blocks=[{'start': '11:00', 'duration_minutes': 30}]))
        if path == 'individual/price':
            return quote
        if path == 'group/14':
            return dict(group, **quote)
        if path in ['group/pay/abonement/14', 'individual/pay/abonement']:
            self.writes.append((path, payload))
            if self.failure:
                if isinstance(self.failure, dict):
                    return self.failure
                raise Problem(self.failure)
            return {'hash': ('oric_' if path.startswith('individual') else 'orgrchc_') +
                    '00000000-0000-4000-8000-000000000001'}
        raise AssertionError('unexpected path')


class BookingTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeWidget()
        self.desk = Desk(School(TEAM, self.fake), Reader)

    def tearDown(self):
        self.desk._clear()

    def scan(self, selection):
        ticket = {'ticket': self.desk.handle('quote', selection)['ticket']}
        self.desk.handle('arm', ticket)
        self.assertEqual(self.desk.handle('read', ticket), {'scanned': True})
        return ticket

    def test_fragmented_and_unrelated_codes(self):
        reader = Scanner.__new__(Scanner)
        reader.buffer = b''
        self.assertIsNone(reader.parse(b'ABO-TE'))
        self.assertEqual(reader.parse(b'STTEST\r\n'), 'ABO-TESTTEST')
        for bad in [b'https://invalid.test/\r', b'ABO-11111111\rABO-11111111\r', b'12345\n']:
            with self.assertRaises(ValueError):
                reader.parse(bad)

    def test_diagnostic_cannot_redeem(self):
        reader = Scanner.__new__(Scanner)
        reader.buffer = b''
        self.assertEqual(reader.parse(b'KRYLO-READER-TEST\r'), 'test')
        with patch.object(Reader, 'read', return_value='test'):
            ticket = {'ticket': self.desk.handle('quote', GROUP)['ticket']}
            self.desk.handle('arm', ticket)
            self.assertEqual(self.desk.handle('read', ticket), {'test': True})
            with self.assertRaises(Problem):
                self.desk.handle('confirm', ticket)
        self.assertFalse(self.fake.writes)

    def test_schedule_and_appointment_match(self):
        for d in [dict(LESSON, end='11:30'), dict(LESSON, count=4), dict(LESSON, style='other'),
                  dict(GROUP, start='09:00'), dict(GROUP, trainerId=11)]:
            with self.assertRaises(Problem):
                self.desk.handle('quote', d)
        self.assertFalse(self.fake.writes)
        available = slots(dict(start='10:00', end='15:00', interval_minutes=30,
                               min_duration_minutes=60, max_duration_minutes=120,
                               school_hours=[dict(start='11:00', end='12:00')]))
        self.assertEqual(available, {'11:00': ['12:00']})

    def test_duplicate_and_ambiguous_names(self):
        self.assertFalse(School(TEAM * 2).photos)
        row = self.desk.handle('catalog', {'kind': 'group'})['items'][0]
        self.assertEqual(row['photo'], 0)
        self.assertNotIn('private', json.dumps(row))

    def test_no_debit_after_cancel_wrong_ticket_or_timeout(self):
        ticket = self.scan(GROUP)
        with self.assertRaises(Problem):
            self.desk.handle('confirm', {'ticket': 'not-valid'})
        self.desk.handle('cancel', ticket)
        with self.assertRaises(Problem):
            self.desk.handle('confirm', ticket)
        ticket = self.scan(LESSON)
        self.desk.deadline = time.monotonic() - 1
        with self.assertRaises(Problem):
            self.desk.handle('confirm', ticket)
        self.assertFalse(self.fake.writes)

    def test_parallel_confirm_consumes_scan_once(self):
        ticket = self.scan(GROUP)
        def confirm(i):
            try:
                return self.desk.handle('confirm', ticket)['booked']
            except Problem:
                return False
        with ThreadPoolExecutor(5) as pool:
            self.assertEqual(sum(pool.map(confirm, range(10))), 1)
        self.assertEqual(len(self.fake.writes), 1)
        payload = self.fake.writes[0][1]
        self.assertIs(payload['check_repeat'], True)
        self.assertNotIn('repeat_token', payload)
        self.assertEqual(payload['expected_quote_hash'], 'test-hash')

    def test_conflict_timeout_and_repeated_seat(self):
        for failure, reason in [('declined', 'declined'), ('changed', 'changed'), ('uncertain', 'uncertain'),
                                ({'repeat_token': 'already-booked'}, 'duplicate'), ({'hash': 'wrong'}, 'uncertain')]:
            self.fake.failure = failure
            ticket = self.scan(GROUP)
            with self.assertRaisesRegex(Problem, reason):
                self.desk.handle('confirm', ticket)
            with self.assertRaisesRegex(Problem, 'expired'):
                self.desk.handle('confirm', ticket)
        self.assertEqual(len(self.fake.writes), 5)

    def test_real_transport_never_retries_write(self):
        with patch('lessons.build_opener') as opener:
            opener.return_value.open.side_effect = TimeoutError()
            with self.assertRaisesRegex(Problem, 'uncertain'):
                widget('group/pay/abonement/14', payload={'test': True})
            self.assertEqual(opener.return_value.open.call_count, 1)

    def test_touch(self):
        with Kiosk(port=0) as server:
            server.desk = self.desk
            server.assets['/team.json'] = ('application/json', json.dumps(TEAM).encode())
            server.assets['/team/0.jpg'] = server.assets['/groups.jpg']
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                subprocess.run(['node', str(Path(__file__).with_suffix('.cjs')), str(server.server_port)],
                               timeout=75, check=True)
            finally:
                server.shutdown()
        self.assertEqual([x[0] for x in self.fake.writes], ['individual/pay/abonement', 'group/pay/abonement/14'])
        self.assertEqual(self.fake.writes[0][1]['instructor_id'], 9)
        self.assertEqual(self.fake.writes[0][1]['is_child'], 1)
        self.assertEqual(self.fake.writes[0][1]['students_count'], 2)
        for _, body in self.fake.writes:
            self.assertEqual(body['abonement_code'], 'ABO-TESTTEST')


if __name__ == '__main__':
    unittest.main()
