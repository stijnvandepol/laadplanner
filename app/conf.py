"""Settings from the environment, read once at start."""

import os
import os.path

from planner import week
from planner.timeutil import get_tz

# ---------------------------------------------------------------------
# Instellingen
# ---------------------------------------------------------------------
TOKEN = os.environ.get('DASHBOARD_TOKEN', '')   # empty: generated at the first start and kept in the database

TOKEN_FROM_ENV = bool(TOKEN)

# the address Homey uses to reach the container; empty = taken from the address the browser used
PUBLIC_URL = os.environ.get('DASHBOARD_URL', '').rstrip('/')

# the Homey script that the container hands out, with URL and token filled in
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT_PATH = next(
    (p for p in (os.path.join(_APP_DIR, 'Accu-Uitvoerder.js'),
                 os.path.join(_APP_DIR, '..', 'homey', 'Accu-Uitvoerder.js')) if os.path.isfile(p)),
    os.path.join(_APP_DIR, 'Accu-Uitvoerder.js'))

# wachtwoord voor het dashboard (de browser vraagt erom); leeg = iedereen op het netwerk kan meekijken
WACHTWOORD = os.environ.get('DASHBOARD_WACHTWOORD', '')

DB_PAD = os.environ.get('DASHBOARD_DB', '/data/accu.db')

POORT = int(os.environ.get('DASHBOARD_PORT', '8080'))

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')

TZ = get_tz('Europe/Amsterdam')

# ligging, alleen voor de zonnestand (nachtwaarden van de omvormer wegfilteren); standaard midden-Nederland
LAT = float(os.environ.get('DASHBOARD_LAT', '52.1'))

LON = float(os.environ.get('DASHBOARD_LON', '5.2'))

MAX_BODY = 4 * 1024 * 1024        # 4 MB

ONTVANGST_OUD_MIN = 30            # langer niets van Homey gehoord: /health waarschuwt

VOORSPELLING_DAGEN = 400          # zo lang blijven oude voorspellingen bewaard

# ---------------------------------------------------------------------
# Schaduwmodus: de container maakt zelf een plan en vergelijkt dat met dat van Homey
# ---------------------------------------------------------------------
SCHADUW_AAN = os.environ.get('DASHBOARD_SCHADUW', '1') != '0'

STUURT_MAX_MIN = 20   # zo lang na de laatste stap geldt de container als degene die stuurt

# ---------------------------------------------------------------------
# Wekelijkse controle: terugblik, weekvoorspelling en instellingen bijstellen
# ---------------------------------------------------------------------
CLAUDE_API_KEY = os.environ.get('CLAUDE_API_KEY', '')        # leeg = eigen berekening

CLAUDE_MODEL = os.environ.get('CLAUDE_MODEL', '') or week.DEFAULT_MODEL

WEEK_INTERVAL_S = 300

FOUT_SAMEN_S = 120   # een fout van dezelfde run als de ontvangst hoort daar nog bij

# ---------------------------------------------------------------------
# Instellingen: huishoudprofiel, planner-instellingen, export/import en voorbeeldprofielen
# ---------------------------------------------------------------------
PROFIELEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'profiles')

LEVERANCIERS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'presets', 'leveranciers.json')
ACCU_PRESETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'presets', 'accus.json')
