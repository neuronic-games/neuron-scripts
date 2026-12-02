# pulse.py v3.1
# Report a pulse to PulseBoard. Cross-platform: Windows, macOS, Linux.
# Neuronic 2025

import os, sys, time, json, socket, platform, subprocess, shutil, ssl, getpass
import urllib.request, urllib.parse, urllib.error
from datetime import datetime, timedelta

import argparse

import settings_loader  # must run before `import settings` below
import settings

_parser = argparse.ArgumentParser(description='Report this machine\'s status to PulseBoard.')
_parser.add_argument('--test', action='store_true',
                     help='Send one report, show the result, and exit (doesn\'t clear crash.log).')
args = _parser.parse_args()

# ── PulseBoard is optional: off when sheetID is blank ────────────────────────

def _setting(name):
    value = str(getattr(settings, name, '') or '').strip()
    return '' if value == '???' else value   # '???' is the old placeholder

if not _setting('sheetID'):
    print('PulseBoard is off (sheetID is blank in settings.py) - no status reports sent.')
    sys.exit(1 if args.test else 0)

_missing = [n for n in ('orgName', 'exhibitName') if not _setting(n)]
if _missing:
    print(f"PulseBoard: set {' and '.join(_missing)} in settings.py "
          "(or blank sheetID to turn PulseBoard off) - no status reports sent.")
    sys.exit(1)

_IS_WIN = sys.platform == 'win32'
_IS_MAC = sys.platform == 'darwin'

# Some Windows machines (especially locked-down/offline kiosks) can't
# validate TLS certs against the OS trust store - Windows normally
# auto-fetches missing root/intermediate CA certs on demand, which needs
# general internet access and can silently fail without it, producing
# "unable to get local issuer certificate" from urlopen(). Using certifi's
# own bundled CA store instead sidesteps that entirely. Falls back to
# urllib's default (OS trust store) behavior if certifi isn't installed.
try:
    import certifi
    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    _SSL_CONTEXT = None

# ── Setup ─────────────────────────────────────────────────────────────────────

host_name = socket.gethostname()
host_ip   = socket.gethostbyname(host_name)
pulse_url  = f"https://zapsheets.com/app/{settings.sheetID}/pulseboard/pulse"
status_url = f"https://zapsheets.com/app/{settings.sheetID}/pulseboard/status"

# Seconds between status reports to /pulseboard/status (kept in PulseBoard's
# live view; the sheet is updated from them nightly). 0 = off: only the
# original reports (start, app up, every 5 hours) are sent.
try:
    STATUS_INTERVAL = int(getattr(settings, 'pulseInterval', 60) or 0)
except (TypeError, ValueError):
    STATUS_INTERVAL = 60
if STATUS_INTERVAL:
    STATUS_INTERVAL = max(STATUS_INTERVAL, 15)

# ── System info ───────────────────────────────────────────────────────────────

def get_os():
    try:
        if _IS_WIN:
            ver   = platform.version().split('.')
            build = int(ver[2]) if len(ver) >= 3 else 0
            name  = 'Windows 11' if build >= 22000 else f'Windows {platform.release()}'
            return f'{name} (build {build})'
        elif _IS_MAC:
            return f'macOS {platform.mac_ver()[0]}'
        else:
            return f'{platform.system()} {platform.release()}'
    except Exception:
        return platform.system()

