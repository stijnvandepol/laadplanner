"""Weekly review (port of Laadplanner-Week.js).

  1. Look back : per day the forecast next to what happened (from the score log).
  2. Forecast  : consumption, solar, price and costs per day for the next 7 days, from weather and history.
  3. Adjust    : tunes planner settings, always within fixed limits and with a maximum step per week.
  4. Report    : stored as 'week' and 'week_log' for the dashboard.

With CLAUDE_API_KEY set, Claude judges the figures and proposes the forecast and the settings; every value
is checked before it is used, and the user chooses what is sent (sharing.py). Without a key, or when Claude
cannot be reached, the own calculation is used.
The planner always keeps working; the review can only steer it within the limits.
"""

from __future__ import annotations

import json
import logging
import math
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, tzinfo
from typing import Any, NamedTuple

from . import sharing
from .config import DAY_FACTOR_LIMITS, TUNABLES, PlannerConfig
from .timeutil import get_tz, local_day, round_to, to_datetime

log = logging.getLogger('laadplanner.week')

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
API_URL = 'https://api.anthropic.com/v1/messages'
DEFAULT_MODEL = 'claude-sonnet-5-5'
API_TIMEOUT_S = 180
MAX_TOKENS = 16_000  # thinking counts towards it; the answer itself is small
HEATING_LIMIT_C = 16  # below it consumption rises with the cold
MAX_STEP = 0.25  # a setting may move at most this share of its range per week
FULL_DAY_QUARTERS = 90
MIN_MODEL_DAYS = 5
LOG_WEEKS = 26
RUN_HOUR, RUN_MINUTE = 5, 30  # Monday, local time
RETRY_MS = 6 * HOUR_MS
WEEKDAYS = ('ma', 'di', 'wo', 'do', 'vr', 'za', 'zo')
FALLBACK_MARKUP = 0.129  # EUR/kWh markup and energy tax when today's prices are unknown

# The settings Claude may adjust, with the explanation it gets. Limits and defaults come from TUNABLES.
ADJUSTABLE = {
    'MIN_MARGE': 'EUR/kWh extra drempel voor laden van het net, bovenop verlies en slijtage; alleen verhogen '
    'als het scorelog laat zien dat netladen geld kost',
    'SLIJTAGE': 'EUR per ontladen kWh, rem op handelen bij kleine prijsverschillen',
    'LAAG_W': 'W per accu waaronder het rendement duidelijk slechter is',
    'ETA_LAAG_KORTING': 'rendementsverlies per richting onder LAAG_W',
    'EEN_ACCU_ONDER_W': 'W: bij kleinere vraag regelt 1 accu en houdt de andere vast',
    'VERBRUIK_FACTOR': 'schaal op de verbruiksvoorspelling (1 = ongewijzigd)',
    'PV_SCHAAL': 'schaal op de zonvoorspelling (1 = ongewijzigd)',
    'KOUD_STOP': 'graden C accutemperatuur waaronder niet van het net geladen wordt',
}
LIMITS = {name: next(t for t in TUNABLES if t.key == name) for name in ADJUSTABLE}  # in the order shown


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _clamp(x: float, low: float, high: float) -> float:
    return min(high, max(low, x))


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _weekday(day: str) -> str:
    return WEEKDAYS[datetime.fromisoformat(day).weekday()]


def _is_weekend(day: str) -> bool:
    return datetime.fromisoformat(day).weekday() >= 5


def _cold(temp: float) -> float:
    return max(0.0, HEATING_LIMIT_C - temp)


# ---------------------------------------------------------------------------
# When to run
# ---------------------------------------------------------------------------
def due(now_ms: int, last_run_ms: int | None, last_attempt_ms: int | None, tz: tzinfo) -> bool:
    """Monday from 05:30 local time; also when there is no review yet or the last one is over 7.5 days old
    (catching up after an outage). At most one attempt per 6 hours."""
    if last_attempt_ms and now_ms - last_attempt_ms < RETRY_MS:
        return False
    if not last_run_ms or now_ms - last_run_ms > 7.5 * DAY_MS:
        return True
    local = to_datetime(now_ms).astimezone(tz)
    after_start = (local.hour, local.minute) >= (RUN_HOUR, RUN_MINUTE)
    return local.weekday() == 0 and after_start and now_ms - last_run_ms > DAY_MS


