#!/usr/bin/env python
# serial_tcp_client.py
# (c) Neuronic LLC 2019, 2026
#
# Forwards every byte from a serial device (e.g. an Arduino reading the
# exhibit's buttons) to the exhibit app over a local TCP connection.
# Exhibit-specific handling of the data can go in kiosk.py (kiosk.send).
#
# Configured in settings_serial.py (see settings_serial.py.sample). guard.py
# runs this automatically when settings_serial.py exists - with no window,
# restarted if it stops, output in serial_tcp_client.log, stopped on
# Ctrl+Shift+S.
#
# By hand:
#   py -3 serial_tcp_client.py            use settings_serial.py
#   py -3 serial_tcp_client.py COM5 -v    a given port, showing the data
#   py -3 serial_tcp_client.py --list     list the serial ports
#
# It never gives up: if the serial device or the app isn't there (yet), it
# keeps retrying every few seconds, logging each problem once (and again
# when it's fixed), not every retry. With serialPort = "auto" it finds the
# Arduino by its USB identity, so a new COM number after re-plugging into
# another USB port doesn't matter.

import argparse
import datetime
import importlib.util
import os
import socket
import sys
import time

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

RETRY_SEC = 5

# USB vendor IDs of Arduino boards and the USB-serial chips Arduino-like
# boards use, for serialPort = "auto".
ARDUINO_VIDS = {
    0x2341: 'Arduino', 0x2A03: 'Arduino', 0x1B4F: 'SparkFun', 0x239A: 'Adafruit',
    0x1A86: 'CH340 USB-serial', 0x0403: 'FTDI USB-serial', 0x10C4: 'CP210x USB-serial',
}


def log(msg):
    print(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}', flush=True)


class Problem:
    """Log a repeating problem once, and log when it clears."""
    def __init__(self, what):
        self.what, self.last = what, None

    def report(self, msg):
        if msg != self.last:
            log(f'{self.what}: {msg}')
            self.last = msg

    def ok(self, msg):
        if self.last is not None:
            log(f'{self.what}: OK again - {msg}')
        else:
            log(f'{self.what}: {msg}')
        self.last = None


