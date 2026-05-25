#!/usr/bin/env sh
set -eu

APP_DIR="${APP_DIR:-$HOME/cli-clock-v2}"
URL="${URL:-http://127.0.0.1:8080}"
USER_ID="$(id -u)"

cd "$APP_DIR"
chmod +x run.sh

python_pids="$(pgrep -f "^python3 main.py$" 2>/dev/null || true)"
if [ -n "$python_pids" ]; then
  kill $python_pids 2>/dev/null || true
  sleep 1
fi

if command -v lsof >/dev/null 2>&1; then
  pids="$(lsof -tiTCP:8080 -sTCP:LISTEN 2>/dev/null || true)"
  if [ -n "$pids" ]; then
    kill $pids 2>/dev/null || true
    sleep 1
  fi
fi

nohup ./run.sh > clock.log 2>&1 &

ready=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS "$URL/api/weather" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done

if [ "$ready" -ne 1 ]; then
  echo "Clock server did not become ready. See $APP_DIR/clock.log" >&2
  exit 1
fi

export XDG_RUNTIME_DIR="/run/user/$USER_ID"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export DISPLAY="${DISPLAY:-:0}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"

if command -v wlr-randr >/dev/null 2>&1; then
  wlr-randr --output HDMI-A-1 --mode 1280x720@60.000000 >/dev/null 2>&1 || true
fi

pids="$(pidof chromium chromium-browser chrome_crashpad_handler 2>/dev/null || true)"
if [ -n "$pids" ]; then
  kill -9 $pids 2>/dev/null || true
  sleep 2
fi

rm -rf /tmp/cli-clock-chromium-profile
setsid chromium-browser \
  --kiosk \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --disable-features=TranslateUI \
  --password-store=basic \
  --user-data-dir=/tmp/cli-clock-chromium-profile \
  --disable-gpu \
  --disable-gpu-compositing \
  --use-gl=swiftshader \
  --ozone-platform=wayland \
  --start-maximized \
  "$URL" > "$APP_DIR/chromium.log" 2>&1 < /dev/null &
