"""Planner core: from measurements, prices, weather and history to a plan and commands.

A pure function: no network, no database, no clock. Everything comes in through PlanInput and goes out
through PlanResult. Ported from the reference script homey/referentie/Laadplanner.js; the arithmetic is kept
step by step identical, so both planners decide the same (see tests/test_planner_js.py).

Row layouts (kept from the reference script, so existing history can be reused):
  history row: [time, price, grid W, import kWh, export kWh,
                then per battery of PlannerConfig.log_batteries, in that order:
                battery %, battery W, battery charged kWh, battery discharged kWh]
  solar row:   [time, grid W, solar W, battery %]
  plan row:    [time UTC, action, battery W (+ = charging), battery % at start, buy price EUR/kWh,
                net demand W, 1 = predicted price]
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import tzinfo

from .config import BatteryConfig, PlannerConfig, solar_start_factor
from .timeutil import (
    DAY_MS,
    HOUR_MS,
    QUARTER_MS,
    format_minute,
    get_tz,
    is_weekend,
    js_round,
    local_day,
    local_hour,
    parse_minute,
    round_to,
    sun_elevation,
    to_datetime,
)

# Actions of the protocol (docs/OPDRACHT.md, paragraph 7)
AUTO = 'AUTO'  # the battery follows the house (zero on the meter); how is up to the link, see Accu-Uitvoerder.js
HOLD = 'VASTHOUDEN'  # do nothing, keep the charge
CHARGE = 'LADEN'  # charge from the grid
DISCHARGE = 'ONTLADEN'  # discharge to the grid (command)
SELL = 'VERKOPEN'  # plan action for discharging to the grid (only with allow_selling)

DARK_W_M2 = 5  # below this irradiance a solar reading counts as 0 (inverters report nonsense at night)
CALIBRATION_MIN_W_M2 = 50
CALIBRATION_MIN_POINTS = 12
CALIBRATION_MIN_DAYS = 3  # learning starts after this many days with usable hours
CALIBRATION_DAYS = 14
CALIBRATION_MIN_SUN_DEG = 5  # only hours with the sun this high above the horizon
CALIBRATION_MAX_KWP_FACTOR = 1.2  # more than this times the installed power is nonsense
VOLTAGE = 230
SOLAR_LOG_ROWS = 960  # 10 days of quarters
FULL_BELOW_W = 50  # a charge plan below this means the battery is full
EPSILON = 1e-9


# ---------------------------------------------------------------------------
# Input and output
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class QuarterPrice:
    start_ms: int
    market: float  # market price excl. VAT, EUR/kWh
    market_vat: float  # VAT over the market price
    markup: float  # supplier markup incl. VAT
    energy_tax: float  # energy tax incl. VAT
    feed_in: float | None = None  # fixed price per exported kWh after net metering; None: market price + markup

    @property
    def buy(self) -> float:
        return self.market + self.market_vat + self.markup + self.energy_tax


@dataclass(frozen=True)
class BatteryState:
    name: str
    soc: float | None  # %
    power_w: float | None = None  # grid side, + = charging
    backup_w: float | None = None  # emergency output
    temperature_c: float | None = None
    silent_s: float | None = None  # seconds since the battery last reported


@dataclass(frozen=True)
class PlanInput:
    now_ms: int
    config: PlannerConfig
    prices: Sequence[QuarterPrice]  # known prices, ascending
    price_forecast: Sequence[tuple[int, float]] | None  # (start ms, market price) after the known prices
    irradiance: dict[int, float]  # start of hour (ms) -> W/m2 on the roof plane
    history: Sequence[Sequence]  # history rows, finished quarters
    solar_log: Sequence[Sequence]  # solar rows
    batteries: Sequence[BatteryState]
    grid_w: float | None  # meter now, + = import
    phase_currents_a: Sequence[float | None]
    solar_w: float  # measured solar power now
    previous_actions: dict[str, str] = field(default_factory=dict)
    forced_action: str | None = None  # manual override: this action now, whatever the plan says


@dataclass(frozen=True)
class Command:
    battery: str
    action: str  # AUTO, VASTHOUDEN, LADEN, ONTLADEN
    power_w: float
    reason: str = ''


@dataclass(frozen=True)
class PlanResult:
    rows: list[list]
    action: str
    commands: list[Command]
    warnings: list[str]
    soc: float
    pv_factor: float
    calibration_points: int
    efficiency: float
    efficiency_source: str
    known_quarters: int
    costs: dict[str, float]  # without battery, always AUTO, this plan (EUR)
    consumption_w: list[int]  # per plan row
    solar_forecast_w: list[int]  # per plan row
    profile: dict[str, list[float]]  # learned consumption per local hour (kW): workday, weekend
    solar_now_w: float
    solar_log: list[list]  # solar rows including this quarter
    actions: dict[str, str]  # action per battery after this plan
    # per plan row: (consumption kWh, solar kWh, buy price, sell price), for the score log
    forecast: list[tuple[float, float, float, float]] = field(default_factory=list)


class PlanError(Exception):
    """No plan possible; the caller falls back to AUTO."""


@dataclass(slots=True)
class _Slot:
    start_ms: int
    buy: float
    sell: float
    predicted: bool
    consumption: float = 0.0  # kWh in this quarter
    solar: float = 0.0  # kWh
    net: float = 0.0  # consumption - solar, kWh; negative = surplus


@dataclass(frozen=True)
class _Member:
    """A battery that takes part in the plan: its configuration, its state and its known charge level."""

    battery: BatteryConfig
    state: BatteryState
    soc: float

    @property
    def grid_power_w(self) -> float:
        return self.state.power_w or 0  # + = charging


@dataclass(frozen=True)
class _Fleet:
    """The batteries that take part."""

    members: tuple[_Member, ...]

    @property
    def capacity_kwh(self) -> float:
        return sum(m.battery.capacity_kwh for m in self.members)

    @property
    def energy_min(self) -> float:
        return sum(m.battery.capacity_kwh * m.battery.min_pct / 100 for m in self.members)

    @property
    def max_kwh_per_quarter(self) -> float:
        return sum(m.battery.max_w for m in self.members) / 1000 * 0.25

    @property
    def energy_now(self) -> float:
        return sum(m.battery.capacity_kwh * max(m.battery.min_pct, m.soc) / 100 for m in self.members)

    @property
    def average_soc(self) -> float:
        return round_to(sum(m.soc for m in self.members) / len(self.members), 0)


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------
def make_plan(inp: PlanInput) -> PlanResult:
    """Makes the plan for the coming hours and the commands for the running quarter.
    Raises PlanError when there are too few prices or no battery level."""
    cfg = inp.config
    tz = get_tz(cfg.timezone)
    quarter_start = inp.now_ms // QUARTER_MS * QUARTER_MS

    slots, known = build_slots(inp, quarter_start)
    fleet = _fleet(inp)
    soc = fleet.average_soc
    solar_log = _append_solar_log(inp.solar_log, quarter_start, inp.grid_w, inp.solar_w or 0, soc)

    irradiance = _Irradiance(inp.irradiance, cfg.solar_per_quarter)
    if cfg.solar_calibration == 'legacy':
        pv_factor, calibration_points = calibrate_solar(solar_log, irradiance, solar_start_factor(cfg))
    else:
        pv_factor, calibration_points = calibrate_solar_robust(solar_log, irradiance, cfg)
    solar_now = 0 if (irradiance.available and irradiance.at(inp.now_ms) < DARK_W_M2) else (inp.solar_w or 0)

    efficiency, efficiency_source = learn_efficiency(inp.history, cfg)
    profile = ConsumptionProfile.learn(
        inp.history, irradiance, pv_factor, tz, cfg.default_consumption_w, len(cfg.log_batteries)
    )
    _fill_demand(slots, cfg, tz, profile, irradiance, pv_factor)
    if inp.grid_w is not None:
        # the running quarter: measured solar weighs more than the forecast
        first = slots[0]
        first.solar = max(first.solar, solar_now / 1000 * 0.25)
        first.net = first.consumption - first.solar

    optimizer = _Optimizer(slots, fleet, cfg, efficiency)
    rows, costs = optimizer.plan(fleet.energy_now)
    if inp.forced_action:
        rows[0][1] = inp.forced_action  # safety rules below still apply per battery
    action = rows[0][1]
    commands, actions, warnings = decide_commands(action, slots[0].net, fleet, inp, cfg)

    return PlanResult(
        rows=rows,
        action=action,
        commands=commands,
        warnings=warnings,
        soc=soc,
        pv_factor=pv_factor,
        calibration_points=calibration_points,
        efficiency=efficiency,
        efficiency_source=efficiency_source,
        known_quarters=known,
        costs=costs,
        consumption_w=[js_round(s.consumption * 4000) for s in slots],
        solar_forecast_w=[js_round(s.solar * 4000) for s in slots],
        profile={
            'workday': [profile.kw(h, False) for h in range(24)],
            'weekend': [profile.kw(h, True) for h in range(24)],
        },
        solar_now_w=solar_now,
        solar_log=solar_log,
        actions=actions,
        forecast=[(s.consumption, s.solar, s.buy, s.sell) for s in slots],
    )


# ---------------------------------------------------------------------------
# 1. Prices
# ---------------------------------------------------------------------------
def build_slots(inp: PlanInput, quarter_start: int) -> tuple[list[_Slot], int]:
    """Consecutive quarters from now: known prices, then predicted prices up to the horizon.
    Only the running quarter is controlled, and that always has a known price."""
    cfg = inp.config
    net_metering_until = cfg.net_metering_until_ms

    def sell_price(start: int, buy: float, market: float) -> float:
        # while net metering applies, export is worth the buy price; after that the market price plus the
        # supplier's markup, minus what the supplier charges per exported kWh (terugleverkosten)
        return buy if start < net_metering_until else market + cfg.feed_in_markup - cfg.feed_in_cost

    known_prices = {p.start_ms: p for p in inp.prices}
    slots: list[_Slot] = []
    t = quarter_start
    while t in known_prices:
        p = known_prices[t]
        if p.feed_in is not None and t >= net_metering_until:
            sell = p.feed_in - cfg.feed_in_cost
        else:
            sell = sell_price(t, p.buy, p.market)
        slots.append(_Slot(t, p.buy, sell, predicted=False))
        t += QUARTER_MS
    known = len(slots)
    if known < 4:
        raise PlanError('geen prijzen beschikbaar')

    if inp.price_forecast and inp.prices:
        last = inp.prices[-1]
        surcharge = last.markup + last.energy_tax
        market = _trusted_forecast(dict(inp.price_forecast), cfg.forecast_trust)
        end = quarter_start + cfg.horizon_hours * HOUR_MS
        t = slots[-1].start_ms + QUARTER_MS
        while t < end and market.get(t) is not None:
            buy = market[t] * (1 + cfg.vat) + surcharge
            slots.append(_Slot(t, buy, sell_price(t, buy, market[t]), predicted=True))
            t += QUARTER_MS
    return slots, known


def _trusted_forecast(market: dict[int, float], trust: float) -> dict[int, float]:
    """Pulls predicted market prices towards their mean: trust 1 keeps them, 0.5 halves every deviation."""
    if trust >= 1 or not market:
        return market
    mean = sum(market.values()) / len(market)
    return {t: mean + trust * (price - mean) for t, price in market.items()}


# ---------------------------------------------------------------------------
# 2. Batteries
# ---------------------------------------------------------------------------
def _fleet(inp: PlanInput) -> _Fleet:
    states = {b.name: b for b in inp.batteries}
    members = tuple(
        _Member(b, state, state.soc)
        for b in inp.config.batteries
        if b.controlled and (state := states.get(b.name)) is not None and state.soc is not None
    )
    if not members:
        raise PlanError('accuniveau onbekend, geen verbinding met de accu')
    return _Fleet(members)


def _append_solar_log(
    log: Sequence[Sequence], quarter_start: int, grid_w: float | None, solar_w: float, soc: float
) -> list[list]:
    rows = [list(r) for r in log]
    now = format_minute(quarter_start)
    if rows and rows[-1][0] == now:
        rows.pop()
    rows.append([now, grid_w, solar_w, soc])
    return rows[-SOLAR_LOG_ROWS:]


# ---------------------------------------------------------------------------
# 3. Solar
# ---------------------------------------------------------------------------
class _Irradiance:
    """Hourly irradiance. By default the value of an hour applies to all its quarters; with interpolate
    a quarter gets a value on the line between the middle of its hour and the middle of the nearest other hour,
    which follows sunrise and sunset better."""

    def __init__(self, by_hour: dict[int, float], interpolate: bool = False):
        self._by_hour = by_hour or {}
        self._interpolate = interpolate

    @property
    def available(self) -> bool:
        return bool(self._by_hour)

    def at(self, ms: int) -> float:
        hour = ms // HOUR_MS * HOUR_MS
        value = self._by_hour.get(hour)
        if value is None:
            return 0
        if not self._interpolate:
            return value
        quarter_middle = ms // QUARTER_MS * QUARTER_MS + QUARTER_MS // 2
        offset = (quarter_middle - hour) / HOUR_MS - 0.5  # from the middle of the hour, -0.5 to 0.5
        neighbour = self._by_hour.get(hour + HOUR_MS if offset > 0 else hour - HOUR_MS)
        return value if neighbour is None else value + abs(offset) * (neighbour - value)


def calibrate_solar(solar_log: Sequence[Sequence], irradiance: _Irradiance, start: float) -> tuple[float, int]:
    """W solar per W/m2: measured solar against forecast irradiance in daylight."""
    total_pv = total_irradiance = 0.0
    points = 0
    for row in solar_log:
        g = irradiance.at(parse_minute(row[0]))
        if g > CALIBRATION_MIN_W_M2 and row[2] is not None:
            total_pv += row[2]
            total_irradiance += g
            points += 1
    if points >= CALIBRATION_MIN_POINTS and total_irradiance > 0:
        return min(12, max(2, total_pv / total_irradiance)), points
    return start, points


def _weighted_median(pairs: list[tuple[float, float]]) -> float:
    """Median of (value, weight) pairs: the value where half of the total weight lies on either side."""
    ordered = sorted(pairs)
    half = sum(w for _, w in ordered) / 2
    running = 0.0
    for value, weight in ordered:
        running += weight
        if running >= half:
            return value
    return ordered[-1][0]


def calibrate_solar_robust(
    solar_log: Sequence[Sequence], irradiance: _Irradiance, cfg: PlannerConfig
) -> tuple[float, int]:
    """W solar per W/m2, learned from the last 14 days per hour: measured against forecast irradiance, only hours
    with the sun above CALIBRATION_MIN_SUN_DEG, nonsense dropped (more than 1.2 x the installed power, when known),
    and the median of measured/forecast weighted by yield instead of an average, so one odd hour or a cloudy
    day with a wrong forecast does not move it. Nothing is learned before 3 days of usable hours."""
    start = solar_start_factor(cfg)
    if not solar_log:
        return start, 0
    newest = parse_minute(solar_log[-1][0])
    oldest = newest - CALIBRATION_DAYS * DAY_MS
    limit_w = cfg.pv_kwp * 1000 * CALIBRATION_MAX_KWP_FACTOR if cfg.pv_kwp > 0 else None
    hours: dict[int, list[float]] = {}  # hour -> [sum of solar W, quarters]
    for row in solar_log:
        ms = parse_minute(row[0])
        pv = row[2]
        if ms < oldest or pv is None or pv < 0:
            continue
        if sun_elevation(ms, cfg.latitude, cfg.longitude) <= CALIBRATION_MIN_SUN_DEG:
            continue
        if limit_w is not None and pv > limit_w:
            continue
        slot = hours.setdefault(ms // HOUR_MS * HOUR_MS, [0.0, 0])
        slot[0] += pv
        slot[1] += 1
    tz = get_tz(cfg.timezone)
    ratios: list[tuple[float, float]] = []
    days: set[str] = set()
    for hour, (total, quarters) in hours.items():
        if quarters < 4:
            continue  # a partly measured hour says little
        measured = total / quarters
        forecast = irradiance.at(hour + HOUR_MS // 2)
        if forecast > CALIBRATION_MIN_W_M2 and measured > 0:
            ratios.append((measured / forecast, measured))
            days.add(to_datetime(hour).astimezone(tz).strftime('%Y-%m-%d'))
    if len(days) >= CALIBRATION_MIN_DAYS and len(ratios) >= CALIBRATION_MIN_POINTS:
        return min(12, max(2, _weighted_median(ratios))), len(ratios)
    return start, len(ratios)


# ---------------------------------------------------------------------------
# 4. Learning: efficiency and consumption
# ---------------------------------------------------------------------------
def _column_groups(batteries: int) -> list[tuple[int, int, int]]:
    """(soc %, charged kWh, discharged kWh) columns per battery in a history row; 4 columns each, from column 5."""
    return [(5 + 4 * i, 7 + 4 * i, 8 + 4 * i) for i in range(batteries)]


def learn_efficiency(history: Sequence[Sequence], cfg: PlannerConfig) -> tuple[float, str]:
    """Efficiency per direction from the counters: charged x eta = discharged / eta + change in content."""
    capacity = {b.name: b.capacity_kwh for b in cfg.batteries}
    charged = discharged = delta = 0.0
    for name, (c_soc, c_in, c_out) in zip(cfg.log_batteries, _column_groups(len(cfg.log_batteries)), strict=True):
        if name not in capacity:
            continue  # a column without a battery in this household (it may still hold old data)
        rows = [r for r in history if r[c_soc] is not None and r[c_in] is not None and r[c_out] is not None]
        if len(rows) < 2:
            continue
        first, last = rows[0], rows[-1]
        if last[c_in] < first[c_in] or last[c_out] < first[c_out]:
            continue  # counter was reset
        charged += last[c_in] - first[c_in]
        discharged += last[c_out] - first[c_out]
        delta += (last[c_soc] - first[c_soc]) / 100 * capacity[name]
    if charged > 15 and discharged > 5:
        eta = (delta + math.sqrt(delta * delta + 4 * charged * discharged)) / (2 * charged)
        return min(0.97, max(0.86, eta)), f'geleerd uit {round_to(charged, 0):g} kWh geladen'
    return cfg.efficiency_start, 'startwaarde'


class ConsumptionProfile:
    """Average consumption per local hour (kW), for workdays and weekends separately."""

    def __init__(self, default_w: float):
        self._default_kw = default_w / 1000
        self._all = [[0.0, 0] for _ in range(24)]
        self._by_type = {False: [[0.0, 0] for _ in range(24)], True: [[0.0, 0] for _ in range(24)]}

    @classmethod
    def learn(
        cls,
        history: Sequence[Sequence],
        irradiance: _Irradiance,
        pv_factor: float,
        tz: tzinfo,
        default_w: float,
        batteries: int = 2,
    ) -> ConsumptionProfile:
        """Gross consumption = from the grid + out of the batteries + estimated solar."""
        profile = cls(default_w)
        groups = _column_groups(batteries)
        for a, b in zip(history, history[1:], strict=False):
            ta, tb = parse_minute(a[0]), parse_minute(b[0])
            hours = (tb - ta) / HOUR_MS
            if hours < 0.15 or hours > 0.4:
                continue
            counters = [3, 4] + [k for _, c_in, c_out in groups for k in (c_in, c_out)]
            if any(a[k] is None or b[k] is None for k in counters):
                continue
            grid = (b[3] - a[3]) - (b[4] - a[4])
            from_batteries = sum((b[c_out] - a[c_out]) - (b[c_in] - a[c_in]) for _, c_in, c_out in groups)
            gross = grid + from_batteries + irradiance.at(ta) * pv_factor / 1000 * hours
            if gross < -0.5 or gross > 5:
                continue  # measurement error
            profile._add(local_hour(ta, tz), is_weekend(ta, tz), max(0, gross) / hours)
        return profile

    def _add(self, hour: int, weekend: bool, kw: float) -> None:
        for bucket in (self._all[hour], self._by_type[weekend][hour]):
            bucket[0] += kw
            bucket[1] += 1

    def kw(self, hour: int, weekend: bool) -> float:
        """Too few measurements for this type of day: all days together, else the default."""
        total, count = self._by_type[weekend][hour]
        if count >= 4:
            return total / count
        total, count = self._all[hour]
        if count >= 3:
            return total / count
        return self._default_kw


def _fill_demand(
    slots: list[_Slot],
    cfg: PlannerConfig,
    tz: tzinfo,
    profile: ConsumptionProfile,
    irradiance: _Irradiance,
    pv_factor: float,
) -> None:
    for s in slots:
        kw = profile.kw(local_hour(s.start_ms, tz), is_weekend(s.start_ms, tz))
        s.consumption = kw * 0.25 * cfg.consumption_factor * cfg.day_factor(local_day(s.start_ms, tz))
        s.solar = irradiance.at(s.start_ms) * pv_factor / 1000 * 0.25 * cfg.pv_scale
        s.net = s.consumption - s.solar
    _apply_caution(slots[1:], cfg.caution)


# pessimistic scenario, after Predbat's PV10 and load scaling: noticeably less sun, a little more consumption
PESSIMISTIC_SOLAR = 0.7
PESSIMISTIC_CONSUMPTION = 1.1


def _apply_caution(slots: list[_Slot], weight: float) -> None:
    """Blends the forecast with a pessimistic scenario (weight 0 = off), so the plan keeps some energy for
    an evening with less sun or more consumption than expected. The running quarter is measured, not changed."""
    if weight <= 0:
        return
    solar = 1 - weight * (1 - PESSIMISTIC_SOLAR)
    consumption = 1 + weight * (PESSIMISTIC_CONSUMPTION - 1)
    for s in slots:
        s.consumption *= consumption
        s.solar *= solar
        s.net = s.consumption - s.solar


# ---------------------------------------------------------------------------
# 5. Optimisation: dynamic programming over energy levels
# ---------------------------------------------------------------------------
TAPER_MIN_SHARE = 0.25


class _Optimizer:
    def __init__(self, slots: list[_Slot], fleet: _Fleet, cfg: PlannerConfig, efficiency: float):
        self.slots = slots
        self.cfg = cfg
        self.eta_charge = self.eta_discharge = efficiency
        self.e_min = fleet.energy_min
        self.e_max = fleet.capacity_kwh * cfg.soc_max_pct / 100
        self.capacity = fleet.capacity_kwh
        self.levels = cfg.energy_levels
        self.level_step = (self.e_max - self.e_min) / self.levels
        self.max_kwh = fleet.max_kwh_per_quarter
        self.taper_from = fleet.capacity_kwh * min(cfg.charge_taper_from_pct, cfg.soc_max_pct) / 100
        self.n_batteries = len(fleet.members)
        charge = [CHARGE] if cfg.grid_charging else []  # strategy 'own solar': never charge on purpose
        self.actions = [AUTO, HOLD, *charge] + ([SELL] if cfg.allow_selling else [])
        # what is left at the end is worth the lowest buy price, so it does not charge on a gamble
        self.end_price = min(s.buy for s in slots)

    @staticmethod
    def cost(slot: _Slot, grid: float) -> float:
        return grid * slot.buy if grid >= 0 else grid * slot.sell

    def max_charge_kwh(self, e: float) -> float:
        """Batteries charge slower when nearly full: from charge_taper_from_pct the power drops linearly
        to a quarter of the maximum at soc_max_pct."""
        if e <= self.taper_from or self.taper_from >= self.e_max:
            return self.max_kwh
        left = (self.e_max - e) / (self.e_max - self.taper_from)
        return self.max_kwh * max(TAPER_MIN_SHARE, TAPER_MIN_SHARE + (1 - TAPER_MIN_SHARE) * left)

    def step(self, s: _Slot, e: float, action: str) -> tuple[float, float, float, float]:
        """One quarter: (new energy, cost, battery W (+ = charging), penalty).
        The penalty (margin on charging from the grid) counts in the choice, not in the shown costs."""
        grid, e2, discharged, power, penalty = s.net, e, 0.0, 0.0, 0.0
        if action == AUTO:
            # with a small demand one battery regulates; below low_power_w per battery efficiency drops
            demand_w = abs(s.net) * 4000
            per_battery = demand_w / (1 if demand_w < self.cfg.single_battery_below_w else self.n_batteries)
            penalty_eta = self.cfg.low_power_penalty if per_battery < self.cfg.low_power_w else 0
            eta_out, eta_in = self.eta_discharge - penalty_eta, self.eta_charge - penalty_eta
            if s.net > 0:
                discharged = min(s.net, self.max_kwh, (e - self.e_min) * eta_out)
                e2 = e - discharged / eta_out
                grid = s.net - discharged
                power = -discharged * 4000
            else:
                charged = min(-s.net, self.max_charge_kwh(e), (self.e_max - e) / eta_in)
                e2 = e + charged * eta_in
                grid = s.net + charged
                power = charged * 4000
        elif action == CHARGE:
            charged = min(self.max_charge_kwh(e), (self.e_max - e) / self.eta_charge)
            e2 = e + charged * self.eta_charge
            grid = s.net + charged
            power = charged * 4000
            penalty = self.cfg.min_margin * max(0, min(charged, grid))  # only the part that comes from the grid
        elif action == SELL:
            discharged = min(self.max_kwh, (e - self.e_min) * self.eta_discharge)
            e2 = e - discharged / self.eta_discharge
            grid = s.net - discharged
            power = -discharged * 4000
        e2 = min(self.e_max, max(self.e_min, e2))
        return e2, self.cost(s, grid) + self.cfg.wear_cost * discharged + penalty, power, penalty

    def residual_value(self, e: float) -> float:
        return (e - self.e_min) * self.eta_discharge * self.end_price

    def _interpolate(self, table: list[float], e: float) -> float:
        x = (e - self.e_min) / self.level_step
        i = min(self.levels - 1, max(0, math.floor(x)))
        f = x - i
        return table[i] * (1 - f) + table[i + 1] * f

    def _best(self, s: _Slot, e: float, future: list[float]) -> tuple[float, str, tuple]:
        best, choice, outcome = math.inf, AUTO, (e, 0.0, 0.0, 0.0)
        for action in self.actions:
            st = self.step(s, e, action)
            total = st[1] + self._interpolate(future, st[0])
            if total < best - EPSILON:
                best, choice, outcome = total, action, st
        return best, choice, outcome

    def _cost_tables(self) -> list[list[float]]:
        """Backwards: tables[t][level] = lowest cost from quarter t at that energy level."""
        n = len(self.slots)
        tables: list[list[float]] = [[] for _ in range(n + 1)]
        tables[n] = [-self.residual_value(self.e_min + level * self.level_step) for level in range(self.levels + 1)]
        for t in range(n - 1, -1, -1):
            tables[t] = [
                self._best(self.slots[t], self.e_min + level * self.level_step, tables[t + 1])[0]
                for level in range(self.levels + 1)
            ]
        return tables

    def plan(self, energy_now: float) -> tuple[list[list], dict[str, float]]:
        """Forwards from the current energy: the best action per quarter, and the expected costs."""
        tables = self._cost_tables()
        e = e_auto = min(self.e_max, max(self.e_min, energy_now))
        rows: list[list] = []
        cost_plan = cost_without = cost_auto = 0.0
        for t, s in enumerate(self.slots):
            _, action, outcome = self._best(s, e, tables[t + 1])
            if action == CHARGE and outcome[2] < FULL_BELOW_W:
                action = HOLD
            rows.append(
                [
                    format_minute(s.start_ms),
                    action,
                    js_round(outcome[2]),
                    round_to(e / self.capacity * 100, 0),
                    round_to(s.buy, 4),
                    js_round(s.net * 4000),
                    1 if s.predicted else 0,
                ]
            )
            cost_plan += outcome[1] - outcome[3]
            e = outcome[0]
            # for comparison: without batteries, and with the batteries always on AUTO
            cost_without += self.cost(s, s.net)
            auto = self.step(s, e_auto, AUTO)
            cost_auto += auto[1]
            e_auto = auto[0]
        cost_plan -= self.residual_value(e)
        cost_auto -= self.residual_value(e_auto)
        return rows, {
            'without': round_to(cost_without, 2),
            'auto': round_to(cost_auto, 2),
            'plan': round_to(cost_plan, 2),
        }


# ---------------------------------------------------------------------------
# 6. Commands for the running quarter, with the safety rules
# ---------------------------------------------------------------------------
def decide_commands(
    plan_action: str, first_net: float, fleet: _Fleet, inp: PlanInput, cfg: PlannerConfig
) -> tuple[list[Command], dict[str, str], list[str]]:
    previous = dict(inp.previous_actions or {})
    warnings = _check_batteries(fleet, previous, cfg)

    demand_now = _house_demand_w(first_net, inp, fleet)
    solo = _solo_battery(plan_action, demand_now, fleet, cfg)

    commands: list[Command] = []
    for member in fleet.members:
        battery, state = member.battery, member.state
        action, power, note = plan_action, battery.max_w, ''
        keeps_reserve = battery.min_pct > cfg.hardware_min_pct and member.soc <= battery.min_pct
        if keeps_reserve and (action == SELL or (action == AUTO and first_net > 0)):
            action = HOLD
        if action == AUTO and solo is not None and solo is not battery:
            action, note = HOLD, 'andere accu regelt'
        if action == CHARGE:
            max_current = _phase_current(battery, inp.phase_currents_a)
            room_w = math.floor(((cfg.phase_max_a - max_current) * VOLTAGE + max(0, member.grid_power_w)) / 50) * 50
            power = min(battery.max_w, room_w)
            if state.temperature_c is not None and state.temperature_c < cfg.cold_stop_c:
                action, note = HOLD, f'te koud om te laden: {state.temperature_c:g} C'
            elif power < cfg.min_charge_w:
                action, note = HOLD, f'geen ruimte op de zekering, {round_to(max_current, 1):g} A'
            elif power < battery.max_w:
                note = f'{power:g} W (zekering, {round_to(max_current, 1):g} A)'
        commands.append(_command(battery, action, power, note))
        previous[battery.name] = action

    warnings += _check_uncontrolled(plan_action, inp, cfg)
    return commands, previous, warnings


def _phase_current(battery: BatteryConfig, currents: Sequence[float | None]) -> float:
    """The current on the battery's own phase, or on the busiest one when its phase is unknown."""
    if 1 <= battery.phase <= len(currents) and currents[battery.phase - 1] is not None:
        return abs(currents[battery.phase - 1])
    return max([abs(a or 0) for a in currents] or [0])