# ---------------------------------------------------------------------------
# 1. Look back
# ---------------------------------------------------------------------------
def _history(score: dict[str, dict], weather: dict[str, dict], today: str) -> list[dict[str, Any]]:
    """The last 14 days before today: forecast and reality side by side."""
    rows = []
    for day in [d for d in sorted(score) if d < today][-14:]:
        d = score[day]
        consumption = d['afn'] - d['ter'] - d['acc'] + d['pv']  # what the house really used
        # the price that was predicted for this day on an earlier day
        earlier = sorted(
            k
            for k in score
            if k < day and len((score[k].get('vsp') or {}).get(day) or []) > 3 and score[k]['vsp'][day][3] == 1
        )
        w = weather.get(day) or {}
        rows.append(
            {
                'dag': day,
                'weekdag': _weekday(day),
                'volledig': d['n'] >= FULL_DAY_QUARTERS,
                'kwartieren': d['n'],
                'temp': w.get('temp'),
                'straling': w.get('straling'),
                'verbruikVoorspeld': d.get('vV'),
                'verbruik': round_to(consumption, 1),
                'opwekVoorspeld': d.get('vPv'),
                'opwek': round_to(d['pv'], 1),
                'prijs': d.get('p'),
                'prijsVoorspeld': score[earlier[-1]]['vsp'][day][0] if earlier else None,
                'kosten': round_to(d['k'], 2),
                'kostenZonderAccu': round_to(d['kZ'], 2),
                'besparing': round_to(d['kZ'] - d['k'], 2),
                'acties': d.get('act'),
            }
        )
    return rows


def _deviation_pct(full: list[dict], field: str, predicted: str) -> float | None:
    """Average relative error of the forecast; + = predicted too high."""
    pairs = [h for h in full if h[predicted] is not None and h[field] is not None and h[field] > 0.5]
    mean = _mean([(h[predicted] - h[field]) / h[field] for h in pairs])
    return round_to(mean * 100, 0) if mean is not None else None


def _look_back(history: list[dict], score: dict[str, dict], previous_week: Any) -> dict[str, Any]:
    full = [h for h in history if h['volledig']]
    result: dict[str, Any] = {
        'dagen': len(full),
        'besparing': round_to(sum(h['besparing'] for h in full), 2),
        'verbruikAfwijkingPct': _deviation_pct(full, 'verbruik', 'verbruikVoorspeld'),
        'opwekAfwijkingPct': _deviation_pct(full, 'opwek', 'opwekVoorspeld'),
        'prijsAfwijkingPct': _deviation_pct(full, 'prijs', 'prijsVoorspeld'),
    }
    if isinstance(previous_week, dict) and isinstance(previous_week.get('dagen'), list):
        by_day = {h['dag']: h for h in history}
        result['vorigeWeekvoorspelling'] = [
            {
                'dag': v['dag'],
                'verbruikVoorspeld': v.get('verbruik'),
                'verbruik': h['verbruik'],
                'opwekVoorspeld': v.get('opwek'),
                'opwek': h['opwek'],
                'kostenVoorspeld': v.get('kosten'),
                'kosten': h['kosten'],
            }
            for v in previous_week['dagen']
            if isinstance(v, dict)
            and isinstance(v.get('dag'), str)
            and (score.get(v['dag']) or {}).get('n', 0) >= FULL_DAY_QUARTERS
            and (h := by_day.get(v['dag']))
        ]
    return result


