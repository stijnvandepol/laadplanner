#!/usr/bin/env bash
# Installs or updates Laadplanner with Docker Compose. Run it again to update: settings, password and data stay.
#
#   curl -fsSL https://raw.githubusercontent.com/stijnvandepol/laadplanner/main/install.sh -o install.sh
#   bash install.sh                       # asks what it needs
#   bash install.sh --yes --link bridge   # asks nothing, for rolling out
#
# Options (all optional):
#   --dir DIR          folder for the installation           (default: ./laadplanner)
#   --link LINK        homey or bridge (without Homey)       (default: homey)
#   --port PORT        port of the dashboard                 (default: 8095)
#   --password PASS    dashboard password                    (default: made for you). Other users of the machine can see
#                      it on the command line: prefer the variable LAADPLANNER_PASSWORD
#   --lat N --lon N    rough location, for the solar forecast (default: the middle of the Netherlands)
#   --version X.Y.Z    pin a version, 1.4.0 or newer         (default: latest)
#   --profile FILE     a settings export (JSON) to load, for example the same home profile for several sites
#   --devices FILE     the meter and batteries for the bridge (JSON, see docs/deploy.md); needs --profile
#   --replace-compose  replace a docker-compose.yml that was changed by hand or is from before 1.4.0 (kept as .bak)
#   --yes              ask nothing
#   --no-start         write the files, start nothing
# It never sets a battery to live: that stays a choice in the dashboard (and BRIDGE_LIVE for the bridge).
set -euo pipefail

REPO="https://raw.githubusercontent.com/stijnvandepol/laadplanner"
DIR=./laadplanner LINK="" PORT="" LAT="" LON="" VERSION="" PROFILE="" DEVICES="" YES=0 START=1 REPLACE=0
PASSWORD="${LAADPLANNER_PASSWORD:-}"

say() { printf '%s\n' "$*"; }
die() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,/^# It never/p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1; shift; continue ;;
    --no-start) START=0; shift; continue ;;
    --replace-compose) REPLACE=1; shift; continue ;;
    --help|-h) usage; exit 0 ;;
    --dir|--link|--port|--password|--lat|--lon|--version|--profile|--devices) [ $# -ge 2 ] || die "$1 needs a value" ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
  case "$1" in
    --dir) DIR=$2 ;; --link) LINK=$2 ;; --port) PORT=$2 ;; --password) PASSWORD=$2 ;; --lat) LAT=$2 ;;
    --lon) LON=$2 ;; --version) VERSION=$2 ;; --profile) PROFILE=$2 ;; --devices) DEVICES=$2 ;;
  esac
  shift 2
done

# ---------- check what was given ----------
number() { [[ "$1" =~ ^-?[0-9]{1,3}(\.[0-9]{1,8})?$ ]]; }
[ -z "$LINK" ] || [ "$LINK" = homey ] || [ "$LINK" = bridge ] || die "--link is homey or bridge"
[ -z "$PORT" ] || { [[ "$PORT" =~ ^[0-9]{1,5}$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ]; } || die "--port is a number from 1 to 65535"
[ -z "$LAT" ] || number "$LAT" || die "--lat is a number, for example 52.1"
[ -z "$LON" ] || number "$LON" || die "--lon is a number, for example 5.2"
[ -z "$VERSION" ] || [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "--version looks like 1.4.0"
if [ -n "$VERSION" ]; then
  IFS=. read -r major minor _ <<< "$VERSION"
  [ "$major" -gt 1 ] || { [ "$major" -eq 1 ] && [ "$minor" -ge 4 ]; } || die "this script needs version 1.4.0 or newer"
fi
[ -z "$PROFILE" ] || [ -r "$PROFILE" ] || die "cannot read $PROFILE"
[ -z "$DEVICES" ] || [ -r "$DEVICES" ] || die "cannot read $DEVICES"
[ -z "$DEVICES" ] || [ -n "$PROFILE" ] || die "--devices needs --profile: the names of the batteries come from it"
# .env and Compose give these characters a meaning of their own
[[ "$PASSWORD" =~ ^[A-Za-z0-9._~@%+=:,/!-]*$ ]] || die "use only letters, digits and ._~@%+=:,/!- in the password"

command -v curl >/dev/null || die "curl is missing"
if [ "$START" = 1 ]; then
  command -v docker >/dev/null || die "Docker is missing. On a Raspberry Pi or server: https://docs.docker.com/engine/install/"
  docker info >/dev/null 2>&1 || die "Docker does not answer. Is it running, and may this user use it (try sudo)?"
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing: https://docs.docker.com/compose/install/"
fi
case "$(uname -m)" in x86_64|amd64|aarch64|arm64) ;; *) die "$(uname -m) is not supported: a 64-bit system is needed" ;; esac
# a 64-bit processor with a 32-bit system on it (some Raspberry Pi's)
[ "$(getconf LONG_BIT 2>/dev/null || echo 64)" = 64 ] || die "this is a 32-bit system: install the 64-bit version of it"

