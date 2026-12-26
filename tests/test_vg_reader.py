import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from threading import Event
from contextlib import nullcontext

import vg_reader as reader


INFO = b'\r\nIronLogic Z-2 USB\r\nS/N: TEST01\r\n'
NOISE = b'\x00\x80\x00\xff'


class ReaderTests(unittest.TestCase):
    def setUp(self):
        src = str(Path(__file__).resolve().parents[3] / 'eski-reader')
        sys.path.insert(0, src)
        self.addCleanup(sys.path.remove, src)

    def test_select_only_z2(self):
        serial, ports = Mock(), Mock()
        good = Mock(vid=0x403, pid=0x1234, device='COM6')
        bank = Mock(vid=0x1234, pid=0x101, device='COM5')
        with patch.object(sys, 'platform', 'win32'), patch.dict(
                sys.modules, {'serial': serial, 'serial.tools.list_ports': ports}):
            for devices in [[], [bank], [good,good]]:
                ports.comports.return_value = devices
                with self.assertRaises(OSError):
                    reader.open_z2()
            serial.Serial.assert_not_called()
            ports.comports.return_value = [bank, good]
            reader.open_z2()
            serial.Serial.assert_called_once_with('COM6', baudrate=9600, timeout=0.15, write_timeout=0.5)

    def test_read_only_once(self):
        port = Mock()
        port.read.side_effect = [b'No card\r\n', b'iCode[1234', b'ABCD] 048,00762\r']
        session = reader.Reader(lambda: nullcontext(port))
        self.assertEqual(session.request('start', 'one'), {'state':'opening'})
        for _ in range(100):
            if session.result['state'] == 'read':
                break
            time.sleep(.005)
        port.reset_input_buffer.assert_called_once()
        self.assertEqual(session.request('poll','two'), {'state':'expired'})
        self.assertEqual(session.request('poll','one'), {'state':'read','card_number':'1234ABCD'})
        session.worker.join(1)
        self.assertFalse(session.worker.is_alive())
        self.assertEqual(session.request('poll','one'), {'state':'expired'})

    def test_garbage_and_inactive_session(self):
        stream = Mock()
        for packet in [b'random text\r', b'iCode[00]\n', b'iCode[00000000]\n', b'x'*1025]:
            stream.read.return_value = packet
            self.assertEqual(reader.read_frame(stream,lambda:True,lambda:None),{'state':'invalid'})
        self.assertEqual(reader.read_frame(stream,lambda:False,lambda:None),{'state':'expired'})

    def test_renew_while_waiting_and_expire_if_disconnected(self):
        port = Mock()
        opened = Event()
        def nothing(_):
            opened.set()
            time.sleep(.002)
            return b''
        port.read.side_effect = nothing
        session = reader.Reader(lambda: nullcontext(port))
        with patch.object(reader.time, 'monotonic', return_value=0) as clock:
            session.request('start','first')
            self.assertTrue(opened.wait(1))
            for elapsed in range(5, 245, 5):
                clock.return_value = elapsed
                self.assertEqual(session.request('poll','first'), {'state':'waiting'})
            clock.return_value += reader.LEASE_SECONDS+1
            session.worker.join(1)
            self.assertFalse(session.worker.is_alive())
            self.assertEqual(session.request('poll','first'), {'state':'expired'})

    def test_drop_unclaimed_card(self):
        port = Mock()
        port.read.return_value = b'iCode[00001234] 048,00762\r'
        session = reader.Reader(lambda: nullcontext(port))
        with patch.object(reader, 'LEASE_SECONDS', .1):
            session.request('start','one')
            session.worker.join(1)
            self.assertFalse(session.worker.is_alive())
            self.assertEqual(session.result, {'state':'expired'})

    def test_late_card_does_not_follow_guest(self):
        first, second = Mock(), Mock()
        started, release = Event(), Event()

        def late(_):
            started.set()
            release.wait(1)
            return b'iCode[0000AAAA]\r'

        first.read.side_effect = late
        second.read.return_value = b'iCode[0000BBBB]\r'
        session = reader.Reader(Mock(side_effect=[nullcontext(first), nullcontext(second)]))
        session.request('start', 'first')
        self.assertTrue(started.wait(1))
        session.request('start', 'next')
        release.set()
        self.assertEqual(session.request('cancel', 'first'), {'state':'expired'})
        for _ in range(100):
            result = session.request('poll', 'next')
            if result['state'] == 'read':
                break
            time.sleep(.005)
        self.assertEqual(result, {'state':'read','card_number':'0000BBBB'})
        self.assertEqual(session.request('poll', 'first'), {'state':'expired'})

    def test_cancel_race(self):
        session = reader.Reader(Mock(side_effect=OSError()))
        session.request('start','first')
        session.worker.join(2)
        self.assertEqual(session.request('poll','first'), {'state':'unavailable'})
        session.request('start','second')
        self.assertEqual(session.request('cancel','second'), {'state':'expired'})
        session.worker.join(2)
        self.assertEqual(session.request('poll','second'), {'state':'expired'})

    def test_binary_noise_without_newline_restarts_only_after_close(self):
        first, second = Mock(), Mock()
        first.read.side_effect = [b'\x00', b'\xf0', b'\x00\x80']
        second.write.return_value = 1
        second.read.side_effect = [INFO, b'', b'iCode[00001234]\r']
        closed, restarting, resume = Event(), Event(), Event()

        class FirstPort(nullcontext):
            def __exit__(self, *args):
                closed.set()

        def reset():
            if closed.is_set():
                restarting.set()
            return resume.wait(2)

        opener = Mock(side_effect=[FirstPort(first), reader.ReaderPortError(False), nullcontext(second)])
        session = reader.Reader(opener, reset)
        session.request('start', 'test')
        self.assertTrue(restarting.wait(1))
        self.assertEqual(session.request('poll', 'test'), {'state': 'recovering'})
        resume.set()
        for _ in range(250):
            result = session.request('poll', 'test')
            if result['state'] == 'read':
                break
            time.sleep(.01)
        self.assertEqual(result, {'state': 'read', 'card_number': '00001234'})
        second.write.assert_called_once_with(b'I')
        self.assertEqual(second.reset_input_buffer.call_count, 2)
        self.assertEqual(session.request('poll', 'test'), {'state': 'expired'})

    @patch.object(reader, 'RECHECK_SECONDS', 0)
    def test_no_restart_loop_or_reuse_of_corrupted_card(self):
        port = Mock()
        port.write.return_value = 1
        port.read.return_value = b'\x00\xff\riCode[00001234]\r'
        reset = Mock(return_value=True)
        session = reader.Reader(lambda: nullcontext(port), reset)
        for token in ('one', 'two'):
            session.request('start', token)
            session.worker.join(2)
            self.assertEqual(session.request('poll', token), {'state':'unavailable'})
        reset.assert_called_once_with()

    def test_cancel_during_restart_does_not_reopen(self):
        port = Mock()
        port.read.return_value = b'\x00' * 14 + b'\xfe' * 10
        resetting, release = Event(), Event()

        def reset():
            resetting.set()
            return release.wait(2)

        opener = Mock(return_value=nullcontext(port))
        session = reader.Reader(opener, reset)
        session.request('start','first')
        self.assertTrue(resetting.wait(1))
        session.request('cancel','first')
        release.set()
        session.worker.join(1)
        opener.assert_called_once_with()
        self.assertEqual(session.request('poll','first'), {'state':'expired'})

    @patch.object(reader, 'RECHECK_SECONDS', 0)
    def test_failed_restart_releases_reader_and_no_restart_for_unrecognized_text(self):
        port = Mock()
        port.write.return_value = 1
        reset = Mock(return_value=False)
        session = reader.Reader(lambda: nullcontext(port), reset)
        for token, line, expected in [('a', b'garbage\r', 'invalid'), ('b', b'\x00'*4, 'unavailable')]:
            port.read.return_value = line
            session.request('start', token)
            session.worker.join(1)
            self.assertEqual(session.request('poll', token), {'state': expected})
        reset.assert_called_once_with()

    def test_silence_and_card_removal_do_not_restart(self):
        port = Mock()
        port.read.side_effect = [b'', b'No card\r\n', b'', b'iCode[00001234]\r']
        reset = Mock()
        session = reader.Reader(lambda: nullcontext(port), reset)
        session.request('start', 'test')
        for _ in range(100):
            result = session.request('poll', 'test')
            if result['state'] == 'read':
                break
            time.sleep(.005)
        self.assertEqual(result['state'], 'read')
        reset.assert_not_called()

    def test_probe_rejects_bad_or_incomplete_responses(self):
        for bad in (b'', NOISE, b'iCode[00000001]\r', INFO.rstrip(),
                    INFO.replace(b'Z-2', b'Z-20'), INFO.replace(b'TEST01', b''), INFO + NOISE):
            port = Mock()
            port.write.return_value = 1
            port.read.side_effect = [bad] + [b''] * 10
            self.assertFalse(reader.check_z2(port, lambda: True))
            port.write.assert_called_once_with(b'I')

    @patch.object(reader, 'RECHECK_SECONDS', 0)
    def test_noise_after_usb_restart_recovers_in_same_session_without_stale_uid(self):
        port = Mock()
        port.write.return_value = 1
        port.read.side_effect = [
            NOISE, NOISE, INFO[:10], INFO[10:], b'', NOISE,
            INFO + b'iCode[0000AAAA]\r', b'', b'iCode[0000BBBB]\r']
        reset = Mock(return_value=True)
        session = reader.Reader(lambda: nullcontext(port), reset)
        session.request('start', 'test')
        for _ in range(200):
            result = session.request('poll', 'test')
            if result['state'] == 'read':
                break
            time.sleep(.01)
        self.assertEqual(result, {'state': 'read', 'card_number': '0000BBBB'})
        self.assertEqual(port.write.call_count, 3)
        reset.assert_called_once_with()

    @patch.object(reader, 'RECHECK_SECONDS', 0)
    @patch.object(reader, 'RECOVERY_ATTEMPTS', 2)
    def test_failed_probe_does_not_disable_next_restart(self):
        port = Mock()
        port.write.return_value = 1
        port.read.return_value = NOISE
        reset = Mock(return_value=True)
        session = reader.Reader(lambda: nullcontext(port), reset)
        for token in ('first', 'cooldown'):
            session.request('start', token)
            session.worker.join(2)
            self.assertEqual(session.request('poll', token)['state'], 'unavailable')
        reset.assert_called_once_with()
        session.next_restart = time.monotonic() - 1
        port.read.side_effect = [NOISE, INFO, b'', b'iCode[0000CCCC]\r']
        session.request('start', 'later')
        for _ in range(200):
            result = session.request('poll', 'later')
            if result['state'] == 'read':
                break
            time.sleep(.01)
        self.assertEqual(result, {'state': 'read', 'card_number': '0000CCCC'})
        self.assertEqual(reset.call_count, 2)

    def test_probe_io_error_can_restart_once_and_resume(self):
        port = Mock()
        port.write.side_effect = [OSError('write timeout'), 1]
        port.read.side_effect = [INFO, b'', b'iCode[0000DDDD]\r']
        reset = Mock(return_value=True)
        session = reader.Reader(lambda: nullcontext(port), reset)
        session.needs_check = True
        session.request('start', 'test')
        for _ in range(200):
            result = session.request('poll', 'test')
            if result['state'] == 'read':
                break
            time.sleep(.01)
        self.assertEqual(result, {'state': 'read', 'card_number': '0000DDDD'})
        reset.assert_called_once_with()
        self.assertFalse(session.needs_check)

    def test_cancel_during_probe_does_not_leak_data_or_trigger_restart(self):
        port, reset = Mock(), Mock()
        port.write.return_value = 1
        session = reader.Reader(lambda: nullcontext(port), reset)
        session.needs_check = True
        def cancel(_):
            session.request('cancel', 'one')
            return INFO + b'iCode[0000AAAA]\r'
        port.read.side_effect = cancel
        session.request('start', 'one')
        session.worker.join(1)
        self.assertFalse(session.worker.is_alive())
        self.assertEqual(session.request('poll', 'one'), {'state': 'expired'})
        self.assertTrue(session.needs_check)
        reset.assert_not_called()
