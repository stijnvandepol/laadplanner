"""Safety rules of the bridge: a pure port of section "3. check and 4. execute" of homey/Accu-Uitvoerder.js.

The rules (fuse, reserve, cold, follow the house) always win over what the container asks. The JavaScript and
this module are held to the same numbers by the shared cases in tests/cases/safety/. Constants keep the names of
the script. Report texts are Dutch, as the notifications of the script are.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

MAX_FUSE_A = 25  # never more than this per phase, also with a bigger main fuse
FUSE_MARGIN = 0.9
MIN_CHARGE_W = 300
HARDWARE_MIN_PCT = 12  # the battery guards this itself; a higher minimum is a reserve kept here
COLD_STOP_C = 1  # battery temperature below which it does not charge, from the grid or from surplus
SILENT_ALARM_S = 900

FOLLOW_FACTOR = 0.9  # deliver this part of the demand, so nothing flows back to the grid
FOLLOW_MIN_W = 100  # below this (delivering or storing) the battery stands still at 0 W
FOLLOW_NEAR_RESERVE_PCT = 5  # this close above the reserve ...
FOLLOW_NEAR_RESERVE_MAX_W = 500  # ... it delivers 500 W at most
FOLLOW_ALARM_W = 400  # the house draws more than this and a battery on AUTO delivers < FOLLOW_MIN_W: notify
FULL_PCT = 100  # full: no more solar surplus can be stored

ACTIONS = ('AUTO', 'VASTHOUDEN', 'LADEN', 'ONTLADEN')


@dataclass(frozen=True)
class BatteryCfg:
    name: str
    min_pct: float
    max_w: float
    method: str = 'follow'  # 'follow' = AUTO done by the bridge in passive mode, 'native' = the battery's own AUTO
    phase: int = 0  # the phase the battery is connected to (1 to 3), 0 = unknown


@dataclass
class BatteryNow:
    soc: float | None
    w: float | None  # + = charging
    temp: float | None
    silent_s: float | None
    sum_w: float | None = None  # a guess for an unknown w: for the house sum only, never for the fuse


@dataclass(frozen=True)
class Command:
    name: str
    action: str
    kind: str  # 'power' (power_w + = charge, 0 = hold) or 'native_auto'
    power_w: int
    note: str = ''


@dataclass
class Decision:
    commands: list[Command] = field(default_factory=list)
    reports: list[str] = field(default_factory=list)  # Dutch texts, as the Homey notifications
    codes: list[str] = field(
        default_factory=list
    )  # stable code per report, same order: silent, not_charging, not_delivering, meter_missing


def _js_round(x: float, n: int = 0) -> float:
    f = 10**n
    return math.floor(x * f + 0.5) / f


def _num(x: float) -> str:
    """A number the way JavaScript prints it in a string: 30 not 30.0."""
    return str(int(x)) if float(x).is_integer() else str(x)


def _number(value) -> float:
    """JavaScript Number(): None -> 0, junk -> NaN."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):  # an integer too large for a float
        return math.nan


