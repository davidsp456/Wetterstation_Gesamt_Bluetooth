import asyncio
import json
import math
import os
from datetime import datetime, timezone

import requests
from bleak import BleakClient, BleakError, BleakScanner

# BLE-Konfiguration (muss exakt zum ESP32-Sketch passen)
DEVICE_NAME = "ESP32-Wetterstation"
SERVICE_UUID = "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
CHARACTERISTIC_UUID = "beb5483e-36e1-4688-b7f5-ea07361b26a8"

# Scan- & Wartezeiten (in Sekunden)
SCAN_TIMEOUT = 15.0
CONNECT_TIMEOUT = 15.0
COOLDOWN_AFTER_SUCCESS = 5.0  # Kurz warten, bis der ESP32 sicher im Deep Sleep ist

# API-Daten für Upload (per Umgebungsvariable setzen oder lokal eintragen)
VERCEL_API_URL = os.environ.get("WEATHER_API_URL", "https://deine-api.vercel.app/api/ingest")
API_KEY = os.environ.get("WEATHER_API_KEY", "DEIN_API_KEY")

# IAQ-/AQI-Berechnung (Algorithmus basierend auf thstielow/raspi-bme680-iaq)
IAQ_PH_SLOPE = 0.03          # Feuchtigkeitskompensation (Standard aus raspi-bme680-iaq)
IAQ_HISTORY_SIZE = 144       # Rollierendes Fenster für Baseline (z. B. 144 x 30 Min. = 3 Tage)
IAQ_SCALE_500 = True         # True: 0–500 (0 = sehr gut), False: 0–100 % (100 = sehr gut)
IAQ_STATE_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "iaq_baseline.json"
)


class IAQTracker:
    """
    Berechnet einen feuchtigkeitskompensierten IAQ-/AQI-Wert aus den BME680-Rohdaten.
    Algorithmus inspiriert von thstielow/raspi-bme680-iaq, angepasst für Deep-Sleep-Intervalle
    mit persistenter Baseline-Speicherung über Neustarts hinweg.
    """

    def __init__(self, ph_slope=IAQ_PH_SLOPE, history_size=IAQ_HISTORY_SIZE, state_file=IAQ_STATE_FILE):
        self.ph_slope = ph_slope
        self.history_size = history_size
        self.state_file = state_file
        self.gas_cal_data = self._load_state()

    def _load_state(self):
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, list):
                return [float(v) for v in saved if isinstance(v, (int, float)) and v > 0][-self.history_size:]
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        return []

    def _save_state(self):
        try:
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(self.gas_cal_data, f)
        except OSError as e:
            print("Hinweis: IAQ-Baseline konnte nicht gespeichert werden:", e)

    @staticmethod
    def _absolute_humidity(temp_c: float, rel_humidity: float) -> float:
        """Absolute Luftfeuchtigkeit in g/m^3 über die Magnus-Formel."""
        rh = max(0.0, min(100.0, rel_humidity))
        sat_vapor_pressure = 6.112 * math.exp((17.62 * temp_c) / (243.12 + temp_c))
        vapor_pressure = (rh / 100.0) * sat_vapor_pressure
        return (216.7 * vapor_pressure) / (273.15 + temp_c)

    def update(self, gas_ohm: float, temp_c: float, rel_humidity: float):
        """
        Erwartet den BME680-Gaswiderstand in Ohm und gibt (iaq_percent, aqi_int) zurück:
        - iaq_percent: 0.0–100.0 % (höher = sauberere Luft)
        - aqi_int: int-Wert für die Datenbank (0–500 bei IAQ_SCALE_500=True, sonst 0–100)
        """
        if gas_ohm <= 0.0:
            return 0.0, 0

        hum_abs = self._absolute_humidity(temp_c, rel_humidity)
        comp_gas = gas_ohm * math.exp(self.ph_slope * hum_abs)

        self.gas_cal_data.append(comp_gas)
        if len(self.gas_cal_data) > self.history_size:
            self.gas_cal_data = self.gas_cal_data[-self.history_size:]
        self._save_state()

        # Mittelwert der bis zu 3 höchsten Werte als stabile Frischluft-Obergrenze
        top_values = sorted(self.gas_cal_data, reverse=True)[:3]
        gas_ceiling = sum(top_values) / len(top_values)

        ratio = min(comp_gas / gas_ceiling, 1.0)
        iaq_percent = (ratio ** 2) * 100.0

        if IAQ_SCALE_500:
            aqi_int = int(round((100.0 - iaq_percent) * 5.0))
        else:
            aqi_int = int(round(iaq_percent))

        return iaq_percent, aqi_int


