# CLI Clock v2

A Raspberry Pi desk display for the current time, date, and Open-Meteo weather.

## Configure

Edit `.env`:

```env
CITY_NAME=Tokyo
CITY_LAT=35.66779452367441
CITY_LON=139.75045708369268
```

Optional environment variables:

```env
HOST=127.0.0.1
PORT=8080
WEATHER_TTL_SECONDS=600
```

## Run

```bash
python3 main.py
```

Open:

```text
http://127.0.0.1:8080
```

For a Raspberry Pi kiosk display, start the app and open Chromium:

```bash
chromium-browser --kiosk http://127.0.0.1:8080
```

The app uses only the Python standard library. No Tkinter, no desktop GUI package, and no API key is needed.
