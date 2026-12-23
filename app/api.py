"""What the dashboard reads: one function per /api/... path, returning plain dicts."""

import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

import bridgeconf
import conf
import discovery
import overview
import stats
from ingest import capaciteit, eigen_accus, sturing_staat, week_invoer, weekcontrole
from planner import __version__, control, settings, shadow, sharing, sources
from planner import week as weekplan
from storage import BATTERY_VELDEN, _lock, dag_grenzen, db, kv_lees, kv_zet, lokale_dag, minuten_geleden

log = logging.getLogger('laadplanner')

# ---------------------------------------------------------------------
# Werkelijk verbruik per kwartier
# ---------------------------------------------------------------------
OUDE_KOLOMMEN = ['soc1', 'soc2', 'w1', 'w2', 'in1', 'uit1', 'in2', 'uit2']   # release 0.7.0, niet meer in gebruik


def kwartieren(con, van, tot=None):
    """De kwartieren vanaf `van` (en tot en met `tot`), elk met `accus`: {naam: {soc, w, kwh_in, kwh_out}}."""
    grens = ' AND t <= ?' if tot else ''
    argumenten = (van, tot) if tot else (van,)
    vraag = f'SELECT * FROM kwartier WHERE t >= ?{grens} ORDER BY t'
    rijen = [dict(r) for r in con.execute(vraag, argumenten)]
    per_accu = {}
    for r in con.execute(f'SELECT * FROM battery_reading WHERE t >= ?{grens}', argumenten):
        per_accu.setdefault(r['t'], {})[r['name']] = {k: r[k] for k in BATTERY_VELDEN}
    for r in rijen:
        for oud in OUDE_KOLOMMEN:
            r.pop(oud, None)
        r['accus'] = per_accu.get(r['t'], {})
    return rijen


def met_verbruik(rijen, namen):
    """Rekent per kwartier het werkelijke huisverbruik en de kosten uit, uit het verschil in tellerstanden.
    verbruik = van het net - naar het net + uit de accu's - in de accu's + opwek. `namen`: de accu's van het huis."""
    uit = []
    vorige = None
    for r in rijen:
        d = dict(r)
        d['verbruik_w'] = None
        d['afn_kwh'] = d['ter_kwh'] = None
        if vorige and vorige['afn'] is not None and d['afn'] is not None:
            dt = (datetime.fromisoformat(d['t']) - datetime.fromisoformat(vorige['t'])).total_seconds()
            if 840 <= dt <= 960:
                tellers = [(a, k) for a in namen for k in ('kwh_in', 'kwh_out')]
                def teller(rij, a, k):
                    return rij['accus'].get(a, {}).get(k)

                if (all(vorige[k] is not None and d[k] is not None for k in ('afn', 'ter'))
                        and all(teller(vorige, a, k) is not None and teller(d, a, k) is not None for a, k in tellers)):
                    da = d['afn'] - vorige['afn']
                    dter = d['ter'] - vorige['ter']
                    accu = sum((d['accus'][a]['kwh_out'] - vorige['accus'][a]['kwh_out'])
                               - (d['accus'][a]['kwh_in'] - vorige['accus'][a]['kwh_in']) for a in namen)
                    pv = (vorige['pv_w'] or 0) / 1000 * 0.25
                    v = da - dter + accu + pv
                    if 0 <= da < 5 and 0 <= dter < 5 and -0.2 <= v < 5:
                        d['verbruik_w'] = round(max(0, v) * 4000)
                        d['afn_kwh'] = round(da, 3)
                        d['ter_kwh'] = round(dter, 3)
        uit.append(d)
        vorige = d
    # de tellerstanden horen bij het begin van het kwartier: verbruik schuift een kwartier terug
    for i in range(len(uit) - 1):
        uit[i]['verbruik_w'] = uit[i + 1]['verbruik_w']
        uit[i]['afn_kwh'] = uit[i + 1]['afn_kwh']
        uit[i]['ter_kwh'] = uit[i + 1]['ter_kwh']
    if uit:
        uit[-1]['verbruik_w'] = uit[-1]['afn_kwh'] = uit[-1]['ter_kwh'] = None
    return uit

def actuele_fout(fout, laatste_ontvangst):
    """De laatste fout, alleen als hij niet achterhaald is. Een fout van het oude Homey-script begint met zijn
    tijd; is die ouder dan de laatste geslaagde ontvangst (op de marge van een run na), dan ging het daarna weer
    goed. Een fout zonder tijd (een waarschuwing van het plan) wordt bij elke ontvangst vervangen en is dus actueel."""
    if not isinstance(fout, str) or not fout.strip():
        return None
    try:
        t = datetime.fromisoformat(fout[:24].replace('Z', '+00:00'))
    except ValueError:
        return fout
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    try:
        ontvangen = datetime.fromisoformat(laatste_ontvangst)
    except (TypeError, ValueError):
        return fout
    return fout if (t - ontvangen).total_seconds() > -conf.FOUT_SAMEN_S else None