iaq_tracker = IAQTracker()


def match_esp32(device, adv_data):
    """Erkennt den ESP32 zuverlässig über Service-UUID oder Gerätenamen."""
    uuids = [u.lower() for u in (adv_data.service_uuids or [])]
    if SERVICE_UUID.lower() in uuids:
        return True
    name = device.name or adv_data.local_name
    return name == DEVICE_NAME


def upload_data(data):
    temp = float(data.get("temperature", 0.0))
    humidity = float(data.get("humidity", 0.0))
    uv = float(data.get("uv", 0.0))
    pressure = float(data.get("pressure", 0.0))
    gas_ohm = float(data.get("aqi", 0.0))

    iaq_percent, aqi_int = iaq_tracker.update(gas_ohm, temp, humidity)
    data["aqi"] = aqi_int

    print("--- EMPFANGENE MESSDATEN ---")
    print(f"Luftfeuchtigkeit:  {humidity:.1f} % rF")
    print(f"UV-Index:          {uv:.1f}")
    print(f"Temperatur:        {temp:.1f} °C")
    print(f"Luftdruck:         {pressure:.1f} hPa")
    print(f"Gaswiderstand:     {gas_ohm:.1f} Ohm ({gas_ohm / 1000.0:.1f} kOhm)")
    print(f"Luftqualität:      {iaq_percent:.1f} % -> AQI: {aqi_int}\n")

    data["recorded_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    headers = {
        "Content-Type": "application/json",
        "x-api-key": API_KEY,
    }

    try:
        upload_response = requests.post(
            VERCEL_API_URL, json=data, headers=headers, timeout=10
        )

        if upload_response.status_code in [200, 201]:
            print("-> Erfolgreich an Supabase hochgeladen\n")
        else:
            print(f"-> Upload Fehler, Status Code: {upload_response.status_code}")
            print(f"Server-Antwort: {upload_response.text}\n")

    except requests.exceptions.RequestException as e:
        print("-> Fehler beim Upload an die API:", e, "\n")


async def main():
    print("Starte BLE-Datenabfrage vom ESP32...")
    print("Warte auf Bluetooth-Signal von 'ESP32-Wetterstation'...\n")

    while True:
        try:
            device = await BleakScanner.find_device_by_filter(
                match_esp32, timeout=SCAN_TIMEOUT
            )

            if device is None:
                # ESP32 befindet sich vermutlich gerade im Deep Sleep -> weiter scannen
                await asyncio.sleep(1.0)
                continue

            print(f"ESP32 gefunden ({device.address}), verbinde...")

            client = BleakClient(device, timeout=CONNECT_TIMEOUT)
            raw_bytes = None
            try:
                await client.connect()
                raw_bytes = await client.read_gatt_char(CHARACTERISTIC_UUID)
            finally:
                try:
                    if client.is_connected:
                        await client.disconnect()
                except (EOFError, BleakError, asyncio.TimeoutError, OSError):
                    # Bekannter Bug in bleak 0.22.3 + BlueZ 5.82 beim Trennen -> ignorieren
                    pass

            if raw_bytes is None:
                await asyncio.sleep(2.0)
                continue

            # Ab hier ist BLE getrennt -> der ESP32 geht sofort wieder in den Deep Sleep
            json_text = raw_bytes.decode("utf-8")
            data = json.loads(json_text)

            upload_data(data)

            print("Warte auf nächsten Messzyklus...\n")
            await asyncio.sleep(COOLDOWN_AFTER_SUCCESS)

        except json.JSONDecodeError as e:
            print("Fehler beim Parsen des JSON vom ESP32:", e)
            await asyncio.sleep(2.0)

        except (BleakError, asyncio.TimeoutError, EOFError, OSError) as e:
            print("BLE-Verbindungsfehler zum ESP32:", e)
            print("Prüfe, ob Bluetooth am Raspberry Pi aktiv ist und der ESP32 in Reichweite liegt.\n")
            await asyncio.sleep(2.0)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nBeendet.")
