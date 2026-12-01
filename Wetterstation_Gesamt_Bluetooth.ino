#include <Wire.h>
#include <Adafruit_Sensor.h>
#include <Adafruit_BME680.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>
#include <esp_sleep.h>

// BLE-Konfiguration (UUIDs werden später auch im Python-Skript verwendet)
const char* DEVICE_NAME         = "ESP32-Wetterstation";
const char* SERVICE_UUID        = "4fafc201-1fb5-459e-8fcc-c5c9c331914b";
const char* CHARACTERISTIC_UUID = "beb5483e-36e1-4688-b7f5-ea07361b26a8";

// Energie- und Zeit-Einstellungen (nach Bedarf anpassbar)
const uint32_t SLEEP_SECONDS        = 60;    // Deep-Sleep-Dauer in Sekunden (z. B. 60 oder 300)
const unsigned long BLE_TIMEOUT_MS  = 20000; // Max. Wartezeit auf eine BLE-Verbindung (20 s)
const unsigned long BLE_CONN_MAX_MS = 15000; // Max. Dauer einer aktiven Verbindung (15 s)

// Sensor-Konfiguration
const int PIN_GUVA_S12SD = 32;
Adafruit_BME680 bme;
bool bmeInitialized = false;

// BLE-Objekte und Status-Flags
BLEServer* pServer                 = nullptr;
BLECharacteristic* pCharacteristic = nullptr;
BLEAdvertising* pAdvertising       = nullptr;

volatile bool deviceConnected = false;
volatile bool dataDelivered   = false;

bool wasConnected              = false;
unsigned long bleStartTime     = 0;
unsigned long connectStartTime = 0;

// Funktionsprototypen
float readUvIndexGUVA(int pin);
bool readBME680Data(float &temp, float &humidity, float &pressure, float &gas);
String buildSensorJsonAndLog();
void startBLE(const String &jsonPayload);
void enterDeepSleep();

// BLE-Callbacks
class WeatherServerCallbacks : public BLEServerCallbacks {
  void onConnect(BLEServer* server) {
    deviceConnected = true;
  }

  void onDisconnect(BLEServer* server) {
    deviceConnected = false;
  }
};

class WeatherCharacteristicCallbacks : public BLECharacteristicCallbacks {
  void onRead(BLECharacteristic* characteristic) {
    dataDelivered = true;
  }
};

void setup() {
  // CPU-Takt auf 80 MHz senken (Minimum für stabilen BLE-Betrieb -> spart Strom)
  setCpuFrequencyMhz(80);

  Serial.begin(9600);
  delay(200); // Kurze Startverzögerung für Hardware & Serial
  Serial.println();
  Serial.println("=== ESP32 Wetterstation (BLE + Deep Sleep) ===");

  // 1. Pin initialisieren
  pinMode(PIN_GUVA_S12SD, INPUT);

  // 2. I2C und BME680 mit Wiederholungsversuchen starten
  Wire.begin();
  int retries = 0;
  while (!bmeInitialized && retries < 5) {
    if (bme.begin(0x77) || bme.begin(0x76)) {
      bmeInitialized = true;
      Serial.println("BME680 erfolgreich initialisiert.");
    } else {
      Serial.println("BME680 nicht gefunden, versuche erneut...");
      retries++;
      delay(500);
    }
  }

  if (bmeInitialized) {
    bme.setTemperatureOversampling(BME680_OS_8X);
    bme.setHumidityOversampling(BME680_OS_2X);
    bme.setPressureOversampling(BME680_OS_4X);
    bme.setIIRFilterSize(BME680_FILTER_SIZE_3);
    bme.setGasHeater(320, 150);
  } else {
    Serial.println("WARNUNG: BME680 konnte nicht gestartet werden. System läuft ohne BME weiter.");
  }

  // 3. Sensoren einmalig auslesen, JSON erzeugen und im Seriellen Monitor ausgeben
  String jsonPayload = buildSensorJsonAndLog();

  // 4. BLE starten und Messwerte zum Abruf bereitstellen
  startBLE(jsonPayload);
}

void loop() {
  bool connectedNow = deviceConnected;
  unsigned long now = millis();

  // Verbindungsaufbau erkennen
  if (connectedNow && !wasConnected) {
    wasConnected = true;
    connectStartTime = now;
    Serial.println("BLE-Client verbunden.");
  }

  // Verbindungsabbau erkennen
  if (!connectedNow && wasConnected) {
    wasConnected = false;
    Serial.println("BLE-Client getrennt.");

    if (!dataDelivered) {
      // Client hat getrennt ohne Daten zu lesen -> weiter werben bis Timeout
      Serial.println("Verbindung ohne Datenabruf getrennt, starte Advertising erneut...");
      delay(100);
      BLEDevice::startAdvertising();
    }
  }

  // Daten wurden gelesen und Client ist getrennt -> sofort in Deep Sleep
  if (!connectedNow && dataDelivered) {
    Serial.println("Daten erfolgreich per BLE übertragen.");
    delay(200);
    enterDeepSleep();
  }

  // Timeout ohne Verbindung
  if (!connectedNow && (now - bleStartTime >= BLE_TIMEOUT_MS)) {
    Serial.println("Keine BLE-Verbindung innerhalb des Timeouts.");
    enterDeepSleep();
  }

  // Schutz-Timeout bei hängender Verbindung
  if (connectedNow && (now - connectStartTime >= BLE_CONN_MAX_MS)) {
    Serial.println("Verbindungs-Timeout erreicht.");
    enterDeepSleep();
  }

  delay(50); // CPU im Leerlauf schonen
}

