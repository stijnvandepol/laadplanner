"""Control: answers the Homey link's quarterly `stap` request (protocol v1, docs/OPDRACHT.md paragraph 7).

The link measures and executes; this module decides. One step:
  measurement -> plan (from cached prices and weather, so it answers within seconds) -> commands per battery.
It also returns the packet the dashboard storage expects, so history, plan and model stay filled once the
old Homey planner is switched off. Safety rules in Homey still have the last word.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from . import advice, sources
from . import score as score_log
from .config import PlannerConfig, battery_name
from .core import AUTO, BatteryState, PlanError, PlanInput, PlanResult, make_plan
from .shadow import Connect, DbCache, KvRead, KvWrite, _history, load_config
from .timeutil import QUARTER_MS, format_minute, get_tz, parse_iso, round_to

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
MAX_CLOCK_DIFFERENCE_MS = 5 * 60_000
REFRESH_WAIT_S = 2.0  # how long a step waits for fresh prices and weather before planning from the cache
STRATEGY_SAVINGS = 'maximale_besparing'
STRATEGY_ZERO = 'nul_op_de_meter'
STRATEGY_SOLAR = 'eigen_verbruik_zon'  # never charge from the grid; store solar and choose when to use it
STRATEGIES = (STRATEGY_SAVINGS, STRATEGY_SOLAR, STRATEGY_ZERO)
HOMEY_OWNS_MS = 45 * 60_000  # while the old Homey script delivered its score log this recently, it keeps it
OVERRIDE_ACTIONS = ('AUTO', 'VASTHOUDEN', 'LADEN')
OVERRIDE_MAX_MS = 24 * 3_600_000
OVERRIDE_SOURCES = ('dashboard', 'homey')
STORED_MEASUREMENT_MAX_MS = 20 * 60_000  # a status call may reuse the last quarter's measurement this long
ACTIONS = ('AUTO', 'VASTHOUDEN', 'LADEN', 'ONTLADEN')


class BadRequest(Exception):
    """The request does not follow the protocol (HTTP 400)."""


class NoPlan(Exception):
    """No plan can be made now (HTTP 503); the link falls back to its stored plan, then to AUTO."""


class SourceRefresher:
    """Refreshes prices and weather in a background thread, one run at a time.
    A step waits briefly for it, so it normally plans with fresh data but never hangs on a slow source."""

    def __init__(self, job: Callable[[int, PlannerConfig], None]):
        self._job = job
        self._lock = threading.Lock()
        self._running: threading.Event | None = None

    def refresh(self, now_ms: int, cfg: PlannerConfig, wait_s: float) -> None:
        with self._lock:
            done = self._running
            if done is None:
                done = self._running = threading.Event()
                threading.Thread(target=self._run, args=(now_ms, cfg, done), daemon=True).start()
        done.wait(wait_s)

    def _run(self, now_ms: int, cfg: PlannerConfig, done: threading.Event) -> None:
        try:
            self._job(now_ms, cfg)
        except Exception:  # noqa: BLE001  a failing source must never stop control
            log.exception('bronnen verversen mislukt')
        finally:
            with self._lock:
                self._running = None
            done.set()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _number(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


# ---------------------------------------------------------------------------
# Manual control: strategy and override
# ---------------------------------------------------------------------------
def _valid_override(value: Any, now: int) -> dict[str, str] | None:
    """An override as stored: action, end time and who set it; None when absent, invalid or expired."""
    if not isinstance(value, dict) or value.get('actie') not in OVERRIDE_ACTIONS:
        return None
    try:
        until = parse_iso(value['tot'])
    except (KeyError, TypeError, ValueError):
        return None
    if until <= now:
        return None
    until = min(until, now + OVERRIDE_MAX_MS)
    source = value.get('bron') if value.get('bron') in OVERRIDE_SOURCES else 'dashboard'
    return {'actie': value['actie'], 'tot': format_minute(until) + ':00Z', 'bron': source}


def read_state(con: Any, kv_read: KvRead, now: int | None = None) -> dict[str, Any]:
    """Strategy and the override that applies now."""
    strategy = kv_read(con, 'strategy')[0]
    return {
        'strategie': strategy if strategy in STRATEGIES else STRATEGY_SAVINGS,
        'override': _valid_override(kv_read(con, 'override')[0], _now_ms() if now is None else now),
        'sturen': _steer_flag(kv_read(con, 'steer')[0]),
    }


def _steer_flag(value: Any) -> bool | None:
    """True or False when the dashboard decided whether the link may command; None = the script's own LIVE."""
    return value if isinstance(value, bool) else None


