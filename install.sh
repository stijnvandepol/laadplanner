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
#   --version X.Y.Z    pin a version                         (default: latest)
#   --profile FILE     a settings export (JSON) to load, for example the same home profile for several sites
#   --yes              ask nothing
#   --no-start         write the files, start nothing
# It never sets a battery to live: that stays a choice in the dashboard (and BRIDGE_LIVE for the bridge).
set -euo pipefail

REPO="https://raw.githubusercontent.com/stijnvandepol/laadplanner"
DIR=./laadplanner LINK="" PORT="" LAT="" LON="" VERSION="" PROFILE="" YES=0 START=1
PASSWORD="${LAADPLANNER_PASSWORD:-}"

say() { printf '%s\n' "$*"; }
die() { printf 'Stopped: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,/^# It never/p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1; shift; continue ;;
    --no-start) START=0; shift; continue ;;
    --help|-h) usage; exit 0 ;;
    --dir|--link|--port|--password|--lat|--lon|--version|--profile) [ $# -ge 2 ] || die "$1 needs a value" ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
  case "$1" in
    --dir) DIR=$2 ;; --link) LINK=$2 ;; --port) PORT=$2 ;; --password) PASSWORD=$2 ;; --lat) LAT=$2 ;;
    --lon) LON=$2 ;; --version) VERSION=$2 ;; --profile) PROFILE=$2 ;;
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
[ -z "$PROFILE" ] || [ -r "$PROFILE" ] || die "cannot read $PROFILE"
# .env and Compose give these characters a meaning of their own
[[ "$PASSWORD" =~ ^[A-Za-z0-9._~@%+=:,/!-]*$ ]] || die "use only letters, digits and ._~@%+=:,/!- in the password"

command -v curl >/dev/null || die "curl is missing"
if [ "$START" = 1 ]; then
  command -v docker >/dev/null || die "Docker is missing. On a Raspberry Pi or server: https://docs.docker.com/engine/install/"
  docker info >/dev/null 2>&1 || die "Docker does not answer. Is it running, and may this user use it (try sudo)?"
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing: https://docs.docker.com/compose/install/"
fi
case "$(uname -m)" in x86_64|amd64|aarch64|arm64) ;; *) die "$(uname -m) is not supported: a 64-bit system is needed" ;; esac

ask() { # ask VAR "question" default
  local answer=""
  if [ "$YES" = 0 ] && [ -r /dev/tty ]; then printf '%s [%s]: ' "$2" "$3" > /dev/tty; read -r answer < /dev/tty || true; fi
  printf -v "$1" '%s' "${answer:-$3}"
}
random() { LC_ALL=C tr -dc 'A-HJ-NP-Za-km-z2-9' < <(head -c 4096 /dev/urandom) | head -c "$1" || true; }

mkdir -p "$DIR"; cd "$DIR"
[ -z "$PROFILE" ] || case "$PROFILE" in /*) ;; *) PROFILE="$OLDPWD/$PROFILE" ;; esac

# ---------- docker-compose.yml ----------
REF=main; [ -z "$VERSION" ] || REF="v$VERSION"
if [ -n "${LAADPLANNER_COMPOSE:-}" ]; then cp "$LAADPLANNER_COMPOSE" docker-compose.yml.new   # from a checkout
else curl -fsSL "$REPO/$REF/docker-compose.yml" -o docker-compose.yml.new || die "cannot fetch docker-compose.yml"; fi
if [ -f docker-compose.yml ] && ! cmp -s docker-compose.yml docker-compose.yml.new; then
  cp docker-compose.yml "docker-compose.yml.$(date +%Y%m%d-%H%M%S).bak"
  say "docker-compose.yml is renewed; the old one is kept as .bak"
fi
mv docker-compose.yml.new docker-compose.yml

# ---------- .env ----------
NEW=0
if [ -f .env ]; then
  say "Existing installation: .env (password, token, choices) stays as it is."
  if ls docker-compose.yml.*.bak >/dev/null 2>&1 && ! grep -q '^COMPOSE_PROFILES=' .env && grep -q '^BRIDGE_TOKEN=.' .env; then
    say "Do you use the bridge? From version 1.4.0 it needs the line COMPOSE_PROFILES=bridge in .env."
  fi
  if [ -n "$VERSION" ]; then
    grep -v '^LAADPLANNER_VERSION=' .env > .env.new || true
    printf 'LAADPLANNER_VERSION=%s\n' "$VERSION" >> .env.new
    chmod 600 .env.new; mv .env.new .env
  fi
else
  NEW=1
  [ -n "$LINK" ] || ask LINK "Do you use Homey, or the bridge without Homey? (homey/bridge)" homey
  [ "$LINK" = homey ] || [ "$LINK" = bridge ] || die "answer homey or bridge"
  PORT="${PORT:-8095}"
  GIVEN=1; [ -n "$PASSWORD" ] || { PASSWORD="$(random 16)"; GIVEN=0; }
  TOKEN="$(random 40)"
  [ ${#TOKEN} -eq 40 ] && [ ${#PASSWORD} -ge 1 ] || die "could not make a token"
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
[ "$START" = 1 ] || { say "Files are ready in $(pwd). Start with: docker compose up -d"; exit 0; }

# ---------- start ----------
value() { sed -n "s/^$1=//p" .env | tail -n 1; }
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
if [ "$NEW" = 1 ]; then   # the wizard starts with the link that was chosen here
  printf '{"route":"%s"}' "$LINK" > .post.tmp
  post /api/wizard .post.tmp || true      # a version from before the wizard
  rm -f .post.tmp
fi
if [ -n "$PROFILE" ]; then
  if [ "$NEW" = 1 ]; then
    { printf '{"importeer":'; cat "$PROFILE"; printf '}'; } > .profile.tmp
    post /api/instellingen .profile.tmp || { rm -f .profile.tmp; die "the profile was refused; the installation runs without it"; }
    rm -f .profile.tmp
    say "Profile loaded."
  else say "Existing installation: --profile is skipped, so your settings stay."; fi
fi

HOST="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
say ""
say "Laadplanner runs: http://${HOST:-localhost}:$PORT"
if [ "$NEW" = 1 ]; then
  say "User name: anything. Password: $([ "$GIVEN" = 1 ] && say 'the one you gave' || say "$PASSWORD")  (also in $(pwd)/.env)"
  say "Open the address: the wizard takes you through the rest. Nothing is commanded until you choose that."
fi