def _house_demand_w(first_net: float, inp: PlanInput, fleet: _Fleet) -> float:
    """What the house asks now without the batteries (W, + = demand, - = surplus)."""
    if inp.grid_w is None:
        return first_net * 4000
    return inp.grid_w - sum(m.grid_power_w for m in fleet.members)


def _solo_battery(plan_action: str, demand_w: float, fleet: _Fleet, cfg: PlannerConfig) -> BatteryConfig | None:
    """With a small demand or surplus one battery regulates (better efficiency, no counteracting):
    on demand the one with most charge above its minimum, on surplus the emptiest."""
    if plan_action != AUTO or len(fleet.members) < 2 or abs(demand_w) >= cfg.single_battery_below_w:
        return None
    if demand_w > 0:
        candidates = [m for m in fleet.members if m.soc > m.battery.min_pct + 1]

        def better(new: _Member, best: _Member) -> bool:
            return new.soc - new.battery.min_pct > best.soc - best.battery.min_pct
    else:
        candidates = [m for m in fleet.members if m.soc < cfg.soc_max_pct]

        def better(new: _Member, best: _Member) -> bool:
            return new.soc < best.soc

    if not candidates:
        return None
    chosen = candidates[0]  # on a tie the first one wins, as in the reference script
    for candidate in candidates[1:]:
        if better(candidate, chosen):
            chosen = candidate
    return chosen.battery


