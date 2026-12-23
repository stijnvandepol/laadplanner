"""Receiving data from Homey (/api/ingest, protocol v1), shadow mode, control state and the weekly review."""

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import conf
import discovery
from planner import control, settings, shadow, sharing, sources, week
from planner import score as score_log
from planner.config import battery_name
from planner.timeutil import get_tz
from storage import (
    BATTERY_VELDEN,
    KWARTIER_VELDEN,
    _lock,
    battery_upsert,
    db,
    getal,
    kv_lees,
    kv_zet,
    kw_tijd,
    kwartier_upsert,
    lokale_dag,
    minuten_geleden,
    zon_hoogte,
)

log = logging.getLogger('laadplanner')

# ---------------------------------------------------------------------
# Ontvangen
# ---------------------------------------------------------------------
def eigen_accus(status, cfg):
    """De accu's uit een status, onder hun naam in het profiel. Een andere naam van dezelfde accu (zoals
    Venus1 van het oude Homey-script) wordt omgezet, een onbekende accu genegeerd en een accu telt maar een keer,
    zodat de bronnen elkaar nooit aanvullen of optellen."""
    uit = {}
    for a in (status or {}).get('accus') or []:
        naam = battery_name(cfg, a.get('naam')) if isinstance(a, dict) else None
        if naam:
            uit[naam] = {**a, 'naam': naam}
    return list(uit.values())

OUDE_VELDEN = ['soc1', 'w1', 'in1', 'uit1', 'soc2', 'w2', 'in2', 'uit2']


def oude_accus(con, t, waarden, cfg):
    """De twee accu's van het oude Homey-script (velden soc1 .. uit2): accu 1 is Venus1, accu 2 is Venus2. Welke accu
    in het profiel dat is, staat in battery_aliases; zonder alias de eerste en de tweede naam, op volgorde van naam."""
    namen = sorted(b.name for b in cfg.batteries)
    for nummer in (1, 2):
        naam = battery_name(cfg, f'venus{nummer}') or (namen[nummer - 1] if len(namen) >= nummer else None)
        if naam:
                battery_upsert(con, t, naam, {'soc': waarden.get(f'soc{nummer}'), 'w': waarden.get(f'w{nummer}'),
                                          'kwh_in': waarden.get(f'in{nummer}'), 'kwh_out': waarden.get(f'uit{nummer}')})


