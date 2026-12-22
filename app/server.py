"""Laadplanner: HTTP server for the dashboard and the Homey link. Handlers live in api.py and ingest.py."""

import base64
import binascii
import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import bridgeconf
import conf
import discovery
from api import (
    api_ai,
    api_ai_voorbeeld,
    api_ai_zet,
    api_bridge,
    api_bridge_dashboard,
    api_bridge_drivers,
    api_bridge_job,
    api_bridge_job_haal,
    api_bridge_job_resultaat,
    api_bridge_job_zet,
    api_bridge_zet,
    api_cijfers,
    api_dag,
    api_export,
    api_health,
    api_instellingen,
    api_instellingen_zet,
    api_koppeling,
    api_model,
    api_nu,
    api_overzicht,
    api_schaduw,
    api_status_lijst,
    api_week,
    api_weekcontrole,
    api_wizard,
    api_wizard_zet,
    bridge_job_opruimen,
    homey_script,
)
from ingest import (
    api_koppeling_zet,
    api_ontdek,
    api_ontdekt,
    api_stap,
    api_status,
    api_sturing,
    api_sturing_zet,
    schaduw_plannen,
    verwerk,
    week_lus,
)
from planner import __version__, control, settings
from storage import init_db

log = logging.getLogger('laadplanner')

# ---------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------
MIME = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
        '.css': 'text/css; charset=utf-8', '.json': 'application/json; charset=utf-8',
        '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.png': 'image/png',
        '.webmanifest': 'application/manifest+json'}
# Browsers fetch the manifest, the icons and the service worker without credentials, so these exact paths are
# served without the dashboard password. They hold no personal data. Everything else stays behind the password.
PUBLIEKE_BESTANDEN = frozenset({
    '/manifest.webmanifest', '/sw.js', '/icons/icon.svg', '/icons/icon-192.png', '/icons/icon-512.png',
    '/icons/apple-touch-icon.png'})

