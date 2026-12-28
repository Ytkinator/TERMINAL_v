"""Private Windows x86 worker for Sber UPOS. Only the local checkout may start it.

The kiosk can run under 64-bit Python. This file must also run standalone
under isolated x86 Python with just the standard library, in the UPOS folder.
"""
import ctypes as ct
import json
import os
from pathlib import Path
import re
import subprocess
import sys

PURCHASE = 1
RUB = 643
MAX_MINOR = 1_000_000_000  # CRM limit, in kopecks
UNKNOWN = ('uncertain', None)
NO_DEBIT = ('declined', None)
RRN = re.compile(r'(?!0{12})[0-9]{12}')
TID = re.compile(r'(?!0{8})[0-9]{8}')
REFUND_ID = re.compile(r'CN:(?=[0-9*]{8,19};)[0-9]{0,6}\*{4,15}[0-9]{4};RN:[1-9][0-9]{0,9};RRN:((?!0{12})[0-9]{12});AC:[A-Za-z0-9]{1,6}')
# Explicit purchase refusals from UPOS errors.h. Do not infer a refusal
# from ranges: e.g. duplicate, MAC, late response and reversal are different.
HOST_REFUSALS = {
    4404, 4405, 4407, 4408, 4409, 4410, 4411, 4412, 4413, 4414, 4433, 4438, 4441, 4443,
    4450, 4451, 4452, 4454, 4455, 4457, 4458, 4461, 4462, 4465, 4475, 4478, 4482, 4493,
}
LOCAL_REFUSALS = {2000, 2008, 4106, 4107, 4117, 4132, 4134, 4148, 4150, 4151, 4334}
REASONS = {
    2000: 'cancelled', 2002: 'card_timeout', 4117: 'cancelled', 4134: 'not_started',
    4106: 'wrong_pin', 4150: 'limit', 4151: 'expired_card', 4334: 'card_timeout',
    4451: 'insufficient_funds', 4454: 'expired_card', 4455: 'wrong_pin', 4461: 'limit', 4465: 'limit',
}


def valid_refund_id(value, reference):
    match = REFUND_ID.fullmatch(value) if isinstance(value, str) else None
    return match is not None and match[1] == reference


