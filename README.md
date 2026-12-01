# ESP32 & Raspberry Pi Wetterstation (BLE + Deep Sleep)

Stromsparende Wetterstation auf Basis eines **Joy-IT NodeMCU ESP32** und eines **Raspberry Pi**. Der ESP32 liest die Sensordaten aus, stellt sie kurz per **Bluetooth Low Energy (BLE)** im JSON-Format bereit und geht danach sofort in den **Deep Sleep**. Der Raspberry Pi empfängt die Daten per BLE und lädt sie über seine normale WLAN-Verbindung an eine REST-API hoch.

## Projektstruktur

- `Wetterstation_Gesamt_Bluetooth.ino` – Arduino/ESP32-Sketch (BME680, GUVA-S12SD, BLE-Server, Deep Sleep)
- `raspberry_pi/wetterstation_blue.py` – Python-Skript für den Raspberry Pi (BLE-Empfang via `bleak` + HTTP-Upload)

## Hardware & Verkabelung (ESP32)

| Sensor | Messung | Anschluss am ESP32 |
|---|---|---|
| **BME680** | Temperatur (°C), Luftfeuchtigkeit (%), Luftdruck (hPa), Gaswiderstand (Ω) | I2C (`SDA` → GPIO 21, `SCL` → GPIO 22, `VCC` → 3,3 V, `GND` → GND) |
| **GUVA-S12SD** | UV-Index | Analog (`OUT` → GPIO 32, `VCC` → 3,3 V, `GND` → GND) |

## JSON-Datenformat (ESP32 → Raspberry Pi)

```json
{"humidity":48.2,"uv":0.0,"temperature":22.4,"pressure":1013.2,"aqi":85300.0}
```

Der ESP32 überträgt unter `"aqi"` den rohen BME680-Gaswiderstand in Ohm (Ω). Das Raspberry-Pi-Skript rechnet diesen Wert mithilfe der Feuchtigkeitskompensation und rollierenden Frischluft-Baseline (Algorithmus nach [thstielow/raspi-bme680-iaq](https://github.com/thstielow/raspi-bme680-iaq)) in einen ganzzahligen AQI-/IAQ-Wert um (Standard: `0–500` mit `0` = sehr gut; über `IAQ_SCALE_500 = False` optional auf `0–100 %` umschaltbar) und speichert die Baseline lokal in `iaq_baseline.json`.

## Einrichtung

### 1. ESP32 (Arduino IDE)
Benötigte Bibliotheken im Bibliotheksverwalter installieren:
- **Adafruit Unified Sensor**
- **Adafruit BME680 Library**

*(Die BLE-Bibliothek ist bereits im ESP32-Boardpaket enthalten.)*

Im Sketch lassen sich oben die Zeitintervalle anpassen:
- `SLEEP_SECONDS` – Deep-Sleep-Dauer zwischen Messungen (Standard: `60`, z. B. `1800` für 30 Minuten)
- `BLE_TIMEOUT_MS` – Maximale Wartezeit auf eine BLE-Verbindung (Standard: `20000` ms)

Serieller Monitor: **9600 Baud**.

### 2. Raspberry Pi
Abhängigkeiten installieren:
```bash
sudo apt update
sudo apt install python3-bleak python3-requests
```

Skript starten (API-URL und API-Key über Umgebungsvariablen übergeben oder lokal im Skript eintragen):
```bash
export WEATHER_API_URL="https://deine-api.vercel.app/api/ingest"
export WEATHER_API_KEY="DEIN_API_KEY"
python3 raspberry_pi/wetterstation_blue.py
```

## BLE-Konfiguration
- **Gerätename:** `ESP32-Wetterstation`
- **Service-UUID:** `4fafc201-1fb5-459e-8fcc-c5c9c331914b`
- **Characteristic-UUID:** `beb5483e-36e1-4688-b7f5-ea07361b26a8`
