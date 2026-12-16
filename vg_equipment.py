"""Read-only VG kiosk checks. Run independently of the display in Windows Task Scheduler."""
import subprocess
import json
from pathlib import Path
import socket
import sys
import time
import urllib.request

URL = 'https://monitor.eskimos.ski/api/ingest/v1/equipment/vg-kiosk-01'
BASE = 'http://localhost:19998'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def app_status():
    with urllib.request.urlopen(BASE + '/api/version', timeout=4) as response:
        identity = json.load(response)
    if str(identity['terminal_id']) != '2' or identity['backend_api_base_url'] != 'https://vg-admin.eskimos.ski':
        return 'warning'
    with urllib.request.urlopen(BASE + '/api/vg/snapshot', timeout=5) as response:
        snapshot = json.load(response)
    return 'warning' if any(not snapshot.get(k) or snapshot[k].get('stale', True)
                            for k in ('catalog', 'rates', 'limits', 'resort', 'rent', 'tickets')) else 'online'


def ssh_status():
    with socket.create_connection(('127.0.0.1', 2222), timeout=3) as client:
        return 'online' if client.recv(128).startswith(b'SSH-2.') else 'offline'


def peripherals():
    # Probe PnP and the spooler without opening a COM port, reading cards or printing.
    command = r"""
    $ErrorActionPreference='Stop'
    $result=@{printer='unknown';reader='unknown';pinpad='unknown'}
    try {
      $ports=@(Get-PnpDevice -Class Ports -PresentOnly)
      foreach($item in @{reader='VID_0403.PID_1234';pinpad='VID_1234.PID_0101'}.GetEnumerator()){
        $matchesFound=@($ports | Where-Object {$_.InstanceId -match $item.Value})
        $result[$item.Key]=if(!$matchesFound.Count){'offline'}elseif($matchesFound[0].Status -eq 'OK'){'online'}else{'warning'}
      }
    } catch {}
    try {
      $queue=@(Get-Printer | Where-Object {$_.Name -match 'POS.?80'})
      $result.printer=if(!$queue.Count -or $queue[0].PrinterStatus -match 'Offline|NotAvailable'){'offline'}elseif($queue[0].PrinterStatus -eq 'Normal'){'online'}else{'warning'}
    } catch {}
    $result | ConvertTo-Json -Compress
    """
    response = subprocess.run([r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',
                               '-NoProfile', '-NonInteractive', '-Command', command],
                              capture_output=True, check=True, timeout=20)
    return json.loads(response.stdout)


def probe(fn):
    try:
        return fn()
    except OSError:
        return 'offline'
    except Exception:
        return 'unknown'


def collect():
    states = {'app': probe(app_status), 'ssh': probe(ssh_status)}
    try:
        states.update(peripherals())
    except (OSError, ValueError, subprocess.SubprocessError):
        states.update(reader='unknown', pinpad='unknown', printer='unknown')
    return {**states, 'checked': int(time.time())}


def send(data):
    token = Path(__file__).with_name('monitor.token').read_text(encoding='ascii').strip()
    if len(token) != 64:
        raise ValueError()
    request = urllib.request.Request(URL, json.dumps(data).encode(), {
        'Content-Type': 'application/json', 'Accept': 'application/json', 'Authorization': 'Bearer ' + token})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=10) as response:
        return response.status == 200 and json.load(response).get('accepted') is True


if __name__ == '__main__':
    report = collect()
    if sys.argv[1:] == ['--check']:
        print(json.dumps(report))
    elif not sys.argv[1:]:
        try:
            sys.exit(0 if send(report) else 1)
        except Exception:
            sys.exit(1)
    else:
        sys.exit(2)
