"""Household configuration. The defaults describe the reference household
(two Marstek Venus E 3.0 of 5.12 kWh, 3x25 A, Frank Energie, the Netherlands)."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime
from typing import Any

CONFIG_VERSION = 1

# The Homey script of the reference household names its batteries Venus1 and Venus2 (lower case here).
DEFAULT_BATTERY_ALIASES = {'venus1': 'accu-1', 'venus2': 'accu-2'}


@dataclass(frozen=True)
class BatteryConfig:
    name: str  # logical name, e.g. 'accu-1'
    min_pct: float  # never discharge below this (reserve)
    capacity_kwh: float = 5.12
    max_w: float = 2500  # max charge and discharge power
    controlled: bool = True  # False: does not take part in the plan
    phase: int = 0  # the phase it is connected to (1 to 3), for the fuse check of the link; 0 = unknown


@dataclass(frozen=True)
class Tunable:
    key: str  # key in the adjusted settings (the 'lp_config' of the Homey script)
    attr: str  # field of PlannerConfig
    default: float
    low: float
    high: float


# Settings the weekly review may adjust; values are always clamped to [low, high].
TUNABLES = (
    Tunable('LAAG_W', 'low_power_w', 250, 100, 500),
    Tunable('ETA_LAAG_KORTING', 'low_power_penalty', 0.05, 0, 0.10),
    Tunable('EEN_ACCU_ONDER_W', 'single_battery_below_w', 600, 0, 1500),
    Tunable('KOUD_STOP', 'cold_stop_c', 1, -5, 5),
    Tunable('MIN_MARGE', 'min_margin', 0, 0, 0.10),
    Tunable('SLIJTAGE', 'wear_cost', 0.02, 0, 0.06),
    Tunable('VERBRUIK_FACTOR', 'consumption_factor', 1, 0.6, 1.6),
    Tunable('PV_SCHAAL', 'pv_scale', 1, 0.3, 3),
    # Not in the reference script; the defaults keep its behaviour.
    Tunable('VOORSPELLING_VERTROUWEN', 'forecast_trust', 1, 0.5, 1),
    Tunable('TERUGLEVERKOSTEN', 'feed_in_cost', 0, 0, 0.30),
    Tunable('VOORZICHTIG', 'caution', 0, 0, 0.5),
    Tunable('LADEN_AFBOUWEN_VANAF', 'charge_taper_from_pct', 100, 80, 100),
)
DAY_FACTOR_LIMITS = (0.6, 1.6)


@dataclass(frozen=True)
class PlannerConfig:
    # Same order as the reference script, so ties are decided the same way.
    batteries: tuple[BatteryConfig, ...] = (BatteryConfig('accu-2', 12), BatteryConfig('accu-1', 30))
    log_batteries: tuple[str, ...] = ('accu-1', 'accu-2')  # battery per group of columns in a history row
    # other names a source may use for a battery (lower case) -> its logical name
    battery_aliases: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BATTERY_ALIASES))
    hardware_min_pct: float = 12  # a higher min_pct is a reserve, also kept in AUTO
    timezone: str = 'Europe/Amsterdam'
    latitude: float = 52.1  # rough is enough; overridden from the environment
    longitude: float = 5.2
    roof_tilt: float = 30
    roof_azimuth: float = -30  # 0 = south, -90 = east
    pv_factor_start: float = 6.75  # W solar per W/m2 irradiance until learned
    pv_kwp: float = 0  # installed solar power (kWp), 0 = unknown; when set it replaces pv_factor_start as the start
    solar_calibration: str = (
        'robust'  # 'legacy' = the reference script's average over all quarters (kept for the fixtures)
    )
    main_fuse_a: float = 25
    fuse_margin: float = 0.9
    min_charge_w: float = 300  # less room on the fuse: do not charge
    horizon_hours: int = 72
    energy_levels: int = 80  # grid of the optimisation
    soc_max_pct: float = 100
    efficiency_start: float = 0.94  # per direction, until learned
    default_consumption_w: float = 350
    vat: float = 0.21
    feed_in_markup: float = 0.0182  # EUR/kWh on top of the market price after net metering ends
    heating_advice: bool = False  # send preheat advice for a heat pump or air conditioner along (advice.py)
    price_source: str = 'frank'  # see sources.PRICE_SOURCES
    price_markup: float = 0.02  # supplier markup incl. VAT, for a source that only knows the market price
    price_energy_tax: float = 0.11  # energy tax incl. VAT, idem; fill in the rate of the year
    fixed_price: float = 0.27  # EUR/kWh all-in, for the fixed tariff
    fixed_feed_in: float = 0.05  # EUR/kWh for export after net metering ends, for the fixed tariff
    fixed_price_night: float = 0  # EUR/kWh at night for a day/night tariff, 0 = one price all day
    night_start_hour: int = 23  # local hour the night tariff starts ...
    night_end_hour: int = 7  # ... and ends; the weekend counts as night as well
    net_metering_until: str = '2027-01-01T00:00:00+01:00'
    allow_selling: bool = False
    # False: the plan never charges from the grid on purpose; it only stores solar surplus and chooses when
    # to use it (strategy 'eigen verbruik zon')
    grid_charging: bool = True
    # spread the hourly irradiance smoothly over the quarters instead of one value per hour (not in the
    # reference script, so off by default)
    solar_per_quarter: bool = False
    command_seconds: int = 960
    silence_alarm_s: int = 900
    # tunable (see TUNABLES)
    low_power_w: float = 250
    low_power_penalty: float = 0.05
    single_battery_below_w: float = 600
    cold_stop_c: float = 1
    min_margin: float = 0
    wear_cost: float = 0.02
    consumption_factor: float = 1
    pv_scale: float = 1
    # 1 = use predicted prices as they are; lower pulls them towards their mean, so the plan bets less on
    # predicted peaks and dips (prices after the published day-ahead prices are uncertain)
    forecast_trust: float = 1
    # EUR/kWh the supplier charges per exported kWh once net metering has ended (terugleverkosten)
    feed_in_cost: float = 0
    # weight of a pessimistic scenario (less solar, more consumption) in the forecast; 0 = off
    caution: float = 0
    # above this charge level the charge power drops linearly to a quarter at soc_max_pct; 100 = off
    charge_taper_from_pct: float = 100
    day_factors: dict[str, float] = field(default_factory=dict)

    @property
    def phase_max_a(self) -> float:
        return self.main_fuse_a * self.fuse_margin

    @property
    def net_metering_until_ms(self) -> int:
        return int(datetime.fromisoformat(self.net_metering_until).timestamp() * 1000)

    def day_factor(self, day: str) -> float:
        value = _number(self.day_factors.get(day))
        return min(DAY_FACTOR_LIMITS[1], max(DAY_FACTOR_LIMITS[0], value)) if value else 1

    def with_overrides(self, overrides: dict[str, Any] | None) -> PlannerConfig:
        """Applies adjusted settings within their limits; missing or invalid values keep the current value."""
        overrides = overrides or {}
        values: dict[str, Any] = {}
        for t in TUNABLES:
            value = _number(overrides.get(t.key))
            values[t.attr] = getattr(self, t.attr) if value is None else min(t.high, max(t.low, value))
        day_factors = overrides.get('dagFactor')
        values['day_factors'] = dict(day_factors) if isinstance(day_factors, dict) else dict(self.day_factors)
        return replace(self, **values)


def battery_name(config: PlannerConfig, name: Any) -> str | None:
    """The logical battery name for a name a source sends: the profile's own name, or an alias of it, in any case
    ('Venus1' from Homey finds 'venus1'). None for a battery the profile does not know."""
    if not isinstance(name, str):
        return None
    known = {b.name.lower(): b.name for b in config.batteries}
    key = name.strip().lower()
    if key in known:
        return known[key]
    target = {a.strip().lower(): t for a, t in config.battery_aliases.items()}.get(key)
    return target if target in known.values() else None


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def reference_household() -> PlannerConfig:
    return PlannerConfig()


PV_PERFORMANCE_RATIO = 0.8  # real yield per kWp relative to the label, as a starting point only


def solar_start_factor(config: PlannerConfig) -> float:
    """W solar per W/m2 irradiance before anything is learned: from the installed kWp when known (1 kWp gives
    1 W per W/m2 at best), otherwise the fixed start value. The planner keeps learning the real value."""
    return config.pv_kwp * PV_PERFORMANCE_RATIO if config.pv_kwp > 0 else config.pv_factor_start


def to_dict(config: PlannerConfig) -> dict[str, Any]:
    data = asdict(config)
    data['version'] = CONFIG_VERSION
    return data


def from_dict(data: dict[str, Any]) -> PlannerConfig:
    known = {f.name for f in fields(PlannerConfig)}
    data = {k: v for k, v in data.items() if k in known}  # a field that no longer exists is ignored
    battery_keys = {f.name for f in fields(BatteryConfig)}  # a key of a newer version is ignored too
    data['batteries'] = tuple(
        BatteryConfig(**{k: v for k, v in b.items() if k in battery_keys}) for b in data.get('batteries', [])
    )
    data['log_batteries'] = tuple(data.get('log_batteries', ('accu-1', 'accu-2')))
    return PlannerConfig(**data)