def decide(
    *,
    now_minute: int,
    quarter: str,
    net_w: float | None,
    phases_a: list[float | None],
    batteries: list[tuple[BatteryCfg, BatteryNow, str | None]],
    answer: dict,
    main_fuse_a: float = MAX_FUSE_A,
    hold: frozenset[str] = frozenset(),
) -> Decision:
    """Check the container's answer against the safety rules and work out the command per battery. ``main_fuse_a``: the
    main fuse of the home (a smaller one lowers the limit). ``hold``: batteries the caller will hold at 0 W whatever
    comes out of this, so the fuse is counted right."""
    commands_in = [o for o in (answer.get('opdrachten') or []) if isinstance(o, dict)]
    plan = answer.get('plan')
    plan_row = (
        next((x for x in plan if isinstance(x, (list, tuple)) and x and x[0] == quarter), None)
        if isinstance(plan, list)
        else None
    )
    # expected demand of the house this quarter (W, + = demand), as the plan has it; without a plan the meter
    if (
        plan_row is not None
        and len(plan_row) > 5
        and isinstance(plan_row[5], (int, float))
        and not isinstance(plan_row[5], bool)
    ):
        demand_w = plan_row[5]
    else:
        demand_w = net_w or 0
    max_current = max([abs(x or 0) for x in phases_a] or [0])
    # Fuse: what may still be added per phase (W). Batteries share it: every step up of one leaves less for the next,
    # also a step from delivering to less or nothing (the demand it was hiding comes back on the phase). So those are
    # claimed first, for every battery, and what is left is for charging. A battery on an unknown phase may be on any
    # of them: it gets the room of the busiest phase and claims it on all.
    phase_max_a = min(MAX_FUSE_A, main_fuse_a) * FUSE_MARGIN
    budget_w = [(phase_max_a - abs(phases_a[i] or 0 if i < len(phases_a) else 0)) * 230 for i in range(3)]

    def phases_of(cfg: BatteryCfg) -> tuple[int, ...]:
        i = cfg.phase - 1
        return (i,) if 0 <= i < len(phases_a) and phases_a[i] is not None else (0, 1, 2)

    def fuse_room(cfg: BatteryCfg, own_w: float) -> float:
        # what it charges with now is already in the measured current; its step up to 0 W was claimed before
        return math.floor((min(budget_w[i] for i in phases_of(cfg)) + max(0, own_w)) / 50) * 50

    def claim(cfg: BatteryCfg, own_w: float, new_w: float) -> None:
        for i in phases_of(cfg):
            budget_w[i] -= max(0, new_w - own_w)

    def reserve_of(cfg: BatteryCfg) -> float:
        return max(cfg.min_pct, HARDWARE_MIN_PCT)

    def requested_action(cfg: BatteryCfg) -> str:
        o = next((x for x in commands_in if x.get('naam') == cfg.name), {})
        return o.get('actie') if o.get('actie') in ACTIONS else 'AUTO'

    def blocked_by_reserve(cfg: BatteryCfg, now: BatteryNow, action: str) -> bool:
        # a battery with a reserve above the hardware minimum is not discharged below it
        return (
            cfg.min_pct > HARDWARE_MIN_PCT
            and now.soc is not None
            and now.soc <= cfg.min_pct
            and (
                action == 'ONTLADEN'
                # a battery's own zero on the meter hides what the house takes: the meter minus the batteries tells
                or (action == 'AUTO' and (demand_w > 0 or (cfg.method == 'native' and (house_w or 0) > 0)))
            )
        )

    # follow the house: what the house needs now = the meter minus what the batteries do (+ = charging)
    house_w = (
        None if net_w is None else net_w - sum((now.sum_w if now.w is None else now.w) or 0 for _, now, _ in batteries)
    )
    followers: list[tuple[BatteryCfg, BatteryNow]] = []
    if house_w is not None:
        for cfg, now, _ in batteries:
            if cfg.method != 'follow' or requested_action(cfg) != 'AUTO' or blocked_by_reserve(cfg, now, 'AUTO'):
                continue
            ok = (
                (now.soc is None or now.soc > reserve_of(cfg))
                if house_w > 0
                # a freezing battery takes no solar surplus either
                else (now.soc is None or now.soc < FULL_PCT) and not (now.temp is not None and now.temp < COLD_STOP_C)
            )
            if ok:
                followers.append((cfg, now))
    follow_w: dict[str, int] = {}  # per battery: + = deliver, - = store surplus
    for cfg, now in followers:
        w = house_w / len(followers) * (FOLLOW_FACTOR if house_w > 0 else 1)
        if w > 0 and now.soc is not None and now.soc - reserve_of(cfg) < FOLLOW_NEAR_RESERVE_PCT:
            w = min(w, FOLLOW_NEAR_RESERVE_MAX_W)
        w = max(-cfg.max_w, min(cfg.max_w, w))
        follow_w[cfg.name] = 0 if abs(w) < FOLLOW_MIN_W else int(_js_round(w))

    def delivers(cfg: BatteryCfg, now: BatteryNow) -> float:
        """What the battery will deliver this step (W); 0 for one that holds or charges."""
        action = requested_action(cfg)
        if cfg.name in hold or blocked_by_reserve(cfg, now, action):
            return 0
        if action == 'ONTLADEN':
            asked = _number(next(x for x in commands_in if x.get('naam') == cfg.name).get('vermogen_w'))
            return max(MIN_CHARGE_W, min(cfg.max_w, asked if asked > 0 else cfg.max_w))
        if action != 'AUTO':
            return 0
        # the battery's own AUTO: it goes on with what it does
        return max(0, follow_w.get(cfg.name, 0)) if cfg.method == 'follow' else max(0, -(now.w or 0))

    for cfg, now, _ in batteries:  # a power that could not be read: it may be delivering all it can
        claim(cfg, -cfg.max_w if now.w is None else min(0, now.w), -delivers(cfg, now))
    for cfg, now in followers:
        if follow_w[cfg.name] < 0 and cfg.name not in hold:  # store a surplus, as far as the fuse allows
            w = min(-follow_w[cfg.name], max(0, fuse_room(cfg, now.w or 0)))
            follow_w[cfg.name] = 0 if w < FOLLOW_MIN_W else -int(_js_round(w))
            claim(cfg, max(0, now.w or 0), -follow_w[cfg.name])

    decision = Decision()

    def report(code: str, text: str) -> None:
        decision.codes.append(code)
        decision.reports.append(text)

    for cfg, now, previous in batteries:
        o = next((x for x in commands_in if x.get('naam') == cfg.name), {'actie': 'AUTO', 'vermogen_w': 0})
        max_w = cfg.max_w
        asked = _number(o.get('vermogen_w'))
        asked = asked if asked > 0 else max_w
        action = o.get('actie') if o.get('actie') in ACTIONS else 'AUTO'
        power = min(max_w, asked)
        note = ''
        soc, temp, silent = now.soc, now.temp, now.silent_s
        own_power = now.w or 0  # + = charging

        if silent is not None and silent > SILENT_ALARM_S:
            report('silent', cfg.name + ' stuurt geen data meer, controleer wifi en de accu-app in Homey')
        elif previous == 'LADEN' and soc is not None and soc < 97 and own_power < 200:
            report('not_charging', cfg.name + ' laadt niet terwijl dat wel de opdracht was')
        elif (
            previous == 'AUTO'
            and house_w is not None
            and house_w > FOLLOW_ALARM_W
            and soc is not None
            and soc - reserve_of(cfg) > FOLLOW_NEAR_RESERVE_PCT
            and -own_power < FOLLOW_MIN_W
        ):
            report('not_delivering', cfg.name + ' levert niet aan het huis terwijl dat wel de opdracht was')
        if blocked_by_reserve(cfg, now, action):
            action = 'VASTHOUDEN'
            note = ' (reserve ' + _num(cfg.min_pct) + '%)'
        if action == 'AUTO' and cfg.method == 'follow' and house_w is None:
            action = 'VASTHOUDEN'
            note = ' (meter onbekend)'
            report('meter_missing', cfg.name + ': geen meterwaarde, accu vastgehouden op 0 W')
        if action == 'LADEN':
            power = min(power, fuse_room(cfg, own_power))
            if temp is not None and temp < COLD_STOP_C:
                action = 'VASTHOUDEN'
                note = ' (te koud: ' + _num(temp) + ' C)'
            elif power < MIN_CHARGE_W:
                action = 'VASTHOUDEN'
                note = ' (geen ruimte op de zekering, ' + _num(_js_round(max_current, 1)) + ' A)'
            elif power < max_w:
                note = ' ' + _num(power) + ' W'

        if action == 'LADEN':
            if cfg.name not in hold:
                claim(cfg, max(0, own_power), power)
            decision.commands.append(Command(cfg.name, action, 'power', int(_js_round(power)), note))
        elif action == 'ONTLADEN':
            decision.commands.append(
                Command(cfg.name, action, 'power', -int(_js_round(max(MIN_CHARGE_W, power))), note)
            )
        elif action == 'VASTHOUDEN':
            decision.commands.append(Command(cfg.name, action, 'power', 0, note))
        elif cfg.method == 'follow':  # a fixed power every step: it follows the house, so it has to be renewed
            w = follow_w.get(cfg.name, 0)
            decision.commands.append(
                Command(cfg.name, action, 'power', -w if w else 0, ' volgt het huis ' + str(w) + ' W')
            )
        elif previous != 'AUTO' or now_minute < 15:  # repeat AUTO every hour
            decision.commands.append(Command(cfg.name, action, 'native_auto', 0, note))
    return decision