def verwerk(p):
    nu = datetime.now(timezone.utc)
    with _lock, db() as con:
        cfg = settings.read_profile(con, kv_lees)
        if isinstance(p.get('status'), dict):
            p = {**p, 'status': {**p['status'], 'accus': eigen_accus(p['status'], cfg)}}
        if isinstance(p.get('model'), dict):   # de capaciteit staat in het profiel, niet in wat er binnenkomt
            p = {**p, 'model': {**p['model'], 'cap_kwh': capaciteit(cfg)}}
        # 1. Historie (eens per uur meegestuurd): accu_log en lp_log uit Homey
        hist = p.get('historie') or {}
        for rij in hist.get('accu_log') or []:
            # [tijd, prijs, netW, afname, teruglevering,
            #  v1 %, v1 W, v1 geladen, v1 ontladen, v2 %, v2 W, v2 geladen, v2 ontladen]
            if not isinstance(rij, list) or len(rij) < 13:
                continue
            t = kw_tijd(rij[0])
            if t:
                waarden = dict(zip(
                    ['prijs', 'net_w', 'afn', 'ter', 'soc1', 'w1', 'in1', 'uit1', 'soc2', 'w2', 'in2', 'uit2'],
                    [getal(x) for x in rij[1:13]], strict=True))
                kwartier_upsert(con, t, waarden)
                oude_accus(con, t, waarden, cfg)
        for rij in hist.get('lp_log') or []:
            # [tijd, net W, opwek W, accu %]; de omvormer geeft 's nachts soms onzin, dan telt 0
            if not isinstance(rij, list) or len(rij) < 3:
                continue
            t = kw_tijd(rij[0])
            pv = getal(rij[2])
            if t and pv is not None:
                kwartier_upsert(con, t, {'pv_w': pv if zon_hoogte(t) > 0 else 0})

        # 2. Meting van dit kwartier
        m = p.get('meting') or {}
        t = kw_tijd(m.get('t'))
        if t:
            w = {k: getal(m.get(k)) for k in KWARTIER_VELDEN if k != 'actie'}
            if w.get('pv_w') is not None and zon_hoogte(t) <= 0:
                w['pv_w'] = 0   # de omvormer geeft 's nachts onzin; de koppeling stuurt geen uurlog die dat herstelt
            w['actie'] = str(m['actie'])[:20] if m.get('actie') else None
            kwartier_upsert(con, t, w)
            oude_accus(con, t, {k: getal(m.get(k)) for k in OUDE_VELDEN}, cfg)
            for naam, a in (m.get('accus') or {}).items() if isinstance(m.get('accus'), dict) else ():
                if (eigen := battery_name(cfg, naam)) and isinstance(a, dict):
                    battery_upsert(con, t, eigen, {k: getal(a.get(k)) for k in BATTERY_VELDEN})

        # 3. Plan: laatste plan bewaren, en het eerste plan van elke dag als dagvoorspelling vastleggen
        plan = p.get('plan')
        if isinstance(plan, dict) and isinstance(plan.get('slots'), list):
            kv_zet(con, 'plan', plan)
            dag = lokale_dag(nu)
            heeft = con.execute('SELECT 1 FROM voorspelling WHERE dag = ? LIMIT 1', (dag,)).fetchone()
            if not heeft:
                for s in plan['slots']:
                    # [tijd, actie, accu W, accu %, prijs, verbruik W, opwek W, voorspeld]
                    if isinstance(s, list) and len(s) >= 8 and kw_tijd(s[0]):
                        con.execute('INSERT OR IGNORE INTO voorspelling VALUES (?,?,?,?,?,?,?,?,?)',
                                    (dag, kw_tijd(s[0]), str(s[1])[:20], getal(s[2]), getal(s[3]),
                                     getal(s[4]), getal(s[5]), getal(s[6]), 1 if s[7] else 0))
                grens = (nu - timedelta(days=conf.VOORSPELLING_DAGEN)).strftime('%Y-%m-%d')
                con.execute('DELETE FROM voorspelling WHERE dag < ?', (grens,))

        # 4. Overige gegevens als geheel bewaren
        if p.get('score') is not None:   # het oude Homey-script houdt zelf het scorelog en de weekcontrole bij
            kv_zet(con, 'homey_score_t', int(nu.timestamp() * 1000))
            # per dag samenvoegen (Homey wint): dagen die de container zelf bijhield blijven staan bij terugdraaien
            eigen = kv_lees(con, 'score')[0]
            if isinstance(eigen, dict) and isinstance(p['score'], dict):
                samen = {**eigen, **p['score']}
                p = {**p, 'score': {dag: samen[dag] for dag in sorted(samen)[-score_log.KEEP_DAYS:]}}
        if isinstance(p.get('config'), dict):   # Homey kent alleen zijn eigen instellingen: de rest blijft staan
            eigen = kv_lees(con, 'config')[0]
            p = {**p, 'config': {**(eigen if isinstance(eigen, dict) else {}), **p['config']}}
        for k in ('status', 'score', 'week', 'week_log', 'config', 'profiel', 'model'):
            if p.get(k) is not None:
                kv_zet(con, k, p[k])
        kv_zet(con, 'fout', p.get('fout'))
        kv_zet(con, 'laatste_ontvangst', nu.isoformat())
        n = con.execute('SELECT COUNT(*) FROM kwartier').fetchone()[0]
    return {'ok': True, 'kwartieren': n}

_schaduw = shadow.ShadowWorker(lambda p: shadow.run(p, db, kv_lees, kv_zet, conf.LAT, conf.LON))

# ---------------------------------------------------------------------
# Sturen: de Homey-koppeling vraagt elk kwartier wat de accu's moeten doen (protocol v1)
# ---------------------------------------------------------------------
_bronnen = control.SourceRefresher(
    lambda nu_ms, cfg: sources.refresh(nu_ms, cfg, shadow.DbCache(db, kv_lees, kv_zet)))

