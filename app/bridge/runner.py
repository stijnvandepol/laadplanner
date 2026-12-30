"""One cycle of the bridge: a port of sections 1 to 5 of homey/Accu-Uitvoerder.js.

Between the quarters a live bridge refreshes every minute (``mode='status'`` without news from the container): it
measures again and applies the last commands with the same safety rules. So AUTO follows the house of this minute, the
fuse is watched while charging, and a command with a countdown is renewed. A failed reading leaves what runs alone
for a moment (the meter
one minute, a battery until its countdown ends), and the checks on a battery that does not do its job stay with the
quarter step.

``run_cycle(mode='step')`` runs every quarter: measure every device (each on its own, a failure only makes its values
None), ask the container (``/api/v1/stap``), fall back to the cached plan or AUTO when that fails, check the answer
against the safety rules and command each battery on its own. ``mode='status'`` runs every minute: it only touches
the devices in trial when the container has new commands (strategy or override changed in the dashboard).

Trial (``live=False``, or the dashboard's ``sturen: false``) measures, asks and decides but commands nothing and
stores nothing a live cycle would (last actions, cached answer, reports), as the Homey script. Only a bridge started
live remembers the dashboard's ``sturen`` flag (``state.steer``), also while that flag makes the cycle a trial. Reports
are Dutch, as the Homey notifications; each text is shown at most once per 6 hours. Error texts are scrubbed of URL
secrets (user info, query string) before they reach a log line or report.

Stricter than the Homey script: when no phase current is known (no meter, meter failed, or a meter without phases)
the fuse cannot be checked, so a LADEN command is replaced by a hold at 0 W with the report
'zekering onbekend, laden gestopt'. Discharging and following the house are unchanged. A battery whose state of
charge is unknown (read failed or no value) is held at 0 W whatever the command ('soc onbekend, accu vastgehouden').

A battery whose driver keeps its last power (``HOLDS_LAST_POWER``, e.g. generic_http) gets one 0 W hold when a live
bridge is switched to trial by the dashboard and when it is no longer commanded; ``hold_batteries`` does that (the
entry point also calls it on a graceful stop).
"""

from __future__ import annotations

import contextlib
import logging
from datetime import UTC, datetime

from bridge import protocol, safety
from bridge.drivers import Driver, DriverError, make, number, scrub

log = logging.getLogger('bridge')

QUARTER_MS = 15 * 60000
REPORT_REPEAT_MS = 6 * 3600 * 1000
NO_STEER = ' (proef: dashboard staat op niet sturen)'
FUSE_UNKNOWN_NOTE = ' (zekering onbekend)'
FUSE_UNKNOWN_REPORT = 'zekering onbekend, laden gestopt'
SOC_UNKNOWN_NOTE = ' (soc onbekend)'
CHECK_FAILED_NOTE = ' (controle mislukt)'
CHECK_FAILED_REPORT = "veiligheidscontrole mislukt, accu's vastgehouden op 0 W"
SOC_UNKNOWN_REPORT = 'soc onbekend, accu vastgehouden'
UNREAD_MIN = 4  # minutes an unread battery is taken to go on with what it did last (its countdown is 5)
UNREAD_HOLDS_MIN = 15  # the same for a battery without a countdown
FROZEN_W = 200  # a battery changed this much and the meter still says exactly the same: the meter stands still
ORPHAN_MS = 24 * 3600 * 1000  # how long a device that left the configuration is still tried
ORPHAN_TRIES = 30  # and at least this often: time the bridge was off does not count as trying
METER_FROZEN = 'de meter geeft steeds dezelfde waarde'
BATTERY_KEYS = ('soc', 'w', 'temp', 'silent_s', 'noodstroom_w', 'geladen_kwh', 'ontladen_kwh')
STEP_ONLY = ('silent', 'not_charging', 'not_delivering')


class ConfigError(Exception):
    """The configuration cannot be used; the message is readable."""


def _describe(e: Exception) -> str:
    """A safe text for an error: our own readable messages with URL secrets scrubbed, otherwise only the type."""
    if isinstance(e, (DriverError, protocol.ContainerError, ConfigError)):
        return scrub(str(e)) or type(e).__name__
    return type(e).__name__