def _command(battery: BatteryConfig, action: str, power: float, note: str) -> Command:
    if action == CHARGE:
        return Command(battery.name, CHARGE, power, note)
    if action == SELL:
        return Command(battery.name, DISCHARGE, battery.max_w, note)
    return Command(battery.name, action, 0, note)


def _check_batteries(fleet: _Fleet, previous: dict[str, str], cfg: PlannerConfig) -> list[str]:
    """Does the battery still report, and did it follow the previous command?"""
    warnings = []
    for m in fleet.members:
        name = m.battery.name
        if m.state.silent_s is not None and m.state.silent_s > cfg.silence_alarm_s:
            warnings.append(f'{name} stuurt geen data meer, controleer de verbinding met de accu')
        elif previous.get(name) == CHARGE and m.soc < 97 and m.grid_power_w < 200:
            warnings.append(f'{name} laadt niet terwijl dat wel de opdracht was')
    return warnings


def _check_uncontrolled(plan_action: str, inp: PlanInput, cfg: PlannerConfig) -> list[str]:
    """A battery that does not take part must not discharge while the others charge from the grid."""
    states = {b.name: b for b in inp.batteries}
    warnings = []
    for battery in cfg.batteries:
        state = states.get(battery.name)
        if (
            not battery.controlled
            and state
            and plan_action == CHARGE
            and state.power_w is not None
            and state.power_w < -200
        ):
            warnings.append(
                f'LET OP: {battery.name} ontlaadt {js_round(-state.power_w)} W terwijl de andere accu laadt'
            )
    return warnings
