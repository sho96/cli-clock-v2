from __future__ import annotations

import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


@dataclass(frozen=True)
class CityConfig:
    name: str
    lat: float
    lon: float


WEATHER_CODES: dict[int, tuple[str, str]] = {
    0: ("Clear", "sun"),
    1: ("Mainly Clear", "sun-cloud"),
    2: ("Partly Cloudy", "cloud-sun"),
    3: ("Overcast", "cloud"),
    45: ("Fog", "fog"),
    48: ("Rime Fog", "fog"),
    51: ("Light Drizzle", "drizzle"),
    53: ("Drizzle", "drizzle"),
    55: ("Heavy Drizzle", "drizzle"),
    56: ("Freezing Drizzle", "sleet"),
    57: ("Freezing Drizzle", "sleet"),
    61: ("Light Rain", "rain"),
    63: ("Rain", "rain"),
    65: ("Heavy Rain", "rain"),
    66: ("Freezing Rain", "sleet"),
    67: ("Freezing Rain", "sleet"),
    71: ("Light Snow", "snow"),
    73: ("Snow", "snow"),
    75: ("Heavy Snow", "snow"),
    77: ("Snow Grains", "snow"),
    80: ("Rain Showers", "showers"),
    81: ("Rain Showers", "showers"),
    82: ("Heavy Showers", "showers"),
    85: ("Snow Showers", "snow"),
    86: ("Heavy Snow Showers", "snow"),
    95: ("Thunderstorm", "thunder"),
    96: ("Thunderstorm With Hail", "thunder"),
    99: ("Thunderstorm With Hail", "thunder"),
}


class WeatherCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timestamp = 0.0
        self._payload: dict[str, Any] | None = None
        self._error: str | None = None

    def get(self, city: CityConfig) -> tuple[dict[str, Any] | None, str | None]:
        now = time.time()
        with self._lock:
            if self._payload and now - self._timestamp < WEATHER_TTL_SECONDS:
                return self._payload, self._error

        try:
            payload = fetch_weather(city)
            error = None
        except Exception as exc:  # noqa: BLE001 - surface cleanly to the display.
            payload = None
            error = str(exc)

        with self._lock:
            if payload:
                self._payload = payload
                self._timestamp = now
                self._error = None
                return payload, None
            self._error = error
            return self._payload, error


weather_cache = WeatherCache()


class DeskClockServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def server_bind(self) -> None:
        # Avoid http.server's reverse DNS lookup, which can stall on offline Pis.
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(self.server_address)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def load_env(path: Path = ENV_PATH) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


SETTINGS = load_env()
HOST = os.getenv("HOST") or SETTINGS.get("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT") or SETTINGS.get("PORT", "8080"))
WEATHER_TTL_SECONDS = int(os.getenv("WEATHER_TTL_SECONDS") or SETTINGS.get("WEATHER_TTL_SECONDS", "600"))


def load_city_config() -> CityConfig:
    name = os.getenv("CITY_NAME") or SETTINGS.get("CITY_NAME") or "Tokyo"
    lat = os.getenv("CITY_LAT") or SETTINGS.get("CITY_LAT")
    lon = os.getenv("CITY_LON") or SETTINGS.get("CITY_LON")

    if not lat or not lon:
        raise SystemExit("Set CITY_NAME, CITY_LAT, and CITY_LON in .env")

    try:
        return CityConfig(name=name, lat=float(lat), lon=float(lon))
    except ValueError as exc:
        raise SystemExit("CITY_LAT and CITY_LON must be numeric values") from exc