class _Broken(Driver):
    """Stands in for a device whose driver could not be built: every call fails with the reason."""

    HOLDS_LAST_POWER = True  # not known: a pending release of it must not be taken as done

    def __init__(self, reason: str):
        super().__init__({})
        self.reason = reason

    def read(self) -> dict:
        raise DriverError(self.reason)

    def set_power(self, watt: int) -> None:
        raise DriverError(self.reason)


def _build(item: dict) -> Driver:
    try:
        return make(item.get('driver'), item.get('settings') or {})
    except Exception as e:  # noqa: BLE001 - a bad device must not take the others down
        return _Broken(_describe(e))


def build_drivers(config: dict | None) -> dict:
    """``{'meter': Driver|None, 'zon': {name: Driver}, 'accus': {name: Driver}}`` from a ``GET /api/v1/bridge``
    answer. A driver that cannot be built fails on every call instead, so only that device is lost."""
    devices = (config or {}).get('config') or {}
    meter = devices.get('meter')
    return {
        'meter': _build(meter) if isinstance(meter, dict) else None,
        'zon': {z['naam']: _build(z) for z in devices.get('zon') or [] if isinstance(z, dict) and 'naam' in z},
        'accus': {a['naam']: _build(a) for a in devices.get('accus') or [] if isinstance(a, dict) and 'naam' in a},
    }


def battery_configs(config: dict | None, drivers: dict | None = None) -> tuple[list[safety.BatteryCfg], list[str]]:
    """The batteries to command, and a report per configured battery that has no limits in the container.

    AUTO is done by the bridge ('follow'), unless the driver says the user chose the battery's own zero on the meter
    (``own_auto``): then 'native'. A 'native' method from the container is refused with ConfigError.
    Reserve and power limit come from the container
    (the household profile), never from defaults here."""
    config = config or {}
    minimum, limit = config.get('min') or {}, config.get('max_w') or {}
    phases = config.get('fase') if isinstance(config.get('fase'), dict) else {}
    out, problems = [], []
    for item in ((config.get('config') or {}).get('accus')) or []:
        if not isinstance(item, dict) or not isinstance(item.get('naam'), str):
            continue
        name = item['naam']
        method = item.get('method', item.get('methode', 'follow'))
        if method != 'follow':
            raise ConfigError(f'{name}: native AUTO is not available in the bridge, only method follow ({method!r})')
        min_pct, max_w = number(minimum.get(name)), number(limit.get(name))
        if min_pct is None or max_w is None or max_w <= 0:
            problems.append(f'{name}: staat niet (meer) in het profiel van de container, niet aangestuurd')
            continue
        phase = phases.get(name)  # absent from an older container: unknown
        driver = ((drivers or {}).get('accus') or {}).get(name)
        way = 'native' if getattr(driver, 'own_auto', False) else 'follow'
        if phase not in (1, 2, 3) or getattr(driver, 'spans_phases', False):
            phase = 0  # unknown, or a group that may be on several: the fuse check counts it on every phase
        out.append(safety.BatteryCfg(name, min_pct, max_w, way, phase))
    return out, problems


def quarter_of(now: datetime) -> str:
    ms = _ms(now)
    return datetime.fromtimestamp(ms // QUARTER_MS * QUARTER_MS / 1000, UTC).strftime('%Y-%m-%dT%H:%M')


def _utc(now: datetime) -> datetime:
    return now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)


def _ms(now: datetime) -> int:
    return int(_utc(now).timestamp() * 1000)


def _read(driver: Driver | None, role_keys: tuple[str, ...]) -> tuple[dict, str | None]:
    """A reading with every key present (unknown = None), and the error text when the device failed."""
    empty = dict.fromkeys(role_keys)
    if driver is None:
        return empty, None
    try:
        raw = driver.read()
    except Exception as e:  # noqa: BLE001 - one device failing never stops the cycle
        return empty, _describe(e)
    if not isinstance(raw, dict):
        return empty, 'device gave no reading'
    return {k: number(raw.get(k)) if k != 'phases_a' else raw.get(k) for k in role_keys}, None


