"""One-shot local Z-2 scan. A live kiosk may wait indefinitely, a lost session cannot."""
import os
from pathlib import Path
import re
import subprocess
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
    return serial.Serial(ports[0], baudrate=9600, timeout=0.15, write_timeout=0.5)


# Renewed by the active page. Release the port if the browser goes away.
LEASE_SECONDS = 12
RESTART_COOLDOWN = 60
RECOVERY_ATTEMPTS = 12
RECHECK_SECONDS = 2.0


def restart_z2():
    """Request the fixed, administrator-provisioned action. No guest or serial data."""
    if sys.platform != 'win32':
        return False
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = Path(__file__).with_name('vg-reader-recovery.ps1').read_text(encoding='ascii')
    try:
        result = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', script],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=22, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


def check_z2(port, active):
    """IronLogic's read-only I command. Never pass diagnostic lines to the UID parser."""
    if not active():
        return False
    port.reset_input_buffer()
    if port.write(b'I') != 1:
        return False
    reply = bytearray()
    for _ in range(10):
        if not active():
            return False
        chunk = port.read(128)
        if not chunk and reply:
            break
        if any(b == 0 or b >= 128 for b in chunk):
            return False
        reply.extend(chunk)
    else:
        return False
    upper = reply.upper()
    return (upper.endswith((b'\r', b'\n')) and b'IRONLOGIC' in upper and b'USB' in upper
            and re.search(br'Z[ -]?2(?![0-9])', upper) is not None
            and re.search(br'S/N[ :=#.-]*[A-Z0-9]+', upper) is not None)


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
        # Z-2 sends ASCII. A failing adapter can emit NUL/high bytes for
        # minutes without a line ending. Never treat a quiet port as a fault.
        noise = sum(b == 0 or b >= 128 for b in buffer)
        if noise >= 4 or (noise and (b'\r' in buffer or b'\n' in buffer)):
            failure('reader', 'binary_noise')
            return {'state': 'corrupt'}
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
    def __init__(self, opener=open_z2, restart=restart_z2):
        self.open = opener
        self.restart = restart
        self.next_restart = 0
        self.needs_check = False
        self.hardware = threading.Lock()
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
                self.stopped.set()
                self.stopped = threading.Event()
                self.result = {'state': 'opening'}
                self.token = token
                self.deadline = now + LEASE_SECONDS
                self.worker = threading.Thread(target=self._scan, daemon=True,
                                               args=(self.stopped,))
                self.worker.start()
            if self.token != token:
                return {'state': 'expired'}
            if action == 'cancel':
                self._expire()
            if action == 'poll' and self.result['state'] in ('waiting', 'opening', 'recovering'):
                self.deadline = now + LEASE_SECONDS
            result = self.result
            if result['state'] == 'read':
                self._expire()
            return result

    def _scan(self, stopped):
        def active():
            return not stopped.is_set() and time.monotonic() < self.deadline

        def publish(result):
            with self.lock:
                if not stopped.is_set():
                    if active():
                        self.result = result
                    else:
                        self._expire()

        # Serialize port ownership across cancellation, USB restart and new scans.
        with self.hardware:
            if not active():
                return
            result = self._read(active, publish, stopped)
        publish(result)
        # Discard an unclaimed number even if no more requests reach this process.
        if result['state'] == 'read' and not stopped.wait(max(0, self.deadline - time.monotonic())):
            with self.lock:
                if self.stopped is stopped:
                    self._expire()

    def _read(self, active, publish, stopped):
        # Serialize recovery across guests, including a previous cancelled probe.
        restarted = False
        attempts = 0
        while active():
            checking = self.needs_check
            if checking:
                if attempts >= RECOVERY_ATTEMPTS:
                    failure('reader', 'recovery_exhausted')
                    return {'state': 'unavailable'}
                attempts += 1
                publish({'state': 'recovering'})
            stage = 'open_failed'
            try:
                with self.open() as port:
                    stage = 'probe_failed'
                    if checking and not check_z2(port, active):
                        if attempts == 1 and active():
                            failure('reader', 'probe_unconfirmed')
                    elif active():
                        if checking:
                            failure('reader', 'probe_confirmed')
                            self.needs_check = False
                        stage = 'read_failed'
                        ready = {'state': 'waiting'}
                        if checking:
                            ready['reconnected'] = True
                        result = read_frame(port, active, lambda: publish(ready))
                        if result['state'] != 'corrupt':
                            return result
                        self.needs_check = True
                        if restarted:
                            failure('reader', 'noise_after_restart')
            except ReaderPortError as error:
                if error.multiple or not checking:
                    failure('reader', 'multiple_readers' if error.multiple else 'reader_not_found')
                    return {'state': 'unavailable'}
                stopped.wait(0.5)
                continue
            except OSError as error:
                failure('reader', stage, error=error)
                if not checking and stage == 'open_failed':
                    return {'state': 'unavailable'}
                # The adapter can disappear briefly while Windows re-enumerates USB.
                self.needs_check = True
                if stage != 'probe_failed':
                    stopped.wait(0.5)
                    continue
                # A probe I/O error on an open port follows the same restart
                # limits as a missing or malformed reply.
            except (ImportError, ValueError, RuntimeError) as error:
                failure('reader', stage, error=error)
                return {'state': 'unavailable'}

            if not active():
                break
            publish({'state': 'recovering'})
            if restarted or time.monotonic() < self.next_restart:
                if not restarted and not checking:
                    failure('reader', 'restart_cooldown')
                stopped.wait(RECHECK_SECONDS)
                continue

            # Close COM first. Windows success only means that the driver restarted.
            restarted = True
            self.next_restart = time.monotonic() + RESTART_COOLDOWN
            try:
                ok = self.restart()
            except (OSError, ValueError, RuntimeError) as error:
                failure('reader', 'restart_failed', error=error)
            else:
                failure('reader', 'restart_completed' if ok else 'restart_failed')
            stopped.wait(0.5)
        return {'state': 'expired'}