def fetch_weather(city: CityConfig) -> dict[str, Any]:
    params = {
        "latitude": city.lat,
        "longitude": city.lon,
        "timezone": "auto",
        "forecast_days": 2,
        "current": (
            "temperature_2m,apparent_temperature,weather_code,precipitation,"
            "wind_speed_10m,wind_direction_10m,is_day"
        ),
        "daily": "temperature_2m_max,temperature_2m_min,weather_code",
        "hourly": "temperature_2m,precipitation_probability,weather_code",
    }
    url = f"{OPEN_METEO_URL}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": "cli-clock-v2/1.0"})

    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Weather request failed: {exc.reason}") from exc

    data = json.loads(raw)
    hourly = build_hourly_forecast(data.get("hourly", {}))
    current_code = int(data.get("current", {}).get("weather_code", 0))
    daily = data.get("daily", {})

    return {
        "city": {"name": city.name, "lat": city.lat, "lon": city.lon},
        "updatedAt": datetime.now().isoformat(timespec="seconds"),
        "timezone": data.get("timezone", ""),
        "current": {
            "temperature": round_float(data.get("current", {}).get("temperature_2m")),
            "apparentTemperature": round_float(data.get("current", {}).get("apparent_temperature")),
            "weatherCode": current_code,
            "weatherText": weather_text(current_code),
            "weatherIcon": weather_icon(current_code, data.get("current", {}).get("is_day", 1)),
            "precipitation": round_float(data.get("current", {}).get("precipitation")),
            "windSpeed": round_float(data.get("current", {}).get("wind_speed_10m")),
            "windDirection": round_float(data.get("current", {}).get("wind_direction_10m")),
            "windCompass": wind_compass(data.get("current", {}).get("wind_direction_10m")),
        },
        "today": {
            "high": round_float(first_value(daily.get("temperature_2m_max"))),
            "low": round_float(first_value(daily.get("temperature_2m_min"))),
            "weatherText": weather_text(int(first_value(daily.get("weather_code")) or current_code)),
            "weatherIcon": weather_icon(int(first_value(daily.get("weather_code")) or current_code), 1),
        },
        "hourly": hourly[:12],
    }


def build_hourly_forecast(hourly: dict[str, list[Any]]) -> list[dict[str, Any]]:
    times = hourly.get("time", [])
    temperatures = hourly.get("temperature_2m", [])
    rain_chances = hourly.get("precipitation_probability", [])
    codes = hourly.get("weather_code", [])
    now = datetime.now()
    forecast: list[dict[str, Any]] = []

    for index, stamp in enumerate(times):
        try:
            forecast_time = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if forecast_time < now:
            continue
        code = int(codes[index]) if index < len(codes) and codes[index] is not None else 0
        forecast.append(
            {
                "time": forecast_time.strftime("%H:%M"),
                "temperature": round_float(temperatures[index] if index < len(temperatures) else None),
                "rainChance": rain_chances[index] if index < len(rain_chances) else None,
                "weatherText": weather_text(code),
                "weatherIcon": weather_icon(code, 1),
            }
        )
    return forecast


def first_value(values: Any) -> Any:
    return values[0] if isinstance(values, list) and values else None


def round_float(value: Any) -> float | None:
    return round(float(value), 1) if value is not None else None


def wind_compass(degrees: Any) -> str:
    if degrees is None:
        return "--"
    directions = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    index = round(float(degrees) / 45) % len(directions)
    return directions[index]


def weather_text(code: int) -> str:
    return WEATHER_CODES.get(code, ("Unknown", "cloud"))[0]


def weather_icon(code: int, is_day: int | bool = 1) -> str:
    name = WEATHER_CODES.get(code, ("Unknown", "cloud"))[1]
    if name == "sun" and not is_day:
        return "moon"
    if name in {"sun-cloud", "cloud-sun"} and not is_day:
        return "moon-cloud"
    return name


def json_response(handler: BaseHTTPRequestHandler, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class ClockHandler(BaseHTTPRequestHandler):
    city = load_city_config()

    def log_message(self, format: str, *args: Any) -> None:
        print(f"{self.address_string()} - {format % args}", file=sys.stderr)

    def do_HEAD(self) -> None:
        if self.path == "/" or self.path.startswith("/?"):
            body = INDEX_HTML.replace("__CITY_NAME__", html_escape(self.city.name)).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_GET(self) -> None:
        if self.path == "/" or self.path.startswith("/?"):
            self.send_html()
            return
        if self.path.startswith("/api/weather"):
            payload, error = weather_cache.get(self.city)
            if payload:
                json_response(self, {**payload, "stale": error is not None, "error": error})
                return
            json_response(self, {"error": error or "Weather unavailable"}, HTTPStatus.BAD_GATEWAY)
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def send_html(self) -> None:
        body = INDEX_HTML.replace("__CITY_NAME__", html_escape(self.city.name)).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def html_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#x27;")
    )


INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Desk Clock</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #0d1116;
      --panel: rgba(255, 255, 255, 0.075);
      --panel-strong: rgba(255, 255, 255, 0.13);
      --text: #f4f7fb;
      --muted: #9aa7b7;
      --line: rgba(255, 255, 255, 0.14);
      --blue: #5bc0eb;
      --green: #75e3a1;
      --amber: #ffd166;
      --rose: #ef476f;
    }

    * { box-sizing: border-box; }

    body {
      min-height: 100vh;
      margin: 0;
      overflow: hidden;
      background:
        radial-gradient(circle at 20% 0%, rgba(91, 192, 235, 0.18), transparent 30rem),
        linear-gradient(135deg, #0d1116 0%, #151b22 48%, #101316 100%);
      color: var(--text);
      font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }

    main {
      display: grid;
      grid-template-columns: minmax(0, 1.1fr) minmax(340px, 0.9fr);
      gap: clamp(18px, 3vw, 42px);
      height: 100vh;
      padding: clamp(18px, 4vw, 52px);
    }

    .clock-panel,
    .weather-panel {
      min-width: 0;
      border: 1px solid var(--line);
      background: var(--panel);
      box-shadow: 0 24px 70px rgba(0, 0, 0, 0.38);
      backdrop-filter: blur(22px);
    }

    .clock-panel {
      display: grid;
      grid-template-rows: auto auto auto 1fr;
      gap: 12px;
      padding: clamp(26px, 5vw, 64px);
      border-radius: 28px;
    }

    .weather-panel {
      display: grid;
      grid-template-rows: minmax(0, 1fr);
      gap: 18px;
      padding: clamp(20px, 3vw, 34px);
      border-radius: 24px;
      overflow: hidden;
    }

    .location {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 18px;
      color: var(--muted);
      font-size: clamp(18px, 2.2vw, 28px);
      font-weight: 650;
    }

    .pulse {
      width: 12px;
      height: 12px;
      border-radius: 999px;
      background: var(--green);
      box-shadow: 0 0 0 8px rgba(117, 227, 161, 0.12);
      flex: 0 0 auto;
    }

    .time {
      align-self: center;
      margin: 0;
      font-size: clamp(82px, 16vw, 220px);
      font-weight: 780;
      line-height: 0.86;
      letter-spacing: 0;
      font-variant-numeric: tabular-nums;
    }

    .seconds {
      color: var(--blue);
      font-size: 0.34em;
      vertical-align: super;
      margin-left: 0.03em;
    }

    .date {
      color: var(--muted);
      font-size: clamp(24px, 4vw, 54px);
      font-weight: 680;
      line-height: 1.1;
    }

    .clock-weather {
      display: grid;
      grid-template-columns: minmax(0, 1.15fr) minmax(260px, 0.85fr);
      gap: 14px;
      align-items: stretch;
      align-self: stretch;
      padding: 18px;
      border-radius: 20px;
      background: rgba(255, 255, 255, 0.055);
      border: 1px solid rgba(255, 255, 255, 0.1);
    }

    .current {
      display: grid;
      grid-template-columns: auto minmax(0, 1fr);
      align-items: center;
      gap: 14px;
      min-width: 0;
    }

    .icon {
      width: 92px;
      height: 92px;
      color: var(--amber);
    }

    .temp {
      font-size: clamp(54px, 7vw, 96px);
      line-height: 0.9;
      font-weight: 760;
      font-variant-numeric: tabular-nums;
    }

    .condition {
      margin-top: 8px;
      color: var(--muted);
      font-size: clamp(18px, 2vw, 26px);
      font-weight: 650;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .wind {
      margin-top: 8px;
      color: var(--blue);
      font-size: clamp(22px, 2.5vw, 34px);
      font-weight: 760;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }

    .range {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
    }

    .metric {
      display: flex;
      flex-direction: column;
      justify-content: center;
      padding: 18px;
      border-radius: 18px;
      background: var(--panel-strong);
      border: 1px solid var(--line);
    }

    .metric span {
      display: block;
      color: var(--muted);
      font-size: 14px;
      font-weight: 760;
      text-transform: uppercase;
    }

    .metric strong {
      display: block;
      margin-top: 8px;
      font-size: clamp(30px, 4vw, 48px);
      font-variant-numeric: tabular-nums;
    }

    .hourly {
      display: grid;
      grid-auto-rows: minmax(54px, 1fr);
      gap: 10px;
      min-height: 0;
      overflow: hidden;
    }

    .hour {
      display: grid;
      grid-template-columns: 64px 38px 1fr auto;
      align-items: center;
      gap: 12px;
      min-height: 0;
      padding: 9px 12px;
      border-radius: 16px;
      background: rgba(255, 255, 255, 0.055);
      border: 1px solid rgba(255, 255, 255, 0.09);
      font-weight: 720;
    }

    .hour svg {
      width: 30px;
      height: 30px;
      color: var(--amber);
    }

    .hour .rain {
      color: var(--blue);
      font-size: 15px;
      text-align: right;
      font-variant-numeric: tabular-nums;
    }

    .hour .hour-temp {
      font-size: 20px;
      font-variant-numeric: tabular-nums;
    }

    .status {
      color: var(--muted);
      font-size: 16px;
      font-weight: 650;
    }

    @media (min-width: 900px) and (max-height: 800px) {
      main {
        grid-template-columns: minmax(0, 1.25fr) minmax(430px, 0.75fr);
        gap: 18px;
        padding: 18px;
      }

      .clock-panel {
        grid-template-rows: auto auto auto 1fr;
        gap: 8px;
        padding: 26px 38px;
        border-radius: 22px;
      }

      .weather-panel {
        gap: 0;
        padding: 18px;
        border-radius: 22px;
      }

      .location {
        font-size: 30px;
      }

      .pulse {
        width: 16px;
        height: 16px;
        box-shadow: 0 0 0 10px rgba(117, 227, 161, 0.12);
      }

      .time {
        align-self: center;
        margin-top: 0;
        font-size: clamp(142px, 14.8vw, 190px);
        line-height: 0.88;
      }

      .seconds {
        font-size: 0.32em;
      }

      .date {
        font-size: 36px;
      }

      .clock-weather {
        grid-template-columns: minmax(0, 1.1fr) minmax(260px, 0.9fr);
        gap: 12px;
        padding: 16px;
        min-height: 260px;
      }

      .current {
        gap: 14px;
      }

      .icon {
        width: 94px;
        height: 94px;
      }

      .temp {
        font-size: 72px;
      }

      .condition {
        margin-top: 3px;
        font-size: 26px;
      }

      .wind {
        margin-top: 8px;
        font-size: 31px;
      }

      .range {
        gap: 10px;
      }

      .metric {
        padding: 16px 14px;
        border-radius: 16px;
      }

      .metric span {
        font-size: 17px;
      }

      .metric strong {
        margin-top: 8px;
        font-size: 43px;
      }

      .hourly {
        grid-auto-rows: minmax(96px, 1fr);
        gap: 10px;
      }

      .hour {
        grid-template-columns: 88px 52px 1fr 64px;
        gap: 16px;
        padding: 12px 16px;
        border-radius: 14px;
        font-size: 31px;
      }

      .hour svg {
        width: 40px;
        height: 40px;
      }

      .hour .hour-temp {
        font-size: 36px;
      }

      .hour .rain {
        font-size: 29px;
      }
    }

    @media (max-width: 760px), (max-height: 520px) {
      body { overflow: auto; }
      main {
        grid-template-columns: 1fr;
        height: auto;
        min-height: 100vh;
      }
      .clock-panel { min-height: 44vh; }
      .weather-panel { min-height: 52vh; }
      .clock-weather { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <main>
    <section class="clock-panel" aria-label="Clock">
      <div class="location">
        <span id="city">__CITY_NAME__</span>
        <span class="pulse" aria-hidden="true"></span>
      </div>
      <div class="date" id="date">Loading date</div>
      <div class="time-wrap">
        <div class="time"><span id="hours">--</span><span class="seconds" id="seconds">--</span></div>
      </div>

      <div class="clock-weather">
        <div class="current">
          <div id="current-icon" class="icon"></div>
          <div>
            <div class="temp" id="current-temp">--℃</div>
            <div class="condition" id="condition">Loading weather</div>
            <div class="wind" id="wind">Wind --</div>
          </div>
        </div>

        <div class="range">
          <div class="metric"><span>High</span><strong id="high">--℃</strong></div>
          <div class="metric"><span>Low</span><strong id="low">--℃</strong></div>
        </div>
      </div>
    </section>

    <section class="weather-panel" aria-label="Weather">
      <div class="hourly" id="hourly">
        <div class="status">Loading hourly forecast</div>
      </div>
    </section>
  </main>

  <script>
    const icons = {
      sun: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>',
      moon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M20.3 14.7A8.5 8.5 0 0 1 9.3 3.7 8.5 8.5 0 1 0 20.3 14.7Z"/></svg>',
      cloud: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 19H8a5 5 0 1 1 1.1-9.88A6.5 6.5 0 0 1 21 13a3.5 3.5 0 0 1-3.5 6Z"/></svg>',
      'sun-cloud': '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="8" cy="8" r="3"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4"/><path d="M17.5 20H9a4.5 4.5 0 1 1 1-8.9A5.5 5.5 0 0 1 21 14.5 3.5 3.5 0 0 1 17.5 20Z"/></svg>',
      'cloud-sun': '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="7.5" cy="7.5" r="3"/><path d="M7.5 1.5v1.8M1.5 7.5h1.8M3.2 3.2l1.2 1.2"/><path d="M17.5 20H9a4.5 4.5 0 1 1 1-8.9A5.5 5.5 0 0 1 21 14.5 3.5 3.5 0 0 1 17.5 20Z"/></svg>',
      'moon-cloud': '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M13 3.5a7 7 0 0 0 5.7 10.9"/><path d="M17.5 20H9a4.5 4.5 0 1 1 1-8.9A5.5 5.5 0 0 1 21 14.5 3.5 3.5 0 0 1 17.5 20Z"/></svg>',
      fog: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 15H8a5 5 0 1 1 1.1-9.88A6.5 6.5 0 0 1 21 9a3.5 3.5 0 0 1-3.5 6ZM4 18h16M6 21h12"/></svg>',
      drizzle: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 15H8a5 5 0 1 1 1.1-9.88A6.5 6.5 0 0 1 21 9a3.5 3.5 0 0 1-3.5 6Z"/><path d="m8 19-1 2m5-2-1 2m5-2-1 2"/></svg>',
      rain: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 15H8a5 5 0 1 1 1.1-9.88A6.5 6.5 0 0 1 21 9a3.5 3.5 0 0 1-3.5 6Z"/><path d="m7 19-1 2m6-2-1 2m6-2-1 2"/></svg>',
      showers: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 15H8a5 5 0 1 1 1.1-9.88A6.5 6.5 0 0 1 21 9a3.5 3.5 0 0 1-3.5 6Z"/><path d="M8 19h.01M12 21h.01M16 19h.01"/></svg>',
      sleet: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 15H8a5 5 0 1 1 1.1-9.88A6.5 6.5 0 0 1 21 9a3.5 3.5 0 0 1-3.5 6Z"/><path d="m8 19-1 2m5-1h.01m5-1-1 2"/></svg>',
      snow: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 15H8a5 5 0 1 1 1.1-9.88A6.5 6.5 0 0 1 21 9a3.5 3.5 0 0 1-3.5 6Z"/><path d="M8 19h.01M12 21h.01M16 19h.01"/></svg>',
      thunder: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17.5 15H8a5 5 0 1 1 1.1-9.88A6.5 6.5 0 0 1 21 9a3.5 3.5 0 0 1-3.5 6Z"/><path d="m13 16-3 5h4l-2 3"/></svg>'
    };

    function formatTemp(value) {
      return value === null || value === undefined ? '--℃' : `${Math.round(value)}℃`;
    }

    function formatWind(speed, compass) {
      if (speed === null || speed === undefined) return 'Wind --';
      const roundedSpeed = Math.round(speed);
      return `Wind ${roundedSpeed} km/h ${compass || '--'}`;
    }

    function updateClock() {
      const now = new Date();
      document.getElementById('hours').textContent = new Intl.DateTimeFormat([], {
        hour: '2-digit',
        minute: '2-digit',
        hour12: false
      }).format(now);
      document.getElementById('seconds').textContent = String(now.getSeconds()).padStart(2, '0');
      document.getElementById('date').textContent = new Intl.DateTimeFormat([], {
        weekday: 'long',
        year: 'numeric',
        month: 'long',
        day: 'numeric'
      }).format(now);
    }

    function renderIcon(target, name) {
      target.innerHTML = icons[name] || icons.cloud;
    }

    async function loadWeather() {
      try {
        const response = await fetch('/api/weather', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Weather unavailable');

        document.getElementById('city').textContent = data.city.name;
        document.getElementById('current-temp').textContent = formatTemp(data.current.temperature);
        document.getElementById('condition').textContent = data.current.weatherText;
        document.getElementById('wind').textContent = formatWind(
          data.current.windSpeed,
          data.current.windCompass
        );
        document.getElementById('high').textContent = formatTemp(data.today.high);
        document.getElementById('low').textContent = formatTemp(data.today.low);
        renderIcon(document.getElementById('current-icon'), data.current.weatherIcon);

        const hourly = document.getElementById('hourly');
        hourly.innerHTML = data.hourly.slice(0, 6).map((item) => `
          <div class="hour">
            <span>${item.time}</span>
            <span>${icons[item.weatherIcon] || icons.cloud}</span>
            <span class="hour-temp">${formatTemp(item.temperature)}</span>
            <span class="rain">${item.rainChance ?? 0}%</span>
          </div>
        `).join('');
      } catch (error) {
        document.getElementById('condition').textContent = error.message;
      }
    }

    updateClock();
    loadWeather();
    setInterval(updateClock, 1000);
    setInterval(loadWeather, 10 * 60 * 1000);
  </script>
</body>
</html>
"""


def run() -> None:
    server = DeskClockServer((HOST, PORT), ClockHandler)

    def shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(f"Desk clock running at http://{HOST}:{PORT}")
    server.serve_forever()
    server.server_close()


if __name__ == "__main__":
    run()