class SberPinpad:
    processor = 'sber'
    requires_scan = True

    def __init__(self, directory, python, terminal, printer):
        self.directory = Path(directory)
        self.python = Path(python)
        self.terminal = terminal
        self.printer = printer

    @classmethod
    def configured(cls, diagnostic=False):
        if sys.platform != 'win32':
            raise ValueError('Sber UPOS requires Windows')
        if ct.sizeof(ct.c_void_p) != 4 and not os.getenv('SBER_PYTHON32'):
            raise ValueError('Set SBER_PYTHON32 to a 32-bit python.exe')
        device = cls(os.getenv('SBER_UPOS_DIR', ''), os.getenv('SBER_PYTHON32') or sys.executable,
                     os.getenv('SBER_TERMINAL_ID', ''), os.getenv('SBER_SLIP_PRINTER', '').strip())
        for path in (device.directory, device.python):
            if not path.is_absolute() or path.drive.startswith('\\\\'):
                raise ValueError('Set local absolute SBER_UPOS_DIR and SBER_PYTHON32 paths')
        if not device.python.is_file() or device.python.name.lower() != 'python.exe':
            raise ValueError('Check SBER_PYTHON32')
        if any(not (device.directory / name).is_file()
               for name in ('pilot_nt.dll', 'gate.dll', 'pinpad.ini')):
            raise ValueError('Incomplete SBER_UPOS_DIR')
        if not TID.fullmatch(device.terminal):
            raise ValueError('Check SBER_TERMINAL_ID')
        if not diagnostic and not device.printer:
            raise ValueError('Set SBER_SLIP_PRINTER to the local slip printer')
        return device

    def invoke(self, action, minor=None, upos_id=None):
        # Do not pass .env, CRM credentials, card data or identifiers on the command line.
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'PROGRAMDATA', 'LOCALAPPDATA', 'USERPROFILE', 'APPDATA'}}
        # The guest GDI queue falls back to SBER_SLIP_PRINTER in vg_kiosk.
        # RAW text on that same roll would run into the next (rotated) document.
        guest = os.getenv('VG_RECEIPT_PRINTER', '').strip() or self.printer
        request = dict(action=action, terminal=self.terminal, printer=self.printer, minor=minor, upos_id=upos_id,
                       print_slip=guest.casefold() != self.printer.casefold())
        try:
            process = subprocess.run(
                [str(self.python), '-I', '-B', '-S', str(Path(__file__).resolve())],
                cwd=self.directory, env=env, input=json.dumps(request).encode('ascii'),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                timeout=20 if action == 'check' else 155)
            if len(process.stdout) <= 512:
                result = json.loads(process.stdout)
                if isinstance(result, dict):
                    return result
        except FileNotFoundError:
            return {'stage': 'runtime'}
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        # A terminated process says nothing about the bank's actual decision.
        return {}

    def check(self):
        reply = self.invoke('check')
        stage = reply.get('stage')
        if stage not in ('ready', 'runtime', 'busy', 'driver', 'pinpad', 'identity', 'printer'):
            stage = 'worker'
        return {'connected': stage in ('ready', 'printer'), 'printer_ready': stage == 'ready', 'stage': stage}

    def debit(self, minor, upos_id):
        if (type(minor) is not int or not 1 <= minor <= MAX_MINOR or
                type(upos_id) is not int or not 1 <= upos_id <= 0xfffffffe):
            return (*UNKNOWN, None, None)
        reply = self.invoke('purchase', minor, upos_id)
        if reply.get('stage') in ('runtime', 'busy', 'driver', 'pinpad', 'identity', 'printer'):
            # The worker only emits these stages before entering card_authorize13.
            print('[UPOS] Purchase not started:', reply['stage'], flush=True)
            return (*NO_DEBIT, 'not_started', None)
        if (reply.get('stage') != 'completed' or type(reply.get('minor')) is not int or reply['minor'] != minor
                or type(reply.get('upos_id')) is not int or reply['upos_id'] != upos_id):
            return (*UNKNOWN, None, None)
        if reply.get('slip') == 'failed':
            print('[UPOS] Slip printing failed. Check the printer and reconcile the slip.', flush=True)
        reference = reply.get('reference')
        if reply.get('outcome') == 'approved' and isinstance(reference, str) and RRN.fullmatch(reference):
            source = reply.get('universal_id')
            return 'approved', reference, None, source if valid_refund_id(source, reference) else None
        if reply.get('outcome') == 'declined' and reference is None:
            reason = reply.get('reason')
            return (*NO_DEBIT, reason if reason in REASONS.values() else 'declined', None)
        if reply.get('outcome') == 'uncertain' and reference is None and reply.get('reason') == 'review':
            return (*UNKNOWN, 'review', None)
        return (*UNKNOWN, None, None)


# pilot_nt.h + paramsln.h, #pragma pack(1), Windows x86 cdecl.
# The pointer is a 32-bit address. No DLL is loaded in the web process.
class Answer13(ct.Structure):
    _pack_ = 1
    _fields_ = [
        ('operation', ct.c_int32), ('amount', ct.c_uint32), ('rcode', ct.c_char * 3),
        ('message', ct.c_char * 16), ('card_type', ct.c_int32), ('check', ct.c_uint32),
        ('auth_code', ct.c_char * 7), ('card_id', ct.c_char * 25), ('error', ct.c_int32),
        ('date', ct.c_char * 20), ('number', ct.c_int32), ('own_card', ct.c_int32),
        ('card_hash', ct.c_char * 41), ('track3', ct.c_char * 104), ('request_id', ct.c_uint32),
        ('department', ct.c_uint32), ('rrn', ct.c_char * 13), ('currency', ct.c_uint32),
        ('entry', ct.c_char), ('card_name', ct.c_char * 33), ('aid', ct.c_char * 33),
        ('error_text', ct.c_char * 128),
    ]


