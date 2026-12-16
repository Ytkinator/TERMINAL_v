import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from threading import Event
from contextlib import nullcontext

import vg_reader as reader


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
            serial.Serial.assert_called_once_with('COM6', baudrate=9600, timeout=0.15)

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
