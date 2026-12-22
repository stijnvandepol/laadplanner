"""What the weekly review may send to Claude, chosen per item by the user.

Two rules:
  - Only fields listed here leave the container. A field nobody listed is left out, so a new figure in the review is
    never shared by accident.
  - What is not shared is not decided either: Claude's value for an item it could not see is ignored, and the own
    calculation is used for it.
"""

from __future__ import annotations

from typing import Any

KEY = 'ai_delen'  # in the kv table: {item: bool}; an item that is missing is shared, as before this choice existed
ITEMS = ('verbruik', 'opwek', 'kosten', 'prijzen', 'weer', 'acties', 'installatie', 'instellingen')
# costs = (consumption - solar) x price: whoever has the costs and two of these can work out the third.
# The other way around is accepted and said on the card: the three together roughly give the costs without battery.
NEEDS = {'kosten': ('verbruik', 'opwek', 'prijzen')}
JUDGED = ('verbruik', 'opwek')  # without at least one of these there is nothing to judge, and nothing is sent

ALWAYS = ''  # dates and counts: without them the answer cannot be matched to a day
DAY_FIELDS = {
    'dag': ALWAYS,
    'weekdag': ALWAYS,
    'volledig': ALWAYS,
    'kwartieren': ALWAYS,
    'temp': 'weer',
    'straling': 'weer',
    'verbruik': 'verbruik',
    'verbruikVoorspeld': 'verbruik',
    'opwek': 'opwek',
    'opwekVoorspeld': 'opwek',
    'prijs': 'prijzen',
    'prijsVoorspeld': 'prijzen',
    'prijsBron': 'prijzen',
    'kosten': 'kosten',
    'kostenVoorspeld': 'kosten',
    'kostenZonderAccu': 'kosten',
    'besparing': 'kosten',
    'acties': 'acties',
}
LOOK_BACK_FIELDS = {
    'dagen': ALWAYS,
    'besparing': 'kosten',
    'verbruikAfwijkingPct': 'verbruik',
    'opwekAfwijkingPct': 'opwek',
    'prijsAfwijkingPct': 'prijzen',
}
# settings that say something about an item, or can only be judged with it
SETTING_ITEMS = {'VERBRUIK_FACTOR': 'verbruik', 'PV_SCHAAL': 'opwek', 'MIN_MARGE': 'kosten', 'SLIJTAGE': 'kosten'}
NAMES = {  # for the prompt, which is in Dutch
    'verbruik': 'verbruik',
    'opwek': 'zonne-opwek',
    'kosten': 'kosten en besparing',
    'prijzen': 'stroomprijzen',
    'weer': 'weer',
    'acties': "acties van de accu's",
    'installatie': 'gegevens van de installatie',
    'instellingen': 'instellingen van de planner',
}


def choice(stored: Any) -> dict[str, bool]:
    """What the user ticked, per item."""
    stored = stored if isinstance(stored, dict) else {}
    return {item: stored.get(item) is not False for item in ITEMS}


def shared(stored: Any) -> frozenset[str]:
    """The items that are really sent: ticked, and with everything they need. Empty = Claude is not asked."""
    ticked = {item for item, on in choice(stored).items() if on}
    allowed = frozenset(i for i in ticked if all(n in ticked for n in NEEDS.get(i, ())))
    return allowed if any(i in allowed for i in JUDGED) else frozenset()


def _pick(row: dict[str, Any], fields: dict[str, str], items: frozenset[str]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k in fields and (fields[k] == ALWAYS or fields[k] in items)}


def _setting_shared(name: str, items: frozenset[str]) -> bool:
    return 'instellingen' in items and SETTING_ITEMS.get(name, 'instellingen') in items


def filtered(data: dict[str, Any], items: frozenset[str]) -> dict[str, Any]:
    """The data of the review with only the shared items in it."""
    look_back = _pick(data['terugblik'], LOOK_BACK_FIELDS, items)
    if 'vorigeWeekvoorspelling' in data['terugblik']:
        look_back['vorigeWeekvoorspelling'] = [
            _pick(d, DAY_FIELDS, items) for d in data['terugblik']['vorigeWeekvoorspelling']
        ]
    result = {
        'vandaag': data['vandaag'],
        'historie': [_pick(d, DAY_FIELDS, items) for d in data['historie']],
        'terugblik': look_back,
        'eigenVoorspelling': [_pick(d, DAY_FIELDS, items) for d in data['eigenVoorspelling']],
    }
    if {'verbruik', 'weer'} <= items:  # kWh per degree: with the consumption it gives the temperature away
        result['verbruikModel'] = data['verbruikModel']
    if 'instellingen' in items:
        for part in ('instellingen', 'grenzen'):
            result[part] = {k: v for k, v in data[part].items() if _setting_shared(k, items)}
    if 'installatie' in items:
        result['rendementPerRichting'] = data['rendementPerRichting']
    return result


def note(items: frozenset[str]) -> list[str]:
    """The line in the prompt about what is missing; nothing when everything is shared."""
    missing = [NAMES[i] for i in ITEMS if i not in items]
    if not missing:
        return []
    return [
        f'De gebruiker deelt niet: {", ".join(missing)}. Schat of benoem dat niet, en laat die velden en '
        'instellingen weg uit je antwoord.'
    ]


def answered(advice: dict[str, Any], items: frozenset[str]) -> dict[str, Any]:
    """Claude's answer without the values it had no data for."""
    advice = dict(advice)
    if isinstance(advice.get('dagen'), list):
        advice['dagen'] = [_pick(d, DAY_FIELDS, items) if isinstance(d, dict) else d for d in advice['dagen']]
    if isinstance(advice.get('config'), dict):
        advice['config'] = {k: v for k, v in advice['config'].items() if _setting_shared(k, items)}
    return advice