def load_settings():
    s = {'serialPort': 'auto', 'serialMatch': '', 'serialBaud': 9600,
         'tcpHost': 'localhost', 'tcpPort': 55555}
    path = os.path.join(_SCRIPT_DIR, 'settings_serial.py')
    if os.path.isfile(path):
        spec = importlib.util.spec_from_file_location('settings_serial', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for k in s:
            if hasattr(mod, k):
                s[k] = getattr(mod, k)
    return s


def list_ports():
    from serial.tools import list_ports as lp
    return list(lp.comports())


def describe(p):
    return f'{p.device} - {p.description} [{p.hwid}]'


def find_arduino(match):
    """The serial port of the Arduino (or the device matching `match`)."""
    ports = list_ports()
    if match:
        hits = [p for p in ports if match.lower() in f'{p.device} {p.description} {p.hwid}'.lower()]
    else:
        hits = [p for p in ports if p.vid in ARDUINO_VIDS or 'arduino' in (p.description or '').lower()]
        # Genuine Arduinos first, then boards behind USB-serial chips.
        hits.sort(key=lambda p: 0 if (p.vid in (0x2341, 0x2A03) or 'arduino' in (p.description or '').lower()) else 1)
    return hits[0] if hits else None, hits, ports


def main():
    s = load_settings()
    ap = argparse.ArgumentParser(description='Forward a serial device (e.g. an Arduino) to the exhibit app over TCP.')
    ap.add_argument('SERIALPORT', nargs='?', default=None,
                    help='serial port, e.g. COM5, or "auto" (default: serialPort in settings_serial.py)')
    ap.add_argument('-p', '--localport', type=int, default=None, metavar='TCPPORT',
                    help='TCP port of the exhibit app (default: tcpPort in settings_serial.py)')
    ap.add_argument('-b', '--baud', type=int, default=None, help='serial speed (default: serialBaud)')
    ap.add_argument('-v', '--verbose', action='store_true', help='show the data as it arrives')
    ap.add_argument('--list', action='store_true', help='list the serial ports and exit')
    args = ap.parse_args()

    try:
        import serial
    except ImportError:
        log('The pyserial package is missing. Install it with: py -3 -m pip install pyserial')
        sys.exit(2)

    if args.list:
        ports = list_ports()
        if not ports:
            print('No serial ports found.')
        for p in ports:
            tag = ' <- Arduino-like' if (p.vid in ARDUINO_VIDS or 'arduino' in (p.description or '').lower()) else ''
            print(describe(p) + tag)
        return

    import kiosk  # exhibit-specific hook (kiosk.send)

    port_setting = args.SERIALPORT or str(s['serialPort'] or 'auto')
    auto = port_setting.lower() == 'auto'
    baud = args.baud or int(s['serialBaud'])
    host, tcp_port = str(s['tcpHost']), args.localport or int(s['tcpPort'])
    log(f'=== serial_tcp_client.py starting: serial {port_setting} at {baud} baud -> {host}:{tcp_port} ===')

    serial_problem, tcp_problem = Problem('Serial'), Problem('App (TCP)')
    tcp = arduino = None
    try:
        while True:
            try:
                if not tcp:
                    tcp = socket.create_connection((host, tcp_port), timeout=5)
                    tcp.settimeout(None)
                    tcp_problem.ok(f'connected to {host}:{tcp_port}')

                if not arduino:
                    if auto:
                        found, hits, ports = find_arduino(str(s['serialMatch'] or ''))
                        if not found:
                            names = ', '.join(p.device for p in ports) or 'none'
                            serial_problem.report('no Arduino found - is it plugged in? '
                                                  f'(serial ports present: {names})')
                            time.sleep(RETRY_SEC)
                            continue
                        if len(hits) > 1 and serial_problem.last is None:
                            log('Several possible devices: ' + '; '.join(describe(p) for p in hits)
                                + f'. Using {found.device} - set serialMatch to choose.')
                        device = found.device
                    else:
                        device = port_setting
                    arduino = serial.Serial(port=device, baudrate=baud, parity=serial.PARITY_NONE,
                                            stopbits=serial.STOPBITS_ONE, bytesize=serial.EIGHTBITS,
                                            timeout=1)
                    serial_problem.ok(f'opened {device}' + (f' ({found.description})' if auto else ''))

                data = arduino.read()   # waits up to 1s
                if data:
                    kiosk.send(data)    # exhibit-specific logic, if any, goes in kiosk.py
                    tcp.sendall(data)
                    if args.verbose:
                        sys.stdout.write(data.decode('utf-8', errors='replace'))
                        sys.stdout.flush()

            except serial.SerialException as e:
                serial_problem.report(f'{e} - retrying every {RETRY_SEC}s')
                if arduino:
                    try:
                        arduino.close()
                    except Exception:
                        pass
                arduino = None
                time.sleep(RETRY_SEC)

            except (ConnectionRefusedError, socket.timeout):
                tcp_problem.report(f'nobody listening on {host}:{tcp_port} - is the exhibit app running? '
                                   f'Retrying every {RETRY_SEC}s')
                if tcp:
                    tcp.close()
                tcp = None
                time.sleep(RETRY_SEC)

            except OSError as e:   # other socket errors, e.g. the app closed the connection
                tcp_problem.report(f'{e} - reconnecting every {RETRY_SEC}s')
                if tcp:
                    try:
                        tcp.close()
                    except Exception:
                        pass
                tcp = None
                time.sleep(RETRY_SEC)

    except KeyboardInterrupt:
        pass
    finally:
        if tcp:
            tcp.close()
        if arduino:
            arduino.close()
        log('Stopped.')


if __name__ == '__main__':
    main()
