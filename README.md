# Sensing-IoT

Windows startup
1. Extract all files to a writable folder. Keep the server and firmware folders intact.
2. Open server/Start-Server.cmd to start GrowLab and open http://localhost:5000/.
   The bundled Windows Python runtime is included. With your own Python 3 installation,
   you can also run `python -B server.py --wifi` from the server folder.
   If another GrowLab instance is using port 5000, stop it before launching this copy.

Arduino firmware
Open firmware/GrowLabIntegratedWiFi/GrowLabIntegratedWiFi.ino in Arduino IDE.
Board: Arduino UNO R4 WiFi, Arduino Renesas UNO core 1.6.0.
Libraries: ArduinoJson 7.4.3, DallasTemperature 4.0.6, OneWire 2.3.8,
DHT sensor library 1.4.7, and Adafruit Unified Sensor 1.1.15.
WiFiS3 and Arduino_LED_Matrix are included with the board core.
Keep care_rules.h in the same sketch folder. If the server's network address changes,
update SERVER_IPV4 in the sketch before uploading.

SQLite
server/data contains portable snapshots of the measurement and pump-control databases.
server/database includes standalone schema SQL for each database. The server builds
its SQLite tables on startup and regenerates the Excel export from the saved readings.

Private configuration
This package contains the original Wi-Fi password and API key in the Arduino sketch
and the matching API key in server/config.json. Replace credentials before publishing.