class Handler(BaseHTTPRequestHandler):
    server_version = f'Laadplanner/{__version__}'

    def log_message(self, fmt, *args):
        if os.environ.get('DASHBOARD_LOG'):
            log.info('%s %s', self.address_string(), fmt % args)

    def fout(self, code, melding):
        """Korte foutmelding naar buiten; de details staan in het log."""
        return self.stuur(code, {'fout': melding})

    def stuur(self, code, data, mime='application/json; charset=utf-8', cache='no-store', extra=()):
        body = data if isinstance(data, bytes) else json.dumps(data, separators=(',', ':')).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        for naam, waarde in extra:
            self.send_header(naam, waarde)
        self.end_headers()
        self.wfile.write(body)

    def koppeling(self, functie, p):
        """Verzoek van de Homey-koppeling. Een fout geeft altijd een foutcode: de koppeling valt dan terug
        op haar bewaarde plan of op AUTO."""
        try:
            return self.stuur(200, functie(p))
        except control.BadRequest as e:
            return self.fout(400, str(e))
        except control.NoPlan as e:
            log.warning('geen plan voor de koppeling: %s', e)
            return self.fout(503, f'geen plan: {e}')
        except Exception:  # noqa: BLE001
            log.exception('verzoek van de koppeling mislukt')
            return self.fout(500, 'interne fout, zie het log van de container')

    def token_ok(self):
        auth = self.headers.get('Authorization', '')
        return bool(conf.TOKEN) and hmac.compare_digest(auth.encode(), ('Bearer ' + conf.TOKEN).encode())

    def ingelogd(self):
        """Vraagt een wachtwoord als DASHBOARD_WACHTWOORD gezet is (HTTP Basic; de naam maakt niet uit)."""
        if not conf.WACHTWOORD:
            return True
        soort, _, waarde = self.headers.get('Authorization', '').partition(' ')
        if soort.lower() != 'basic':
            return False
        try:
            _naam, _, wachtwoord = base64.b64decode(waarde, validate=True).decode('utf-8').partition(':')
        except (binascii.Error, UnicodeDecodeError):
            return False
        return hmac.compare_digest(wachtwoord.encode(), conf.WACHTWOORD.encode())

    def vraag_wachtwoord(self):
        body = b'Wachtwoord nodig'
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="Laadplanner", charset="UTF-8"')
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ('/api/v1/bridge', '/api/v1/bridge/job'):  # the bridge: bearer token, never the password
            if not self.token_ok():
                return self.stuur(401, {'fout': 'token klopt niet'})
            return self.stuur(200, api_bridge() if u.path == '/api/v1/bridge' else api_bridge_job_haal())
        # /health blijft open: de healthcheck van Docker heeft geen wachtwoord
        if u.path != '/health' and u.path not in PUBLIEKE_BESTANDEN and not self.ingelogd():
            return self.vraag_wachtwoord()
        try:
            if u.path == '/api/nu':
                return self.stuur(200, api_nu())
            if u.path == '/api/overzicht':
                return self.stuur(200, api_overzicht())
            if u.path == '/api/cijfers':
                return self.stuur(200, api_cijfers())
            if u.path == '/api/dag':
                return self.stuur(200, api_dag((q.get('dag') or q.get('d') or [None])[0]))
            if u.path == '/api/week':
                return self.stuur(200, api_week())
            if u.path == '/api/ai':
                return self.stuur(200, api_ai())
            if u.path == '/api/ai/voorbeeld':
                return self.stuur(200, api_ai_voorbeeld())
            if u.path == '/api/status':
                return self.stuur(200, api_status_lijst())
            if u.path == '/api/model':
                return self.stuur(200, api_model())
            if u.path == '/api/instellingen':
                return self.stuur(200, api_instellingen())
            if u.path == '/api/instellingen/export':
                return self.stuur(200, api_export())
            if u.path == '/api/sturing':
                return self.stuur(200, api_sturing())
            if u.path == '/api/wizard':
                return self.stuur(200, api_wizard())
            if u.path == '/api/bridge':
                return self.stuur(200, api_bridge_dashboard())
            if u.path == '/api/bridge/job':     # state and filtered result of a job; never its settings
                return self.stuur(200, api_bridge_job((q.get('id') or [None])[0]))
            if u.path == '/api/schaduw':
                return self.stuur(200, api_schaduw())
            if u.path == '/health':
                return self.stuur(200, api_health())
            if u.path in ('/api/v1/script', '/api/v1/koppeling', '/api/v1/ontdek'):
                if not conf.WACHTWOORD:     # the token is in it: only behind the password
                    return self.fout(403, 'stel DASHBOARD_WACHTWOORD in om het script te kunnen ophalen')
                host = self.headers.get('Host')
                if u.path == '/api/v1/koppeling':
                    return self.stuur(200, api_koppeling(host))
                if u.path == '/api/v1/ontdek':
                    return self.stuur(200, api_ontdekt())
                return self.stuur(200, homey_script(host), 'text/javascript; charset=utf-8')
        except control.BadRequest as e:
            return self.fout(400, str(e))
        except Exception:  # noqa: BLE001
            log.exception('fout bij GET %s', u.path)
            return self.fout(500, 'interne fout, zie het log van de container')
        # statische bestanden
        naam = 'index.html' if u.path in ('/', '') else u.path.lstrip('/')
        pad = os.path.realpath(os.path.join(conf.STATIC, naam))
        if not pad.startswith(os.path.realpath(conf.STATIC) + os.sep) or not os.path.isfile(pad):
            return self.stuur(404, {'fout': 'niet gevonden'})
        with open(pad, 'rb') as f:
            body = f.read()
        extra = ()
        if u.path == '/sw.js':      # the cache name carries the version, so a release replaces the old cache
            body = body.replace(b'__VERSION__', __version__.encode())
            extra = (('Service-Worker-Allowed', '/'),)
        # no-cache: the browser may keep a copy but must ask again, so a new release is never hidden by an old file
        self.stuur(200, body, MIME.get(os.path.splitext(pad)[1], 'application/octet-stream'), 'no-cache', extra)

    def lees_json(self):
        """Het JSON-object uit de body, of None nadat de foutmelding verstuurd is."""
        try:
            lengte = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            return self.fout(400, 'Content-Length is geen getal')
        if lengte <= 0:
            return self.fout(400, 'leeg verzoek')
        if lengte > conf.MAX_BODY:
            return self.fout(413, 'te groot')
        try:
            p = json.loads(self.rfile.read(lengte))
        except (ValueError, UnicodeDecodeError):    # JSONDecodeError is een ValueError
            return self.fout(400, 'geen geldige JSON')
        if not isinstance(p, dict):
            return self.fout(400, 'geen JSON-object')
        return p

    def do_POST(self):
        pad = urlparse(self.path).path
        if pad in DASHBOARD_ACTIES:
            return self.dashboard_actie(DASHBOARD_ACTIES[pad])
        if pad not in ('/api/ingest', '/api/v1/stap', '/api/v1/status', '/api/v1/ontdek', '/api/v1/bridge/drivers',
                       '/api/v1/bridge/job'):
            return self.stuur(404, {'fout': 'niet gevonden'})
        if not self.token_ok():
            return self.stuur(401, {'fout': 'token klopt niet'})
        p = self.lees_json()
        if p is None:
            return None
        if pad == '/api/v1/ontdek':
            try:
                return self.stuur(200, api_ontdek(p))
            except discovery.Invalid as e:
                return self.fout(400, str(e))
        if pad in ('/api/v1/bridge/drivers', '/api/v1/bridge/job'):  # data from the bridge, never code
            try:
                return self.stuur(200, (api_bridge_drivers if pad == '/api/v1/bridge/drivers'
                                        else api_bridge_job_resultaat)(p))
            except bridgeconf.Invalid as e:
                return self.fout(400, str(e))
        if pad == '/api/v1/stap':
            return self.koppeling(api_stap, p)
        if pad == '/api/v1/status':
            return self.koppeling(api_status, p)
        try:
            antwoord = verwerk(p)
        except (ValueError, TypeError, KeyError, AttributeError) as e:     # pakket klopt niet
            log.warning('ongeldig pakket van %s: %r', self.address_string(), e)
            return self.fout(400, f'pakket klopt niet: {type(e).__name__}')
        except Exception:  # noqa: BLE001
            log.exception('pakket verwerken mislukt')
            return self.fout(500, 'interne fout, zie het log van de container')
        schaduw_plannen(p)
        return self.stuur(200, antwoord)

    def dashboard_actie(self, functie):
        """Wijzigen vanuit het dashboard: alleen met het wachtwoord, en alleen vanaf de eigen pagina.
        De eigen header kan een andere website niet meesturen, dus die kan niet stiekem iets instellen."""
        if not conf.WACHTWOORD:
            return self.fout(403, 'stel DASHBOARD_WACHTWOORD in om vanuit het dashboard te kunnen sturen')
        if not self.ingelogd():
            return self.vraag_wachtwoord()
        if self.headers.get('X-Laadplanner') != '1':
            return self.fout(403, 'alleen vanuit het dashboard')
        p = self.lees_json()
        if p is None:
            return None
        try:
            return self.stuur(200, functie(p))
        except (control.BadRequest, settings.Invalid) as e:
            return self.fout(400, str(e))
        except Exception:  # noqa: BLE001
            log.exception('actie vanuit het dashboard mislukt')
            return self.fout(500, 'interne fout, zie het log van de container')

