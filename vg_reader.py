"""One-shot local Z-2 scan. A live kiosk may wait indefinitely, a lost session cannot."""
import re
import sys
import threading
import time

from vg_diagnostics import failure


class ReaderPortError(OSError):
    def __init__(self, multiple):
        super().__init__('Expected a single Z-2')
        self.multiple = multiple


def open_z2():
    if sys.platform != 'win32':
        raise OSError('Windows reader unavailable')
    import serial
    from serial.tools.list_ports import comports
    ports = [p.device for p in comports()
             if (p.vid, p.pid) == (0x0403, 0x1234)
             and re.fullmatch(r'COM[1-9][0-9]*', p.device, re.I)]
    if len(ports) != 1:
        raise ReaderPortError(len(ports) > 1)
    return serial.Serial(ports[0], baudrate=9600, timeout=0.15)


# Renewed by the active page. Release the port if the browser goes away.
LEASE_SECONDS = 12


def read_frame(port, active, ready):
    # The release packages the shared Eski Reader parser without the gateway or its history.
    from z2_usb_reader import parse_card_line
    port.reset_input_buffer()
    ready()
    buffer = bytearray()
    while active():
        chunk = port.read(256)
        if not chunk:
            continue
        buffer.extend(chunk)
        if len(buffer) > 1024:
            failure('reader', 'frame_overflow')
            return {'state': 'invalid'}
        lines = re.split(br'[\r\n]', buffer)
        buffer = bytearray(lines.pop())
        for line in lines:
            if not line.strip() or line.strip().lower() == b'no card':
                continue
            card = parse_card_line(line.decode('ascii', 'replace'))
            if card and len(card.uid_hex) in (8, 10, 14, 16, 20) and card.uid_decimal:
                return {'state': 'read', 'card_number': card.uid_hex}
            if not card:
                failure('reader', 'invalid_frame')
            elif not card.uid_decimal:
                failure('reader', 'empty_uid')
            else:
                failure('reader', 'unsupported_uid_length')
            return {'state': 'invalid'}
    return {'state': 'expired'}


class Reader:
    def __init__(self, opener=open_z2):
        self.open = opener
        self.lock = threading.Lock()
        self.token = None
        self.stopped = threading.Event()
        self.result = {'state': 'expired'}
        self.deadline = 0
        self.worker = None

    def _expire(self):
        self.stopped.set()
        self.result = {'state': 'expired'}

    def request(self, action, token):
        with self.lock:
            now = time.monotonic()
            if now >= self.deadline:
                self._expire()
            if action == 'start' and self.token != token:
                previous = self.worker
                self.stopped.set()
                self.stopped = threading.Event()
                self.result = {'state': 'opening'}
                self.token = token
                self.deadline = now + LEASE_SECONDS
                self.worker = threading.Thread(target=self._scan, daemon=True,
                                               args=(previous, self.stopped))
                self.worker.start()
            if self.token != token:
                return {'state': 'expired'}
            if action == 'cancel':
                self._expire()
            if action == 'poll' and self.result['state'] in ('waiting', 'opening'):
                self.deadline = now + LEASE_SECONDS
            result = self.result
            if result['state'] == 'read':
                self._expire()
            return result

    def _scan(self, previous, stopped):
        def active():
            return not stopped.is_set() and time.monotonic() < self.deadline

        def publish(result):
            with self.lock:
                if not stopped.is_set():
                    if active():
                        self.result = result
                    else:
                        self._expire()

        if previous is not None:
            previous.join(timeout=1)
        if not active():
            return
        stage = 'open_failed'
        try:
            with self.open() as port:
                stage = 'read_failed'
                result = read_frame(port, active, lambda: publish({'state': 'waiting'}))
        except (OSError, ImportError, ValueError, RuntimeError) as error:
            if isinstance(error, ReaderPortError):
                stage = 'multiple_readers' if error.multiple else 'reader_not_found'
            failure('reader', stage, error=error)
            result = {'state': 'unavailable'}
        publish(result)
        # Discard an unclaimed number even if no more requests reach this process.
        if result['state'] == 'read' and not stopped.wait(max(0, self.deadline - time.monotonic())):
            with self.lock:
                if self.stopped is stopped:
                    self._expire()
