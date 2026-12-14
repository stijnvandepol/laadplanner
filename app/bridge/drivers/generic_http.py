"""Generic HTTP driver for a device with a simple JSON API.

Settings: ``role`` (meter | solar | battery, default battery), ``read_url``,
``json_paths`` (name -> dotted path, numeric list indexes allowed, e.g.
``{"soc": "data.soc", "w": "data.points.0.power"}``), ``write_url``,
``write_method`` (default POST) and ``write_body``. In ``write_url`` and
``write_body`` the literal ``{watt}`` is replaced by an integer (so a GET with
the power in the URL works); nothing else is templated. Only http and https
URLs. A battery on this driver keeps its last power until it gets a new one
(``HOLDS_LAST_POWER``): choose a device with a timeout of its own if you can.
The names in ``json_paths`` are the read keys of the role (battery ``w`` is
+ = charging; meter ``net_w`` is + = import). A meter may also give its phase
currents one by one as ``phase_l1_a``, ``phase_l2_a`` and ``phase_l3_a``; they
become ``phases_a`` = [l1, l2, l3].

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request

from . import OPENER, PHASE_KEYS, READ_KEYS, ROLES, TIMEOUT_S, Driver, DriverError, dig, field, number, to_watt

WATT = '{watt}'


def _check_url(url: str, what: str) -> str:
    url = str(url or '').strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise DriverError(f'{what} must be an http or https URL')
    return url


class GenericHttp(Driver):
    TESTED = False
    HOLDS_LAST_POWER = True  # a plain HTTP device has no expiry of its own

    def __init__(self, settings: dict):
        super().__init__(settings)
        s = self.settings
        self.ROLE = s.get('role') or 'battery'
        if self.ROLE not in ROLES:
            raise DriverError(f'role must be one of {", ".join(ROLES)}')
        self.read_url = _check_url(s.get('read_url'), 'read_url') if s.get('read_url') else None
        self.write_url = None
        if s.get('write_url'):
            template = str(s.get('write_url')).strip()
            _check_url(template.replace(WATT, '0'), 'write_url')  # the scheme check on the template as it will be sent
            self.write_url = template
        paths = s.get('json_paths') or {}
        if isinstance(paths, str):
            try:
                paths = json.loads(paths)
            except ValueError as exc:
                raise DriverError('json_paths is not valid JSON') from exc
        if not isinstance(paths, dict):
            raise DriverError('json_paths must be an object of name -> path')
        self.json_paths = {str(k): str(v) for k, v in paths.items()}
        self.write_method = str(s.get('write_method') or 'POST').upper()
        if self.write_method not in ('POST', 'PUT', 'PATCH', 'GET'):
            raise DriverError('write_method must be POST, PUT, PATCH or GET')
        allowed = set(READ_KEYS[self.ROLE]) | (set(PHASE_KEYS) if self.ROLE == 'meter' else set())
        unknown = sorted(set(self.json_paths) - allowed)
        if unknown:
            raise DriverError(f'json_paths names not valid for role {self.ROLE}: {", ".join(unknown)}')
        self.write_body = str(s.get('write_body') or '')
        if not self.read_url:
            raise DriverError('read_url is required')

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('role', 'Role (meter, solar or battery)', 'text', 'battery', False),
            field('read_url', 'URL to read (http or https)', 'text', None, True),
            field('json_paths', 'Value paths as JSON, e.g. {"soc": "data.soc", "w": "data.power"}', 'text', None, True),
            field('write_url', 'URL to set power (batteries); {watt} becomes an integer', 'text', None, False),
            field('write_method', 'Method to set power', 'text', 'POST', False),
            field('write_body', 'Body to set power; {watt} becomes an integer', 'text', None, False),
        ]

    def _request(self, url: str, method: str = 'GET', body: str | None = None):
        data = body.encode('utf-8') if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            kind = 'application/json' if body.lstrip()[:1] in ('{', '[') else 'text/plain'
            req.add_header('Content-Type', kind)
        try:
            with OPENER.open(req, timeout=TIMEOUT_S) as resp:
                return resp.read(1_000_000)
        except (OSError, ValueError) as exc:
            raise DriverError(f'device not reachable: {exc}') from exc

    def read(self) -> dict:
        try:
            doc = json.loads(self._request(self.read_url).decode('utf-8'))
        except ValueError as exc:
            raise DriverError('device did not answer with JSON') from exc
        out = {k: None for k in READ_KEYS[self.ROLE]}
        phases = {}
        for name, path in self.json_paths.items():
            value = number(dig(doc, path))
            if name in PHASE_KEYS:
                phases[name] = value
            else:
                out[name] = value
        if phases:
            out['phases_a'] = [phases.get(k) for k in PHASE_KEYS]
        return out

    def set_power(self, watt: int) -> None:
        if not self.write_url:
            raise DriverError('no write_url configured')
        w = to_watt(watt)
        body = self.write_body.replace(WATT, str(w)) if self.write_body else None
        self._request(self.write_url.replace(WATT, str(w)), self.write_method, body)
