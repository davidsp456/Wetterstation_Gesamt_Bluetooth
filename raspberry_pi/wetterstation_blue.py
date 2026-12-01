import asyncio
import json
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


def match_esp32(device, adv_data):
    """Erkennt den ESP32 zuverlässig über Service-UUID oder Gerätenamen."""
    uuids = [u.lower() for u in (adv_data.service_uuids or [])]
    if SERVICE_UUID.lower() in uuids:
        return True
    name = device.name or adv_data.local_name
    return name == DEVICE_NAME


def upload_data(data):
    print("--- EMPFANGENE MESSDATEN ---")
    print(f"Luftfeuchtigkeit:  {data.get('humidity', 0.0)} % rF")
    print(f"UV-Index:          {data.get('uv', 0.0)}")
    print(f"Temperatur:        {data.get('temperature', 0.0)} °C")
    print(f"Luftdruck:         {data.get('pressure', 0.0)} hPa")
    print(f"Luftverschmutzung: {data.get('aqi', 0.0)} kOhm\n")

    # Wandel aqi Float in Int um
    if "aqi" in data and data["aqi"] is not None:
        data["aqi"] = int(float(data["aqi"]))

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