def set_state(con: Any, kv_read: KvRead, kv_write: KvWrite, change: dict, source: str) -> dict[str, Any]:
    """Applies a change from the dashboard or Homey: {'strategie': ...} and/or {'override': {...} or None}.
    Marks it as pending, so the link gets new commands at its next status call."""
    now = _now_ms()
    if 'strategie' in change:
        if change['strategie'] not in STRATEGIES:
            raise BadRequest(f'onbekende strategie, kies uit {", ".join(STRATEGIES)}')
        kv_write(con, 'strategy', change['strategie'])
    if 'override' in change:
        override = change['override']
        if override is not None:
            override = _valid_override({**override, 'bron': source} if isinstance(override, dict) else None, now)
            if override is None:
                raise BadRequest(
                    f'override klopt niet: actie uit {", ".join(OVERRIDE_ACTIONS)} en een eindtijd in de toekomst'
                )
        kv_write(con, 'override', override)
    if 'sturen' in change:
        if change['sturen'] is not None and not isinstance(change['sturen'], bool):
            raise BadRequest('sturen moet true, false of null zijn')
        kv_write(con, 'steer', change['sturen'])
    kv_write(con, 'control_pending', True)
    return read_state(con, kv_read, now)


def _parse(request: dict) -> tuple[int, str, dict]:
    """Checks the envelope; returns (time ms, quarter, measurement)."""
    if request.get('v') != PROTOCOL_VERSION:
        raise BadRequest(f'versie {request.get("v")!r} wordt niet ondersteund, verwacht {PROTOCOL_VERSION}')
    try:
        now = parse_iso(request['t'])
    except (KeyError, TypeError, ValueError) as e:
        raise BadRequest('t ontbreekt of is geen tijd') from e
    if abs(now - _now_ms()) > MAX_CLOCK_DIFFERENCE_MS:
        raise BadRequest('de klok van de koppeling wijkt meer dan 5 minuten af')
    quarter = format_minute(now // QUARTER_MS * QUARTER_MS)
    if request.get('kwartier') != quarter:
        raise BadRequest(f'kwartier {request.get("kwartier")!r} hoort niet bij t, verwacht {quarter}')
    measurement = request.get('meting')
    if not isinstance(measurement, dict) or not isinstance(measurement.get('accus'), list):
        raise BadRequest('meting.accus ontbreekt')
    return now, quarter, measurement


def _plan_input(
    now: int, measurement: dict, cfg: PlannerConfig, history: list[list], solar_log: list[list], cache: sources.Cache
) -> PlanInput:
    meter = measurement.get('meter') or {}
    batteries = [b for b in measurement['accus'] if isinstance(b, dict) and isinstance(b.get('naam'), str)]
    planned = {b.name for b in cfg.batteries if b.controlled}
    measured = {b['naam'] for b in batteries}
    if not planned & measured:  # names in the settings differ from those in the link
        raise PlanError(
            f'geen accu uit de instellingen ({", ".join(sorted(planned))}) zit in de meting '
            f'({", ".join(sorted(measured)) or "leeg"}); maak de namen gelijk'
        )
    return PlanInput(
        now_ms=now,
        config=cfg,
        prices=sources.prices(now, cfg, cache, fetch=False),
        price_forecast=sources.forecast(now, cfg, cache, fetch=False),
        irradiance=sources.irradiance(now, cfg, cache, fetch=False),
        history=history,
        solar_log=solar_log,
        batteries=[
            BatteryState(
                b['naam'],
                _number(b.get('soc')),
                _number(b.get('w')),
                _number(b.get('noodstroom_w')),
                _number(b.get('temp')),
                _number(b.get('stil_s')),
            )
            for b in batteries
        ],
        grid_w=_number(meter.get('net_w')),
        phase_currents_a=[_number(a) for a in meter.get('fasen_a') or []],
        solar_w=_solar_w(measurement),
        previous_actions={b['naam']: b['laatste_opdracht'] for b in batteries if b.get('laatste_opdracht') in ACTIONS},
    )


def _own_names(measurement: dict, cfg: PlannerConfig) -> tuple[dict, dict[str, str]]:
    """The measurement with the batteries under the profile's names (case does not matter, aliases count), and
    the names as the link sent them, to answer in the link's own words. Unknown names stay as they are."""
    own: list[Any] = []
    sent: dict[str, str] = {}
    for b in measurement['accus']:
        name = battery_name(cfg, b.get('naam')) if isinstance(b, dict) else None
        if name:
            sent[name] = b['naam']
            b = {**b, 'naam': name}
        own.append(b)
    return {**measurement, 'accus': own}, sent


def _solar_w(measurement: dict) -> float:
    return sum(_number(z.get('w')) or 0 for z in measurement.get('zon') or [] if isinstance(z, dict))


def _zero_on_the_meter(result: PlanResult) -> PlanResult:
    """Strategy 'nul op de meter': the batteries only follow the meter, the plan is kept for the forecast."""
    commands = [replace(c, action=AUTO, power_w=0, reason='strategie nul op de meter') for c in result.commands]
    return replace(result, action=AUTO, commands=commands, rows=[[r[0], AUTO, *r[2:]] for r in result.rows])


def _response(now: int, cfg: PlannerConfig, strategy: str, result: PlanResult) -> dict[str, Any]:
    valid_until = format_minute(now + cfg.command_seconds * 1000) + ':00Z'
    plan = [list(row) for row in result.rows]
    plan[0].append({c.battery: c.action for c in result.commands})  # only known for the running quarter
    return {
        'v': PROTOCOL_VERSION,
        'gemaakt': format_minute(now) + ':00Z',
        'strategie': strategy,
        'opdrachten': [
            {
                'naam': c.battery,
                'actie': c.action,
                'vermogen_w': c.power_w,
                'geldig_tot': valid_until,
                'reden': c.reason,
            }
            for c in result.commands
        ],
        'plan': plan,
        'adviezen': advice.preheat(plan, now // QUARTER_MS * QUARTER_MS) if cfg.heating_advice else [],
        'waarschuwingen': result.warnings,
    }


def _storage_packet(
    now: int, quarter: str, request: dict, cfg: PlannerConfig, result: PlanResult, link: str
) -> dict[str, Any]:
    """The step in the shape /api/ingest stores, so the dashboard and the learning keep their data."""
    measurement = request['meting']
    meter = measurement.get('meter') or {}
    by_name: dict[str, dict] = {
        b['naam']: b for b in measurement['accus'] if isinstance(b, dict) and isinstance(b.get('naam'), str)
    }
    commands = {c.battery: c.action for c in result.commands}
    solar = _solar_w(measurement)
    price = result.rows[0][4]
    reading: dict[str, Any] = {
        't': quarter,
        'prijs': price,
        'net_w': meter.get('net_w'),
        'pv_w': solar,
        'actie': result.action,
        'afn': meter.get('afname_kwh'),
        'ter': meter.get('teruglevering_kwh'),
    }
    reading['accus'] = {  # one entry per battery that was measured; the dashboard stores them per battery
        name: {
            'soc': b.get('soc'),
            'w': b.get('w'),
            'kwh_in': b.get('geladen_kwh'),
            'kwh_out': b.get('ontladen_kwh'),
        }
        for name in cfg.log_batteries
        if (b := by_name.get(name))
    }
    temperatures = [t for b in by_name.values() if (t := _number(b.get('temp'))) is not None]
    reading['temp'] = min(temperatures) if temperatures else None
    minimum = {b.name: b.min_pct for b in cfg.batteries}
    eta = result.efficiency
    return {
        'meting': reading,
        'plan': {
            'gemaakt': request['t'],
            'nBekend': result.known_quarters,
            'kosten': {'zonder': result.costs['without'], 'auto': result.costs['auto'], 'plan': result.costs['plan']},
            'slots': [
                [*row[:5], result.consumption_w[i], result.solar_forecast_w[i], row[6]]
                for i, row in enumerate(result.rows)
            ],
        },
        'status': {
            't': request['t'],
            'live': True,
            'actie': result.action,
            'uitvoer': f'container stuurt via {link}',
            'reden': '; '.join(dict.fromkeys(c.reason for c in result.commands if c.reason)) or None,
            'accus': [
                {
                    'naam': name,
                    'min': minimum.get(name),
                    'soc': b.get('soc'),
                    'w': b.get('w'),
                    'noodstroom_w': b.get('noodstroom_w'),
                    'temp': b.get('temp'),
                    'opdracht': commands.get(name),
                    'stil_s': b.get('stil_s'),
                }
                for name, b in by_name.items()
            ],
            'net_w': meter.get('net_w'),
            'pv_w': solar,
            'prijs': price,
            'fasen_a': meter.get('fasen_a') or [],
        },
        'model': {
            'eta': round_to(eta, 3),
            'eta_tekst': result.efficiency_source,
            'pvFactor': round_to(result.pv_factor, 2),
            'nKal': result.calibration_points,
            'cap_kwh': sum(b.capacity_kwh for b in cfg.batteries if b.controlled),
            'drempel': {'factor': round_to(1 / (eta * eta), 3), 'slijtage': cfg.wear_cost, 'marge': cfg.min_margin},
        },
        'profiel': {
            'werkdag': [round_to(x, 3) for x in result.profile['workday']],
            'weekend': [round_to(x, 3) for x in result.profile['weekend']],
        },
        'fout': '; '.join(result.warnings) or None,
        'historie': request.get('historie') if isinstance(request.get('historie'), dict) else None,
    }


def step(
    request: dict,
    connect: Connect,
    kv_read: KvRead,
    kv_write: KvWrite,
    refresher: SourceRefresher,
    latitude: float,
    longitude: float,
    measured_now: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One quarter: returns (answer for the link, packet for the dashboard storage).
    Raises BadRequest or NoPlan; the link then falls back.
    measured_now=False: the measurement is a replay of the last step (status call), so it is not kept as new."""
    now, quarter, measurement = _parse(request)
    with connect() as con:
        cfg = load_config(con, kv_read, kv_write, latitude, longitude)
        cfg = cfg.with_overrides(kv_read(con, 'config')[0])  # settings last tuned by the weekly review
        original = measurement
        measurement, sent_names = _own_names(measurement, cfg)
        request = {**request, 'meting': measurement}
        state = read_state(con, kv_read, now)
        history, solar_log = _history(con, quarter, cfg.log_batteries)
        kv_write(con, 'control_pending', False)  # this answer carries the current strategy and override
        if measured_now:
            kv_write(con, 'last_measurement', {'t': now, 'meting': original})  # in the link's own names
    strategy, override = state['strategie'], state['override']
    if strategy == STRATEGY_SOLAR:
        cfg = replace(cfg, grid_charging=False)
    refresher.refresh(now, cfg, REFRESH_WAIT_S)
    cache = DbCache(connect, kv_read, kv_write)
    try:
        plan_input = _plan_input(now, measurement, cfg, history, solar_log, cache)
        if override:
            plan_input = replace(plan_input, forced_action=override['actie'])
        result = make_plan(plan_input)
    except PlanError as e:
        raise NoPlan(str(e)) from e
    if override:
        reason = f'handmatig tot {override["tot"][11:16]} UTC ({override["bron"]})'
        result = replace(result, commands=[replace(c, reason=c.reason or reason) for c in result.commands])
    elif strategy == STRATEGY_ZERO:
        result = _zero_on_the_meter(result)
    if measured_now:  # after strategy and override: the score counts what was really commanded
        _keep_score(connect, kv_read, kv_write, now, quarter, cfg, measurement, result, plan_input)
    link = str(request.get('koppeling') or 'onbekende koppeling')[:40]
    answer = _response(now, cfg, strategy, result) | {'override': override}
    if state['sturen'] is not None:  # additive field: a script that does not know it keeps its own LIVE
        answer['sturen'] = state['sturen']
    for command in answer['opdrachten']:  # the link knows its batteries by the names it sent
        command['naam'] = sent_names.get(command['naam'], command['naam'])
    if answer['plan'] and isinstance(answer['plan'][0][-1], dict):
        answer['plan'][0][-1] = {sent_names.get(n, n): a for n, a in answer['plan'][0][-1].items()}
    packet = _storage_packet(now, quarter, request, cfg, result, link)
    if request.get('proef') is True or state['sturen'] is False:  # nothing is commanded: not "live"
        packet['status']['live'] = False
    return answer, packet


def homey_owns_learning(con: Any, kv_read: KvRead, now: int) -> bool:
    """True while the old Homey script still delivers its own score log and weekly review: the container
    then leaves those alone, so the two never write the same data."""
    delivered = _number(kv_read(con, 'homey_score_t')[0])
    return delivered is not None and now - delivered < HOMEY_OWNS_MS


def _keep_score(
    connect: Connect,
    kv_read: KvRead,
    kv_write: KvWrite,
    now: int,
    quarter: str,
    cfg: PlannerConfig,
    measurement: dict,
    result: PlanResult,
    plan_input: PlanInput,
) -> None:
    """Adds the quarter to the score log. A failure here never costs the plan."""
    try:
        with connect() as con:
            if homey_owns_learning(con, kv_read, now):
                return
            score, previous = score_log.update(
                kv_read(con, 'score')[0],
                kv_read(con, 'score_previous')[0],
                now,
                quarter,
                get_tz(cfg.timezone),
                measurement,
                result,
                plan_input.prices,
            )
            kv_write(con, 'score', score)
            kv_write(con, 'score_previous', previous)
    except Exception:  # noqa: BLE001
        log.exception('scorelog bijwerken mislukt')


def status(
    request: dict,
    connect: Connect,
    kv_read: KvRead,
    kv_write: KvWrite,
    replay_step: Callable[[dict], dict[str, Any]],
) -> dict[str, Any]:
    """The link's status call (every minute): takes over an override set in Homey, and returns new commands
    only when the strategy or override changed since the last answer. The commands are computed from the
    measurement of the last step; if that is too old, the next step brings them."""
    if request.get('v') != PROTOCOL_VERSION:
        raise BadRequest(f'versie {request.get("v")!r} wordt niet ondersteund, verwacht {PROTOCOL_VERSION}')
    sent = request.get('override')
    if sent is not None and not isinstance(sent, dict):
        raise BadRequest('override moet een object zijn')
    now = _now_ms()
    with connect() as con:
        # Homey repeats its override every minute. Only a change in what Homey sends counts, so an override
        # that was ended or replaced in the dashboard is not put back by the next repeat.
        sent = {'actie': sent.get('actie'), 'tot': sent.get('tot')} if sent else None
        if sent != kv_read(con, 'homey_override')[0]:
            kv_write(con, 'homey_override', sent)
            current = read_state(con, kv_read, now)['override']
            from_homey = _valid_override({**sent, 'bron': 'homey'}, now) if sent else None
            if from_homey:
                kv_write(con, 'override', from_homey)
                kv_write(con, 'control_pending', True)
            elif current and current['bron'] == 'homey':
                kv_write(con, 'override', None)  # withdrawn or expired in Homey
                kv_write(con, 'control_pending', True)
        pending = bool(kv_read(con, 'control_pending')[0])
        stored = kv_read(con, 'last_measurement')[0]
        steer = read_state(con, kv_read, now)['sturen']
        # live or trial follows the link within a minute, not only at the next quarter
        recorded = kv_read(con, 'status')[0]
        live = not (request.get('proef') is True or steer is False)
        if isinstance(recorded, dict) and recorded.get('live') is not live:
            kv_write(con, 'status', {**recorded, 'live': live})
    # additive, as in the step answer: only when the dashboard decided whether the link may command
    extra = {} if steer is None else {'sturen': steer}
    if not pending or not isinstance(stored, dict) or now - stored.get('t', 0) > STORED_MEASUREMENT_MAX_MS:
        return {'opdrachten': None} | extra
    answer = replay_step(
        {
            'v': PROTOCOL_VERSION,
            't': format_minute(now) + ':00Z',
            'kwartier': format_minute(now // QUARTER_MS * QUARTER_MS),
            'koppeling': request.get('koppeling'),
            'meting': stored['meting'],
            'historie': None,
            'proef': request.get('proef'),
        }
    )
    return {
        'opdrachten': answer['opdrachten'],
        'override': answer['override'],
        'strategie': answer['strategie'],
    } | extra
