"""Private VG service diagnostics. Never forward a request, URL, traceback or device reply."""
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import sqlite3
import urllib.error

# Isolated from the legacy HTTP and bank loggers. Silent in rehearsal and on import.
_log = logging.Logger('vg.diagnostics')
_log.propagate = False
_ACTIONS = ('preview', 'start', 'status', 'print', 'acquiring', 'reader', 'recovery',
            'catalog', 'rates', 'limits', 'rent', 'resort', 'tickets', 'hours')
_SOURCES = ('vg_payment.py', 'vg_kiosk.py', 'vg_sync.py', 'vg_reader.py', 'vg_print.py',
            'sber_upos.py', 'vg_public.py')


class _LocalFile(RotatingFileHandler):
    def handleError(self, record):
        # The default handler prints the original exception to stderr, including URLs.
        pass


@contextmanager
def recording(directory):
    handler = None
    try:
        if directory:
            directory = Path(directory)
            directory.mkdir(parents=True, exist_ok=True)
            handler = _LocalFile(directory / 'diagnostics.jsonl', maxBytes=1024 * 1024,
                                 backupCount=3, encoding='utf-8', delay=True)
            _log.addHandler(handler)
    except OSError:
        pass
    try:
        yield
    finally:
        if handler:
            _log.removeHandler(handler)
            try:
                handler.close()
            except OSError:
                pass


def _error_fields(error):
    cause = error.reason if isinstance(error, urllib.error.URLError) else error
    fields = {}
    if isinstance(error, urllib.error.HTTPError):
        fields['error'] = 'http'
        if type(error.code) is int and 100 <= error.code <= 599:
            fields['http_status'] = error.code
    elif isinstance(cause, TimeoutError):
        fields['error'] = 'timeout'
    elif isinstance(error, (urllib.error.URLError, ConnectionError)):
        fields['error'] = 'connection'
    elif isinstance(error, sqlite3.Error):
        fields['error'] = 'storage'
    elif isinstance(error, ImportError):
        fields['error'] = 'dependency'
    elif isinstance(error, OSError):
        fields['error'] = 'io'
    elif isinstance(error, (ValueError, KeyError, TypeError, AttributeError)):
        fields['error'] = 'invalid_data'
    else:
        fields['error'] = 'unexpected'
    frame = error.__traceback__
    while frame:
        file = Path(frame.tb_frame.f_code.co_filename).name
        if file in _SOURCES:
            fields['source'] = f'{file}:{frame.tb_lineno}'
        frame = frame.tb_next
    return fields


def _dpapi(payload, *, decrypt=False):
    """Use current-user Windows DPAPI even in trimmed Python distributions without win32crypt."""
    import ctypes as c
    from ctypes import wintypes

    class Blob(c.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', c.c_void_p)]

    crypt = c.WinDLL('crypt32', use_last_error=True)
    release = c.WinDLL('kernel32').LocalFree
    release.argtypes = [c.c_void_p]
    release.restype = c.c_void_p
    transform = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    transform.argtypes = [c.POINTER(Blob), c.c_void_p, c.c_void_p, c.c_void_p, c.c_void_p,
                          wintypes.DWORD, c.POINTER(Blob)]
    transform.restype = wintypes.BOOL
    buf = c.create_string_buffer(payload)
    source = Blob(len(payload), c.addressof(buf))
    result = Blob()
    # CRYPTPROTECT_UI_FORBIDDEN. No interactive prompts on the terminal.
    if not transform(c.byref(source), None, None, None, None, 1, c.byref(result)):
        raise c.WinError(c.get_last_error())
    try:
        return c.string_at(result.data, result.size)
    finally:
        release(result.data)


def _protect_card(event, data):
    # Protect the UID under the Windows service account. Never fall back to plaintext.
    card = data.get('card_number')
    if (event['action'] not in ('preview', 'start') or event.get('kind') not in ('skipass', 'wallet')
            or 'request_id' not in event or not isinstance(card, str) or len(card) not in (8, 10, 14, 16, 20)
            or not re.fullmatch('[A-F0-9]+', card) or not card.strip('0')):
        return
    try:
        payload = (event['request_id'] + '|' + card).encode('ascii')
        sealed = _dpapi(payload)
        event['card_dpapi'] = base64.b64encode(sealed).decode('ascii')
    except Exception:
        event['card_protection_failed'] = True


def failure(action, reason, data=None, error=None):
    """Callers supply fixed event names. Extract only validated routing fields from checkout."""
    try:
        if not _log.handlers or action not in _ACTIONS:
            return
        event = {'time': datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
                 'action': action, 'reason': reason}
        if isinstance(data, dict):
            request = data.get('request_id')
            if isinstance(request, str) and re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', request):
                event['request_id'] = request
            if data.get('kind') in ('skipass', 'wallet', 'tickets', 'rent'):
                event['kind'] = data['kind']
            tariff = data.get('tariff_id')
            if data.get('kind') == 'skipass' and type(tariff) is int and 0 < tariff <= 2147483647:
                event['tariff_id'] = tariff
            _protect_card(event, data)
        if error is not None:
            event.update(_error_fields(error))
        _log.warning(json.dumps(event, separators=(',', ':')))
    except Exception:
        # A full disk or unavailable diagnostics must not affect a sale or cause a retry.
        pass


def lookup(directory, request_id):
    """Private console only. No localhost endpoint, raw browser request or provider message."""
    for suffix in ('', '.1', '.2', '.3'):
        path = Path(directory) / ('diagnostics.jsonl' + suffix)
        if not path.is_file():
            continue
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get('request_id') != request_id:
                    continue
                sealed = row.pop('card_dpapi', None)
                if sealed:
                    try:
                        clear = _dpapi(base64.b64decode(sealed, validate=True), decrypt=True)
                        owner, card = clear.decode('ascii').split('|')
                        if owner != request_id or not re.fullmatch('[A-F0-9]{8,20}', card):
                            raise ValueError()
                        row['card_number'] = card
                        if card.startswith('E0') and len(card) == 16:
                            row['printed_number'] = card[2:]
                    except Exception:
                        row['card_decryption_failed'] = True
                yield row


if __name__ == '__main__':
    import argparse
    import uuid
    parser = argparse.ArgumentParser(description='Read a failed VG checkout under its Windows service account')
    parser.add_argument('request_id', type=uuid.UUID)
    request_id = str(parser.parse_args().request_id)
    directory = Path(os.environ['LOCALAPPDATA']) / 'VG-Kiosk'
    for entry in lookup(directory, request_id):
        print(json.dumps(entry))