# ---------------------------------------------------------------------------
# 2. Own forecast
# ---------------------------------------------------------------------------
def _fit(points: list[tuple[float, float]]) -> tuple[float, float]:
    """Least squares of consumption on cold: (base kWh per day, kWh per degree below the heating limit)."""
    x, y = [p[0] for p in points], [p[1] for p in points]
    x_mean, y_mean = sum(x) / len(x), sum(y) / len(y)
    sxx = sum((v - x_mean) ** 2 for v in x)
    slope = _clamp(sum((v - x_mean) * (y[i] - y_mean) for i, v in enumerate(x)) / sxx, 0, 5) if sxx > 1 else 0
    return y_mean - slope * x_mean, slope


def consumption_model(full: list[dict], profile_day: dict[str, float | None]) -> dict[str, Any] | None:
    """Consumption per day against the cold (degree days below the heating limit). It is evaluated on the
    score log, out of sample: each day is predicted from the other days and compared with what the hour
    profile would have said. `gebruikt` tells whether it beat the profile."""
    used = [h for h in full if h['temp'] is not None and h['verbruik'] > 1]
    if len(used) < MIN_MODEL_DAYS:
        return None
    points = [(_cold(h['temp']), h['verbruik']) for h in used]
    base, slope = _fit(points)
    model_errors, profile_errors = [], []
    for i, h in enumerate(used):
        b, s = _fit(points[:i] + points[i + 1 :])
        model_errors.append(abs(max(2, b + s * points[i][0]) - h['verbruik']) / h['verbruik'])
        if profile := profile_day.get(h['dag']):
            profile_errors.append(abs(profile - h['verbruik']) / h['verbruik'])
    model_error, profile_error = _mean(model_errors), _mean(profile_errors)
    return {
        'basis': base,
        'perGraad': slope,
        'punten': len(used),
        'foutModelPct': round_to(model_error * 100, 1) if model_error is not None else None,
        'foutProfielPct': round_to(profile_error * 100, 1) if profile_error is not None else None,
        'gebruikt': profile_error is None or (model_error is not None and model_error <= profile_error),
    }


def _price_per_day(
    known: dict[str, list], forecast: Any, today: str, tz: tzinfo, vat: float
) -> dict[str, dict[str, Any]]:
    """Average all-in price per day: published (supplier) or predicted."""
    all_in = lambda x: x['marketPrice'] + x['marketPriceTax'] + x['sourcingMarkupPrice'] + x['energyTaxPrice']  # noqa: E731
    per_day: dict[str, dict[str, Any]] = {}
    for day, prices in known.items():
        if isinstance(prices, list) and len(prices) >= 92:
            per_day[day] = {'prijs': _mean([all_in(x) for x in prices]), 'bron': 'bekend'}
    if isinstance(forecast, dict) and isinstance(forecast.get('p'), list):
        last = (known.get(today) or [None])[-1]
        markup = last['sourcingMarkupPrice'] + last['energyTaxPrice'] if last else FALLBACK_MARKUP
        predicted: dict[str, list[float]] = {}
        for t, market in forecast['p']:
            predicted.setdefault(local_day(t, tz), []).append(market * (1 + vat) + markup)
        for day, values in predicted.items():
            if day not in per_day and len(values) >= FULL_DAY_QUARTERS:
                per_day[day] = {'prijs': _mean(values), 'bron': 'voorspeld'}
    return per_day


