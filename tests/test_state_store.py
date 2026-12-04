import json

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
