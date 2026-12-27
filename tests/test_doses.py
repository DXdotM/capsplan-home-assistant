"""Doses per intake time and the doses of the different medication types.

The payloads are exactly what the CapsPlan app writes to iCloud.
"""

from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.capsplan.const import CONF_USER_RECORD, CONF_WEB_AUTH_TOKEN, DOMAIN

from .test_logic import MED, UNSET, logic, medication, micros, record, store_with

TZ = ZoneInfo("Europe/Berlin")
MORNING = datetime(2026, 10, 19, 6, tzinfo=TZ)  # a Monday


def slot(time: str, week_days=()) -> dict:
    return {"_med": MED, "intervalDays": 1, "intervalStartDate": UNSET, "slotOrder": 0,
            "time": time, "weekDays": list(week_days)}


def doses(slot_doses, slots=()) -> dict:
    return record(f"dose-{MED}", "dose", {
        "_med": MED, "slotDoses": list(slot_doses),
        "slots": [{"time": t, "weekDays": list(w), "dose": d} for t, w, d in slots]})


def strength(quarters: int) -> dict:
    return record("strength-s", "strength", {
        "_med": MED, "divisibility": 0, "isArchived": False, "looseQuarters": 0, "packSize": 0,
        "quarters": quarters, "reminderEnabled": False, "sortOrder": 0, "strength": 5.0,
        "thresholdQuarters": 0})


def planned(store, now=MORNING, language="en"):
    med = logic.build(store, TZ, language)[MED]
    return [(d.time.strftime("%H:%M"), d.dose) for d in logic.planned_doses(med, now.date(), now)]


def label(language="en", **fields) -> str:
    med = logic.build(store_with(record(f"medication-{MED}", "medication", medication(**fields))),
                      TZ, language)[MED]
    return logic.dose_label(med, logic.planned_doses(med, MORNING.date(), MORNING)[0].dose)


def test_own_dose_per_time_and_supply():
    store = store_with(
        # The order in which records arrive doesn't matter.
        doses([5.0, 10.0], [("08:00", (), 5.0), ("20:00", (), 10.0)]),
        record(f"medication-{MED}", "medication", medication()),
        record("slot-1", "slot", slot("08:00")), record("slot-2", "slot", slot("20:00")),
        strength(4 * 30),
    )
    assert planned(store) == [("08:00", 5), ("20:00", 10)]
    # 150 mg, 15 mg a day: after today 135 mg are left, 9 more days.
    med = logic.build(store, TZ)[MED]
    assert logic.medication_state(med, MORNING).supply_days == 9


def test_own_dose_per_time_without_saved_slots():
    store = store_with(record(f"medication-{MED}", "medication", medication()), doses([5.0, 10.0]))
    assert planned(store) == [("08:00", 5), ("20:00", 10)]


def test_same_time_with_another_dose_on_other_weekdays():
    store = store_with(
        record(f"medication-{MED}", "medication", medication(scheduledTimes=["08:00"])),
        record("slot-1", "slot", slot("08:00", [1, 2, 3, 4, 5])),
        record("slot-2", "slot", slot("08:00", [6, 7])),
        doses([5.0], [("08:00", [1, 2, 3, 4, 5], 5.0), ("08:00", [6, 7], 7.5)]),
    )
    assert planned(store) == [("08:00", 5)]
    assert planned(store, datetime(2026, 10, 24, 6, tzinfo=TZ)) == [("08:00", 7.5)]


def test_slot_without_own_dose_takes_the_one_at_its_time():
    # An older app version created the slots anew, with other weekdays.
    store = store_with(
        record(f"medication-{MED}", "medication", medication()),
        record("slot-1", "slot", slot("08:00", [1])), record("slot-2", "slot", slot("20:00", [1])),
        doses([5.0, 10.0], [("08:00", (), 5.0), ("20:00", (), 10.0)]),
    )
    assert planned(store) == [("08:00", 5), ("20:00", 10)]


def test_dose_changed_on_an_older_app_version_counts():
    store = store_with(record(f"medication-{MED}", "medication", medication(doseAmount=7.5)),
                       doses([5.0, 10.0]))
    assert planned(store) == [("08:00", 7.5), ("20:00", 7.5)]


def test_back_to_one_dose():
    store = store_with(record(f"medication-{MED}", "medication", medication()), doses([5.0, 10.0]))
    store.apply([record(f"dose-{MED}", "dose", {}) | {"deleted": True}])
    assert planned(store) == [("08:00", 5), ("20:00", 5)]