def api_stap(p, gemeten=True):
    """Maakt het plan voor dit kwartier, bewaart meting en plan voor het dashboard en geeft de opdrachten terug.
    gemeten=False: de meting is die van de vorige stap (bij een statusmelding) en wordt niet opnieuw bewaard."""
    antwoord, pakket = control.step(p, db, kv_lees, kv_zet, _bronnen, conf.LAT, conf.LON, measured_now=gemeten)
    if gemeten:
        verwerk(pakket)
        with db() as con:
            kv_zet(con, 'laatste_stap', antwoord['gemaakt'])
            # the link name is only valid until the next delivery by someone else (the old script's ingest)
            kv_zet(con, 'laatste_koppeling', {'naam': str(p.get('koppeling') or '')[:40],
                                              'ontvangst': kv_lees(con, 'laatste_ontvangst')[0]})
    return antwoord

def api_status(p):
    """Elke minuut van de koppeling: nieuwe opdrachten alleen als strategie of override veranderd is."""
    return control.status(p, db, kv_lees, kv_zet, lambda verzoek: api_stap(verzoek, gemeten=False))

def sturing_staat(con):
    """Strategie en override, of het dashboard mag wijzigen, en of de container op dit moment stuurt."""
    leeftijd = minuten_geleden(kv_lees(con, 'laatste_stap')[0])
    return control.read_state(con, kv_lees) | {
        'kan_wijzigen': bool(conf.WACHTWOORD), 'stuurt': leeftijd is not None and leeftijd <= conf.STUURT_MAX_MIN}

def api_sturing():
    with db() as con:
        return sturing_staat(con)

def api_sturing_zet(p):
    """Strategie of handmatige override vanuit het dashboard."""
    wijziging = {k: p[k] for k in ('strategie', 'override', 'sturen') if k in p}
    if not wijziging:
        raise control.BadRequest('geef strategie, override of sturen')
    with db() as con:
        control.set_state(con, kv_lees, kv_zet, wijziging, 'dashboard')
        staat = sturing_staat(con)
    log.info('sturing gewijzigd vanuit het dashboard: %s', wijziging)
    return staat

_week_lock = threading.Lock()

def week_invoer(nu_ms):
    """Waar de weekcontrole mee rekent (zonder het weer)."""
    with db() as con:
        cfg = shadow.load_config(con, kv_lees, kv_zet, conf.LAT, conf.LON)
        cfg = cfg.with_overrides(kv_lees(con, 'config')[0])
        cijfers = {
            'score': kv_lees(con, 'score')[0] or {},
            'profile': kv_lees(con, 'profiel')[0] or {},
            'model_info': kv_lees(con, 'model')[0] or {},
            'price_forecast': kv_lees(con, 'source_forecast')[0] if cfg.price_source != sources.SOURCE_FIXED else None,
            'previous_week': kv_lees(con, 'week')[0],
        }
    cijfers['known_prices'] = sources.price_records(nu_ms, cfg, shadow.DbCache(db, kv_lees, kv_zet))
    return cfg, cijfers