def _phases(value) -> list:
    if not isinstance(value, (list, tuple)):
        return [None, None, None]
    return [number(x) for x in value]


class _Cycle:
    def __init__(self, state, now: datetime, live: bool):
        self.state, self.now, self.live = state, _utc(now), live
        self.now_ms = _ms(now)

    def report(self, text: str) -> None:
        """Like report() in the Homey script: trial only logs; live keeps the last report and shows each text at
        most once per 6 hours."""
        text = scrub(text)
        if not self.live:
            log.info('report (trial, not stored): %s', text)
            return
        self.state.last_report = {'t': protocol.iso(self.now), 'text': text}
        reported = {k: t for k, t in self.state.reported.items() if 0 <= self.now_ms - t <= REPORT_REPEAT_MS}
        if text not in reported:
            reported[text] = self.now_ms
            log.warning('report: %s', text)
        self.state.reported = reported


def save_state(state) -> None:
    """Save the state file; a failure is logged, never raised."""
    try:
        state.save()
    except (OSError, TypeError, ValueError) as e:
        log.error('bridge state not saved (%s): %s', state.path, e)


_save = save_state


def _let_go(driver: Driver) -> tuple[bool, str | None]:
    """Release one battery, else tell it 0 W. (whether it was let go of, what went wrong on the way)"""
    try:
        driver.release()
        return True, None
    except Exception as e:  # noqa: BLE001 - whatever the driver raises
        error = _describe(e)
    try:
        driver.set_power(0)
    except Exception:  # noqa: BLE001
        return False, error
    return True, error


def hold_batteries(drivers: dict, names, state, now: datetime, why: str, items: dict | None = None) -> list[str]:
    """Release each named battery whose driver keeps its last power (``HOLDS_LAST_POWER``): back to its own control
    when it has one, else 0 W. Only batteries this bridge has commanded (``state.previous``, or still waiting to be
    released). When the hand back fails it is told 0 W; when that fails too it is tried again every minute:
    through the same device (``state.releasing``), or, for a device that leaves the configuration (``items``: its
    configuration item per name), through a driver built from that item (``state.orphans``). A failure is reported,
    never raised. Returns the names that were released."""
    reporter = _Cycle(state, now, True)
    held = []
    for name in names:
        driver = (drivers or {}).get(name)
        if driver is None or not getattr(driver, 'HOLDS_LAST_POWER', False):
            continue
        if name not in state.previous and name not in state.releasing:
            continue
        ok, error = _let_go(driver)
        if not ok:
            reporter.report(f'{name} niet op 0 W gezet ({why}): {error}')
            item = (items or {}).get(name)
            if item is None:
                state.releasing.add(name)
                continue
            if not any({**x, 'sinds': 0, 'pogingen': 0} == {**item, 'sinds': 0, 'pogingen': 0} for x in state.orphans):
                state.orphans.append({**item, 'sinds': _ms(now)})
        else:
            if error:
                reporter.report(f'{name} niet teruggegeven aan zichzelf, op 0 W gezet ({why}): {error}')
            held.append(name)
            log.info('%s released (%s)', name, why)
        state.releasing.discard(name)
        state.previous.pop(name, None)
        state.sent.pop(name, None)
        state.native.discard(name)
    return held


def release_orphans(state, now: datetime) -> None:
    """Try once more to release one device that left the configuration while it could not be reached: one a minute, in
    turn, and after the batteries have been commanded, so an address that never answers holds nothing up."""
    if not state.orphans:
        return
    reporter = _Cycle(state, now, True)
    item = state.orphans.pop(0)
    ok, error = _let_go(_build(item))
    if ok:
        # it may be a device that is configured again (renamed, other settings): command every battery anew
        state.sent.clear()
        state.native.clear()
        log.info('%s released (left the configuration)', item['naam'])
    else:
        item['pogingen'] = item.get('pogingen', 0) + 1
        if _ms(now) - item.setdefault('sinds', _ms(now)) > ORPHAN_MS and item['pogingen'] >= ORPHAN_TRIES:
            # gone for good, sold or switched off; its settings (with any password) are not kept for ever
            reporter.report(f'{item["naam"]} (niet meer ingesteld) niet bereikt in 24 uur, controleer de accu zelf')
        else:
            state.orphans.append(item)
            reporter.report(f'{item["naam"]} (niet meer ingesteld) niet op 0 W gezet: {error}')
    _save(state)


