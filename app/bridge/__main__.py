"""Entry point of the bridge: ``python -m bridge`` (run from ``app/``).

Environment: ``BRIDGE_URL`` (the container, e.g. http://laadplanner:8080), ``BRIDGE_TOKEN`` (same as
``DASHBOARD_TOKEN``), ``BRIDGE_LIVE`` (``1`` = command the batteries; anything else is trial), ``BRIDGE_STATE``
(default ``/data/bridge-state.json``) and ``BRIDGE_DRIVERS`` (folder with custom drivers, default ``/data/drivers``).

The loop wakes just after every full minute: it fetches the configuration (``GET /api/v1/bridge``; the copy in the
state file is used while the container is down), then runs a step when a new UTC quarter has started (and once at
start-up) and a status call otherwise. Before that it re-scans the drivers folder when a file was added, removed or
changed (name, modification time, size) and then rebuilds the devices; load errors are logged once per change.
Between the minute ticks it asks the container every JOB_POLL_S seconds for a job from the dashboard ("test this
device", "search"; see jobs.py), runs it in a worker thread while the loop waits for it, and posts the result. A job
never runs during a tick, and a failing poll is logged at debug level only and not repeated until the next tick.
SIGTERM and SIGINT stop it after the cycle that is running: no new job is fetched or started, a running job is left
behind at once (its result is not posted) and no tick follows; a live bridge then sends a 0 W hold to every battery
whose driver keeps its last power (a crash or power loss cannot do that). Each hold may take up to the guard's 10 s,
so give the container time to stop (``stop_grace_period: 60s`` in docker-compose.yml). Logs go to stdout; the token and
device settings are never logged.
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
from datetime import UTC, datetime, timedelta

from bridge import __version__, drivers, jobs, runner
from bridge.drivers import custom
from bridge.protocol import Container, ContainerError
from bridge.state import State

log = logging.getLogger('bridge')

DEFAULT_STATE = '/data/bridge-state.json'
DEFAULT_DRIVERS = '/data/drivers'
REPORT_EVERY_S = 3600  # report the catalogue at least this often, so a container that lost it heals
TICK_MARGIN_S = 0.5  # wake this long after the full minute, so the clock has surely passed it
JOB_POLL_S = 5  # between ticks, ask the container this often for a job from the dashboard
JOB_PATH = '/api/v1/bridge/job'
STOP_CHECK_S = 0.1  # while a job runs, look this often whether a stop was requested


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
    def __init__(
        self,
        container,
        state: State,
        *,
        live: bool,
        version: str,
        make_drivers=runner.build_drivers,
        drivers_dir: str | os.PathLike | None = None,
        stop_event: threading.Event | None = None,
    ):
        self.container, self.state, self.live, self.version = container, state, live, version
        self.make_drivers = make_drivers
        self.drivers_dir = drivers_dir
        self.stop_event = stop_event if stop_event is not None else threading.Event()  # set by SIGTERM / SIGINT
        self.load_errors: list[dict] = []
        self._stat_sig: tuple | None = None  # names, mtimes and sizes in the drivers folder at the last look
        self._drivers_sig: tuple | None = None  # names and content hashes at the last load
        self.drivers: dict | None = None
        self._built_for: str | None = None
        self._built_config: dict | None = None
        self._built_reg: dict = {}  # driver name -> class the devices were built with
        self.last_step_quarter: str | None = None
        self._config_error: str | None = None
        self._reported_key: str | None = None  # the catalogue the container last accepted
        self._reported_at: datetime | None = None
        self._report_error: str | None = None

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

    def scan_drivers(self) -> bool:
        """Load the custom drivers again when the content of the folder changed (a touch or a save without a change
        is no change); True when they were (re)loaded. A file whose content stayed the same keeps its driver class,
        so only the devices of changed, removed or broken drivers are rebuilt (see _ensure_drivers)."""
        if not self.drivers_dir:
            return False
        stat = custom.signature(self.drivers_dir)
        if stat == self._stat_sig:
            return False
        self._stat_sig = stat
        sig = custom.content(self.drivers_dir)
        if sig == self._drivers_sig:
            return False
        result = custom.load(self.drivers_dir)
        drivers.set_custom(result.registry)
        new_errors = [e for e in result.errors if e not in self.load_errors]
        self._drivers_sig, self.load_errors = sig, result.errors
        log.info('custom drivers loaded: %s', ', '.join(sorted(result.registry)) or 'none')
        for error in new_errors:
            log.warning('custom driver %s not loaded: %s', error['bestand'], error['fout'])
        return True

    def report_drivers(self, now: datetime) -> None:
        """Tell the container which custom drivers (and load errors) exist: when that changed and at least hourly.
        Only data goes over: names, roles, setting fields. A failure is logged once and retried next minute."""
        body = {
            'drivers': {
                name: {'rol': entry['rol'], 'velden': entry['velden'], 'zoeken': entry['zoeken']}
                for name, entry in drivers.catalogue().items()
                if entry['eigen']
            },
            'fouten': self.load_errors,
            'versie': self.version,
        }
        key = json.dumps([body['drivers'], body['fouten']], sort_keys=True)
        due = self._reported_at is None or (now - self._reported_at).total_seconds() >= REPORT_EVERY_S
        if key == self._reported_key and not due:
            return
        try:
            self.container.post('/api/v1/bridge/drivers', body)
        except Exception as e:  # noqa: BLE001 - never stops the cycle; the next minute tries again
            if str(e) != self._report_error:
                log.warning('custom drivers not reported to the container: %s', e)
            self._report_error = str(e)
            return
        self._report_error = None
        self._reported_key, self._reported_at = key, now

    def _run_job(self, job: dict) -> dict | None:
        """The job's result, or None when a stop was requested before it ended: the job's worker thread (a daemon)
        is left behind, so the stop goes on to the 0 W holds at once."""
        box = {}
        worker = threading.Thread(
            target=lambda: box.update(result=jobs.run(job, drivers.registry())), name='bridge job', daemon=True
        )
        worker.start()
        while worker.is_alive():
            if self.stop_event.wait(STOP_CHECK_S):
                log.info('job %s left behind: the bridge stops', job.get('soort'))
                return None
        return box.get('result') or {'ok': False, 'fout': 'job failed'}

    def poll_job(self) -> bool:
        """Ask the container for a job, run it (the loop waits for it, see _run_job) and post the result. False when
        the container could not be asked or a stop was requested: the loop then waits for the next tick or ends.
        Failures are logged at debug level only."""
        if self.stop_event.is_set():
            return False
        try:
            answer = self.container.get(JOB_PATH, timeout=jobs.JOB_HTTP_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - an older or unreachable container: quiet, the next tick goes on
            log.debug('no job fetched: %s', e)
            return False
        job = answer.get('job') if isinstance(answer, dict) else None
        if not isinstance(job, dict) or not isinstance(job.get('id'), str):
            return True
        if self.stop_event.is_set():  # the stop came during the GET: the job is not started
            return False
        result = self._run_job(job)
        if result is None:
            return False
        body = {'id': job['id'], 'ok': result['ok']}
        if result['ok']:
            body['resultaat'] = {k: v for k, v in result.items() if k != 'ok'}
        else:
            body['fout'] = result['fout']
        name = job.get('driver') if isinstance(job.get('driver'), str) else '?'
        log.info('job %s for driver %s: %s', job.get('soort'), name[:40], 'done' if result['ok'] else 'failed')
        try:
            self.container.post(JOB_PATH, body, timeout=jobs.JOB_HTTP_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001
            log.debug('job result not posted: %s', e)
        return True

    def _changed_drivers(self, reg: dict) -> set:
        return {n for n in set(self._built_reg) | set(reg) if self._built_reg.get(n) is not reg.get(n)}

    def _rebuild_changed(self, changed: set, reg: dict, now: datetime) -> None:
        """Rebuild only the devices whose driver changed, was removed or broke; a live battery among them that was
        commanded gets a 0 W hold through its old driver and the same tick runs a step through the new one."""
        old = self.drivers
        new = {'meter': old.get('meter'), 'zon': dict(old.get('zon') or {}), 'accus': dict(old.get('accus') or {})}
        devices = (self.state.config or {}).get('config') or {}
        rebuilt = []
        meter = devices.get('meter')
        if isinstance(meter, dict) and meter.get('driver') in changed:
            new['meter'] = runner._build(meter)
            rebuilt.append('meter')
        accus = []
        for slot in ('zon', 'accus'):
            for item in devices.get(slot) or []:
                if isinstance(item, dict) and isinstance(item.get('naam'), str) and item.get('driver') in changed:
                    new[slot][item['naam']] = runner._build(item)
                    rebuilt.append(item['naam'])
                    if slot == 'accus':
                        accus.append(item['naam'])
        self.drivers, self._built_reg = new, reg
        if rebuilt:
            log.info('devices rebuilt after a driver change: %s', ', '.join(rebuilt))
        if self.live:
            names = [n for n in accus if n in self.state.previous]
            if runner.hold_batteries(old.get('accus') or {}, names, self.state, now, 'eigen driver gewijzigd'):
                self.last_step_quarter = None  # command again through the new driver in this tick

    def _ensure_drivers(self, now: datetime) -> None:
        key = json.dumps(self.state.config, sort_keys=True)
        reg = drivers.registry()
        if self.drivers is not None and key == self._built_for:
            changed_drivers = self._changed_drivers(reg)
            if changed_drivers:
                self._rebuild_changed(changed_drivers, reg, now)
            return
        old_drivers, old_config, changed_drivers = self.drivers, self._built_config, self._changed_drivers(reg)
        self.drivers = self.make_drivers(self.state.config)
        self._built_for, self._built_config, self._built_reg = key, self.state.config, reg
        log.info('devices (re)built from the configuration')
        if not _batteries(old_config) and _batteries(self.state.config):
            self.last_step_quarter = None  # the first batteries: measure now, not only at the next quarter
        if old_drivers is None:
            return
        # in trial too: previous and releasing only name what this bridge commanded itself
        # a battery that was commanded but is gone from the configuration (or now has other settings, or a driver
        # that changed, was removed or broke) is held at 0 W through its old driver, so it does not keep its last power
        before, after = _batteries(old_config), _batteries(self.state.config)
        ours = set(self.state.previous) | self.state.releasing
        changed = sorted(n for n in ours if n in before and before[n] != after.get(n))
        unchanged = [n for n in ours if n in before and n not in changed]
        reloads = sorted(n for n in unchanged if before[n].get('driver') in changed_drivers)
        old_accus = old_drivers.get('accus') or {}
        held = runner.hold_batteries(old_accus, changed, self.state, now, 'niet meer ingesteld', before)
        held += runner.hold_batteries(old_accus, reloads, self.state, now, 'eigen driver gewijzigd', before)
        if held:
            self.last_step_quarter = None  # command the remaining batteries again in this tick
        # another device under the same name starts without a history
        for n in changed + reloads:
            self.state.previous.pop(n, None)
            self.state.sent.pop(n, None)
            self.state.measured.pop(n, None)
            self.state.native.discard(n)
        if changed or reloads:
            runner.save_state(self.state)

    def stop(self, now: datetime) -> None:
        """On a graceful stop of a live bridge: a 0 W hold to every battery that would keep its last power."""
        if not self.live or not self.drivers:
            return
        accus = self.drivers.get('accus') or {}
        held = runner.hold_batteries(accus, list(accus), self.state, now, 'bridge stopt')
        if held:
            log.info('released at stop: %s', ', '.join(held))
        runner.save_state(self.state)

    def tick(self, now: datetime) -> str | None:
        """One wake-up: refresh the configuration, then a step (new quarter) or a status call."""
        try:
            try:
                self.scan_drivers()
            except Exception as e:  # noqa: BLE001 - keep the drivers we have
                log.error('drivers folder not scanned: %s', type(e).__name__)
            if self.drivers is None:
                self._ensure_drivers(now)  # from the stored configuration first, to know what was commanded
            self.refresh_config()
            self._ensure_drivers(now)
            try:
                self.report_drivers(now)
            except Exception as e:  # noqa: BLE001
                log.error('custom drivers not reported: %s', type(e).__name__)
            quarter = runner.quarter_of(now)
            mode = 'step' if quarter != self.last_step_quarter else 'status'
            if mode == 'step':
                self.last_step_quarter = quarter  # once per quarter, also when the step fails
            summary = runner.run_cycle(
                mode=mode,
                container=self.container,
                state=self.state,
                drivers=self.drivers,
                config=self.state.config,
                now=now,
                live=self.live,
                version=self.version,
            )
            runner.release_orphans(self.state, now)
            return summary
        except Exception as e:  # noqa: BLE001 - the loop keeps running; the next minute tries again
            log.exception('cycle failed: %s', e)
            return None


def seconds_to_next_tick(now: datetime) -> float:
    return 60 - (now.second + now.microsecond / 1e6) + TICK_MARGIN_S


def _now() -> datetime:
    return datetime.now(UTC)


def _poll(bridge) -> bool:
    try:
        return bridge.poll_job() is not False
    except Exception as e:  # noqa: BLE001 - never stops the loop
        log.debug('job poll failed: %s', type(e).__name__)
        return False


def run(
    bridge: Bridge,
    wait: Callable[[float], bool],
    clock: Callable[[], datetime] = _now,
    stopped: Callable[[], bool] | None = None,
) -> None:
    """Tick at start and after every full minute until ``wait`` returns True (stop requested); in between, poll for a
    job every JOB_POLL_S seconds. The time of the next tick is fixed when a tick ends, so a long job delays that tick
    by at most its own duration and never skips it. Before a quarter tick (a step) no poll starts in the last
    ``jobs.job_reserve_s()`` seconds, so a job never delays a step. ``stopped`` (the stop event's ``is_set``) is asked
    after a poll, so a stop that came during a job does not run another tick first."""
    bridge.tick(clock())
    while True:
        now = clock()
        due = now + timedelta(seconds=seconds_to_next_tick(now))
        polling = True
        while True:
            now = clock()
            left = (due - now).total_seconds()
            if left > 60 + TICK_MARGIN_S:  # the clock stepped back: aim at its next full minute instead
                due = now + timedelta(seconds=seconds_to_next_tick(now))
                left = (due - now).total_seconds()
            if left <= 0:
                break
            if wait(min(JOB_POLL_S, left) if polling else left):
                return
            remaining = (due - clock()).total_seconds()
            quarter = due.minute % 15 == 0
            if remaining > 0 and polling and not (quarter and remaining < jobs.job_reserve_s()):
                polling = _poll(bridge)
                if stopped is not None and stopped():
                    return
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
        drivers_dir = os.environ.get('BRIDGE_DRIVERS', '').strip() or DEFAULT_DRIVERS
        bridge = Bridge(container, state, live=live, version=__version__, drivers_dir=drivers_dir, stop_event=stop)
        run(bridge, stop.wait, stopped=stop.is_set)
        bridge.stop(_now())
        log.info('bridge stopped')
        return 0
    finally:
        log.removeHandler(handler)
        log.setLevel(old_level)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
