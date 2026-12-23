"""A pretend home to try the bridge and the wizard: two Marstek Venus E and a CT003 (UDP) and a HomeWizard P1 (HTTP).

python tests/tools/fake_home.py [--house 600] [--host 0.0.0.0]

The batteries answer as a Venus E 3.0 on firmware 148 is reported to: no bat_power, counters at 0, 16-bit request ids
and deaf for 2 s after a reply. They charge and deliver what they are told, and their level moves with it. Fill in on
the Start tab: this machine's address, UDP ports 30001 and 30002, and <address>:8081 for the HomeWizard
meter or only the address for the CT003."""

import argparse
import json
import math
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'app'))
from bridge.drivers import marstek_ct  # noqa: E402

CAPACITY_WH = 5120
DEAF_S = 2.0


class Venus:
    def __init__(self, host, port, soc):
        self.port, self.wh, self.w, self.until, self.at = port, soc / 100 * CAPACITY_WH, 0, 0.0, time.monotonic()
        self.lock = threading.Lock()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, port))

    def move(self):
        """The level follows the power; a passive command ends by itself, a full or empty battery stops."""
        with self.lock:
            now = time.monotonic()
            if now > self.until:
                self.w = 0
            self.wh = min(CAPACITY_WH, max(0.12 * CAPACITY_WH, self.wh + self.w * (now - self.at) / 3600))
            if (self.w > 0 and self.wh >= CAPACITY_WH) or (self.w < 0 and self.wh <= 0.12 * CAPACITY_WH):
                self.w = 0
            self.at = now
            return self.w

    def serve(self):
        deaf_until = 0.0
        while True:
            raw, addr = self.sock.recvfrom(65535)
            if time.monotonic() < deaf_until:
                continue
            try:
                request = json.loads(raw)
                reply = {'id': request['id'] % 65536, 'src': 'VenusE-demo', 'result': self.answer(request)}
            except (ValueError, KeyError, TypeError):
                continue
            self.sock.sendto(json.dumps(reply).encode(), addr)
            deaf_until = time.monotonic() + DEAF_S

    def answer(self, request):
        self.move()
        method, soc = request['method'], round(self.wh / CAPACITY_WH * 100)
        if method == 'Marstek.GetDevice':
            return {'device': 'VenusE 3.0', 'ver': 148, 'wifi_name': 'demo', 'ip': '192.0.2.10'}
        if method == 'ES.GetStatus':
            totals = {'total_pv_energy': 0, 'total_grid_output_energy': 0, 'total_grid_input_energy': 0}
            power = {'pv_power': 0, 'ongrid_power': -self.w, 'offgrid_power': 0}
            return {'id': 0, 'bat_soc': soc, 'bat_cap': CAPACITY_WH, **power, **totals, 'total_load_energy': 0}
        if method == 'Bat.GetStatus':
            return {'id': 0, 'soc': soc, 'charg_flag': True, 'dischrg_flag': True, 'bat_temp': 19.5}
        if method == 'ES.SetMode':
            passive = request['params']['config']['passive_cfg']
            with self.lock:
                self.w, self.until = -passive['power'], time.monotonic() + passive['cd_time']
            print(f'battery on port {self.port}: {self.w:+d} W (+ = charging)', flush=True)
            return {'id': 0, 'set_result': True}
        return {}


def net_power(house_w, batteries):
    return round(house_w * (1 + 0.15 * math.sin(time.time() / 40)) + sum(b.move() for b in batteries))


def ct003(host, port, house_w, batteries):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, port))
    while True:
        raw, addr = sock.recvfrom(4096)
        asked = marstek_ct.parse(raw)
        if not asked or len(asked) < 6 or asked[2] != 'HME-3':  # a CT003 only answers to its own name
            continue
        net = net_power(house_w, batteries)
        who = ['HME-3', '009b01020304', asked[0], asked[1]]
        numbers = [net - 230, 138, 92, net, 1, 0, 0, 0, -61, 0, *[0] * 10, 20_000_000, 23_210_000, 6_000_000, 6_340_000]
        sock.sendto(marstek_ct.frame([*who, *map(str, numbers)]), addr)


def meter(host, port, house_w, batteries):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            net = net_power(house_w, batteries)
            data = {'active_power_w': net, 'total_power_import_kwh': 4321.0, 'total_power_export_kwh': 1234.0}
            data |= {f'active_current_l{i}_a': round(x, 2) for i, x in ((1, net / 230), (2, 0.6), (3, 0.4))}
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--host', default='127.0.0.1', help='address to listen on (0.0.0.0 for a bridge in Docker)')
    parser.add_argument('--house', type=float, default=600, help='what the house draws (W)')
    options = parser.parse_args()
    batteries = [Venus(options.host, 30001, 64), Venus(options.host, 30002, 37)]
    for b in batteries:
        threading.Thread(target=b.serve, daemon=True).start()
    threading.Thread(target=ct003, args=(options.host, 12345, options.house, batteries), daemon=True).start()
    print('batteries on UDP 30001 and 30002, HomeWizard on HTTP 8081, CT003 on UDP 12345', flush=True)
    meter(options.host, 8081, options.house, batteries).serve_forever()


if __name__ == '__main__':
    main()