def run_cycle(
    *, mode: str, container, state, drivers: dict, config: dict, now: datetime, live: bool, version: str
) -> str:
    """One status or step cycle; returns the one-line summary (also logged)."""
    if mode not in ('step', 'status'):
        raise ValueError(f'unknown mode {mode!r}')
    cycle = _Cycle(state, now, live)
    quarter = quarter_of(now)
    steer_before = state.steer
    accus = drivers.get('accus') or {}
    refresh, no_news = False, 'no change'

    def release_on_trial() -> None:
        # a live bridge that the dashboard just switched to trial leaves no battery on its last power
        if live and steer_before is not False and state.steer is False:
            hold_batteries(accus, list(accus), state, now, 'dashboard zet sturen uit')

    # what this bridge commanded and could not release yet is finished also in trial; so is what a live bridge that
    # did not stop cleanly left behind, once it starts in trial
    waiting = set(state.releasing) if live else state.releasing | set(state.previous)
    if waiting:
        hold_batteries(accus, sorted(waiting), state, now, 'nog vrij te geven')
        _save(state)

    try:
        batteries, problems = battery_configs(config, drivers)
    except ConfigError as e:
        cycle.report(_describe(e))
        _save(state)
        return _log(f'Bridge {quarter} UTC | configuration refused: {_describe(e)}')
    if not batteries and not problems:
        return _log(f'Bridge {quarter} UTC | no batteries configured, set up the devices in the dashboard')

    if mode == 'status':
        try:
            changed = container.post(
                '/api/v1/status', protocol.status_request(cycle.now, version, None, not cycle.live)
            )
        except Exception as e:  # noqa: BLE001 - the quarter step takes care of the fallback
            changed = {}
            no_news = f'container not reachable ({_describe(e)}); the quarter step handles the fallback'
            log.warning('Status: %s', no_news)
        if not isinstance(changed, dict):
            changed = {}
        if live and isinstance(changed.get('sturen'), bool):  # a status answer only sets the flag, never clears it
            state.steer = changed['sturen']
        if not isinstance(changed.get('opdrachten'), list):
            if state.steer != steer_before:  # remembered at once, not only after the next step
                release_on_trial()
                _save(state)
            refresh = live and state.steer is not False and state.orders is not None
            if not refresh:
                return _log(f'Status {cycle.now.strftime("%H:%M")} UTC | {no_news}')
            batteries = [cfg for cfg in batteries if cfg.name in state.orders['names']]
            problems = []  # reported by the step

    for text in problems:
        cycle.report(text)

    # ---------- 1. measure ----------
    meter, meter_error = _read(drivers.get('meter'), ('net_w', 'phases_a', 'import_kwh', 'export_kwh'))
    solar = []
    if not refresh:
        for name, driver in (drivers.get('zon') or {}).items():
            reading, error = _read(driver, ('w',))
            if error:
                log.warning('solar %s not read: %s', name, error)
            solar.append({'naam': name, 'w': reading['w']})
    measured, errors = [], {}
    for cfg in batteries:
        reading, error = _read(accus.get(cfg.name), BATTERY_KEYS)
        if error:
            errors[cfg.name] = error
        measured.append((cfg, reading))
    if not meter_error and _frozen(state, meter, measured):
        meter, meter_error = dict.fromkeys(meter), METER_FROZEN
    if meter_error and refresh and _missed(state, 'meter') < 2:
        return _log(f'Refresh {cycle.now.strftime("%H:%M")} UTC | meter not read, what runs goes on: {meter_error}')
    if not meter_error:
        state.missed.pop('meter', None)
    if meter_error:
        cycle.report(f'meter niet uitgelezen: {meter_error}')
    phases = _phases(meter['phases_a'])
    previous = {k: v for k, v in state.previous.items() if v in safety.ACTIONS}
    unread, power_now, guessed = set(), {}, set()  # power_now: what each battery is taken to do, for the sums
    sum_w = {}  # a power that is too old to use: what the battery was told, for the house sum only
    for cfg, reading in measured:
        error, name = errors.get(cfg.name), cfg.name
        power_now[name] = reading['w']
        if not error:
            state.missed.pop(name, None)
            if reading['w'] is not None:
                state.measured[name] = reading['w']
            elif live and (name in state.sent or name in state.measured):  # its power is too old to use
                sum_w[name] = state.sent.get(name, state.measured.get(name))
                guessed.add(name)
            continue
        if refresh:
            log.warning('%s not read this minute: %s', name, error)
            unread.add(name)
        else:
            cycle.report(f'{name} niet uitgelezen: {error}')
        if live and name in state.measured:
            holds = getattr(accus.get(name), 'HOLDS_LAST_POWER', False)
            if _missed(state, name) <= (UNREAD_HOLDS_MIN if holds else UNREAD_MIN):
                # the most it may be delivering: that demand comes back on the phase when it stops
                last = state.measured[name]
                power_now[name] = min(last, state.sent.get(name, last))
                guessed.add(name)
            else:  # its countdown ended
                power_now[name] = 0
    measurement = {
        'meter': {
            'net_w': meter['net_w'],
            'afname_kwh': meter['import_kwh'],
            'teruglevering_kwh': meter['export_kwh'],
            'fasen_a': phases,
        },
        'zon': solar,
        'accus': [
            {
                'naam': cfg.name,
                'soc': r['soc'],
                'w': r['w'],
                'noodstroom_w': r['noodstroom_w'],
                'temp': r['temp'],
                'stil_s': r['silent_s'],
                'geladen_kwh': r['geladen_kwh'],
                'ontladen_kwh': r['ontladen_kwh'],
                'laatste_opdracht': previous.get(cfg.name),
            }
            for cfg, r in measured
        ],
    }

    # ---------- 2. ask ----------
    names = [cfg.name for cfg in batteries]
    answer = None
    if refresh:
        answer, source = state.orders['answer'], 'refresh'
    elif mode == 'status':
        answer = {'opdrachten': changed['opdrachten'], 'plan': None}
        if isinstance(changed.get('sturen'), bool):
            answer['sturen'] = changed['sturen']
        source = 'container, gewijzigde sturing'
    else:
        source = 'container'
        history = {'accu_log': []} if cycle.now.minute < 15 else None  # once an hour; the bridge keeps no log yet
        try:
            answer = container.post(
                '/api/v1/stap',
                protocol.step_request(cycle.now, quarter, measurement, version, history, not cycle.live),
            )
            if not protocol.valid_answer(answer, cycle.now):
                raise protocol.ContainerError('unexpected answer from the container')
            if live:
                # a step answer without the field clears the flag (protocol-v1.md)
                state.steer = answer['sturen'] if isinstance(answer.get('sturen'), bool) else None
                state.cache = {'t_ms': cycle.now_ms, 'answer': answer}
        except Exception as e:  # noqa: BLE001 - whatever went wrong, the batteries get the fallback
            cause = _describe(e)
            log.warning('container not used: %s', cause)
            answer, source = protocol.fallback_answer(
                state, names, quarter, cycle.now_ms, {cfg.name: cfg.max_w for cfg in batteries}
            )
            tail = "accu's op AUTO (volgen het huis)" if answer['plan'] is None else 'verder met het bewaarde plan'
            cycle.report(f'container niet gebruikt ({cause}), {tail}')

    if live and not refresh:
        state.orders = {'names': names, 'answer': {'opdrachten': answer['opdrachten'], 'plan': answer.get('plan')}}
    release_on_trial()
    stale = [n for n in state.previous if n not in names]  # commanded before, not any more (e.g. no limits)
    if live and stale:
        hold_batteries(accus, stale, state, now, 'niet meer aangestuurd')
        state.previous = {k: v for k, v in state.previous.items() if k not in stale}
        previous = {k: v for k, v in previous.items() if k not in stale}

    # ---------- 3. check ----------
    # The dashboard's "do not steer" holds until an answer says otherwise, also for a fallback (which carries no
    # flag); a deliberate step beyond the Homey script, pinned in docs/protocol-v1.md.
    steer = answer.get('sturen') if isinstance(answer.get('sturen'), bool) else state.steer
    if steer is False and cycle.live:
        cycle.live = False
        source += NO_STEER
    soc_unknown = {cfg.name for cfg, r in measured if r['soc'] is None}
    fuse_a = number((config or {}).get('zekering_a'))  # absent from an older container
    try:
        decision = safety.decide(
            now_minute=cycle.now.minute,
            quarter=quarter,
            net_w=meter['net_w'],
            phases_a=phases,
            batteries=[
                (
                    cfg,
                    safety.BatteryNow(r['soc'], power_now[cfg.name], r['temp'], r['silent_s'], sum_w.get(cfg.name)),
                    # its own zero on the meter is told again until that was confirmed once
                    None if cfg.method == 'native' and cfg.name not in state.native else previous.get(cfg.name),
                )
                for cfg, r in measured
            ],
            answer=answer,
            main_fuse_a=fuse_a if fuse_a is not None and fuse_a > 0 else safety.MAX_FUSE_A,
            hold=frozenset(soc_unknown),
        )
    except Exception as e:  # whatever the container or a device said: a check that fails never leaves a battery going
        log.exception('safety check failed')
        text = f'{CHECK_FAILED_REPORT} ({type(e).__name__})'
        decision = safety.Decision(
            [safety.Command(cfg.name, 'VASTHOUDEN', 'power', 0, CHECK_FAILED_NOTE) for cfg, _ in measured],
            [text],
            ['check_failed'],
        )
    if guessed:
        # What an unread battery does is a guess, and following the house is a sum with that guess in it. So the others
        # may go on or do less, never more or the other way around: no battery charges or empties into another.
        for i, c in enumerate(decision.commands):
            sent = state.sent.get(c.name, 0)  # nothing known to be sent (a failed write): it stays where it is, at 0
            if guessed - {c.name} and c.action == 'AUTO' and c.kind == 'power':
                power = max(min(0, sent), min(max(0, sent), c.power_w))
                if power != c.power_w:
                    note = f' volgt het huis {-power} W, voorzichtig'
                    decision.commands[i] = safety.Command(c.name, c.action, c.kind, power, note)
    for i, c in enumerate(decision.commands):  # stricter than the Homey script: never steer a battery blind
        if c.name in soc_unknown:
            decision.commands[i] = safety.Command(c.name, 'VASTHOUDEN', 'power', 0, SOC_UNKNOWN_NOTE)
            if c.name in unread:
                continue
            decision.codes.append('soc_unknown')
            decision.reports.append(f'{c.name}: {SOC_UNKNOWN_REPORT}')
    if not any(p is not None for p in phases):  # stricter than the Homey script: never charge blind on the fuse
        charging = [c for c in decision.commands if c.action == 'LADEN' and c.power_w > 0]
        for c in charging:
            i = decision.commands.index(c)
            decision.commands[i] = safety.Command(c.name, 'VASTHOUDEN', 'power', 0, FUSE_UNKNOWN_NOTE)
        if charging:
            decision.codes.append('fuse_unknown')
            decision.reports.append(FUSE_UNKNOWN_REPORT)
    for code, text in zip(decision.codes, decision.reports, strict=True):
        if not (refresh and code in STEP_ONLY):  # a battery needs up to a minute to get up to power
            cycle.report(text)

    # ---------- 4. execute: every battery on its own ----------
    # its own AUTO gets no command every step; without its level it is held all the same, never left to itself
    ordered = {c.name for c in decision.commands}
    for cfg in batteries:
        if cfg.name in soc_unknown and cfg.name not in ordered:
            decision.commands.append(safety.Command(cfg.name, 'VASTHOUDEN', 'power', 0, SOC_UNKNOWN_NOTE))
            if cfg.name not in unread:
                cycle.report(f'{cfg.name}: {SOC_UNKNOWN_REPORT}')
    commands = {c.name: c for c in decision.commands}
    done = []
    for cfg in batteries:
        command = commands.get(cfg.name)
        if cfg.name in unread:
            # One with a countdown stops by itself. One that keeps its power is told to hold: at once while it charges
            # (the fuse), after a second miss otherwise.
            sent = state.sent.get(cfg.name)
            stop = sent is None or sent > 0 or (sent < 0 and state.missed.get(cfg.name, 0) >= 2)
            if not (cycle.live and stop and getattr(accus.get(cfg.name), 'HOLDS_LAST_POWER', False)):
                done.append(f'{cfg.name} not read')
                continue
        if command is None:  # only a 'native' battery skips a step, and the bridge has none
            continue
        try:
            driver = accus.get(cfg.name, _Broken('no driver'))
            if command.kind == 'native_auto':
                if cycle.live and not (refresh and cfg.name in state.native):
                    try:
                        driver.set_auto()
                    except Exception:
                        with contextlib.suppress(Exception):
                            driver.set_power(0)  # never left on an old order because its own control is out of reach
                        raise
                    state.native.add(cfg.name)
                    state.sent.pop(cfg.name, None)
                    state.releasing.discard(cfg.name)
            elif cycle.live:
                # a battery without a countdown keeps what it was told: the same again every minute is only traffic
                recorded = _recorded(driver, command.action)
                same = refresh and previous.get(cfg.name) == recorded and state.sent.get(cfg.name) == command.power_w
                if not (same and getattr(driver, 'HOLDS_LAST_POWER', False)):
                    driver.set_power(command.power_w)
                state.sent[cfg.name] = command.power_w
                state.native.discard(cfg.name)
                state.releasing.discard(cfg.name)
            note = command.note
            previous[cfg.name] = _recorded(driver, command.action)
            if previous[cfg.name] != command.action:
                note += ' (alleen uit zon: van het net kan alleen op vol vermogen)'
            done.append(f'{cfg.name} {command.action}{note}')
        except Exception as e:  # noqa: BLE001 - a failure of one battery does not stop the other
            if cycle.live:  # what it does now is unknown: nothing counts as sent, and it counts as commanded
                state.sent.pop(cfg.name, None)
                state.native.discard(cfg.name)
                previous[cfg.name] = 'VASTHOUDEN'
            done.append(f'{cfg.name} MISLUKT')
            cycle.report(f'{cfg.name} aansturen mislukt: {_describe(e)}')
    if cycle.live:
        state.previous = previous

    _save(state)
    mode_text = 'LIVE' if cycle.live else 'PROEF, niets aangestuurd'
    return _log(f'Bridge {quarter} UTC | {mode_text} | {source} | {", ".join(done)}')


