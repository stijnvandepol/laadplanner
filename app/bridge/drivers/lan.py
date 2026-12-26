"""Small helpers shared by the meter drivers: an address check, one HTTP read and phase currents from phase powers."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request

from . import OPENER, TIMEOUT_S, DriverError, number

# A meter that gives watts per phase and no amperes: divided by a bit less than 230 V, so a poor power factor or a low
# voltage does not make the current look smaller than it is. The fuse check depends on it.
PHASE_VOLT = 215
SILENT_W = 100  # more than this in total while every phase says 0: the meter does not measure per phase


def host_of(settings: dict, driver: str) -> str:
    host = str(settings.get('host') or '').strip()
    if not host or any(c in host for c in '/?#@') or any(c.isspace() for c in host):
        raise DriverError(f'{driver} needs a host (address or name, no path)')
    return host


def port_of(settings: dict, default: int) -> int:
    try:
        port = int(settings.get('port') or default)
    except (TypeError, ValueError) as exc:
        raise DriverError('port must be a number') from exc
    if not 1 <= port <= 65535:
        raise DriverError('port out of range')
    return port


def fetch(url: str, timeout: float = TIMEOUT_S, missing_ok: bool = False) -> bytes | None:
    """The body of a GET; None for a 404 when ``missing_ok``."""
    try:
        with OPENER.open(url, timeout=timeout) as resp:
            return resp.read(1_000_000)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if missing_ok and code == 404:
            return None
        hint = ' (switch the password of the device off)' if code in (401, 403) else ''
        raise DriverError(f'meter answered with HTTP {code}{hint}') from exc
    except (OSError, ValueError) as exc:
        raise DriverError(f'meter not reachable: {exc}') from exc


def fetch_json(url: str, timeout: float = TIMEOUT_S, missing_ok: bool = False):
    raw = fetch(url, timeout, missing_ok)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode('utf-8'))
    except (ValueError, RecursionError) as exc:
        raise DriverError('meter did not answer with JSON') from exc


def total(*values) -> float | None:
    """The sum of the known values, None when none is known."""
    known = [v for v in map(number, values) if v is not None]
    return sum(known) if known else None


def phases_of(net_w, amps, watts) -> list[float | None]:
    """[l1, l2, l3] in A, + = import. Per phase the larger of the measured current (often whole amperes) and what the
    power says. All zero while the meter as a whole says otherwise is no measurement (seen on 3 x 230 V without
    neutral): then every phase is unknown, and the bridge does not charge from the grid."""
    out: list[float | None] = []
    for amp, watt in zip(map(number, amps), map(number, watts), strict=True):
        if amp is None and watt is None:
            out.append(None)
            continue
        size = max(abs(amp or 0), abs(watt or 0) / PHASE_VOLT)
        out.append(round(-size if (watt or amp or 0) < 0 else size, 2))
    if number(net_w) is not None and abs(net_w) > SILENT_W and not any(out):
        return [None, None, None]
    return out


def request_json(
    url: str, body=None, method: str | None = None, headers: dict | None = None, hint: str = '', opener=None
):
    """One JSON request to a device. ``body`` is sent as JSON; an empty answer gives None."""
    data = None if body is None else json.dumps(body).encode()
    head = {'Accept': 'application/json', **(headers or {})}
    if data is not None:
        head['Content-Type'] = 'application/json'
    request = urllib.request.Request(url, data=data, headers=head, method=method)
    try:
        with (opener or OPENER).open(request, timeout=TIMEOUT_S) as resp:
            raw = resp.read(8_000_000)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        extra = f' ({hint})' if code in (401, 403) and hint else ''
        raise DriverError(f'device answered with HTTP {code}{extra}') from exc
    except ValueError as exc:  # its text may hold a header, and so a key
        raise DriverError('device not reachable: the address or a setting is not valid') from exc
    except (OSError, http.client.HTTPException) as exc:
        raise DriverError(f'device not reachable: {exc}') from exc
    if not raw.strip():
        return None
    try:
        return json.loads(raw.decode('utf-8'))
    except (ValueError, RecursionError) as exc:
        raise DriverError('device did not answer with JSON') from exc