DASHBOARD_ACTIES = {'/api/ai': api_ai_zet, '/api/wizard': api_wizard_zet,
                    '/api/sturing': api_sturing_zet, '/api/v1/koppeling': api_koppeling_zet,
                    '/api/v1/bridge': api_bridge_zet, '/api/bridge/job': api_bridge_job_zet,
                    '/api/weekcontrole': api_weekcontrole, '/api/instellingen': api_instellingen_zet}

if __name__ == '__main__':
    logging.basicConfig(level=os.environ.get('DASHBOARD_LOGNIVEAU', 'INFO').upper(),
                        format='%(asctime)s %(levelname)-7s %(name)s: %(message)s')
    if not conf.WACHTWOORD:
        log.info('DASHBOARD_WACHTWOORD is leeg: het dashboard is zonder wachtwoord te lezen')
    init_db()
    bridge_job_opruimen()   # a job that expired before the restart forgets its settings
    threading.Thread(target=week_lus, daemon=True, name='weekcontrole').start()
    bron = f'met Claude ({conf.CLAUDE_MODEL})' if conf.CLAUDE_API_KEY else 'eigen berekening (geen CLAUDE_API_KEY)'
    log.info('weekcontrole: %s', bron)
    log.info('Laadplanner %s luistert op poort %s, database %s', __version__, conf.POORT, conf.DB_PAD)
    ThreadingHTTPServer(('0.0.0.0', conf.POORT), Handler).serve_forever()