def get_memory():
    try:
        if _IS_WIN:
            import ctypes
            class MEMSTATEX(ctypes.Structure):
                _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                             ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                             ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                             ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                             ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
            mem = MEMSTATEX()
            mem.dwLength = ctypes.sizeof(MEMSTATEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
            free_gb  = mem.ullAvailPhys / (1024 ** 3)
            total_gb = mem.ullTotalPhys  / (1024 ** 3)
        elif _IS_MAC:
            total_bytes = int(subprocess.check_output(['sysctl', '-n', 'hw.memsize']).decode().strip())
            vm = subprocess.check_output(['vm_stat']).decode()
            page_size = 4096
            free_pages = 0
            for line in vm.splitlines():
                if 'Pages free' in line or 'Pages inactive' in line:
                    free_pages += int(line.split(':')[1].strip().rstrip('.'))
            total_gb = total_bytes / (1024 ** 3)
            free_gb  = (free_pages * page_size) / (1024 ** 3)
        else:  # Linux
            info = {}
            with open('/proc/meminfo') as f:
                for line in f:
                    k, v = line.split(':')
                    info[k.strip()] = int(v.strip().split()[0]) * 1024
            total_gb = info['MemTotal']     / (1024 ** 3)
            free_gb  = info['MemAvailable'] / (1024 ** 3)
        return f'{free_gb:.1f}/{total_gb:.0f} GB'
    except Exception:
        return ''

def get_disk():
    try:
        path = getattr(settings, 'appPath', os.path.expanduser('~'))
        usage = shutil.disk_usage(path)
        free_gb  = usage.free  / (1024 ** 3)
        total_gb = usage.total / (1024 ** 3)
        return f'{free_gb:.0f}/{total_gb:.0f} GB'
    except Exception:
        return ''

def get_uptime():
    try:
        if _IS_WIN:
            import ctypes
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            secs = ctypes.windll.kernel32.GetTickCount64() // 1000
        elif _IS_MAC:
            import re, time as _t
            out = subprocess.check_output(['sysctl', '-n', 'kern.boottime']).decode()
            m = re.search(r'sec\s*=\s*(\d+)', out)
            secs = int(_t.time()) - int(m.group(1)) if m else 0
        else:  # Linux
            with open('/proc/uptime') as f:
                secs = int(float(f.read().split()[0]))
        h, rem = divmod(secs, 3600)
        m, s   = divmod(rem, 60)
        return f'{h:02d}:{m:02d}'
    except Exception:
        return ''

def get_last_reboot():
    try:
        if _IS_WIN:
            import ctypes
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            ms     = ctypes.windll.kernel32.GetTickCount64()
            reboot = datetime.now() - timedelta(milliseconds=ms)
        elif _IS_MAC:
            import re, time as _t
            out = subprocess.check_output(['sysctl', '-n', 'kern.boottime']).decode()
            m = re.search(r'sec\s*=\s*(\d+)', out)
            reboot = datetime.fromtimestamp(int(m.group(1))) if m else datetime.now()
        else:  # Linux
            with open('/proc/uptime') as f:
                reboot = datetime.now() - timedelta(seconds=float(f.read().split()[0]))
        return reboot.strftime('%m/%d %H:%M')
    except Exception:
        return ''

# ── TeamViewer ID ─────────────────────────────────────────────────────────────

def get_teamviewer_id():
    if _IS_WIN:
        try:
            import winreg
            for path in [r'SOFTWARE\WOW6432Node\TeamViewer', r'SOFTWARE\TeamViewer']:
                try:
                    key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
                    val, _ = winreg.QueryValueEx(key, 'ClientID')
                    return str(val)
                except Exception:
                    continue
        except Exception:
            pass
    else:
        import re
        try:
            out = subprocess.check_output(['teamviewer', 'info'], text=True, stderr=subprocess.DEVNULL)
            m = re.search(r'TeamViewer ID:\s*(\d+)', out)
            if m:
                return m.group(1)
        except Exception:
            pass
        for conf in ['/opt/teamviewer/config/global.conf',
                     os.path.expanduser('~/.config/teamviewer/global.conf')]:
            try:
                with open(conf) as f:
                    for line in f:
                        m = re.match(r'\s*ClientID\s*=\s*(\d+)', line, re.IGNORECASE)
                        if m:
                            return m.group(1)
            except Exception:
                continue
    return ''

# ── Current user ──────────────────────────────────────────────────────────────

def get_current_user():
    try:
        return getpass.getuser()
    except Exception:
        return ''

# ── Process check ─────────────────────────────────────────────────────────────

def is_running():
    try:
        exe = getattr(settings, 'appEXEName', '')
        if not exe:
            return ''
        if _IS_WIN:
            for line in os.popen('tasklist').read().splitlines():
                if exe in line:
                    return line
        else:
            result = subprocess.run(['pgrep', '-f', exe], capture_output=True, text=True)
            if result.returncode == 0:
                return result.stdout.strip()
    except Exception:
        pass
    return ''

# ── Crash log ─────────────────────────────────────────────────────────────────

crash_file = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    getattr(settings, 'crashPath', 'crash.log')
)