String buildSensorJsonAndLog() {
  float uv = readUvIndexGUVA(PIN_GUVA_S12SD);

  float temp = 0.0, humidity = 0.0, press = 0.0, gas = 0.0;
  bool bmeSuccess = false;

  if (bmeInitialized) {
    bmeSuccess = readBME680Data(temp, humidity, press, gas);
  }

  if (!bmeSuccess) {
    temp = 0.0;
    humidity = 0.0;
    press = 0.0;
    gas = 0.0;
  }

  // JSON-String erstellen (exakt gleiches Format wie bisher)
  String jsonPayload = "{";
  jsonPayload += "\"humidity\":" + String(humidity, 1) + ",";
  jsonPayload += "\"uv\":" + String(uv, 1) + ",";
  jsonPayload += "\"temperature\":" + String(temp, 1) + ",";
  jsonPayload += "\"pressure\":" + String(press, 1) + ",";
  jsonPayload += "\"aqi\":" + String(gas, 1);
  jsonPayload += "}";

  // Messwerte im Seriellen Monitor ausgeben
  Serial.println("--- Messwerte ---");
  if (!bmeInitialized) {
    Serial.println("WARNUNG: BME680 wurde nicht initialisiert.");
  } else if (!bmeSuccess) {
    Serial.println("WARNUNG: BME680 konnte nicht ausgelesen werden.");
  }
  Serial.print("Temperatur:       "); Serial.print(temp, 1);     Serial.println(" °C");
  Serial.print("Luftfeuchtigkeit: "); Serial.print(humidity, 1); Serial.println(" %");
  Serial.print("Luftdruck:        "); Serial.print(press, 1);    Serial.println(" hPa");
  Serial.print("Gas (AQI):        "); Serial.print(gas, 1);      Serial.println(" kOhm");
  Serial.print("UV-Index:         "); Serial.println(uv, 1);
  Serial.println("-----------------");
  Serial.print("JSON: ");
  Serial.println(jsonPayload);

  return jsonPayload;
}

void startBLE(const String &jsonPayload) {
  BLEDevice::init(DEVICE_NAME);
  BLEDevice::setMTU(256); // Ausreichend für das komplette JSON in einem Paket

  pServer = BLEDevice::createServer();
  pServer->setCallbacks(new WeatherServerCallbacks());

  BLEService* pService = pServer->createService(SERVICE_UUID);
  pCharacteristic = pService->createCharacteristic(
    CHARACTERISTIC_UUID,
    BLECharacteristic::PROPERTY_READ | BLECharacteristic::PROPERTY_NOTIFY
  );
  pCharacteristic->addDescriptor(new BLE2902());
  pCharacteristic->setCallbacks(new WeatherCharacteristicCallbacks());

  // Rohbytes übergeben -> kompatibel mit ESP32 Arduino Core 2.x UND 3.x
  pCharacteristic->setValue((uint8_t*)jsonPayload.c_str(), jsonPayload.length());

  pService->start();

  pAdvertising = BLEDevice::getAdvertising();
  pAdvertising->addServiceUUID(SERVICE_UUID);
  pAdvertising->setScanResponse(true);
  pAdvertising->setMinPreferred(0x06);
  pAdvertising->setMaxPreferred(0x12);
  BLEDevice::startAdvertising();

  bleStartTime = millis();
  Serial.print("BLE aktiv (");
  Serial.print(DEVICE_NAME);
  Serial.print("). Warte bis zu ");
  Serial.print(BLE_TIMEOUT_MS / 1000);
  Serial.println(" s auf Verbindung...");
}

void enterDeepSleep() {
  Serial.print("Gehe für ");
  Serial.print(SLEEP_SECONDS);
  Serial.println(" Sekunden in den Deep Sleep...");
  Serial.flush();

  if (pAdvertising != nullptr) {
    pAdvertising->stop();
  }
  if (deviceConnected && pServer != nullptr) {
    pServer->disconnect(pServer->getConnId());
    delay(100);
  }
  delay(50);

  // BLE-Stack deaktivieren, damit das Funkmodul im Deep Sleep vollständig aus ist
  BLEDevice::deinit(false);

  esp_sleep_enable_timer_wakeup((uint64_t)SLEEP_SECONDS * 1000000ULL);
  esp_deep_sleep_start();
}

// Sensor-Funktionen
float readUvIndexGUVA(int pin) {
  long sum = 0;
  for (int i = 0; i < 10; i++) { sum += analogRead(pin); delay(2); }
  float voltage = (sum / 10.0) * (3.3 / 4095.0);
  return (voltage < 0.05) ? 0.0 : (voltage / 0.1);
}

bool readBME680Data(float &temp, float &humidity, float &pressure, float &gas) {
  if (bme.performReading()) {
    temp     = bme.temperature;
    humidity = bme.humidity;
    pressure = bme.pressure / 100.0;
    gas      = bme.gas_resistance / 1000.0;
    return true;
  }
  return false;
}