def test_current_dose_is_the_next_one():
    store = store_with(record(f"medication-{MED}", "medication", medication(createdAt=micros(MORNING))),
                       doses([5.0, 10.0]))
    med = logic.build(store, TZ)[MED]
    assert logic.medication_state(med, MORNING).current_dose == 5
    from .test_logic import intake
    store.apply([record("intake-1", "intake", intake(MORNING.replace(hour=8)))])
    med = logic.build(store, TZ)[MED]
    assert logic.medication_state(med, MORNING.replace(hour=12)).current_dose == 10


def test_finished_taper_plans_nothing():
    start = micros(datetime(2026, 10, 1, tzinfo=TZ))
    store = store_with(
        record(f"medication-{MED}", "medication",
               medication(isTapering=True, taperingStartDate=start, scheduledTimes=["08:00"])),
        record("tapering-0", "tapering", {"_med": MED, "doseValue": 5.0, "doseValues": [],
                                          "durationDays": 5, "phaseOrder": 0}))
    assert planned(store, datetime(2026, 10, 5, 6, tzinfo=TZ)) == [("08:00", 5)]
    assert planned(store, datetime(2026, 10, 6, 6, tzinfo=TZ)) == []


COMBINATION = {
    "name": "Olmesartan/Amlodipin", "isCombination": True, "doseAmount": None, "doseTablet": 1.0,
    "useStrengths": False,
    "ingredients": [{"name": "Olmesartan", "amount": 20.0, "unit": "mg"},
                    {"name": "Amlodipin", "amount": 10.0, "unit": "mg"}],
}


@pytest.mark.parametrize(("language", "fields", "expected"), [
    ("en", {"doseAmount": 5.0}, "Ramipril 5 mg"),
    ("de", {"type": 1, "doseAmount": None, "doseLiquidMl": 7.5}, "Ramipril 7.5 ml"),
    ("de", {"type": 2, "doseAmount": None, "doseDrops": 20}, "Ramipril 20 Tropfen"),
    ("en", {"type": 2, "doseAmount": None, "doseDrops": 1}, "Ramipril 1 drop"),
    ("de", {"type": 8, "doseAmount": None, "doseDrops": 2}, "Ramipril 2 Sprühstöße"),
    ("it", {"type": 8, "doseAmount": None, "doseDrops": 1}, "Ramipril 1 spruzzo"),
    ("fr", {"type": 8, "doseAmount": None, "doseDrops": 2}, "Ramipril 2 sprays"),
    ("de", COMBINATION, "Olmesartan/Amlodipin 1 Tbl. (20 mg / 10 mg)"),
    ("de", COMBINATION | {"type": 3, "doseTablet": 2.0}, "Olmesartan/Amlodipin 2 Kps. (20 mg / 10 mg)"),
    # No dose in the app: an inhaler, or a liquid without an amount.
    ("en", {"type": 6, "doseAmount": None}, "Ramipril"),
    ("en", {"type": 1, "doseAmount": None, "doseLiquidMl": 0.0}, "Ramipril"),
])
def test_dose_label_per_type(language, fields, expected):
    assert label(language, **fields) == expected


def test_units_exist_in_every_language():
    for words in logic.UNITS.values():
        assert set(words) == {"de", "en", "es", "it", "tr"}


async def test_entities_show_the_doses(hass, freezer):
    hass.config.language = "de"
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(MORNING)
    entry = MockConfigEntry(domain=DOMAIN, unique_id="u",
                            data={CONF_WEB_AUTH_TOKEN: "t", CONF_USER_RECORD: "u"})
    entry.add_to_hass(hass)
    recs = [
        record(f"medication-{MED}", "medication", medication()), doses([5.0, 10.0]),
        record("medication-b", "medication", medication(**COMBINATION, scheduledTimes=["07:00"])),
        record("medication-c", "medication", medication(
            name="Nasenspray", type=8, doseAmount=None, doseDrops=2, scheduledTimes=["09:00"])),
    ]
    with patch("custom_components.capsplan.api.CapsPlanClient.zone_changes", return_value=(recs, "s")):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get("sensor.capsplan_heute_noch").state == (
        "07:00 Olmesartan/Amlodipin 1 Tbl. (20 mg / 10 mg), 08:00 Ramipril 5 mg, "
        "09:00 Nasenspray 2 Sprühstöße, 20:00 Ramipril 10 mg")
    spray = hass.states.get("sensor.nasenspray_aktuelle_dosis")
    assert (spray.state, spray.attributes["unit_of_measurement"]) == ("2", "Sprühstöße")
    combination = hass.states.get("sensor.olmesartan_amlodipin_aktuelle_dosis")
    assert (combination.state, combination.attributes["ingredients"]) == ("1", "20 mg / 10 mg")
    ramipril = hass.states.get("sensor.ramipril_aktuelle_dosis")
    assert (ramipril.state, ramipril.attributes["unit_of_measurement"]) == ("5", "mg")
