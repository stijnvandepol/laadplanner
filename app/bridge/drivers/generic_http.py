"""Generic HTTP driver for a device with a simple JSON API.

Settings: ``role`` (meter | solar | battery, default battery), ``read_url``,
``json_paths`` (name -> dotted path, numeric list indexes allowed, e.g.
``{"soc": "data.soc", "w": "data.points.0.power"}``), ``write_url``,
``write_method`` (default POST) and ``write_body`` in which ``{watt}`` is
replaced by an integer. No other templating. Only http and https URLs.
The names in ``json_paths`` are the read keys of the role (battery ``w`` is
+ = charging; meter ``net_w`` is + = import).

NOT VERIFIED ON HARDWARE (TESTED = False).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from . import READ_KEYS, ROLES, TIMEOUT_S, Driver, DriverError, field


def _check_url(url: str, what: str) -> str:
    url = str(url or '').strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise DriverError(f'{what} must be an http or https URL')
    return url


def dig(data, path: str):
    """Follow a dotted path through dicts and lists; None when absent."""
    cur = data
    for part in str(path).split('.'):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
        if cur is None:
            return None
    return cur


class GenericHttp(Driver):
    TESTED = False

    def __init__(self, settings: dict):
        super().__init__(settings)
        s = self.settings
        self.ROLE = s.get('role') or 'battery'
        if self.ROLE not in ROLES:
            raise DriverError(f'role must be one of {", ".join(ROLES)}')
        self.read_url = _check_url(s.get('read_url'), 'read_url') if s.get('read_url') else None
        self.write_url = _check_url(s.get('write_url'), 'write_url') if s.get('write_url') else None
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
        self.write_body = str(s.get('write_body') or '')
        if not self.read_url:
            raise DriverError('read_url is required')

    @classmethod
    def describe(cls) -> list[dict]:
        return [
            field('role', 'Role (meter, solar or battery)', 'text', 'battery', False),
            field('read_url', 'URL to read (http or https)', 'text', None, True),
            field('json_paths', 'Value paths as JSON, e.g. {"soc": "data.soc", "w": "data.power"}', 'text', None, True),
            field('write_url', 'URL to set power (batteries)', 'text', None, False),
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
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                return resp.read(1_000_000)
        except (OSError, ValueError, urllib.error.URLError) as exc:
            raise DriverError(f'device not reachable: {exc}') from exc

    def read(self) -> dict:
        try:
            doc = json.loads(self._request(self.read_url).decode('utf-8'))
        except ValueError as exc:
            raise DriverError('device did not answer with JSON') from exc
        out = {k: None for k in READ_KEYS[self.ROLE]}
        for name, path in self.json_paths.items():
            value = dig(doc, path)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                value = None
            out[name] = value
        return out

    def set_power(self, watt: int) -> None:
        if not self.write_url:
            raise DriverError('no write_url configured')
        body = self.write_body.replace('{watt}', str(int(watt))) if self.write_body else None
        self._request(self.write_url, self.write_method, body)