def _own_forecast(
    days: list[str],
    history: list[dict],
    weather: dict[str, dict],
    profile_day: dict[str, float | None],
    model: dict[str, Any] | None,
    pv_factor: float,
    prices: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    full = [h for h in history if h['volledig']]
    # solar: kWh per MJ/m2 from the history, otherwise the solar factor the planner learned
    sunny = [h for h in full if (h['straling'] or 0) > 0.5]
    solar_per_mj = (
        sum(h['opwek'] for h in sunny) / sum(h['straling'] for h in sunny) if len(sunny) >= 3 else pv_factor / 3.6
    )
    recent_price = _mean([h['prijs'] for h in history if h['prijs'] is not None][-7:])

    rows = []
    for day in days:
        w = weather.get(day) or {}
        temp, radiation = w.get('temp'), w.get('straling')
        if model and model['gebruikt'] and temp is not None:
            consumption = max(2, model['basis'] + model['perGraad'] * _cold(temp))
        else:
            consumption = profile_day.get(day)
        solar = radiation * solar_per_mj if radiation is not None else None
        price = prices.get(day) or {'prijs': recent_price, 'bron': 'gemiddelde vorige week'}
        known = consumption is not None and price['prijs'] is not None
        costs = max(0, consumption - (solar or 0)) * price['prijs'] if known else None
        rows.append(
            {
                'dag': day,
                'weekdag': _weekday(day),
                'temp': temp,
                'verbruik': round_to(consumption, 1) if consumption is not None else None,
                'opwek': round_to(solar, 1) if solar is not None else None,
                'prijs': round_to(price['prijs'], 3) if price['prijs'] is not None else None,
                'prijsBron': price['bron'],
                'kosten': round_to(costs, 2) if costs is not None else None,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# 3. Claude (optional)
# ---------------------------------------------------------------------------
def _installation(cfg: PlannerConfig, items: frozenset[str]) -> str:
    if 'installatie' not in items:
        return "Installatie: thuisaccu's, zonnepanelen, dynamisch energiecontract met kwartierprijzen."
    batteries = [b for b in cfg.batteries if b.controlled]
    capacity = sum(b.capacity_kwh for b in batteries)
    return (
        f'Installatie: {len(batteries)} thuisaccu(s), samen {capacity:.1f} kWh, zonnepanelen, '
        'dynamisch energiecontract met kwartierprijzen.'
    )


def _prompt(cfg: PlannerConfig, items: frozenset[str] = frozenset(sharing.ITEMS)) -> str:
    return '\n'.join(
        [
            'Je bent de wekelijkse controleur van een thuisbatterij-planner in een Nederlands huishouden.',
            _installation(cfg, items),
            'De planner optimaliseert elk kwartier zelf (dynamisch programmeren). Jij stuurt alleen bij via '
            'instellingen en een weekvoorspelling.',
            'Je krijgt JSON met: historie per dag (voorspeld en werkelijk), terugblik, de eigen weekvoorspelling '
            'van de planner, de huidige instellingen en hun grenzen.',
            *sharing.note(items),
            'Doe het volgende:',
            '1. Beoordeel waar de voorspellingen structureel naast zaten en of de accu geld opleverde.',
            '2. Geef per dag voor de komende 7 dagen je verwachting. Wijk alleen van de eigen voorspelling af als '
            'de data daar reden voor geeft.',
            '3. Stel instellingen alleen bij als de data dat onderbouwt. Bij weinig data (minder dan 5 volledige '
            'dagen) of twijfel: niets wijzigen. Blijf binnen de grenzen.',
            'Antwoord met uitsluitend geldig JSON, zonder tekst eromheen, in deze vorm:',
            '{"terugblik":"2-4 zinnen","dagen":[{"dag":"JJJJ-MM-DD","verbruik":0,"opwek":0,"kosten":0}],'
            '"config":{"NAAM":waarde},"waarom":"1-3 zinnen over de wijzigingen, of waarom er niets wijzigt"}',
            'Getallen: verbruik en opwek in kWh, kosten in EUR. Schrijf in het Nederlands, kort en feitelijk.',
        ]
    )


def ask_claude(api_key: str, model: str, system: str, data: dict[str, Any]) -> dict[str, Any]:
    """One Messages API call; returns the JSON object from the answer. Raises on any failure.
    Plain HTTP on purpose: the container uses only the standard library. The key is never logged or stored."""
    body = {
        'model': model,
        'max_tokens': MAX_TOKENS,
        'system': system,
        'messages': [{'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}],
    }
    request = urllib.request.Request(  # noqa: S310  fixed https URL
        API_URL,
        data=json.dumps(body).encode(),
        headers={'content-type': 'application/json', 'x-api-key': api_key, 'anthropic-version': '2023-06-01'},
    )
    try:
        with urllib.request.urlopen(request, timeout=API_TIMEOUT_S) as response:  # noqa: S310
            answer = json.loads(response.read())
    except urllib.error.HTTPError as e:
        try:
            message = (json.loads(e.read()).get('error') or {}).get('message') or 'onbekende fout'
        except (ValueError, AttributeError):
            message = 'onbekende fout'
        raise RuntimeError(f'API {e.code}: {str(message)[:200]}') from None
    if answer.get('stop_reason') == 'refusal':
        raise RuntimeError('het model weigerde te antwoorden')
    if answer.get('stop_reason') == 'max_tokens':
        raise RuntimeError('het antwoord was te lang en is afgekapt')
    text = ''.join(c.get('text') or '' for c in answer.get('content') or [] if c.get('type') == 'text')
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end <= start:
        raise RuntimeError('geen JSON in het antwoord')
    advice = json.loads(text[start : end + 1])
    if not isinstance(advice, dict):
        raise RuntimeError('het antwoord is geen JSON-object')
    return advice


# ---------------------------------------------------------------------------
# 4. Check and assemble
# ---------------------------------------------------------------------------
def _checked_days(own: list[dict], advice: dict | None) -> list[dict]:
    """Claude's values are only taken over when they are valid and plausible."""
    proposed: list = advice['dagen'] if advice and isinstance(advice.get('dagen'), list) else []
    by_day = {x['dag']: x for x in reversed(proposed) if isinstance(x, dict) and isinstance(x.get('dag'), str)}

    def valid(value: Any, high: float, digits: int, fallback: Any) -> Any:
        number = _number(value)
        return round_to(number, digits) if number is not None and 0 <= number <= high else fallback

    days = []
    for row in own:
        ai = by_day.get(row['dag'])
        if ai:
            row = row | {
                'verbruik': valid(ai.get('verbruik'), 150, 1, row['verbruik']),
                'opwek': valid(ai.get('opwek'), 80, 1, row['opwek']),
                'kosten': valid(ai.get('kosten'), 100, 2, row['kosten']),
            }
        days.append(row)
    return days


def _checked_settings(current: dict[str, float], advice: dict | None) -> tuple[dict[str, float], list[str]]:
    """Only known names, within the limits, with a maximum step per week."""
    new, changes = dict(current), []
    proposed: dict = advice['config'] if advice and isinstance(advice.get('config'), dict) else {}
    for name, limit in LIMITS.items():
        try:
            asked = float(proposed[name])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(asked):
            continue
        step, old = (limit.high - limit.low) * MAX_STEP, current[name]
        value = round_to(_clamp(_clamp(asked, old - step, old + step), limit.low, limit.high), 3)
        if value != old:
            new[name] = value
            changes.append(f'{name}: {_plain(old)} -> {_plain(value)}')
    return new, changes


PV_SCALE_DAYS = 7  # full days the own calculation looks at
PV_SCALE_MIN_DAYS = 3
PV_SCALE_DEADBAND = 0.10  # no change while the forecast is within 10% of reality


def _own_pv_scale(full: list[dict], current: float) -> float | None:
    """The solar scale the own calculation would set: the current scale times measured over predicted solar of the
    last full days. Without a key nothing else tunes PV_SCHAAL, so a forecast that is structurally off (a learned
    factor against its limit, a missing inverter) would never be corrected. None when there is too little to go on
    or the forecast is close enough."""
    pairs = [
        (h['opwek'], h['opwekVoorspeld'])
        for h in full[-PV_SCALE_DAYS:]
        if h['opwek'] is not None and h['opwekVoorspeld'] is not None and h['opwekVoorspeld'] > 0.3
    ]
    if len(pairs) < PV_SCALE_MIN_DAYS:
        return None
    ratio = sum(m for m, _ in pairs) / sum(p for _, p in pairs)
    return current * ratio if abs(ratio - 1) > PV_SCALE_DEADBAND else None


def _plain(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x)


class Analysis(NamedTuple):
    """The figures of the review before anybody judges them."""

    today: str
    history: list[dict[str, Any]]
    full: list[dict[str, Any]]
    look_back: dict[str, Any]
    settings: dict[str, float]
    consumption: dict[str, Any] | None
    own: list[dict[str, Any]]
    eta: Any
    profile_kwh: Callable[[str], float | None]


def _analyse(
    now_ms: int,
    cfg: PlannerConfig,
    score: dict[str, dict],
    weather: dict[str, dict],
    profile: dict[str, Any],
    model_info: dict[str, Any],
    known_prices: dict[str, list],
    price_forecast: Any,
    previous_week: Any,
) -> Analysis:
    tz = get_tz(cfg.timezone)
    today = local_day(now_ms, tz)
    days = [local_day(now_ms + i * DAY_MS, tz) for i in range(7)]

    def profile_kwh(day: str) -> float | None:
        hours = profile.get('weekend' if _is_weekend(day) else 'werkdag')
        return sum(hours) if isinstance(hours, list) and hours else None

    history = _history(score, weather, today)
    look_back = _look_back(history, score, previous_week)
    full = [h for h in history if h['volledig']]
    settings = {name: getattr(cfg, limit.attr) for name, limit in LIMITS.items()}
    # what the planner itself would have predicted for a past day: profile x the consumption factor
    past_profile = {h['dag']: (p * settings['VERBRUIK_FACTOR'] if (p := profile_kwh(h['dag'])) else None) for h in full}
    consumption = consumption_model(full, past_profile)
    own = _own_forecast(
        days,
        history,
        weather,
        {day: profile_kwh(day) for day in days},
        consumption,
        _number(model_info.get('pvFactor')) or cfg.pv_factor_start,
        _price_per_day(known_prices, price_forecast, today, tz, cfg.vat),
    )
    return Analysis(today, history, full, look_back, settings, consumption, own, model_info.get('eta'), profile_kwh)


def _request(cfg: PlannerConfig, a: Analysis, items: frozenset[str]) -> tuple[str, dict[str, Any]]:
    """What is sent to Claude: the instruction and the data, with only the shared items."""
    data = {
        'vandaag': a.today,
        'historie': a.history,
        'terugblik': a.look_back,
        'eigenVoorspelling': a.own,
        'verbruikModel': a.consumption,
        'instellingen': a.settings,
        'grenzen': {
            name: {'min': limit.low, 'max': limit.high, 'standaard': limit.default, 'uitleg': ADJUSTABLE[name]}
            for name, limit in LIMITS.items()
        },
        'rendementPerRichting': a.eta,
    }
    return _prompt(cfg, items), sharing.filtered(data, items)


def preview(share: Any, now_ms: int, cfg: PlannerConfig, **figures: Any) -> dict[str, Any] | None:
    """Exactly what the review would send now, for the user to read. None = nothing. Same arguments as `review`."""
    items = sharing.shared(share)
    if not items:
        return None
    system, data = _request(cfg, _analyse(now_ms, cfg, **figures), items)
    return {'opdracht': system, 'gegevens': data}


def review(
    now_ms: int,
    cfg: PlannerConfig,
    score: dict[str, dict],
    weather: dict[str, dict],
    profile: dict[str, Any],
    model_info: dict[str, Any],
    known_prices: dict[str, list],
    price_forecast: Any,
    previous_week: Any,
    api_key: str = '',
    model: str = DEFAULT_MODEL,
    share: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Runs the review. Returns (week record, adjusted settings to store). `cfg` holds the settings in force,
    `share` what may be sent to Claude (see sharing.py; None = everything)."""
    a = _analyse(now_ms, cfg, score, weather, profile, model_info, known_prices, price_forecast, previous_week)
    look_back, full, settings, consumption, own = a.look_back, a.full, a.settings, a.consumption, a.own
    profile_kwh = a.profile_kwh

    source, advice, error = 'eigen berekening', None, None
    items = sharing.shared(share)
    if api_key and items:
        try:
            advice = sharing.answered(ask_claude(api_key, model, *_request(cfg, a, items)), items)
            source = f'Claude ({model})'
        except Exception as e:  # noqa: BLE001  the own calculation always remains
            error = str(e)[:300]
            log.warning('Claude niet gebruikt: %s (eigen berekening gebruikt)', error)

    forecast = _checked_days(own, advice)
    new_settings, changes = _checked_settings(settings, advice)
    asked_for_solar = bool(advice and isinstance(advice.get('config'), dict) and 'PV_SCHAAL' in advice['config'])
    own_changes: list[str] = []  # settings the own calculation adjusted, also in a review by Claude
    if not asked_for_solar and (own_scale := _own_pv_scale(full, settings['PV_SCHAAL'])) is not None:
        new_settings, more = _checked_settings(new_settings, {'config': {'PV_SCHAAL': own_scale}})
        changes += more
        own_changes = ['PV_SCHAAL'] if more else []
    # day factor: expected consumption divided by what the planner itself would calculate for that day
    # (hour profile x VERBRUIK_FACTOR), so the two do not count twice
    # A day whose forecast is the hour profile itself gets factor 1: the planner then applies VERBRUIK_FACTOR
    # as usual, instead of having it divided away here.
    from_profile = {o['dag'] for o, d in zip(own, forecast, strict=True) if o['verbruik'] == d['verbruik']}
    if consumption and consumption['gebruikt']:
        from_profile = {day for day in from_profile if (weather.get(day) or {}).get('temp') is None}
    day_factors = {
        d['dag']: 1.0
        if d['dag'] in from_profile
        else round_to(_clamp(d['verbruik'] / (base * new_settings['VERBRUIK_FACTOR']), *DAY_FACTOR_LIMITS), 2)
        for d in forecast
        if (base := profile_kwh(d['dag'])) and d['verbruik'] is not None
    }

    def text(key: str, length: int) -> str | None:
        return advice[key][:length] if advice and isinstance(advice.get(key), str) else None

    def total(key: str) -> str:
        values = [d[key] for d in forecast if d[key] is not None]
        return _plain(round_to(sum(values), 2 if key == 'kosten' else 0)) if values else '?'

    changed = _changed_text(changes)
    week = {
        't': now_ms,
        'gemaakt': to_datetime(now_ms).strftime('%Y-%m-%dT%H:%M:%S.') + f'{now_ms % 1000:03d}Z',
        'bron': source,
        'claudeFout': error,
        'gedeeld': sorted(items) if api_key else [],  # also when the call failed: it may have been sent
        'terugblik': look_back,
        'terugblikTekst': text('terugblik', 800),
        'dagen': forecast,
        'dagFactor': day_factors,
        'wijzigingen': changes,
        'eigenBijgesteld': own_changes,
        'waarom': text('waarom', 600),
        'verbruikModel': consumption,
        'samenvatting': f'Laadplanner week: verwacht {total("verbruik")} kWh verbruik, {total("opwek")} kWh opwek, '
        f'EUR {total("kosten")}. Vorige periode bespaard: EUR {_plain(look_back["besparing"])}. {changed} ({source}).',
    }
    return week, {**new_settings, 'dagFactor': day_factors, 't': now_ms, 'bron': source}


def _changed_text(changes: list[str]) -> str:
    return 'Bijgesteld: ' + ', '.join(changes) if changes else 'Niets gewijzigd'


def withdraw(week: dict[str, Any], names: set[str]) -> None:
    """Takes adjustments that were not applied out of the record, so it only tells what really changed."""
    kept = [line for line in week['wijzigingen'] if line.split(':')[0] not in names]
    week['samenvatting'] = week['samenvatting'].replace(_changed_text(week['wijzigingen']), _changed_text(kept))
    week['wijzigingen'] = kept


def log_entry(week: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """The line kept in the week log (half a year)."""
    return {
        'gemaakt': week['gemaakt'],
        'bron': week['bron'],
        'terugblik': week['terugblik'],
        'wijzigingen': week['wijzigingen'],
        'waarom': week['waarom'],
        'config': {name: settings[name] for name in LIMITS},
        'dagen': week['dagen'],
    }