def api_nu():
    with db() as con:
        cfg = settings.read_profile(con, kv_lees)
        plan, plan_t = kv_lees(con, 'plan')
        status, _ = kv_lees(con, 'status')
        fout, _ = kv_lees(con, 'fout')
        laatste, _ = kv_lees(con, 'laatste_ontvangst')
        score, _ = kv_lees(con, 'score', {})
        model, _ = kv_lees(con, 'model')
        vandaag = lokale_dag(datetime.now(timezone.utc))
        van, _tot = dag_grenzen(vandaag)
        # de laatste 12 uur aan metingen, voor de grafiek naast het plan
        sinds = (datetime.now(timezone.utc) - timedelta(hours=12)).strftime('%Y-%m-%dT%H:%M')
        rijen = met_verbruik(kwartieren(con, sinds), [b.name for b in cfg.batteries])
    if isinstance(status, dict):   # ook een status die bewaard is voor de namen gelijkgetrokken werden
        status = {**status, 'accus': eigen_accus(status, cfg)}
    model = {**model, 'cap_kwh': capaciteit(cfg)} if isinstance(model, dict) else model
    capaciteiten = {b.name: b.capacity_kwh for b in cfg.batteries}
    return {'nu': datetime.now(timezone.utc).isoformat(), 'laatste_ontvangst': laatste, 'status': status,
            'fout': actuele_fout(fout, laatste), 'plan': plan, 'model': model, 'vandaag': vandaag,
            'capaciteiten': capaciteiten, 'score_vandaag': (score or {}).get(vandaag), 'recent': rijen}

def vergelijking(metingen, voorspelling):
    """Werkelijk tegenover voorspeld, per soort alleen over de kwartieren die gemeten zijn. De voorspelling voor
    de hele dag staat er los naast: een dag die nog bezig is, is anders altijd te hoog voorspeld."""
    vsp = {r['t']: r for r in voorspelling}

    def kwh(rijen, veld):
        waarden = [r[veld] for r in rijen if r.get(veld) is not None]
        return round(sum(waarden) / 4000, 2) if waarden else None

    def soort(veld):   # 'verbruik_w' en 'pv_w' heten in de metingen en in de voorspelling hetzelfde
        gemeten = [r for r in metingen if r.get(veld) is not None]
        werkelijk = kwh(gemeten, veld)
        zelfde = kwh([vsp[r['t']] for r in gemeten if r['t'] in vsp], veld)
        afwijking = round((zelfde - werkelijk) / werkelijk * 100) if zelfde is not None and werkelijk else None
        return {'kwartieren': len(gemeten), 'werkelijk': werkelijk, 'voorspeld': zelfde,
                'afwijking_pct': afwijking, 'voorspeld_dag': kwh(list(vsp.values()), veld)}

    return {'verbruik': soort('verbruik_w'), 'opwek': soort('pv_w')}

def api_dag(dag):
    """Eén lokale kalenderdag. Zonder datum de dag van vandaag; een datum zonder gegevens geeft een lege dag,
    nooit een andere dag; iets dat geen datum is, is een fout van de vrager."""
    if dag is None:
        dag = lokale_dag(datetime.now(timezone.utc))
    try:
        datetime.strptime(dag, '%Y-%m-%d')
    except (TypeError, ValueError):
        raise control.BadRequest('geen geldige datum (JJJJ-MM-DD)') from None
    van, tot = dag_grenzen(dag)
    with db() as con:
        cfg = settings.read_profile(con, kv_lees)
        rijen = kwartieren(con, van, tot)
        # voorspelling gemaakt op deze dag; anders die van de dag ervoor
        vorige_dag = (datetime.strptime(dag, '%Y-%m-%d') - timedelta(days=1)).strftime('%Y-%m-%d')
        bron = None
        for d in (dag, vorige_dag):
            vsp = con.execute('SELECT * FROM voorspelling WHERE dag = ? AND t >= ? AND t < ? ORDER BY t',
                              (d, van, tot)).fetchall()
            if vsp:
                bron = d
                break
        score, _ = kv_lees(con, 'score', {})
        dagen = [r[0] for r in con.execute(
            "SELECT DISTINCT substr(t, 1, 10) FROM kwartier ORDER BY 1").fetchall()]
    namen = [b.name for b in cfg.batteries]
    metingen = [r for r in met_verbruik(rijen, namen) if r['t'] < tot]
    voorspelling = [dict(r) for r in vsp] if bron else []
    return {'dag': dag, 'van': van, 'tot': tot, 'accu_namen': namen, 'metingen': metingen,
            'leeg': not metingen and not voorspelling, 'voorspelling': voorspelling, 'voorspelling_van': bron,
            'vergelijking': vergelijking(metingen, voorspelling),
            'score': (score or {}).get(dag), 'eerste_dag': dagen[0] if dagen else None}

def api_week():
    with db() as con:
        score, _ = kv_lees(con, 'score', {})
        verslag, _ = kv_lees(con, 'week')
        week_log, _ = kv_lees(con, 'week_log', [])
        config_log, _ = kv_lees(con, settings.LOG_KEY, [])
        homey = control.homey_owns_learning(con, kv_lees, int(time.time() * 1000))
    return {'score': score or {}, 'week': verslag, 'week_log': week_log or [],
            'config_log': (config_log or [])[-20:], 'claude': bool(conf.CLAUDE_API_KEY),
            'kan_draaien': bool(conf.WACHTWOORD) and not homey}

