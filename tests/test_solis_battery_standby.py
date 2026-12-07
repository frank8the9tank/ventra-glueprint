"""The Solis hybrid battery blueprint with standby (user, 2026-11-18): as the Solis battery blueprint, and
the inverter's power state switch goes off (standby, ~60 W instead of ~360 W) after the setpoint was 0 for
a while — only when it has run long enough since its last wake-up — and on again as soon as the setpoint
isn't 0 or the battery is handed back."""
from datetime import datetime, timedelta, timezone

import jinja2
import pytest

from conftest import blueprint_path, load

NOW = datetime(2026, 11, 18, 20, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def blueprint():
    return load(blueprint_path("battery", "solis_battery_standby.yaml"))


def _controlled(blueprint):
    branch = next(item for item in blueprint["actions"][0]["choose"] if item["alias"] == "Controlled")
    return {item["alias"]: item for item in branch["sequence"][0]["choose"]}


def test_the_standby_inputs_and_their_defaults(blueprint):
    inputs = blueprint["blueprint"]["input"]
    assert inputs["power_state"]["selector"]["entity"]["filter"][0] == {"domain": "switch"}
    assert (inputs["idle_minutes"]["default"], inputs["running_hours"]["default"]) == (30, 4)


def test_a_setpoint_change_wakes_it_at_once(blueprint):
    assert {"trigger": "state", "entity_id": "ems_setpoint"} in blueprint["triggers"]
    assert {"trigger": "time_pattern", "seconds": "/15"} in blueprint["triggers"]


def test_controlled_wakes_goes_to_standby_or_runs(blueprint):
    branches = _controlled(blueprint)
    assert list(branches) == ["Wake up", "Standby", "Running"]                  # waking comes first
    assert branches["Wake up"]["conditions"][0]["value_template"] == "{{ asleep and in_use }}"
    assert branches["Wake up"]["sequence"][0]["action"] == "switch.turn_on"
    assert branches["Standby"]["conditions"][0]["value_template"] == "{{ not asleep and idle_long and running_long }}"
    assert branches["Standby"]["sequence"][0]["action"] == "switch.turn_off"
    command = branches["Running"]["sequence"][0]                               # nothing is written in standby
    assert branches["Running"]["conditions"][0]["value_template"] == "{{ not asleep }}"
    assert str(command["then"][0]["data"]["option"]) == "option_discharge"


def test_handed_back_it_runs_again(blueprint):
    released = next(item for item in blueprint["actions"][0]["choose"] if item["alias"] == "Released")["sequence"]
    assert released[0]["if"][0]["value_template"] == "{{ asleep }}" and released[0]["then"][0]["action"] == "switch.turn_on"
    # both powers back to 0 (user, 2026-11-22), then "None"
    assert [step["then"][0]["data"]["value"] for step in released[1:3]] == ["{{ charge_zero }}", "{{ discharge_zero }}"]
    assert all(step["then"][0]["continue_on_error"] is True for step in released[1:3])
    assert str(released[3]["then"][0]["data"]["option"]) == "option_off"


class _State:
    def __init__(self, state, changed_ago):
        self.state = state
        self.last_changed = NOW - changed_ago


def _render(blueprint, variable, setpoint="0", setpoint_ago=timedelta(minutes=45), power="on", power_ago=timedelta(hours=6)):
    objects = {"number.ems_solis_battery_power": _State(str(setpoint), setpoint_ago), "switch.power_state": _State(power, power_ago)}
    environment = jinja2.Environment()
    environment.globals.update(
        states=lambda entity_id: objects[entity_id].state if entity_id in objects else "0",
        is_state=lambda entity_id, value: entity_id in objects and objects[entity_id].state == value,
        expand=lambda entity_id: [objects[entity_id]] if entity_id in objects else [],
        now=lambda: NOW)
    return environment.from_string(blueprint["variables"][variable]).render(
        ems_setpoint="number.ems_solis_battery_power", power_state="switch.power_state", idle_minutes=30, running_hours=4).strip()


@pytest.mark.parametrize("setpoint, ago, expected", [
    ("0", timedelta(minutes=45), "True"),           # 0 for 45 minutes
    ("0", timedelta(minutes=10), "False"),          # 0 for 10 minutes: not yet
    ("-2500", timedelta(hours=2), "False"),         # in use
    ("0.4", timedelta(hours=1), "True"),            # under 1 W counts as 0
])
def test_idle_long_enough(blueprint, setpoint, ago, expected):
    assert _render(blueprint, "idle_long", setpoint=setpoint, setpoint_ago=ago) == expected


@pytest.mark.parametrize("power, ago, expected", [
    ("on", timedelta(hours=6), "True"),             # running 6 hours
    ("on", timedelta(hours=1), "False"),            # woken an hour ago: not again yet
    ("off", timedelta(hours=6), "False"),           # in standby
])
def test_running_long_enough_since_its_last_wake_up(blueprint, power, ago, expected):
    assert _render(blueprint, "running_long", power=power, power_ago=ago) == expected


def test_asleep_and_in_use(blueprint):
    assert _render(blueprint, "asleep", power="off") == "True" and _render(blueprint, "asleep", power="on") == "False"
    assert _render(blueprint, "in_use", setpoint="1500") == "True" and _render(blueprint, "in_use", setpoint="0") == "False"
