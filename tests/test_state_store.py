import json
from datetime import timedelta

from mirrordash_tesla.fleet.schedule import Schedule
from mirrordash_tesla.state_store import StateStore
from mirrordash_tesla.vehicle import VehicleState

from .fleet_helpers import NOW


def test_state_poll_time_and_schedule_round_trip(tmp_path):
    schedule = Schedule(NOW, NOW, True, 2)
    StateStore(str(tmp_path)).save(VehicleState(name="Bil"), NOW, schedule)
    store = StateStore(str(tmp_path))
    state, next_poll_at = store.load()
    assert state.name == "Bil" and next_poll_at == NOW and store.load_schedule() == schedule


def test_a_file_without_a_schedule_loads_with_the_default(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"state": {"name": "Bil"}, "next_poll_at": NOW.isoformat()}))
    store = StateStore(str(tmp_path))
    assert store.load()[0].name == "Bil" and store.load_schedule() == Schedule()


def test_the_schedule_is_saved_even_before_any_state_exists(tmp_path):
    store = StateStore(str(tmp_path))
    store.save(None, None, Schedule(failures=3))
    assert store.load() == (None, None) and store.load_schedule().failures == 3
    store.save(None, None)  # nothing to save
    assert store.load_schedule().failures == 3


def test_a_broken_file_loads_as_nothing(tmp_path):
    (tmp_path / "state.json").write_text("{broken")
    store = StateStore(str(tmp_path))
    assert store.load() == (None, None) and store.load_schedule() == Schedule()


def test_naive_times_in_the_file_are_read_as_utc(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({
        "state": {"name": "Bil", "updated_at": "2026-06-10T10:00:00", "asleep_since": "2026-06-10T09:00:00",
                  "full_at": "2026-06-10T12:00:00"},
        "next_poll_at": "2026-06-10T10:05:00",
        "schedule": {"next_read_at": "2026-06-10T10:10:00", "last_attempt": "2026-06-10T10:00:00"}}))
    store = StateStore(str(tmp_path))
    state, next_poll_at = store.load()
    schedule = store.load_schedule()
    for moment in (state.updated_at, state.asleep_since, state.full_at, next_poll_at, schedule.next_read_at,
                   schedule.last_attempt):
        assert moment.tzinfo is not None
    assert state.updated_at == NOW - timedelta(minutes=30) and next_poll_at > NOW - timedelta(hours=1)


def test_full_at_round_trips(tmp_path):
    full_at = NOW + timedelta(minutes=45)
    StateStore(str(tmp_path)).save(VehicleState(name="Bil", full_at=full_at), NOW, Schedule())
    assert StateStore(str(tmp_path)).load()[0].full_at == full_at


def test_the_vehicle_key_is_saved_with_the_state(tmp_path):
    store = StateStore(str(tmp_path))
    assert store.load_vehicle() == (None, None)
    store.save(VehicleState(name="Bil"), NOW, Schedule(), vehicle="VIN1", wanted="Tess")
    assert StateStore(str(tmp_path)).load_vehicle() == ("VIN1", "Tess")