def read_and_clear_crashes(clear=True):
    if not os.path.exists(crash_file):
        return 0, ''
    with open(crash_file, 'r') as f:
        lines = f.readlines()
    times = []
    for line in lines:
        try:
            t = line.split(': App Restarted')[0].split('.')[0].split(':', 2)[2].split(' ')[1]
            times.append(t)
        except IndexError:
            pass
    if clear:
        open(crash_file, 'w').close()
    return len(lines), ', '.join(times)

# ── guard.py's status.json ───────────────────────────────────────────────────

status_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'status.json')

def read_guard_status():
    """guard.py's latest view of the exhibit (app up/ready, OBS, displays,
    last exit, restarts today), or None if guard isn't writing it."""
    try:
        with open(status_file, encoding='utf-8') as f:
            data = json.load(f)
        age = time.time() - float(data.get('written_at', 0))
        if age > float(data.get('valid_for', 120)):
            return None
        return {k: str(v) for k, v in data.items() if k not in ('written_at', 'valid_for')}
    except Exception:
        return None

def status_fields():
    """Extra fields for /pulseboard/status."""
    guard = read_guard_status()
    if guard:
        fields = dict(guard, guard_alive='1')
    else:
        fields = {'guard_alive': '0', 'app_up': '1' if is_running() else '0'}
    fields['pulse_interval'] = str(STATUS_INTERVAL)
    return fields

# ── Send heartbeat ─────────────────────────────────────────────────────────────

_last_result = {}
_last_http_code = None

def send_pulse(status='', include_crashes=False, url=None, extra=None):
    """POST a report. url defaults to /pulseboard/pulse. Returns True if the
    server said ok; _last_http_code is set to the HTTP error code, if any
    (404 from /pulseboard/status = that endpoint isn't deployed)."""
    global _last_result, _last_http_code
    url = url or pulse_url
    _last_http_code = None
    payload = {
        'tab':         settings.orgName,
        'exhibit':     settings.exhibitName,
        'host':        host_name,
        'ip':          host_ip,
        'user':        get_current_user(),
        'os':          get_os(),
        'memory':      get_memory(),
        'disk':        get_disk(),
        'uptime':      get_uptime(),
        'last_reboot':   get_last_reboot(),
        'teamviewer_id': get_teamviewer_id(),
        'time':          datetime.now().strftime('%m/%d/%Y  %H:%M:%S'),
    }
    if status:
        payload['status'] = status
    if include_crashes:
        crashes, crash_times = read_and_clear_crashes()
        payload['crashes']     = crashes
        payload['crash_times'] = crash_times
    if extra:
        payload.update(extra)

    name = url.rsplit('/', 1)[-1].capitalize()   # "Pulse" or "Status"
    stamp = datetime.now().strftime('%H:%M:%S')
    data = urllib.parse.urlencode(payload).encode()
    try:
        with urllib.request.urlopen(url, data, timeout=15, context=_SSL_CONTEXT) as resp:
            result = json.loads(resp.read())
        _last_result = result
        if result.get('ok'):
            if url == pulse_url or args.test:
                print(f"[{stamp}] {name} OK")
            return True
        print(f"[{stamp}] {name}: server error: {result.get('error', 'unknown')}")
    except urllib.error.HTTPError as e:
        _last_http_code = e.code
        if not (e.code == 404 and url == status_url):
            print(f"[{stamp}] {name}: server error HTTP {e.code}")
    except Exception as e:
        print(f"[{stamp}] {name}: could not reach server ({e})")
    return False

def send_status():
    """One status report. Returns 'ok', 'missing' (endpoint not deployed)
    or 'error'. Crashes are included (and crash.log cleared) only if the
    report gets through, so none are lost while the server is unreachable."""
    crashes, crash_times = read_and_clear_crashes(clear=False)
    extra = {'crashes': str(crashes), 'crash_times': crash_times, **status_fields()}
    if not send_pulse(status='Ok' if is_running() else '', url=status_url, extra=extra):
        return 'missing' if _last_http_code == 404 else 'error'
    if crashes:
        _drop_crash_lines(crashes)
    return 'ok'

