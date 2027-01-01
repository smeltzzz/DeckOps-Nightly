#!/bin/bash
# DeckOps offline launch for Plutonium games, run by each game's offline script
# (DeckOps_Offline.exe through launcher_offline.sh). Always on the host.
# The game runs from DeckOps' offline Plutonium copy in its own prefix, inside Steam
# Linux Runtime like Steam's own launches: straight on the host, BO2 stalls in Game Mode
# until its console window is switched to (Deck, 2026-10-08).
# WaW MP, BO1 MP, BO2 MP and MW3 MP also host a hidden local dedicated server and join it: plain -lan
# play can't create a private match without a Plutonium account.
# Usage: lan_server.sh <mode> <game dir, game prefix> +name "<player>" [<port> <game dir, server prefix> <server args...>]
# Extra game args: CLIENT_ARGS (word-split, no spaces inside an arg).

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
J="$PROJECT_ROOT/deckops.json"
# The path goes in as an argument, not into the Python source (a ' in it broke the
# program), a null value must read as empty rather than the text "None", and the
# fields are split on a character that is not shell whitespace (a Steam folder
# with a space in its name used to split in two).
IFS=$'\037' read -r GE SR < <(python3 - "$J" 2>/dev/null <<'PY'
import json, sys
try:
    with open(sys.argv[1]) as f:
        d = json.load(f)
    print(d.get('ge_proton_version') or '', d.get('steam_root') or '', sep='\x1f')
except Exception:
    pass
PY
)
[ -n "$GE" ] && [ -n "$SR" ] || { echo "Could not read ge_proton_version or steam_root from deckops.json"; exit 1; }
PR="$SR/compatibilitytools.d/$GE/proton"
# Game and server need different prefixes: the game's waitforexitandrun waits for
# every wineserver on its prefix. The server uses the Offline launcher's prefix.
GP="$HOME/.local/share/deckops/lan_prefix"
SP="$HOME/.local/share/deckops/launcher_prefix"
MODE=$1 GAME=$2 NAME=$4; shift 4
case "$MODE" in
  t4sp|t4mp|t5sp|t5mp|t6zm|t6mp|iw5mp|iw5mp_ds) ;;
  *) echo "Unsupported offline Plutonium mode: $MODE"; exit 1 ;;
esac
PORT=$1 SGAME=$2; [ $# -ge 2 ] && shift 2
SV="$HOME/.local/share/deckops/lan/$MODE/server"
CL="$HOME/.local/share/deckops/lan/$MODE/client"
# A shared server stays up until the last game using it exits. All session
# registrations and shutdown decisions are serialized with the startup lock.
OWN_UNIT=
SESSION_FILE=
LOCK_HELD=
STATE_DIR="$HOME/.local/share/deckops/lan/$MODE"
SERVER_STATE="$STATE_DIR/server.unit"
SESSIONS="$STATE_DIR/.sessions"
# The UDP port is shared across modes: a per-mode lock lets two different
# games both see it free and start competing servers.
LOCK_FILE="$HOME/.local/share/deckops/lan/server.lock"
unsafe_server_state() {
  [ -L "$STATE_DIR" ] || [ -L "$SESSIONS" ] || [ -L "$SERVER_STATE" ]
}
unsafe_server_lock() {
  [ -L "$LOCK_FILE" ] || { [ -e "$LOCK_FILE" ] && \
    { [ ! -f "$LOCK_FILE" ] || [ "$(stat -c %h -- "$LOCK_FILE" 2>/dev/null)" != 1 ]; }; }
}
cleanup_server() {
  if unsafe_server_state; then
    echo "Refusing redirected LAN server state during cleanup"
    return
  fi
  if [ -z "$SESSION_FILE" ]; then
    [ -z "$OWN_UNIT" ] || systemctl --user stop "$OWN_UNIT" 2>/dev/null
    return
  fi
  if [ -z "$LOCK_HELD" ]; then
    unsafe_server_lock && { echo "Refusing redirected LAN server lock"; return; }
    exec 9>>"$LOCK_FILE" && flock 9 || return
  fi
  rm -f "$SESSION_FILE"
  for member in "$SESSIONS"/*; do
    [ -f "$member" ] || continue
    pid=${member##*/}; pid=${pid%%-*}
    kill -0 "$pid" 2>/dev/null || rm -f "$member"
  done
  if ! compgen -G "$SESSIONS/*" >/dev/null && [ -f "$SERVER_STATE" ]; then
    unit=$(cat "$SERVER_STATE")
    [ -z "$unit" ] || systemctl --user stop "$unit" 2>/dev/null
    rm -f "$SERVER_STATE"
  fi
  flock -u 9
  exec 9>&-
}