def voorbeeldprofielen():
    uit = {}
    for bestand in sorted(os.listdir(conf.PROFIELEN)) if os.path.isdir(conf.PROFIELEN) else []:
        if bestand.endswith('.json'):
            with open(os.path.join(conf.PROFIELEN, bestand), encoding='utf-8') as f:
                uit[bestand[:-5]] = json.load(f)
    return uit

def leveranciers():
    """Presets per supplier: markup per kWh incl. VAT with the source it comes from. Empty if the file is missing."""
    try:
        with open(conf.LEVERANCIERS, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {'leveranciers': []}

def api_instellingen():
    with db() as con:
        profiel = settings.read_profile(con, kv_lees)
        waarden = settings.tunable_values(profiel, kv_lees(con, 'config')[0])
        logboek, _ = kv_lees(con, settings.LOG_KEY, [])
        strategie = control.read_state(con, kv_lees)['strategie']
        bevestigd = bool(kv_lees(con, 'setup_klaar')[0])
        stuurt = sturing_staat(con)['stuurt']
        homey_leert = control.homey_owns_learning(con, kv_lees, int(time.time() * 1000))
    veld = lambda grenzen: {k: {'min': v[0], 'max': v[1], 'label': v[2]} for k, v in grenzen.items()}  # noqa: E731
    return {
        'profiel': settings.profile_view(profiel),
        'velden': {'getallen': veld(settings.PROFILE_NUMBERS), 'vinkjes': settings.PROFILE_FLAGS,
                   'keuzes': {k: {'label': v[0], 'opties': v[1]} for k, v in settings.PROFILE_CHOICES.items()},
                   'accu': veld(settings.BATTERY_NUMBERS), 'max_accus': settings.MAX_BATTERIES},
        'instellingen': [{'naam': t.key, 'waarde': waarden[t.key], 'standaard': t.default, 'min': t.low, 'max': t.high}
                         for t in settings.TUNABLES],
        'strategie': strategie,
        'leveranciers': leveranciers(),
        'voorbeelden': [{'id': k, 'naam': v.get('naam', k), 'beschrijving': v.get('beschrijving', '')}
                        for k, v in voorbeeldprofielen().items()],
        'logboek': (logboek or [])[-30:],
        'kan_wijzigen': bool(conf.WACHTWOORD),
        'bevestigd': bevestigd,
        'stuurt': stuurt,
        'homey_leert': homey_leert,
    }

def api_export():
    with db() as con:
        return settings.export(con, kv_lees, control.read_state(con, kv_lees)['strategie'])

def api_instellingen_zet(p):
    """Wijzigen vanuit het dashboard: profiel, planner-instellingen, een import of een voorbeeldprofiel.
    Alles of niets: bij een fout wordt er niets opgeslagen."""
    nu_ms = int(time.time() * 1000)
    with _lock, db() as con:
        if 'leverancier' in p:
            keuze = next((x for x in leveranciers()['leveranciers'] if x['id'] == p['leverancier']), None)
            if keuze is None:
                raise settings.Invalid('onbekende leverancier')
            settings.write_profile(con, kv_lees, kv_zet, {'price_source': sources.SOURCE_ENERGYZERO,
                                   'price_markup': keuze['markup']}, 'handmatig', f'leverancier {keuze["naam"]}', nu_ms)
        elif 'voorbeeld' in p or 'importeer' in p:
            if 'voorbeeld' in p:
                data = voorbeeldprofielen().get(str(p['voorbeeld']))
                if data is None:
                    raise settings.Invalid('onbekend voorbeeldprofiel')
                waarom = f'voorbeeldprofiel {p["voorbeeld"]}'
            else:
                data, waarom = p['importeer'], 'import'
            settings.import_(con, kv_lees, kv_zet, data, 'handmatig', waarom, nu_ms)
            if data.get('strategie') in control.STRATEGIES:
                control.set_state(con, kv_lees, kv_zet, {'strategie': data['strategie']}, 'dashboard')
        else:
            if not any(k in p for k in ('profiel', 'instellingen', 'bevestigd')):
                raise settings.Invalid('geef profiel of instellingen')
            waarden = settings.checked_tunables(p.get('instellingen') or {})
            profiel = settings.read_profile(con, kv_lees)
            geldend = settings.tunable_values(profiel, kv_lees(con, 'config')[0])
            if isinstance(p.get('profiel'), dict):
                settings.write_profile(con, kv_lees, kv_zet, p['profiel'], 'handmatig', None, nu_ms)
            if waarden:
                settings.write_config(con, kv_lees, kv_zet, waarden, 'handmatig', None, nu_ms, geldend)
        kv_zet(con, 'setup_klaar', True)
        kv_zet(con, 'control_pending', True)   # de koppeling krijgt bij de volgende status een nieuw plan
    log.info('instellingen gewijzigd vanuit het dashboard')
    return api_instellingen()

def api_weekcontrole(_p):
    """De weekcontrole nu draaien, vanuit het dashboard."""
    return {'week': weekcontrole(handmatig=True)}

def api_ai():
    """Wat de weekcontrole met Claude deelt: de keuze van de gebruiker en wat er daardoor echt meegaat."""
    with db() as con:
        delen = kv_lees(con, sharing.KEY)[0]
        homey = control.homey_owns_learning(con, kv_lees, int(time.time() * 1000))
    mee = sharing.shared(delen)
    return {'claude': bool(conf.CLAUDE_API_KEY), 'model': conf.CLAUDE_MODEL, 'kan_wijzigen': bool(conf.WACHTWOORD),
            'homey_leert': homey,   # the old script then does the review, and asks Claude itself
            'delen': [{'id': i, 'aan': aan, 'mee': i in mee, 'nodig': list(sharing.NEEDS.get(i, ()))}
                      for i, aan in sharing.choice(delen).items()]}

def api_ai_zet(p):
    """Vanuit het dashboard: {'delen': {onderdeel: true/false}}; wat er niet in staat blijft zoals het was."""
    nieuw = p.get('delen')
    if not isinstance(nieuw, dict) or not nieuw:
        raise control.BadRequest('geef delen')
    if any(k not in sharing.ITEMS or not isinstance(v, bool) for k, v in nieuw.items()):
        raise control.BadRequest('onbekend onderdeel, of geen ja of nee')
    with _lock, db() as con:
        kv_zet(con, sharing.KEY, {**sharing.choice(kv_lees(con, sharing.KEY)[0]), **nieuw})
    log.info('delen met Claude gewijzigd vanuit het dashboard: %s', nieuw)
    return api_ai()

def api_ai_voorbeeld():
    """Precies wat er nu naar Claude zou gaan. Er wordt niets verstuurd."""
    nu_ms = int(time.time() * 1000)
    cfg, cijfers = week_invoer(nu_ms)
    weer = sources.daily_weather(cfg)
    with db() as con:
        delen = kv_lees(con, sharing.KEY)[0]
    return {'voorbeeld': weekplan.preview(delen, nu_ms, cfg, weather=weer, **cijfers)}

def api_schaduw():
    with db() as con:
        samenvatting = shadow.summary(con)
        samenvatting['sources'], _ = kv_lees(con, sources.STATUS_KEY, {})
    return samenvatting

def api_health():
    """Draait de server, en komt er nog data binnen? HTTP 200 zolang de database werkt;
    'status' zegt of er iets aandacht vraagt (Homey stil, bron onbereikbaar, schaduwplan mislukt)."""
    with db() as con:
        laatste, _ = kv_lees(con, 'laatste_ontvangst')
        bronnen, _ = kv_lees(con, sources.STATUS_KEY, {})
        laatste_stap, _ = kv_lees(con, 'laatste_stap')
        schaduw = con.execute('SELECT quarter, error FROM shadow ORDER BY quarter DESC LIMIT 1').fetchone()
    leeftijd = minuten_geleden(laatste)
    meldingen = []
    if leeftijd is None:
        meldingen.append('nog niets ontvangen van Homey')
    elif leeftijd > conf.ONTVANGST_OUD_MIN:
        meldingen.append(f'{leeftijd:g} minuten niets ontvangen van Homey')
    if conf.SCHADUW_AAN:
        meldingen += [f'{naam} niet bereikbaar: {b.get("error")}' for naam, b in (bronnen or {}).items()
                      if b.get('failures')]
        if schaduw and schaduw['error']:
            meldingen.append(f'laatste schaduwplan mislukt: {schaduw["error"]}')
    return {'ok': True, 'versie': __version__, 'status': 'waarschuwing' if meldingen else 'ok',
            'meldingen': meldingen, 'laatste_ontvangst': laatste, 'ontvangst_minuten_geleden': leeftijd,
            'schaduw': {'aan': conf.SCHADUW_AAN, 'laatste_kwartier': schaduw['quarter'] if schaduw else None},
            'sturing': {'laatste_plan': laatste_stap, 'minuten_geleden': minuten_geleden(laatste_stap)},
            'bronnen': bronnen}

def controles(feiten):
    """De checklist van de Status-tab: een lijst {id, staat, ...} met staat ok, waarschuwing, fout of wacht.
    De tekst en wat je eraan doet staan in het dashboard (i18n); hier alleen wat er aan de hand is."""
    uit = [{'id': 'container', 'staat': 'ok', 'versie': feiten['versie']}]
    uit.append({'id': 'wachtwoord', 'staat': 'ok' if feiten['wachtwoord'] else 'waarschuwing'})
    uit.append({'id': 'token', 'staat': 'ok' if feiten['token'] else 'fout'})
    minuten = feiten['ontvangst_min']
    # a link that calls itself 'bridge ...' is the container-side bridge instead of the Homey script
    link = {'link': 'bridge'} if str(feiten.get('koppeling') or '').startswith('bridge') else {}
    if minuten is None:
        uit.append({'id': 'script', 'staat': 'fout'} | link)
    else:
        staat = 'fout' if minuten > feiten['oud_min'] else 'ok'
        uit.append({'id': 'script', 'staat': staat, 'minuten': round(minuten)} | link)
    geen_sturing = 'wacht' if minuten is None else 'waarschuwing'
    if feiten['stuurt']:
        uit.append({'id': 'sturing', 'staat': 'ok'})
    elif minuten is not None and minuten <= feiten['oud_min']:
        # no steps from the Accu-Uitvoerder, but data keeps coming in through /api/ingest: the old Laadplanner steers
        uit.append({'id': 'sturing', 'staat': 'ok', 'bron': 'laadplanner'})
    else:
        uit.append({'id': 'sturing', 'staat': geen_sturing})
    uit.append({'id': 'profiel', 'staat': 'ok' if feiten['bevestigd'] else 'waarschuwing'})
    status = feiten['status'] if isinstance(feiten['status'], dict) else None
    if status is None:
        uit.append({'id': 'meter', 'staat': 'wacht'})
    else:
        uit.append({'id': 'meter', 'staat': 'ok' if status.get('net_w') is not None else 'waarschuwing'})
    gemeten = {a['naam']: a for a in (status or {}).get('accus') or [] if isinstance(a, dict)}
    for naam, soc in (feiten.get('accu_meting') or {}).items():   # the old script reports in the history, not in status
        gemeten.setdefault(naam, {'soc': soc})
    for naam in feiten['accus']:
        if naam in gemeten and gemeten[naam].get('soc') is not None:
            uit.append({'id': 'accu', 'staat': 'ok', 'naam': naam, 'soc': gemeten[naam]['soc']})
        else:
            uit.append({'id': 'accu', 'staat': 'wacht' if status is None else 'waarschuwing', 'naam': naam})
    if feiten['bronnen']:
        for naam, b in sorted(feiten['bronnen'].items()):
            fout = bool(b.get('failures'))
            uit.append({'id': 'bron', 'staat': 'fout' if fout else 'ok', 'naam': naam, 'ok_at': b.get('ok_at'),
                        'fout': b.get('error') if fout else None})
    else:
        uit.append({'id': 'bron', 'staat': 'wacht', 'naam': ''})
    if feiten['fout']:
        uit.append({'id': 'fout', 'staat': 'waarschuwing', 'tekst': feiten['fout']})
    return uit

def api_status_lijst():
    with db() as con:
        cfg = settings.read_profile(con, kv_lees)
        status, _ = kv_lees(con, 'status')
        fout, _ = kv_lees(con, 'fout')
        laatste, _ = kv_lees(con, 'laatste_ontvangst')
        koppeling, _ = kv_lees(con, 'laatste_koppeling')
        # only the link whose step was the last delivery counts; a later ingest means the old script is back
        koppeling = koppeling['naam'] if isinstance(koppeling, dict) and koppeling.get('ontvangst') == laatste else None
        bronnen, _ = kv_lees(con, sources.STATUS_KEY, {})
        bevestigd = bool(kv_lees(con, 'setup_klaar')[0])
        stuurt = sturing_staat(con)['stuurt']
        accu_meting = {}
        for b in cfg.batteries:
            r = con.execute('SELECT t, soc FROM battery_reading WHERE name = ? AND soc IS NOT NULL '
                            'ORDER BY t DESC LIMIT 1', (b.name,)).fetchone()
            leeftijd = minuten_geleden(r['t']) if r else None
            if leeftijd is not None and leeftijd <= conf.ONTVANGST_OUD_MIN:
                accu_meting[b.name] = r['soc']
    feiten = {'versie': __version__, 'wachtwoord': bool(conf.WACHTWOORD), 'token': bool(conf.TOKEN),
              'ontvangst_min': minuten_geleden(laatste), 'koppeling': koppeling, 'oud_min': conf.ONTVANGST_OUD_MIN,
              'stuurt': stuurt,
              'bevestigd': bevestigd, 'status': status, 'accus': [b.name for b in cfg.batteries],
              'bronnen': bronnen or {}, 'fout': actuele_fout(fout, laatste), 'accu_meting': accu_meting}
    if isinstance(status, dict):
        feiten['status'] = {**status, 'accus': eigen_accus(status, cfg)}
    return {'controles': controles(feiten)}

def api_overzicht():
    """The glance screen: state now, batteries, today's saving, health verdict and age of the data."""
    now = datetime.now(timezone.utc)
    with db() as con:
        cfg = settings.read_profile(con, kv_lees)
        plan, _ = kv_lees(con, 'plan')
        status, _ = kv_lees(con, 'status')
        laatste, _ = kv_lees(con, 'laatste_ontvangst')
        score, _ = kv_lees(con, 'score', {})
        state = control.read_state(con, kv_lees)
    if isinstance(status, dict):
        status = {**status, 'accus': eigen_accus(status, cfg)}
    return overview.build(
        now=now, plan=plan, status=status, score_today=(score or {}).get(lokale_dag(now)),
        batteries=[(b.name, b.capacity_kwh) for b in cfg.batteries], checks=api_status_lijst()['controles'],
        last_receipt=laatste, override=state['override'], strategy=state['strategie'])

def api_cijfers():
    """Statistics of the last 30 days from the score log: saving, self-use, cycles and forecast accuracy."""
    with db() as con:
        cfg = settings.read_profile(con, kv_lees)
        score, _ = kv_lees(con, 'score', {})
    return stats.build(score=score or {}, today=lokale_dag(datetime.now(timezone.utc)),
                       capacities_kwh=sum(b.capacity_kwh for b in cfg.batteries))

def api_model():
    with db() as con:
        config, _ = kv_lees(con, 'config', {})
        profiel, _ = kv_lees(con, 'profiel')
        model, _ = kv_lees(con, 'model')
        week, _ = kv_lees(con, 'week')
        n = con.execute('SELECT COUNT(*), MIN(t), MAX(t) FROM kwartier').fetchone()
    return {'config': config, 'profiel': profiel, 'model': model,
            'wijzigingen': (week or {}).get('wijzigingen'), 'waarom': (week or {}).get('waarom'),
            'opslag': {'kwartieren': n[0], 'van': n[1], 'tot': n[2]}}


# ---------------------------------------------------------------------
# Setup wizard: where the user is, and the battery presets
# ---------------------------------------------------------------------
WIZARD_KEY = 'wizard'
WIZARD_STEPS = ('welkom', 'koppeling', 'accus', 'huis', 'contract', 'verbinden', 'controle')
WIZARD_LINKS = ('homey', 'bridge')


def accu_presets():
    """Batteries with known figures (app/presets/accus.json); the first one is preselected in the wizard."""
    try:
        with open(conf.ACCU_PRESETS, encoding='utf-8') as f:
            return json.load(f)['accus']
    except (OSError, ValueError, KeyError):
        log.exception('accus.json niet gelezen')
        return []


def _untouched(con):
    """An installation that was never connected: no link seen, no devices chosen. A profile may be there already (a
    prepared one, loaded by install.sh): the wizard then shows its values."""
    return not any(kv_lees(con, k)[0] for k in ('laatste_ontvangst', 'bridge_config', 'koppeling_keuze'))


def _wizard_view(con):
    stored = kv_lees(con, WIZARD_KEY)[0]
    state = stored if isinstance(stored, dict) else {}
    return {'tonen': not state['klaar'] if state else _untouched(con), 'stap': state.get('stap') or WIZARD_STEPS[0],
            'route': state.get('route'), 'accu': state.get('accu'), 'accus': accu_presets(),
            # the profile counts as the user's own once it was saved or a link worked with it
            'bevestigd': bool(kv_lees(con, 'setup_klaar')[0]) or not _untouched(con),
            'proef': _untouched(con) or control.read_state(con, kv_lees)['sturen'] is False,
            'kan_wijzigen': bool(conf.WACHTWOORD)}


def api_wizard():
    with db() as con:
        return _wizard_view(con)


def api_wizard_zet(p):
    """From the dashboard: remember the step, the link, the battery preset and whether the wizard is done. The first
    call on a fresh installation puts steering on trial: a wizard never ends in a battery that is being controlled
    without the user having chosen that."""
    state = {}
    if 'stap' in p:
        if p['stap'] not in WIZARD_STEPS:
            raise control.BadRequest('onbekende stap')
        state['stap'] = p['stap']
    if 'route' in p:
        if p['route'] not in WIZARD_LINKS:
            raise control.BadRequest('kies homey of bridge')
        state['route'] = p['route']
    if 'accu' in p:
        if p['accu'] is not None and p['accu'] not in [a['id'] for a in accu_presets()]:
            raise control.BadRequest('onbekende accu')
        state['accu'] = p['accu']
    if 'klaar' in p:
        if not isinstance(p['klaar'], bool):
            raise control.BadRequest('klaar moet true of false zijn')
        state['klaar'] = p['klaar']
    if not state:
        raise control.BadRequest('geef stap, route, accu of klaar')
    with _lock, db() as con:
        stored = kv_lees(con, WIZARD_KEY)[0]
        if not isinstance(stored, dict):
            stored = {'klaar': False}
            if _untouched(con):
                control.set_state(con, kv_lees, kv_zet, {'sturen': False}, 'dashboard')
        kv_zet(con, WIZARD_KEY, {**stored, **state})
        return _wizard_view(con)


# ---------------------------------------------------------------------
# Homey link: address, token and the ready-made script
# ---------------------------------------------------------------------
_URL_OK = re.compile(r'^https?://[A-Za-z0-9._:\-\[\]]+(/[A-Za-z0-9._~/\-]*)?$')


def container_url(host=None):
    """The address Homey should use: DASHBOARD_URL, else the address the browser used."""
    url = conf.PUBLIC_URL or (f'http://{host}' if host else '')
    return url if _URL_OK.match(url) else ''


def api_koppeling(host=None):
    return {'url': container_url(host), 'token': conf.TOKEN, 'token_uit_omgeving': conf.TOKEN_FROM_ENV}


def homey_script(host=None):
    """homey/Accu-Uitvoerder.js with CONTAINER_URL and CONTAINER_TOKEN filled in; everything else stays as shipped."""
    with open(conf.SCRIPT_PATH, encoding='utf-8') as f:
        tekst = f.read()
    with db() as con:
        keuze = kv_lees(con, 'koppeling_keuze')[0]
        profile = settings.read_profile(con, kv_lees)
    tekst = discovery.fill_fuse(tekst, profile.main_fuse_a)
    if keuze:
        tekst = discovery.fill_script(tekst, keuze, {b.name: b for b in profile.batteries})
    url, token = container_url(host), conf.TOKEN
    tekst, n1 = re.subn(r"^const CONTAINER_URL = '[^']*';", lambda _m: f"const CONTAINER_URL = '{url}';",
                        tekst, count=1, flags=re.M)
    tekst, n2 = re.subn(r"^const CONTAINER_TOKEN = '[^']*';", lambda _m: f"const CONTAINER_TOKEN = '{token}';",
                        tekst, count=1, flags=re.M)
    if n1 != 1 or n2 != 1:
        raise RuntimeError('Accu-Uitvoerder.js heeft de regels CONTAINER_URL en CONTAINER_TOKEN niet meer')
    return tekst.encode('utf-8')


# ---------------------------------------------------------------------
# Bridge: configuration stored here, fetched by the bridge with the token
# ---------------------------------------------------------------------
def _bridge_limits(con, config):
    """Reserve and power limit per controlled battery: from the profile; the battery's own max_w only lowers it."""
    batteries = [b for b in settings.read_profile(con, kv_lees).batteries if b.controlled]
    own = {a['naam']: a.get('max_w') for a in (config or {}).get('accus', [])}
    minimum = {b.name: b.min_pct for b in batteries}
    limit = {b.name: min(b.max_w, own[b.name]) if own.get(b.name) else b.max_w for b in batteries}
    return minimum, limit


CONTACT_EVERY_S = 60   # the bridge's last contact is written at most this often (it asks every few seconds)
_contact_at = None     # time.time() of the last write, in this process


def _iso(nu):
    return datetime.fromtimestamp(nu, timezone.utc).isoformat(timespec='seconds')


def _bridge_contact(con, nu):
    """Record that the bridge asked (config or job poll), throttled so the polls cause no write storm. A clock that
    stepped back writes again."""
    global _contact_at
    if _contact_at is not None and 0 <= nu - _contact_at < CONTACT_EVERY_S:
        return
    _contact_at = nu
    kv_zet(con, 'bridge_contact', _iso(nu))


def api_bridge(nu=None):
    """For the bridge (bearer token): the full configuration, passwords included."""
    nu = time.time() if nu is None else nu
    with _lock, db() as con:
        _purge_job(con, nu)
        _bridge_contact(con, nu)
        config = kv_lees(con, 'bridge_config')[0] or None
        minimum, limit = _bridge_limits(con, config)
        profile = settings.read_profile(con, kv_lees)
        phase = {b.name: b.phase for b in profile.batteries if b.controlled and b.phase}
    return {'config': config, 'min': minimum, 'max_w': limit, 'fase': phase, 'zekering_a': profile.main_fuse_a}


def api_bridge_dashboard():
    """For the dashboard: as api_bridge but with passwords masked, no token, plus what the form needs."""
    with _lock, db() as con:
        _purge_job(con)
        config = kv_lees(con, 'bridge_config')[0] or None
        minimum, limit = _bridge_limits(con, config)
        reported = kv_lees(con, 'bridge_drivers')[0] or {}
        contact = kv_lees(con, 'bridge_contact')[0]
    drivers = bridgeconf.catalogue(reported.get('drivers'))
    # last seen: a catalogue report, a config fetch or a job poll, whichever is newer (one ISO format: compares as text)
    seen = [x for x in (reported.get('t'), contact) if isinstance(x, str)]
    return {'config': bridgeconf.settings_for_dashboard(config, reported.get('drivers')), 'min': minimum,
            'max_w': limit, 'accus': list(minimum), 'drivers': drivers, 'fouten': reported.get('fouten') or [],
            'bridge_gezien': max(seen) if seen else None}


def api_bridge_zet(p):
    """From the dashboard: store the bridge configuration (a '***' keeps the stored password, only for an unchanged
    device)."""
    with _lock, db() as con:
        _purge_job(con)
        names = [b.name for b in settings.read_profile(con, kv_lees).batteries if b.controlled]
        stored = kv_lees(con, 'bridge_config')[0]
        reported = (kv_lees(con, 'bridge_drivers')[0] or {}).get('drivers')
        try:
            bridgeconf.refuse_changed_secrets(p, stored)  # as for a test job: never a saved secret to a changed device
            config = bridgeconf.clean(bridgeconf.restore_masked(p, stored), names, reported, stored)
        except bridgeconf.Invalid as e:
            raise control.BadRequest(str(e)) from e
        kv_zet(con, 'bridge_config', config)
    return {'config': bridgeconf.settings_for_dashboard(config, reported)}


def api_bridge_drivers(p):
    """From the bridge (bearer token): the catalogue of its custom drivers, stored as checked data only. The
    container never loads or runs a custom driver. Raises bridgeconf.Invalid for a body that cannot be used."""
    checked = bridgeconf.check_report(p)
    with _lock, db() as con:
        kv_zet(con, 'bridge_drivers', {'t': datetime.now(timezone.utc).isoformat(timespec='seconds'), **checked})
    return {'ok': True}


# ---------------------------------------------------------------------
# Bridge jobs: "test this device" and "search", one job slot (kv bridge_job)
# ---------------------------------------------------------------------
JOB_TTL_S = 60      # a job the bridge did not pick up this long after it was asked for is 'verlopen'
# A job the bridge picked up ('bezig') has this long from the pickup: longer than the longest job the bridge can run
# (bridge.jobs.job_reserve_s(), pinned by a test), so a slow but working device is not cut off by the pickup limit.
JOB_BUSY_S = 45


def _job(con):
    job = kv_lees(con, 'bridge_job')[0]
    return job if isinstance(job, dict) and isinstance(job.get('id'), str) else None


def _job_state(job, nu):
    if job['staat'] == 'klaar':
        return 'klaar'
    picked = job.get('opgehaald')
    if job['staat'] == 'bezig' and isinstance(picked, (int, float)):
        late = nu - picked > JOB_BUSY_S
    else:   # waiting, or busy from before the pickup time was stored
        late = nu - job.get('t', 0) > JOB_TTL_S
    return 'verlopen' if late else job['staat']


def _forget_if_expired(con, job, nu):
    """An expired job drops its settings and possible secrets (the bridge or the dashboard poll sees it first)."""
    if _job_state(job, nu) == 'verlopen' and ('settings' in job or job.get('verberg')):
        kv_zet(con, 'bridge_job', {k: v for k, v in job.items() if k not in ('settings', 'verberg')})


def _purge_job(con, nu=None):
    """Drop the settings and possible secrets of an expired job; called wherever the bridge config or a job is read
    or written, and at start-up, so they never linger in the database."""
    job = _job(con)
    if job is not None:
        _forget_if_expired(con, job, time.time() if nu is None else nu)


def bridge_job_opruimen(nu=None):
    """At start-up: an expired job from before the restart forgets its settings."""
    with _lock, db() as con:
        _purge_job(con, nu)


def _same_id(job, job_id):
    return job is not None and isinstance(job_id, str) and hmac.compare_digest(job['id'].encode(), job_id.encode())


def api_bridge_job_zet(p, nu=None):
    """From the dashboard: a new job; it replaces the one before. Settings are checked like a saved device and a
    '***' is restored from the stored config. The answer is only the (unguessable) id."""
    nu = time.time() if nu is None else nu
    with _lock, db() as con:
        _purge_job(con, nu)
        stored = kv_lees(con, 'bridge_config')[0]
        reported = (kv_lees(con, 'bridge_drivers')[0] or {}).get('drivers')
        try:
            job = bridgeconf.job_request(p, stored, reported)
        except bridgeconf.Invalid as e:
            raise control.BadRequest(str(e)) from e
        job.update(id=secrets.token_urlsafe(18), t=nu, staat='wacht', resultaat=None)
        kv_zet(con, 'bridge_job', job)
    return {'id': job['id']}


def api_bridge_job(job_id, nu=None):
    """For the dashboard: the state of a job and its filtered result; never its settings. An unknown or replaced id
    reads as 'verlopen', so the page stops waiting."""
    nu = time.time() if nu is None else nu
    with _lock, db() as con:
        job = _job(con)
        if job is not None:
            _forget_if_expired(con, job, nu)
    if not _same_id(job, job_id):
        return {'staat': 'verlopen', 'soort': None, 'resultaat': None, 'opgehaald': False}
    staat = _job_state(job, nu)
    # opgehaald: the bridge picked the job up; an expired job that was picked up means the device did not answer in time
    return {'staat': staat, 'soort': job.get('soort'), 'resultaat': job.get('resultaat') if staat == 'klaar' else None,
            'opgehaald': job['staat'] in ('bezig', 'klaar')}


def api_bridge_job_haal(nu=None):
    """For the bridge (bearer token): the waiting job, once; it becomes 'bezig' and its settings leave the database.
    An expired job drops its settings and secrets."""
    nu = time.time() if nu is None else nu
    with _lock, db() as con:
        _bridge_contact(con, nu)
        job = _job(con)
        # no settings left: purged after it expired (a clock that stepped back can make it look waiting again)
        if job is None or job['staat'] != 'wacht' or _job_state(job, nu) == 'verlopen' or 'settings' not in job:
            if job is not None:
                _forget_if_expired(con, job, nu)
            return {'job': None}
        out = {k: job.get(k) for k in ('id', 'soort', 'driver', 'slot', 'settings')}
        job = {k: v for k, v in job.items() if k != 'settings'}
        kv_zet(con, 'bridge_job', {**job, 'staat': 'bezig', 'opgehaald': nu})
    return {'job': out}


def api_bridge_job_resultaat(p, nu=None):
    """From the bridge (bearer token): the result of the job it fetched. Ignored (bewaard False) for another id, a job
    not fetched, already done or expired. Raises bridgeconf.Invalid for a body that cannot be used."""
    if not isinstance(p, dict) or not isinstance(p.get('id'), str) or not isinstance(p.get('ok'), bool):
        raise bridgeconf.Invalid('resultaat klopt niet: id en ok zijn nodig')
    nu = time.time() if nu is None else nu
    with _lock, db() as con:
        job = _job(con)
        if not _same_id(job, p['id']) or job['staat'] != 'bezig' or _job_state(job, nu) == 'verlopen':
            return {'ok': True, 'bewaard': False}
        resultaat = bridgeconf.check_job_result(job, p)
        job = {k: v for k, v in job.items() if k not in ('settings', 'verberg')}
        kv_zet(con, 'bridge_job', {**job, 'staat': 'klaar', 'resultaat': resultaat})
    return {'ok': True, 'bewaard': True}