def _recorded(driver, action: str) -> str:
    """What to remember for the next round: a charge that only takes surplus promises nothing from the grid, so it is
    kept as holding (no "does not charge" report)."""
    return 'VASTHOUDEN' if action == 'LADEN' and getattr(driver, 'surplus_only', False) else action


def _frozen(state, meter: dict, measured: list) -> bool:
    """True when the meter stands still: exactly the same figures while a battery changed by more than FROZEN_W.

    The safety rules correct the meter for what the batteries do. With a meter that keeps an old value (a P1 cable that
    came loose behind a reader that goes on answering) every round would count that power once more, up to full
    power and past the fuse. The verdict stays until the meter gives something else, so a battery that is back at 0 W
    does not start it all over again."""
    figures = [meter['net_w'], meter['phases_a'], meter['import_kwh'], meter['export_kwh']]
    powers = {cfg.name: r['w'] for cfg, r in measured if r['w'] is not None}
    seen = state.meter_seen
    if seen is None or seen['figures'] != figures:
        state.meter_seen = {'figures': figures, 'powers': powers, 'frozen': False}
        return False
    for name, w in powers.items():
        if abs(w - seen['powers'].setdefault(name, w)) > FROZEN_W:
            seen['frozen'] = True
    return seen['frozen']


def _missed(state, device: str) -> int:
    """One more minute in a row that this device could not be read."""
    state.missed[device] = state.missed.get(device, 0) + 1
    return state.missed[device]


def _log(summary: str) -> str:
    log.info('%s', summary)
    return summary