mkdir -p "$PROJECT_ROOT/logs" "$(dirname "$LOCK_FILE")" || exit 1
# Concurrent launches of the same mode must not truncate one another's log.
exec >>"$PROJECT_ROOT/logs/lan_$MODE.log" 2>&1
echo "$(date +%T) start $MODE $GAME${PORT:+, server on port $PORT: $*}"
unsafe_server_state && { echo "Refusing redirected LAN server state"; exit 1; }
[ -x "$PR" ] || { echo "Proton not found: $PR"; exit 1; }
# Relink the offline copies so mods added and Plutonium files updated since the install
# show up, and get the Steam Linux Runtime and the library mounts back.
# Steam's launch environment is meant for the game, not the host Python (as in prelaunch.sh).
if ! IFS=$'\037' read -r SLR MOUNTS < <(timeout 60 env -u LD_PRELOAD -u LD_LIBRARY_PATH -u PYTHONHOME -u PYTHONPATH \
  "$PROJECT_ROOT/.venv/bin/python3" "$PROJECT_ROOT/src/prelaunch.py" lan "$MODE"); then
  echo "Offline prelaunch gave no runtime settings; using existing offline files and host Proton"
  SLR=
  MOUNTS=
fi
echo "runtime: ${SLR:-none, running on the host}  mounts: ${MOUNTS:-none}"
[ -d "$CL" ] && { [ -z "$PORT" ] || [ -d "$SV" ]; } || { echo "Offline folders missing, add Offline Mode again in DeckOps"; exit 1; }

export STEAM_COMPAT_CLIENT_INSTALL_PATH="$SR"
# Steam's Stop button sends TERM: release this session's server reference.
trap cleanup_server EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# ---
# Server

# 0: listening; 1: not listening; 2: couldn't inspect. Match the local
# address, not the peer address or a substring of another port.
port_listening() {
  local sockets
  sockets=$(ss -H -uln) || return 2
  awk -v port=":$PORT" 'NF >= 5 && $(NF-1) ~ (port "$") { found=1 } END { exit !found }' <<<"$sockets"
}

unit_active() {
  systemctl --user is-active --quiet "$UNIT" || {
    echo "LAN server unit $UNIT is not active ($1); see journalctl --user -u $UNIT"
    return 1
  }
}

map_ready() {
  # Validate a single datagram from the local server. A UDP socket opens
  # before the map is loaded; any random packet is not a status response.
  timeout 1 env -u LD_PRELOAD -u LD_LIBRARY_PATH -u PYTHONHOME -u PYTHONPATH python3 - "$PORT" "$Q" <<'PY'
import socket
import sys

port, query = sys.argv[1:]
header = b'\xff' * 4
response = b'statusResponse' if query == 'getstatus' else b'infoResponse'
try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(0.8)
        sock.connect(('127.0.0.1', int(port)))
        sock.send(header + query.encode('ascii'))
        data = sock.recv(65535)
except OSError:
    sys.exit(1)
first, _, body = data.partition(b'\n')
if first.rstrip(b'\r') != header + response:
    sys.exit(1)
fields = body.split(b'\n', 1)[0].rstrip(b'\x00\r').split(b'\\')
pairs = dict(zip(fields[1::2], fields[2::2]))
sys.exit(0 if pairs.get(b'mapname', b'').strip() else 1)
PY
}