def _drop_crash_lines(n):
    """Remove the first n lines of crash.log (the ones just reported),
    keeping any written since."""
    try:
        with open(crash_file, 'r') as f:
            rest = f.readlines()[n:]
        with open(crash_file, 'w') as f:
            f.writelines(rest)
    except Exception:
        pass

# ── Main loop ─────────────────────────────────────────────────────────────────

CRASH_PULSE_INTERVAL = 5 * 60 * 60  # 5 hours in seconds

# ── Test mode: one report, then exit ─────────────────────────────────────────

if args.test:
    print(f"Testing {settings.exhibitName} (tab {settings.orgName}) → {pulse_url}")
    running = bool(is_running())
    exe = getattr(settings, 'appEXEName', '') or '(none set)'
    print(f"App {exe}: {'running' if running else 'not running'}")
    # Crashes are left out so the test doesn't clear crash.log.
    ok = send_pulse(status='Ok' if running else '')
    if STATUS_INTERVAL:
        fields = status_fields()
        print(f"Status ({'from guard' if fields['guard_alive'] == '1' else 'guard not running'}): "
              + ', '.join(f'{k}={v}' for k, v in fields.items()))
        if send_pulse(status='Ok' if running else '', url=status_url, extra=fields):
            print(f"Status reports OK - this PC will report every {STATUS_INTERVAL}s.")
        elif _last_http_code == 404:
            print("PulseBoard has no /status endpoint yet - this PC will report every 5 hours.")
    if ok:
        print(f"Success - check the '{settings.orgName}' tab for row '{settings.exhibitName}'.")
        share_url = _last_result.get('share_url')
        if share_url:
            new = ' (new)' if _last_result.get('share_created') else ''
            print(f"Client link for '{settings.orgName}'{new}: {share_url}")
    else:
        print("Failed - see the message above. Check sheetID, orgName and exhibitName "
              "in settings.py, and that this PC can reach zapsheets.com.")
    sys.exit(0 if ok else 1)

print(f"Monitoring {settings.exhibitName} → {pulse_url}")
# One report to /pulse at start, so a new machine shows in the sheet right away.
send_pulse(include_crashes=True)
last_crash_pulse = time.time()

# Status mode: a report to /status every STATUS_INTERVAL seconds.
# Fallback ("legacy") mode, when STATUS_INTERVAL is 0 or the server has no
# /status endpoint yet: reports to /pulse when the app comes up and every 5
# hours. In fallback, /status is tried again every hour.
legacy = not STATUS_INTERVAL
retry_status_at = 0.0
next_status = time.time()
update_counter = 0
if STATUS_INTERVAL:
    print(f"Status reports every {STATUS_INTERVAL}s → {status_url}")

while True:
    now = time.time()
    if STATUS_INTERVAL and now >= next_status and (not legacy or now >= retry_status_at):
        next_status = now + STATUS_INTERVAL
        result = send_status()
        if result == 'missing':
            if not legacy:
                print("PulseBoard has no /status endpoint yet - reporting every 5 hours "
                      "instead (trying /status again hourly).")
            legacy = True
            retry_status_at = now + 3600
        elif result == 'ok' and legacy:
            print(f"/status is available - reporting every {STATUS_INTERVAL}s.")
            legacy = False

    if not legacy:
        time.sleep(max(1.0, next_status - time.time()))
        continue

    res = is_running()
    if not res:
        update_counter = 0
        time.sleep(2)
    elif 'Not Responding' in res:
        time.sleep(2)
    else:
        update_counter += 1
        if update_counter == 1:
            send_pulse(status='Ok', include_crashes=True)
            last_crash_pulse = time.time()
        elif time.time() - last_crash_pulse >= CRASH_PULSE_INTERVAL:
            send_pulse(status='Ok', include_crashes=True)
            last_crash_pulse = time.time()
        time.sleep(5)
