"""Newland FM60 USB CDC. No writes, no persistent scan history."""
import ctypes
import os
import re
import time
from ctypes import wintypes


class Scanner:
    def __init__(self):
        if os.name != 'nt':
            raise OSError('Scanner requires Windows')
        import winreg
        # The installed reader is provisioned on COM7. Never try other peripherals.
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r'SYSTEM\CurrentControlSet\Enum\USB\VID_1EAB&PID_3506') as device:
            ports = []
            for index in range(winreg.QueryInfoKey(device)[0]):
                with winreg.OpenKey(device, winreg.EnumKey(device, index) + r'\Device Parameters') as key:
                    ports.append(winreg.QueryValueEx(key, 'PortName')[0])
        if ports != ['COM7']:
            raise OSError('Check scanner assignment')
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                       ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        handle = kernel.CreateFileW(r'\\.\COM7', 0xC0000000, 0, None, 3, 0, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = wintypes.HANDLE(handle)
        self.kernel = kernel
        self.buffer = b''
        self.received = 0
        # ReadFile returns immediately with just the bytes already in the CDC queue.
        timeouts = (wintypes.DWORD * 5)(0xffffffff, 0, 0, 0, 0)
        if not kernel.SetCommTimeouts(self.handle, timeouts) or not kernel.PurgeComm(self.handle, 8):
            self.close()
            raise OSError('Scanner not ready')

    def read(self):
        chunk = ctypes.create_string_buffer(256)
        size = wintypes.DWORD()
        if not self.kernel.ReadFile(self.handle, chunk, len(chunk), ctypes.byref(size), None):
            raise OSError('Scanner disconnected')
        return self.parse(chunk.raw[:size.value])

    def parse(self, chunk):
        if chunk:
            self.received = time.monotonic()
            self.buffer += chunk
        if not self.buffer:
            return None
        if len(self.buffer) > 80:
            raise ValueError
        if not self.buffer.endswith((b'\r', b'\n')) and time.monotonic() - self.received < .35:
            return None
        raw = self.buffer.rstrip(b'\r\n').upper()
        self.buffer = b''
        if raw == b'KRYLO-READER-TEST':
            return 'test'
        if not re.fullmatch(rb'ABO-[A-Z0-9]{8}', raw):
            raise ValueError
        return raw.decode('ascii')

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
        self.buffer = b''