def weekcontrole(nu_ms=None, handmatig=False):
    """Draait de wekelijkse controle als het tijd is (of altijd bij handmatig). Geeft het weekverslag of None.
    Niet zolang het oude Homey-script zelf nog een scorelog levert, en alleen als de container stuurt."""
    nu_ms = int(time.time() * 1000) if nu_ms is None else nu_ms
    with _week_lock:
        cfg, cijfers = week_invoer(nu_ms)
        vorige = cijfers['previous_week']
        with db() as con:
            poging = kv_lees(con, 'week_poging')[0]
            homey = control.homey_owns_learning(con, kv_lees, nu_ms)
            stuurt = sturing_staat(con)['stuurt']
        if homey:
            if handmatig:
                raise control.BadRequest('het Homey-script doet de weekcontrole nog zelf')
            return None
        laatst = vorige.get('t') if isinstance(vorige, dict) else None
        if not handmatig and not (stuurt and week.due(nu_ms, laatst, poging, get_tz(cfg.timezone))):
            return None
        with db() as con:
            kv_zet(con, 'week_poging', nu_ms)
        weer = sources.daily_weather(cfg)
        with db() as con:   # pas nu: wie tijdens het ophalen iets uitzet, deelt het niet meer
            delen = kv_lees(con, sharing.KEY)[0]
        verslag, instellingen = week.review(
            nu_ms, cfg, weather=weer, **cijfers,
            api_key=conf.CLAUDE_API_KEY, model=conf.CLAUDE_MODEL, share=delen)
        with db() as con:
            wie = 'Claude' if verslag['bron'].startswith('Claude') else 'weekcontrole'
            geldend = {naam: getattr(cfg, t.attr) for naam, t in week.LIMITS.items()}
            nu_cfg = shadow.load_config(con, kv_lees, kv_zet, conf.LAT, conf.LON)
            nu_cfg = nu_cfg.with_overrides(kv_lees(con, 'config')[0])
            huidig = {naam: getattr(nu_cfg, t.attr) for naam, t in week.LIMITS.items()}
            # changed by hand while the review ran: that choice stays
            zelf = {naam for naam in week.LIMITS if huidig[naam] != geldend[naam]}
            instellingen = {**instellingen, **{naam: huidig[naam] for naam in zelf}}
            week.withdraw(verslag, zelf)
            nieuw = {k: v for k, v in instellingen.items() if k not in week.LIMITS or v != huidig[k]}
            # what the own calculation adjusted is not logged as Claude's
            eigen = {k: v for k, v in nieuw.items() if k in verslag['eigenBijgesteld']}
            rest = {k: v for k, v in nieuw.items() if k not in eigen}
            settings.write_config(con, kv_lees, kv_zet, rest, wie, verslag['waarom'], nu_ms, geldend)
            if eigen:
                settings.write_config(con, kv_lees, kv_zet, eigen, 'weekcontrole',
                                      'de zonvoorspelling zat er meer dan 10% naast', nu_ms, geldend)
            kv_zet(con, 'week', verslag)
            logboek = kv_lees(con, 'week_log')[0]
            logboek = logboek if isinstance(logboek, list) else []
            kv_zet(con, 'week_log', [*logboek, week.log_entry(verslag, instellingen)][-week.LOG_WEEKS:])
        log.info('weekcontrole: %s', verslag['samenvatting'])
        return verslag

def week_lus():
    while True:
        time.sleep(conf.WEEK_INTERVAL_S)
        try:
            weekcontrole()
        except Exception:  # noqa: BLE001
            log.exception('weekcontrole mislukt')

def schaduw_plannen(p):
    """Laat de container zelf een plan maken voor dit pakket (op de achtergrond)."""
    if conf.SCHADUW_AAN:
        _schaduw.submit(p)

# ---------------------------------------------------------------------
# API
# ---------------------------------------------------------------------
def capaciteit(cfg):
    return round(sum(b.capacity_kwh for b in cfg.batteries if b.controlled), 2)


# ---------------------------------------------------------------------
# Discovery of Homey devices (see discovery.py)
# ---------------------------------------------------------------------
def api_ontdek(p):
    """From the Homey script: the devices it can see."""
    with db() as con:
        kv_zet(con, 'ontdekt', discovery.clean_devices(p))
    return {'ok': True}

def api_ontdekt():
    with db() as con:
        devices, t = kv_lees(con, 'ontdekt')
        keuze = kv_lees(con, 'koppeling_keuze')[0]
        names = [b.name for b in settings.read_profile(con, kv_lees).batteries if b.controlled]
    return {'apparaten': discovery.with_guesses(devices or []), 't': t, 'keuze': keuze, 'accus': names}

def api_koppeling_zet(p):
    """From the dashboard: which device is the meter, the solar inverters and the batteries."""
    with db() as con:
        devices = kv_lees(con, 'ontdekt')[0] or []
        names = [b.name for b in settings.read_profile(con, kv_lees).batteries if b.controlled]
        try:
            keuze = discovery.checked_mapping(p, devices, names)
        except discovery.Invalid as e:
            raise control.BadRequest(str(e)) from e
        kv_zet(con, 'koppeling_keuze', keuze)
    return {'keuze': keuze}
