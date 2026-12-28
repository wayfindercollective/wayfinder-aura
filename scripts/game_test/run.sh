#!/usr/bin/env bash
# run.sh sdl2|sdl3|glfw|proton  texts|games|repeat|say TEXT
# XKB_DEFAULT_LAYOUT=es run.sh ...   the same with a Spanish keyboard
#
# Tests Aura's real game path (wayfinder_main._inject_into_game_chat) on a Steam
# Deck without a game, an account or the screen: a game-like window runs inside a
# hidden gamescope, SteamOS Game Mode's compositor, and this checkout's code types
# and pastes into it with the installed Flatpak's Python and xdotool. The Aura
# that is running is not touched. See docs/GAME-TESTING.md.
set -u
KIND=$1 MODE=$2 HERE=$(cd "$(dirname "$0")" && pwd) REPO=$(cd "$(dirname "$0")/../.." && pwd)
W=$(mktemp -d "${TMPDIR:-/tmp}/aura-game-test.XXXXXX")
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}
unset WAYLAND_DISPLAY
STEAM=$HOME/.local/share/Steam
if [ "$KIND" = proton ]; then
  PROTON=${PROTON:-$(ls -d "$STEAM"/steamapps/common/Proton\ [0-9]* | sort -V | tail -1)}
  mkdir "$W/prefix"
  cat > "$W/window.sh" <<E
export STEAM_COMPAT_DATA_PATH="$W/prefix" STEAM_COMPAT_CLIENT_INSTALL_PATH="$STEAM" WINEDEBUG=-all SteamAppId=1 SteamGameId=1
exec "$STEAM/steamapps/common/SteamLinuxRuntime_sniper/run" -- "$PROTON/proton" run "${WINDOW_EXE:-$HERE/window_proton.exe}" 'Z:$W/report.json' 30
E
else
  echo "exec python3 '$HERE/window_native.py' $KIND '$W/report.json' 30" > "$W/window.sh"
fi
setsid gamescope --backend headless -W 1280 -H 800 -- \
  bash -c "echo \$DISPLAY > '$W/display'; . '$W/window.sh'" > "$W/log" 2>&1 < /dev/null &
SCOPE=$!
trap 'kill -- -$SCOPE 2>/dev/null; sleep .5; rm -rf "$W"' EXIT
for _ in $(seq 300); do [ -s "$W/report.json" ] || ! kill -0 $SCOPE 2>/dev/null || { sleep .2; continue; }; break; done
[ -s "$W/report.json" ] || { echo "$KIND: the window never came up"; tail -5 "$W/log"; exit 2; }
sleep 1
DISPLAY=$(cat "$W/display") timeout 170 flatpak run --filesystem="$W" --filesystem="$REPO:ro" \
  --env=PYTHONDONTWRITEBYTECODE=1 --command=python3 io.wayfindercollective.WayfinderAura \
  "$HERE/drive.py" "$W" "$KIND" "$MODE" "${3:-}" 2>&1 | grep -v "xauth\|pystray\|dbus-python\|FontManager\|customtkinter\|circle_shapes"
exit "${PIPESTATUS[0]}"
