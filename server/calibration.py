"""Calibration points and derived values for the observation station."""

SOIL_REFERENCE_ADC = 2081


def soil_percent(raw):
    return None if raw is None else round(raw / SOIL_REFERENCE_ADC * 100, 1)


def init_calibration(connection):
    connection.execute('''
        CREATE TABLE IF NOT EXISTS calibration_points (
            device_id TEXT NOT NULL,
            adc_bits INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('light', 'dry', 'wet')),
            adc REAL NOT NULL,
            span REAL NOT NULL,
            sample_id INTEGER NOT NULL,
            reference_lux REAL,
            PRIMARY KEY (device_id, adc_bits, kind)
        )
    ''')


def load_calibration(connection):
    profiles = {}
    for point in connection.execute('SELECT * FROM calibration_points'):
        key = (point['device_id'], point['adc_bits'])
        profiles.setdefault(key, {})[point['kind']] = dict(point)
    return profiles


def apply_calibration(record, profiles):
    reading = dict(record)
    points = profiles.get((reading['device_id'], reading['adc_bits']), {})
    light = points.get('light')
    reading['light_lux_estimate'] = None
    if light and reading['light_raw'] is not None:
        # A single reference gives a proportional estimate in comparable lighting.
        reading['light_lux_estimate'] = round(reading['light_raw'] * light['reference_lux'] / light['adc'])

    reading['soil_relative_percent'] = soil_percent(reading['soil_raw'])
    return reading


def save_point(connection, *, device_id, adc_bits, kind, adc, span, sample_id, reference_lux=None):
    connection.execute('''
        INSERT INTO calibration_points (device_id, adc_bits, kind, adc, span, sample_id, reference_lux)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(device_id, adc_bits, kind) DO UPDATE SET
            adc = excluded.adc, span = excluded.span,
            sample_id = excluded.sample_id, reference_lux = excluded.reference_lux
    ''', (device_id, adc_bits, kind, adc, span, sample_id, reference_lux))