class Identity(ct.Structure):
    _pack_ = 1
    _fields_ = [('terminal', ct.c_char * 9), ('merchant', ct.c_char * 16)]


class StatusQuery(ct.Structure):
    _fields_ = [('size', ct.c_uint32), ('request_id', ct.c_uint32)]


def card_wait_timeout(code, answer):
    return (code == answer.error == 2002 and answer.rcode == b'99' and not answer.rrn and not answer.auth_code
            and not answer.card_id and not answer.card_hash and not answer.aid and answer.entry == b'\0')


def decision(code, answer, minor, status=None):
    if (answer.operation, answer.amount, answer.currency, answer.error) != (PURCHASE, minor, RUB, code):
        return UNKNOWN
    # pilot_nt may return the ASCII string "0" instead of the SDK's "00".
    # Keep an exact allowlist: an empty or malformed RCode is never success.
    if code == 0 and answer.rcode in (b'0', b'00'):
        ref = answer.rrn.decode('ascii', 'replace')
        return ('approved', ref) if RRN.fullmatch(ref) else UNKNOWN
    if answer.auth_code:
        return UNKNOWN
    if code in LOCAL_REFUSALS and answer.rcode in (b'', b'99') and not answer.rrn:
        return NO_DEBIT
    if code in HOST_REFUSALS and (
            answer.rcode == str(code - 4400).encode('ascii').zfill(2)):
        return NO_DEBIT
    # ERR_TIMEOUT (completed command) is different from 2004 / a missing reply.
    # Only a synchronous check in this same worker, on this same device, can
    # corroborate it. A later shift may simply have no record of the operation.
    if card_wait_timeout(code, answer) and status == 4311:
        return NO_DEBIT
    return UNKNOWN


def function(library, name, returns, *args):
    method = getattr(library, name)
    method.argtypes = args
    method.restype = returns
    return method


class SlipPrinter:
    """Windows RAW spooler. Dedicated, preconfigured CP866 thermal printer."""
    def __init__(self, name):
        spool = ct.WinDLL('winspool.drv', winmode=0x800)  # System32
        handle, text, uint = ct.c_void_p, ct.c_wchar_p, ct.c_uint32
        self.handle = handle()
        self.start = function(spool, 'StartDocPrinterW', uint, handle, uint, ct.POINTER(text))
        self.write = function(spool, 'WritePrinter', ct.c_int, handle, ct.c_char_p, uint, ct.POINTER(uint))
        self.end = function(spool, 'EndDocPrinter', ct.c_int, handle)
        self.abort = function(spool, 'AbortPrinter', ct.c_int, handle)
        self.close = function(spool, 'ClosePrinter', ct.c_int, handle)
        open_printer = function(spool, 'OpenPrinterW', ct.c_int, text, ct.POINTER(handle), handle)
        if not name or not open_printer(name, ct.byref(self.handle), None):
            raise OSError('Printer unavailable')

    def send(self, slip):
        document = (ct.c_wchar_p * 3)('UPOS', None, 'RAW')
        if not slip or not self.start(self.handle, 1, document):
            return False
        written = ct.c_uint32()
        if not self.write(self.handle, slip, len(slip), ct.byref(written)) or written.value != len(slip):
            self.abort(self.handle)
            return False
        return bool(self.end(self.handle))


def print_slip(address, printer, kernel):
    if not address:
        return 'none'
    try:
        if printer is None:
            return 'skipped'
        # UPOS owns the representation. Never parse a receipt as approval or
        # persist its bytes in the application, the journal or the IPC response.
        size = kernel.GlobalSize(address)
        if 0 < size <= 65536:
            slip = ct.string_at(address, size).split(b'\0', 1)[0]
            if printer.send(slip):
                return 'queued'
    except (OSError, ValueError):
        pass
    finally:
        kernel.GlobalFree(address)
    return 'failed'


