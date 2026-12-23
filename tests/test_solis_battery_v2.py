"""The Solis hybrid battery blueprint, every 5 seconds: the same as solis_battery.yaml (Ventra-EMS's
battery setpoint, W, − = charge → RC force charge / discharge), only checked every 5 instead of 15 seconds."""
import jinja2
import pytest

from conftest import blueprint_path, load


@pytest.fixture(scope="module")
def blueprint():
    return load(blueprint_path("battery", "solis_battery_v2.yaml"))


def _branches(blueprint):
    return {branch["conditions"][0]["state"]: branch["sequence"] for branch in blueprint["actions"][0]["choose"]}


def test_picks_the_entities_of_the_integration(blueprint):
    inputs = blueprint["blueprint"]["input"]
    assert inputs["ems_take_control"]["selector"]["entity"]["filter"][0] == {"integration": "ventra_ems", "domain": "switch"}
    assert inputs["ems_setpoint"]["selector"]["entity"]["filter"][0] == {"integration": "ventra_ems", "domain": "number"}
    assert {name: inputs[name]["default"] for name in ("option_charge", "option_discharge", "option_off")} == {
        "option_charge": "Solis RC Force Battery Charge", "option_discharge": "Solis RC Force Battery Discharge", "option_off": "None"}


def test_runs_every_5_seconds_and_on_take_control(blueprint):
    assert {"trigger": "time_pattern", "seconds": "/5"} in blueprint["triggers"]
    assert {"trigger": "state", "entity_id": "ems_take_control"} in blueprint["triggers"]


def test_controlled_selects_the_command_before_the_powers(blueprint):
    command, charge, discharge = _branches(blueprint)["on"]
    assert command["if"][0]["value_template"] == "{{ setpoint > 0 }}"           # written every cycle (RC timeout)
    assert str(command["then"][0]["data"]["option"]) == "option_discharge"
    assert str(command["else"][0]["data"]["option"]) == "option_charge"
    assert charge["then"][0]["data"]["value"] == "{{ charge_value }}" and "!=" in charge["if"][0]["value_template"]
    assert discharge["then"][0]["data"]["value"] == "{{ discharge_value }}" and "!=" in discharge["if"][0]["value_template"]


def test_released_hands_the_battery_back(blueprint):
    """Both powers back to 0 first (user, 2026-11-22: the last power stayed in the inverter), then "None";
    a power that can't be written never keeps the command from "None"."""
    charge, discharge, command = _branches(blueprint)["off"]
    for step, name in ((charge, "charge"), (discharge, "discharge")):
        action = step["then"][0]
        assert action["action"] == "number.set_value" and action["data"]["value"] == "{{ %s_zero }}" % name
        assert str(action["target"]["entity_id"]) == f"{name}_power" and action["continue_on_error"] is True
        assert f"!= ({name}_zero" in step["if"][0]["value_template"]                     # only when it isn't 0 yet
    assert str(command["then"][0]["data"]["option"]) == "option_off"


@pytest.mark.parametrize("minimum, zero", [(0, "0"), (None, "0"), (100, "100.0")])
def test_released_power_is_zero_within_its_range(blueprint, minimum, zero):
    environment = jinja2.Environment()
    environment.globals.update(state_attr=lambda entity_id, name: minimum if name == "min" else None)
    value = environment.from_string(blueprint["variables"]["charge_zero"]).render(charge_power="number.charge").strip()
    assert float(value) == float(zero)


def _render(blueprint, variable, setpoint, unit="W", maximum=10000):
    attributes = {"unit_of_measurement": unit, "min": 0, "max": maximum}
    environment = jinja2.Environment()
    environment.globals.update(
        states=lambda entity_id: str(setpoint) if entity_id == "number.ems_solis_battery_power" else "0",
        state_attr=lambda entity_id, name: attributes.get(name))
    template = environment.from_string(blueprint["variables"][variable])
    return template.render(ems_setpoint="number.ems_solis_battery_power", charge_power="number.charge",
                           discharge_power="number.discharge").strip()


@pytest.mark.parametrize("setpoint, charge, discharge", [
    (-3000, "3000", "0"),          # charge 3 kW
    (2500, "0", "2500"),           # discharge 2.5 kW
    (0, "0", "0"),
    ("unavailable", "0", "0"),
    (-12000, "10000", "0"),        # inside the power's range
])
def test_the_setpoint_goes_to_one_power(blueprint, setpoint, charge, discharge):
    assert _render(blueprint, "charge_value", setpoint) == charge
    assert _render(blueprint, "discharge_value", setpoint) == discharge


def test_only_the_interval_differs_from_solis_battery(blueprint):
    original = load(blueprint_path("battery", "solis_battery.yaml"))
    assert blueprint["actions"] == original["actions"] and blueprint["variables"] == original["variables"]
    assert blueprint["blueprint"]["input"] == original["blueprint"]["input"]