ask() { # ask VAR "question" default
  local answer=""
  if [ "$YES" = 0 ] && { : < /dev/tty; } 2>/dev/null; then printf '%s [%s]: ' "$2" "$3" > /dev/tty; read -r answer < /dev/tty || true; fi
  printf -v "$1" '%s' "${answer:-$3}"
}
random() { LC_ALL=C tr -dc 'A-HJ-NP-Za-km-z2-9' < <(head -c 4096 /dev/urandom) | head -c "$1" || true; }

# New, or was something installed here before? A first run that stopped halfway leaves .setup-pending: it is finished.
NEW=0
if [ -f "$DIR/.setup-pending" ]; then NEW=1
elif [ ! -e "$DIR/.env" ] && [ ! -e "$DIR/docker-compose.yml" ] && [ ! -e "$DIR/data" ]; then NEW=1; fi
if [ "$NEW" = 1 ] && [ ! -f "$DIR/.env" ]; then
  [ -n "$LINK" ] || { ask LINK "Do you use Homey, or the bridge without Homey? (homey/bridge)" homey; say "Link: $LINK (another one: --link)"; }
  [ "$LINK" = homey ] || [ "$LINK" = bridge ] || die "answer homey or bridge"
fi

mkdir -p "$DIR"; cd "$DIR"
[ -z "$PROFILE" ] || case "$PROFILE" in /*) ;; *) PROFILE="$OLDPWD/$PROFILE" ;; esac
[ -z "$DEVICES" ] || case "$DEVICES" in /*) ;; *) DEVICES="$OLDPWD/$DEVICES" ;; esac

# ---------- docker-compose.yml ----------
REF=main; [ -z "$VERSION" ] || REF="v$VERSION"
if [ -n "${LAADPLANNER_COMPOSE:-}" ]; then cp "$LAADPLANNER_COMPOSE" docker-compose.yml.new   # from a checkout
else curl -fsSL "$REPO/$REF/docker-compose.yml" -o docker-compose.yml.new || die "cannot fetch docker-compose.yml"; fi
sum() { cksum < "$1"; }
STRANGE=""
if [ -f docker-compose.yml ] && ! cmp -s docker-compose.yml docker-compose.yml.new; then
  # only a file this script wrote itself is renewed without asking: another one may hold your own folders and ports
  [ "$(sum docker-compose.yml)" = "$(cat .compose-sum 2>/dev/null)" ] || STRANGE=1
  if [ "$REPLACE" = 0 ] && [ -n "$STRANGE" ]; then
    rm -f docker-compose.yml.new
    die "docker-compose.yml was changed by hand or is from before 1.4.0. Nothing is changed. Look at the differences with
$REPO/$REF/docker-compose.yml
and run this again with --replace-compose: it puts the new file there, keeps yours as .bak and starts nothing yet"
  fi
  OLD="docker-compose.yml.$(date +%Y%m%d-%H%M%S).bak"
  cp docker-compose.yml "$OLD"
  say "docker-compose.yml is renewed; the old one is $OLD"
fi
# to be looked at before the first start; noted before the file is replaced, so a run that is cut off cannot forget it
[ -z "$STRANGE" ] || date -u +%Y-%m-%dT%H:%M:%S > .compose-check
mv docker-compose.yml.new docker-compose.yml
sum docker-compose.yml > .compose-sum

# ---------- .env ----------
value() { [ ! -f .env ] || sed -n "s/^$1=//p" .env | tail -n 1; }
if [ -f .env ] || [ "$NEW" = 0 ]; then
  if [ "$NEW" = 1 ]; then
    say "Finishing the installation that was started here before."
    PASSWORD="$(value DASHBOARD_WACHTWOORD)"; GIVEN=0
    LINK=homey; [ "$(value COMPOSE_PROFILES)" != bridge ] || LINK=bridge
  elif [ -f .env ]; then say "Existing installation: .env (password, token, choices) stays as it is."
  else
    # the token is in the database: a new one here would lock out the link that works now
    ( umask 077; say "# Made by install.sh. Password and token: see docs/settings.md" > .env )
    say "Existing installation without .env: its token stays. Set DASHBOARD_WACHTWOORD in $(pwd)/.env if you have none."
  fi
  if [ -z "$(value COMPOSE_PROFILES)" ] && [ -n "$(value BRIDGE_TOKEN)" ]; then
    say "Do you use the bridge? From version 1.4.0 it needs the line COMPOSE_PROFILES=bridge in .env."
  fi
  if [ -n "$VERSION" ]; then
    rm -f .env.new
    ( umask 077; { grep -v '^LAADPLANNER_VERSION=' .env || true; printf 'LAADPLANNER_VERSION=%s\n' "$VERSION"; } > .env.new )
    mv .env.new .env
  fi
else
  PORT="${PORT:-8095}"
  GIVEN=1; [ -n "$PASSWORD" ] || { PASSWORD="$(random 16)"; GIVEN=0; }
  TOKEN="$(random 40)"
  [ ${#TOKEN} -eq 40 ] && [ ${#PASSWORD} -ge 1 ] || die "could not make a token"
  : > .setup-pending
  ( umask 077
    {
      say "# Made by install.sh. Keep this file to yourself."
      say "DASHBOARD_WACHTWOORD=$PASSWORD"
      say "DASHBOARD_TOKEN=$TOKEN"
      say "LAADPLANNER_PORT=$PORT"
      [ -z "$VERSION" ] || say "LAADPLANNER_VERSION=$VERSION"
      [ -z "$LAT" ] || say "DASHBOARD_LAT=$LAT"
      [ -z "$LON" ] || say "DASHBOARD_LON=$LON"
      if [ "$LINK" = bridge ]; then
        say "COMPOSE_PROFILES=bridge"
        say "BRIDGE_LIVE=0"
        # on Linux the bridge sits on the host's network, so it can search for batteries; Docker Desktop cannot
        if [ "$(uname -s)" = Linux ] && ! docker info 2>/dev/null | grep -q 'Docker Desktop'; then
          say "BRIDGE_NETWORK=host"
          say "BRIDGE_URL=http://127.0.0.1:$PORT"
        fi
      fi
    } > .env )
fi
if [ -f .compose-check ] && [ -z "$STRANGE" ]; then   # replaced in an earlier run: started by hand since?
  CREATED="$(docker inspect -f '{{.Created}}' "$(docker compose ps -a -q laadplanner 2>/dev/null)" 2>/dev/null || true)"
  if [[ "$CREATED" > "$(cat .compose-check)" ]]; then rm -f .compose-check
  else STRANGE=1; OLD="$(ls -t docker-compose.yml.*.bak 2>/dev/null | head -n 1 || true)"; OLD="${OLD:-your old file}"; fi
fi
if [ -n "$STRANGE" ]; then   # its folders and ports may be needed: starting now could begin with an empty database
  say "Not started yet. Put your own folders and ports from $OLD back in $(pwd)/docker-compose.yml, then:
  docker compose pull && docker compose up -d --force-recreate"   # without force Docker may keep the old container
  exit 0
fi
[ "$START" = 1 ] || { say "Files are ready in $(pwd). Start with: docker compose up -d"; exit 0; }

# ---------- start ----------
PORT="$(value LAADPLANNER_PORT)"; PORT="${PORT:-8095}"
[ -n "${LAADPLANNER_NO_PULL:-}" ] || docker compose pull --quiet
docker compose up -d
URL="http://127.0.0.1:$PORT"
say "Waiting for the dashboard..."
for i in $(seq 60); do curl -fsS -m 3 "$URL/health" >/dev/null 2>&1 && break; [ "$i" -lt 60 ] || die "the dashboard does not answer; see: docker compose logs"; sleep 1; done

# change something through the dashboard's own API: post PATH FILE. The password goes in through stdin, so it is not
# visible in the list of processes.
post() {
  printf 'user = "x:%s"\n' "$PASSWORD" | curl -fsS -m 20 -K - -H 'Content-Type: application/json' -H 'X-Laadplanner: 1' \
    --data-binary "@$2" "$URL$1" >/dev/null
}
# set up in the dashboard already (after --no-start, say)? Then it is an existing installation.
if [ "$NEW" = 1 ]; then
  STATE="$(printf 'user = "x:%s"\n' "$PASSWORD" | curl -fsS -m 20 -K - "$URL/api/wizard")" || die "cannot see whether this installation was set up already. It runs, and nothing is changed; run this again"
  case "$STATE" in *'"bevestigd":true'*)
    # confirmed by the profile this script loaded itself in a run that then stopped at the devices: go on with those
    if [ -n "$DEVICES" ] && grep -q profile .setup-pending && printf 'user = "x:%s"\n' "$PASSWORD" | curl -fsS -m 20 -K - "$URL/api/bridge" | grep -q '"config":null'
    then PROFILE=""; say "The profile was loaded before."
    else NEW=0; say "This installation was set up already: its settings stay."; fi ;;
  esac
fi
if [ "$NEW" = 1 ]; then   # the wizard starts with the link that was chosen here
  printf '{"route":"%s"}' "$LINK" > .post.tmp
  post /api/wizard .post.tmp || true      # a version from before the wizard
  rm -f .post.tmp
fi
if [ -n "$PROFILE" ]; then
  if [ "$NEW" = 1 ]; then
    { printf '{"importeer":'; cat "$PROFILE"; printf '}'; } > .profile.tmp
    post /api/instellingen .profile.tmp || { rm -f .profile.tmp; die "the profile was refused; the rest runs. Run this again with a good file, or without --profile"; }
    rm -f .profile.tmp
    echo profile > .setup-pending
    say "Profile loaded."
  else say "Existing installation: --profile is skipped, so your settings stay."; fi
fi
if [ -n "$DEVICES" ]; then
  if [ "$NEW" = 1 ]; then
    post /api/v1/bridge "$DEVICES" || die "the devices in $DEVICES were refused (a name or setting is wrong). The rest runs: correct the file and run this again, or fill them in on the tab Start"
    say "Devices loaded: test each of them on the tab Start."
  else say "Existing installation: --devices is skipped, so your devices stay."; fi
fi

rm -f .setup-pending
HOST="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
say ""
say "Laadplanner runs: http://${HOST:-localhost}:$PORT"
if [ "$NEW" = 1 ]; then
  say "User name: anything. Password: $([ "$GIVEN" = 1 ] && say 'the one you gave' || say "$PASSWORD")  (also in $(pwd)/.env)"
  say "Open the address: the wizard takes you through the rest. Nothing is commanded until you choose that."
fi
