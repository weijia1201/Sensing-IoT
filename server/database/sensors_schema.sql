-- SQLite schema for sensors.sqlite3

BEGIN;

CREATE TABLE calibration_points (
            device_id TEXT NOT NULL,
            adc_bits INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('light', 'dry', 'wet')),
            adc REAL NOT NULL,
            span REAL NOT NULL,
            sample_id INTEGER NOT NULL,
            reference_lux REAL,
            PRIMARY KEY (device_id, adc_bits, kind)
        );

CREATE TABLE care_reports (reading_id INTEGER PRIMARY KEY REFERENCES readings(id), payload TEXT NOT NULL);

CREATE TABLE readings (id INTEGER PRIMARY KEY, received_at TEXT NOT NULL, device_id TEXT NOT NULL, uptime_ms INTEGER, adc_bits INTEGER, light_raw INTEGER, soil_raw INTEGER, soil_relative_percent REAL, temperature_c REAL, air_temperature_c REAL);

CREATE INDEX device_time ON readings(device_id,received_at);

COMMIT;
