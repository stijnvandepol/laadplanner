"""Protocol v1 from the bridge side: HTTP client, request shapes, answer check and fallback.

A port of ``homey/Accu-Uitvoerder.js`` (``validAnswer``, the request bodies and the fallback). Field names are Dutch
as in the protocol (``docs/protocol-v1.md``); everything else is English. The token only travels in the
``Authorization`` header and never appears in an error message or log line.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

from bridge.drivers import OPENER, DriverError

PROTOCOL = 1
CACHE_MAX_MIN = 120  # how long the plan received last may be used
MAX_ANSWER_BYTES = 4 * 1024 * 1024
CLOCK_TEXT = 'wijkt meer dan 5 minuten af'  # the container's error when t is off (planner/control.py)
CLOCK_MESSAGE = 'the bridge clock differs more than 5 minutes from the container clock'


class ContainerError(Exception):
    """The container could not be used; ``status`` is the HTTP status, or None without an answer."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _describe_http_error(e: urllib.error.HTTPError) -> str:
    detail = ''
    try:
        body = json.loads(e.read(65536).decode('utf-8', 'replace'))
        if isinstance(body, dict) and isinstance(body.get('fout'), str):
            detail = body['fout']
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        e.close()
    if e.code == 401:
        return 'token rejected by the container (HTTP 401)'
    if e.code == 400 and CLOCK_TEXT in detail:
        return CLOCK_MESSAGE
    text = f'container answered HTTP {e.code}'
    return f'{text}: {detail[:200]}' if detail else text


class Container:
    def __init__(self, url: str, token: str, timeout: float = 8.0):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.hostname:
            raise ContainerError('container url must be http(s)://host[:port]')
        self.url = url.rstrip('/')
        self._token = token
        self.timeout = timeout

    def __repr__(self) -> str:
        return f'Container({self.url!r})'

    def _call(self, method: str, path: str, body: dict | None, timeout: float | None = None) -> dict:
        if not path.startswith('/'):
            raise ContainerError('path must start with /')
        data = None if body is None else json.dumps(body).encode('utf-8')
        headers = {'Authorization': f'Bearer {self._token}', 'Accept': 'application/json'}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        timeout = self.timeout if timeout is None else timeout
        try:
            with OPENER.open(request, timeout=timeout) as response:
                raw = response.read(MAX_ANSWER_BYTES + 1)
        except urllib.error.HTTPError as e:
            raise ContainerError(_describe_http_error(e), e.code) from None
        except urllib.error.URLError as e:
            reason = e.reason
            if isinstance(reason, TimeoutError):
                raise ContainerError(f'container did not answer within {timeout:g} s') from None
            if isinstance(reason, ConnectionRefusedError):
                raise ContainerError('connection to the container refused') from None
            raise ContainerError(f'container not reachable: {type(reason).__name__}') from None
        except TimeoutError:
            raise ContainerError(f'container did not answer within {timeout:g} s') from None
        except http.client.HTTPException as e:  # garbage instead of HTTP (BadStatusLine, IncompleteRead, ...)
            raise ContainerError(f'container sent an invalid HTTP answer ({type(e).__name__})') from None
        except DriverError as e:  # refused redirect
            raise ContainerError(str(e)) from None
        except (OSError, ValueError) as e:
            raise ContainerError(f'container not reachable: {type(e).__name__}') from None
        if len(raw) > MAX_ANSWER_BYTES:
            raise ContainerError('container answer too large')
        try:
            answer = json.loads(raw.decode('utf-8'))
        except ValueError:
            raise ContainerError('container answer is not JSON') from None
        if not isinstance(answer, dict):
            raise ContainerError('container answer is not a JSON object')
        return answer

    def post(self, path: str, body: dict, timeout: float | None = None) -> dict:
        return self._call('POST', path, body, timeout)

    def get(self, path: str, timeout: float | None = None) -> dict:
        return self._call('GET', path, None, timeout)


def iso(now: datetime) -> str:
    """UTC time as JavaScript's toISOString writes it: 2026-12-09T09:30:00.000Z."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def step_request(
    now: datetime, quarter: str, measurement: dict, version: str, history: dict | None, trial: bool = False
) -> dict:
    request = {
        'v': PROTOCOL,
        't': iso(now),
        'kwartier': quarter,
        'koppeling': f'bridge {version}',
        'meting': measurement,
        'historie': history,
    }
    if trial:  # additive field: the dashboard then does not call this link live
        request['proef'] = True
    return request


def status_request(now: datetime, version: str, override: dict | None, trial: bool = False) -> dict:
    request = {'v': PROTOCOL, 't': iso(now), 'koppeling': f'bridge {version}'}
    if override:
        request['override'] = {'actie': override.get('actie'), 'tot': override.get('tot'), 'bron': 'bridge'}
    if trial:
        request['proef'] = True
    return request


def _parse_time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def valid_answer(answer, now: datetime) -> bool:
    """Same rules as ``validAnswer`` in the Homey script: right version, lists for opdrachten and plan, a name per
    command and no command past its ``geldig_tot``."""
    if not isinstance(answer, dict) or answer.get('v') != PROTOCOL:
        return False
    if not isinstance(answer.get('opdrachten'), list) or not isinstance(answer.get('plan'), list):
        return False
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    for command in answer['opdrachten']:
        if not isinstance(command, dict) or not isinstance(command.get('naam'), str):
            return False
        until = command.get('geldig_tot')
        if until:  # JS: a falsy value means no expiry
            parsed = _parse_time(until)
            if parsed is None or parsed <= now:
                return False
    return True


def fallback_answer(state, battery_names: list[str], quarter: str, now_ms: int, max_w: dict | None = None):
    """The plan received last for this quarter (at most ``CACHE_MAX_MIN`` old), otherwise AUTO.

    Returns ``(answer, source)``. ``max_w`` maps battery name to its maximum power (the power of a cached command);
    missing names get 0.
    """
    max_w = max_w or {}
    cache = state.cache
    plan = cache['answer'].get('plan') if cache else None
    row = None
    if isinstance(plan, list):
        row = next((x for x in plan if isinstance(x, list) and x and x[0] == quarter), None)
    age_ms = now_ms - cache['t_ms'] if cache else None
    if row is not None and 0 <= age_ms <= CACHE_MAX_MIN * 60000 and len(row) > 1:
        per_battery = row[7] if len(row) > 7 and isinstance(row[7], dict) else {}
        joint = 'ONTLADEN' if row[1] == 'VERKOPEN' else row[1]
        commands = []
        for name in battery_names:
            action = per_battery.get(name) or joint
            if action == 'VERKOPEN':
                action = 'ONTLADEN'
            commands.append({'naam': name, 'actie': action, 'vermogen_w': max_w.get(name, 0), 'reden': 'bewaard plan'})
        at = datetime.fromtimestamp(cache['t_ms'] / 1000, UTC).strftime('%H:%M')
        return {
            'opdrachten': commands,
            'plan': plan,
            'gemaakt': cache['answer'].get('gemaakt'),
        }, f'cached plan of {at} UTC'
    commands = [{'naam': n, 'actie': 'AUTO', 'vermogen_w': 0, 'reden': 'geen plan'} for n in battery_names]
    return {'opdrachten': commands, 'plan': None}, 'fallback AUTO'