def execute(driver, kernel, request, printer_factory=SlipPrinter):
    # Resolve every required export before initiating any financial operation.
    test = function(driver, '_TestPinpad', ct.c_int)
    identify = function(driver, '_GetMerchantIdTerminalId', ct.c_int, ct.POINTER(Identity))
    buy = function(driver, '_card_authorize13', ct.c_int, ct.c_void_p, ct.POINTER(Answer13))
    lookup = function(driver, '_GetOperationStatusByRequestId', ct.c_int, ct.POINTER(StatusQuery), ct.c_void_p)
    identity = Identity()
    if test() != 0:
        return {'stage': 'pinpad'}
    if identify(ct.byref(identity)) != 0 or identity.terminal != request['terminal'].encode('ascii'):
        return {'stage': 'identity'}
    try:
        printer = printer_factory(request['printer'])
    except OSError:
        return {'stage': 'printer'}
    try:
        if request['action'] == 'check':
            return {'stage': 'ready'}
        minor = request['minor']
        upos_id = request.get('upos_id')
        if (request['action'] != 'purchase' or type(minor) is not int or not 1 <= minor <= MAX_MINOR
                or type(upos_id) is not int or not 1 <= upos_id <= 0xfffffffe):
            raise ValueError()
        answer = Answer13(operation=PURCHASE, amount=minor, currency=RUB, request_id=upos_id)
        try:
            code = buy(None, ct.byref(answer))
            status = None
            if (answer.request_id == upos_id and card_wait_timeout(code, answer)
                    and (answer.operation, answer.amount, answer.currency) == (PURCHASE, minor, RUB)):
                query = StatusQuery(ct.sizeof(StatusQuery), upos_id)
                status = lookup(ct.byref(query), None)
            outcome, reference = decision(code, answer, minor, status) if answer.request_id == upos_id else UNKNOWN
        finally:
            slip = print_slip(answer.check, printer if request.get('print_slip') is True else None, kernel)
        result = dict(stage='completed', outcome=outcome, reference=reference, minor=minor, slip=slip,
                      upos_id=answer.request_id)
        if outcome == 'approved':
            # Only masked details from this exact successful call may leave the worker.
            card = answer.card_id.decode('ascii', 'replace').strip()
            auth = answer.auth_code.decode('ascii', 'replace').strip()
            source = f'CN:{card};RN:{answer.number};RRN:{reference};AC:{auth}'
            if valid_refund_id(source, reference):
                result['universal_id'] = source
        elif outcome == 'declined':
            result['reason'] = REASONS.get(code, 'declined')
        elif outcome == 'uncertain' and status in (0, 4316):
            # Status answered for this exact timeout. Found or pending reversal
            # is not a decision. A transport/identity error can never opt in.
            result['reason'] = 'review'
        return result
    finally:
        printer.close(printer.handle)


def worker(request):
    if sys.platform != 'win32' or ct.sizeof(ct.c_void_p) != 4 or not TID.fullmatch(request['terminal']):
        return {'stage': 'runtime'}
    kernel = ct.WinDLL('kernel32', use_last_error=True)
    function(kernel, 'GlobalSize', ct.c_size_t, ct.c_void_p)
    function(kernel, 'GlobalFree', ct.c_void_p, ct.c_void_p)
    # A diagnostic under an administrator account must not race the kiosk service.
    mutex = function(kernel, 'CreateMutexW', ct.c_void_p, ct.c_void_p, ct.c_int, ct.c_wchar_p)
    ct.set_last_error(0)
    lock = mutex(None, True, r'Global\EskimosVG-Sber-UPOS')
    if not lock or ct.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return {'stage': 'busy'}
    # Process exit releases the named mutex even if the driver crashes.
    directory = Path.cwd()
    with os.add_dll_directory(str(directory)):
        try:
            driver = ct.CDLL(str(directory / 'pilot_nt.dll'))
            done = function(driver, '_Done', None)
        except (OSError, AttributeError):
            return {'stage': 'driver'}
        try:
            return execute(driver, kernel, request)
        finally:
            done()


if __name__ == '__main__':
    try:
        result = worker(json.loads(sys.stdin.buffer.read(4096)))
    except Exception:
        # Never output native exceptions, card fields, slips or diagnostics.
        sys.exit(2)
    print(json.dumps(result), flush=True)
