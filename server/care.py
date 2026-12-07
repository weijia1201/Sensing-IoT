"""Translate GrowLab's white-peace-lily state codes into display text."""

import json


PUMP_STATES = ("idle", "confirming", "starting", "cooldown", "sensor_fault",
               "driver_fault", "session_limit", "disabled")


def read_report(data):
    if "care" not in data:
        return None
    care = data["care"]
    if not isinstance(care, dict) or data.get("adc_bits") != 12:
        raise ValueError("invalid care report")
    report = {}
    for key, highest in (("soil", 2), ("temperature", 2), ("light", 1)):
        state = care.get(key)
        if state is not None and (type(state) is not int or not 0 <= state <= highest):
            raise ValueError("invalid care " + key)
        report[key] = state
    for key, highest in (("cycles", 24), ("last_run_ms", 4294967295), ("reserved_ms", 120000)):
        value = care.get(key)
        if type(value) is not int or not 0 <= value <= highest:
            raise ValueError("invalid care " + key)
        report[key] = value
    if care.get("pump") not in PUMP_STATES:
        raise ValueError("invalid care pump state")
    report["pump"] = care["pump"]
    return report


def recommendation(reading, stored_report):
    if stored_report is None:
        soil_raw = reading["soil_raw"]
        temp_c = reading["temperature_c"]
        lux = reading["light_lux_estimate"]
        soil = None if reading["adc_bits"] != 12 or soil_raw in (None, 0, 4095) else (
            0 if soil_raw > 2100 else 2 if soil_raw < 1400 else 1
        )
        temp = None if temp_c in (None, 85) else 0 if temp_c < 20 else 2 if temp_c > 28 else 1
        light = None if lux is None else int(lux >= 65)
        report = {"soil": soil, "temperature": temp, "light": light, "pump": "disabled"}
    else:
        report = json.loads(stored_report)
        soil, temp, light = report["soil"], report["temperature"], report["light"]

    actions = []
    if soil is None:
        actions.append("Check the soil moisture probe")
    elif soil == 0:
        actions.append("Water the plant" if temp is not None and light is not None else "Pause watering until all sensor readings are available")
    elif soil == 2:
        actions.append("Pause watering")
        if temp == 1 and light == 1:
            actions.append("Check the saucer for standing water")
    if temp is None:
        actions.append("Check the soil temperature probe")
    elif temp == 0:
        actions.append("Move the plant somewhere warmer indoors")
    elif temp == 2:
        actions.append("Move the plant somewhere cooler with indirect light" if light == 0 else "Move the plant into shade")
    if light is None:
        actions.append("Check the light reading and calibration")
    elif light == 0 and temp != 2:
        actions.append("Provide more light")
    return {
        **report,
        "source": "wifi" if stored_report is not None else "legacy",
        "received_at": reading["received_at"],
        "device_id": reading["device_id"],
        "actions": actions or ["Maintain current conditions"],
    }
