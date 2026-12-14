"""Entry point of the bridge: ``python -m bridge`` (run from ``app/``).

Environment: ``BRIDGE_URL`` (the container, e.g. http://laadplanner:8080), ``BRIDGE_TOKEN`` (same as
``DASHBOARD_TOKEN``), ``BRIDGE_LIVE`` (``1`` = command the batteries; anything else is trial) and ``BRIDGE_STATE``
(default ``/data/bridge-state.json``).

The loop wakes just after every full minute: it fetches the configuration (``GET /api/v1/bridge``; the copy in the
state file is used while the container is down), then runs a step when a new UTC quarter has started (and once at
start-up) and a status call otherwise. SIGTERM and SIGINT stop it after the cycle that is running; a live bridge then
sends a 0 W hold to every battery whose driver keeps its last power (a crash or power loss cannot do that). Logs go to
stdout; the token and device settings are never logged.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime

from bridge import __version__, runner
from bridge.protocol import Container, ContainerError
from bridge.state import State

log = logging.getLogger('bridge')

DEFAULT_STATE = '/data/bridge-state.json'
TICK_MARGIN_S = 0.5  # wake this long after the full minute, so the clock has surely passed it


def _valid_config(answer) -> bool:
    return (
        isinstance(answer, dict)
        and (answer.get('config') is None or isinstance(answer.get('config'), dict))
        and isinstance(answer.get('min'), dict)
        and isinstance(answer.get('max_w'), dict)
    )


def _batteries(config: dict | None) -> dict:
    """Battery name -> its configuration item (driver and settings)."""
    items = ((config or {}).get('config') or {}).get('accus') or []
    return {a['naam']: a for a in items if isinstance(a, dict) and isinstance(a.get('naam'), str)}


class Bridge:
    def __init__(self, container, state: State, *, live: bool, version: str, make_drivers=runner.build_drivers):
        self.container, self.state, self.live, self.version = container, state, live, version
        self.make_drivers = make_drivers
        self.drivers: dict | None = None
        self._built_for: str | None = None
        self._built_config: dict | None = None
        self.last_step_quarter: str | None = None
        self._config_error: str | None = None

    def refresh_config(self) -> None:
        try:
            answer = self.container.get('/api/v1/bridge')
            if not _valid_config(answer):
                raise ContainerError('unexpected configuration answer from the container')
        except Exception as e:  # noqa: BLE001 - keep the configuration we have
            if str(e) != self._config_error:
                log.warning('configuration not fetched, using the stored one: %s', e)
            self._config_error = str(e)
            return
        self._config_error = None
        self.state.config = answer

    def _ensure_drivers(self, now: datetime) -> None:
        key = json.dumps(self.state.config, sort_keys=True)
        if self.drivers is not None and key == self._built_for:
            return
        old_drivers, old_config = self.drivers, self._built_config
        self.drivers = self.make_drivers(self.state.config)
        self._built_for, self._built_config = key, self.state.config
        log.info('devices (re)built from the configuration')
        if old_drivers is None or not self.live:
            return
        # a battery that was commanded but is gone from the configuration (or now has other settings) is held at
        # 0 W through its old driver, so it does not keep its last power
        before, after = _batteries(old_config), _batteries(self.state.config)
        changed = [n for n in self.state.previous if n in before and before[n] != after.get(n)]
        runner.hold_batteries(old_drivers.get('accus') or {}, changed, self.state, now, 'niet meer ingesteld')
        gone = [n for n in changed if n not in after]
        if gone:
            self.state.previous = {k: v for k, v in self.state.previous.items() if k not in gone}
            runner.save_state(self.state)

    def stop(self, now: datetime) -> None:
        """On a graceful stop of a live bridge: a 0 W hold to every battery that would keep its last power."""
        if not self.live or not self.drivers:
            return
        accus = self.drivers.get('accus') or {}
        held = runner.hold_batteries(accus, list(accus), self.state, now, 'bridge stopt')
        for name in held:
            self.state.previous[name] = 'VASTHOUDEN'
        runner.save_state(self.state)

    def tick(self, now: datetime) -> str | None:
        """One wake-up: refresh the configuration, then a step (new quarter) or a status call."""
        try:
            if self.drivers is None:
                self._ensure_drivers(now)  # from the stored configuration first, to know what was commanded
            self.refresh_config()
            self._ensure_drivers(now)
            quarter = runner.quarter_of(now)
            mode = 'step' if quarter != self.last_step_quarter else 'status'
            if mode == 'step':
                self.last_step_quarter = quarter  # once per quarter, also when the step fails
            return runner.run_cycle(
                mode=mode,
                container=self.container,
                state=self.state,
                drivers=self.drivers,
                config=self.state.config,
                now=now,
                live=self.live,
                version=self.version,
            )
        except Exception as e:  # noqa: BLE001 - the loop keeps running; the next minute tries again
            log.exception('cycle failed: %s', e)
            return None


def seconds_to_next_tick(now: datetime) -> float:
    return 60 - (now.second + now.microsecond / 1e6) + TICK_MARGIN_S


def _now() -> datetime:
    return datetime.now(UTC)


def run(bridge: Bridge, wait: Callable[[float], bool], clock: Callable[[], datetime] = _now) -> None:
    """Tick at start and after every full minute until ``wait`` returns True (stop requested)."""
    bridge.tick(clock())
    while not wait(seconds_to_next_tick(clock())):
        bridge.tick(clock())


def _where(url: str) -> str:
    """scheme://host[:port] of the container, without user info, path or query."""
    parts = urllib.parse.urlsplit(url)
    try:
        port = f':{parts.port}' if parts.port else ''
    except ValueError:
        port = ''
    return f'{parts.scheme}://{parts.hostname}{port}'


def main(argv: list[str] | None = None) -> int:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    old_level = log.level
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        url = os.environ.get('BRIDGE_URL', '').strip()
        token = os.environ.get('BRIDGE_TOKEN', '').strip()
        if not url or not token:
            log.error('set BRIDGE_URL and BRIDGE_TOKEN (the DASHBOARD_TOKEN of the container)')
            return 2
        try:
            container = Container(url, token)
        except ContainerError as e:
            log.error('BRIDGE_URL: %s', e)
            return 2
        live = os.environ.get('BRIDGE_LIVE', '').strip() == '1'
        state = State(os.environ.get('BRIDGE_STATE', '').strip() or DEFAULT_STATE)
        state.load()
        stop = threading.Event()

        def request_stop(signum, frame):
            stop.set()

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)
        log.info(
            'Laadplanner bridge %s started: %s, container %s, state %s',
            __version__,
            'LIVE' if live else 'trial (nothing is commanded; BRIDGE_LIVE=1 to command)',
            _where(url),
            state.path,
        )
        bridge = Bridge(container, state, live=live, version=__version__)
        run(bridge, stop.wait)
        bridge.stop(_now())
        log.info('bridge stopped')
        return 0
    finally:
        log.removeHandler(handler)
        log.setLevel(old_level)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