CONNECT=()
if [ -n "$PORT" ]; then
  # Plutonium MW3 has no GSC file I/O: its menu logs every class save as DCAC;class;<guid>;<n>;<picks> and
  # the class in use as DCAC;use;<guid>;<n or ->. The last of each per player comes back here as dvars,
  # ahead of the map rotation.
  if [ "$MODE" = iw5mp ]; then
    SAVED=()
    while IFS=';' read -r _ T G A B; do
      case $T in
        class) SAVED+=(+set "dcac_${G}_$A" "$B") ;;
        use) SAVED+=(+set "dcac_use_$G" "$A") ;;
      esac
    done < <(grep -a -o 'DCAC;class;[^;]*;[0-4];[^;]*\|DCAC;use;[^;]*;[-0-4]' "$SV/storage/iw5/games_mp.log" 2>/dev/null \
      | awk -F';' '{k = $2 ";" $3; if ($2 == "class") k = k ";" $4; l[k] = $0} END {for (k in l) print l[k]}')
    set -- "${SAVED[@]}" "$@"
  fi
  # A random first map each start, then the normal rotation: base-game maps for BO1, BO2 and MW3 (DLC may be
  # missing), any installed map for WaW. Only maps installed here (dcac_maps) are picked.
  case $MODE in
    t4mp) POOL='' ROT="gametype tdm map" ;;
    t5mp) POOL="mp_array mp_cracked mp_crisis mp_firingrange mp_duga mp_hanoi mp_cairo mp_havoc mp_cosmodrome mp_nuked mp_radiation mp_mountain mp_villa mp_russianbase" ROT="gametype tdm map" ;;
    t6mp) POOL="mp_la mp_dockside mp_carrier mp_drone mp_express mp_hijacked mp_meltdown mp_overflow mp_nightclub mp_raid mp_slums mp_village mp_turbine mp_socotra mp_nuketown_2020" ROT="execgts tdm.cfg map" ;;
    iw5mp) POOL="mp_alpha mp_bootleg mp_bravo mp_carbon mp_dome mp_exchange mp_hardhat mp_interchange mp_lambeth mp_mogadishu mp_paris mp_plaza2 mp_radar mp_seatown mp_underground mp_village" ROT="dsr TDM_default map" ;;
  esac
  HAVE=; PREV=; for a in "$@"; do [ "$PREV" = dcac_maps ] && HAVE=$a; PREV=$a; done
  MAP=$(if [ -z "$POOL" ]; then tr , '\n' <<<"$HAVE"; elif [ -z "$HAVE" ]; then tr ' ' '\n' <<<"$POOL"
    else tr ' ' '\n' <<<"$POOL" | grep -xF -f <(tr , '\n' <<<"$HAVE"); fi | grep . | shuf -n1)
  if [ -n "$MAP" ]; then
    ARGS=()
    for a in "$@"; do
      if [ "$a" = +map_rotate ] || [ "$a" = +start_map_rotate ]; then ARGS+=(+set sv_maprotationcurrent "$ROT $MAP"); fi
      ARGS+=("$a")
    done
    set -- "${ARGS[@]}"
  fi
  # Serialize the port check and startup. Without this lock, two launchers
  # could both observe a closed port and start competing dedicated servers.
  if ! [[ "$PORT" =~ ^[1-9][0-9]{0,4}$ ]] || [ "$PORT" -gt 65535 ]; then
    echo "Invalid LAN server port: $PORT"; exit 1
  fi
  unsafe_server_state && { echo "Refusing redirected LAN server state"; exit 1; }
  mkdir -p "$SESSIONS" || exit 1
  unsafe_server_state && { echo "Refusing redirected LAN server state"; exit 1; }
  unsafe_server_lock && { echo "Refusing redirected LAN server lock"; exit 1; }
  exec 9>>"$LOCK_FILE" && flock 9 || { echo "could not lock server startup"; exit 1; }
  LOCK_HELD=1
  port_listening
  listener_status=$?
  case $listener_status in
    0)
      # Never join or stop another mode's server based just on the port.
      UNIT=
      if [ -s "$SERVER_STATE" ]; then UNIT=$(cat "$SERVER_STATE"); fi
      if ! [[ "$UNIT" =~ ^deckops-lan-$MODE-[0-9a-f]{16}$ ]] ||
         ! systemctl --user is-active --quiet "$UNIT" 2>/dev/null; then
        echo "Port $PORT is already in use by another game/server; close it before launching $MODE"
        exit 1
      fi
      ;;
    1) ;;
    *) echo "Could not inspect the LAN server UDP listener on port $PORT"; exit 1 ;;
  esac
  if [ "$listener_status" -eq 1 ]; then
    UNIT="deckops-lan-$MODE-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
    # systemd-run with the display passed in: a headless server stalls under Proton, and in Game Mode
    # this keeps its window out of the Steam launch so gamescope never focuses it.
    # Game Mode's systemd user environment has no DISPLAY, so it is passed in.
    systemd-run --user --collect --unit="$UNIT" -p TimeoutStopSec=10 -E DISPLAY="${DISPLAY:-:0}" \
      -E WAYLAND_DISPLAY="$WAYLAND_DISPLAY" -E GAMESCOPE_WAYLAND_DISPLAY="$GAMESCOPE_WAYLAND_DISPLAY" \
      -E XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" \
      -E STEAM_COMPAT_DATA_PATH="$SP" -E STEAM_COMPAT_CLIENT_INSTALL_PATH="$SR" \
      --working-directory="$SV" \
      "$PR" run "$SV/bin/plutonium-bootstrapper-win32.exe" "$MODE" "$SGAME" -lan -dedicated +set net_port "$PORT" "$@" \
      || { echo "Could not start LAN server unit $UNIT; see journalctl --user -u $UNIT"; exit 1; }
    OWN_UNIT=$UNIT
    listener_start=$SECONDS
    for ((i=0; i<180; i++)); do
      unit_active "waiting for UDP listener" || exit 1
      port_listening
      listener_status=$?
      case $listener_status in
        0) break ;;
        1) sleep 1 ;;
        *) echo "Could not inspect the LAN server UDP listener on port $PORT"; exit 1 ;;
      esac
    done
    if [ "$listener_status" -ne 0 ]; then
      echo "LAN server did not listen on UDP port $PORT"; exit 1
    fi
    printf '%s\n' "$UNIT" > "$SERVER_STATE" || { echo "Could not record LAN server unit $UNIT"; exit 1; }
    echo "$(date +%T) server listening after $((SECONDS - listener_start))s"
  fi
  SESSION_FILE="$SESSIONS/$$-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
  : > "$SESSION_FILE" || { echo "Could not register LAN server session"; exit 1; }
  flock -u 9
  exec 9>&-
  LOCK_HELD=
  # WaW drops a +connect sent before the map loads. MW3 answers getinfo, not getstatus.
  Q=getstatus; [ "$MODE" = iw5mp ] && Q=getinfo
  MAP_READY=
  for ((i=1; i<=60; i++)); do
    unit_active "waiting for map readiness" || exit 1
    if map_ready; then
      unit_active "after map readiness probe" || exit 1
      MAP_READY=1
      break
    fi
    sleep .2
  done
  if [ -z "$MAP_READY" ]; then
    unit_active "after map readiness timeout" || exit 1
    port_listening
    case $? in
      0) echo "LAN server listened on UDP port $PORT, but did not report a ready map ($Q)" ;;
      1) echo "LAN server stopped listening on UDP port $PORT before the map was ready" ;;
      *) echo "Could not inspect the LAN server UDP listener on port $PORT" ;;
    esac
    exit 1
  fi
  echo "$(date +%T) server map up after ${i} tries"
  CONNECT=(+set deckops_lan_port "$PORT" +connect "127.0.0.1:$PORT")
fi

# ---
# Game

cd "$CL" || exit 1
export STEAM_COMPAT_DATA_PATH="$GP" STEAM_COMPAT_MOUNTS="$MOUNTS"
# Steam's own launch: the runtime's entry point, then proton waitforexitandrun
if [ -n "$SLR" ]; then RUN=("$SLR/_v2-entry-point" --verb=waitforexitandrun -- "$PR" waitforexitandrun); else RUN=("$PR" run); fi
# Plutonium's own launcher passes a fresh random -token even in LAN mode
TOKEN=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
# Returns when the game exits; staying alive here also keeps the Steam session open
"${RUN[@]}" "$CL/bin/plutonium-bootstrapper-win32.exe" "$MODE" "$GAME" -token "$TOKEN" -lan +name "$NAME" \
  $CLIENT_ARGS "${CONNECT[@]}"
status=$?
echo "$(date +%T) game closed (status $status)${PORT:+, releasing server session}"
exit "$status"
