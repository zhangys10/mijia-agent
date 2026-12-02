from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from mijia_agent.app import create_app
from mijia_agent.climate_profile import ClimateProfileRequest, derive_climate_profile
from mijia_agent.config import Settings


def settings():
    return Settings(
        internal_secret="internal-secret-" * 3,
        tools_secret="tools-secret-" * 3,
        gateway_key="fake-key",
        gateway_url="https://gateway.example/v1",
        console_url="https://console.example",
        model="test-model",
        allowed_models=("test-model",),
    )


def compact_cell(*, actuator: str = "b", manual_count: int = 0, history_count: int = 0, mode: str | None = "cool", target: float = 24.0, conflicting_mode: bool = False):
    start = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
    def evidence(count: int, manual: bool):
        if not count:
            return None
        modes = [] if mode is None else ([[mode, float(count)]] if not conflicting_mode else [["cool", 3.0], ["heat", 3.0]])
        mode_counts = [] if mode is None else ([[mode, count]] if not conflicting_mode else [["cool", 3], ["heat", 3]])
        return {
            "count": count,
            "dates": [(start + timedelta(days=index)).date().isoformat() for index in range(min(count, 4))],
            "from": start.isoformat(),
            "to": (start + timedelta(days=max(0, count - 1))).isoformat(),
            "targets": [[target, float(count) * (4.0 if manual else 1.0)]],
            "modes": modes,
            "modeCounts": mode_counts,
        }
    return {
        "roomRef": "room_" + "a" * 24,
        "actuatorRef": "actuator_" + actuator * 24,
        "timeWindow": "06-12",
        "ambientBand": "24-28",
        "manual": evidence(manual_count, True),
        "history": evidence(history_count, False),
    }


def test_derives_learned_cell_without_model_access():
    request = ClimateProfileRequest.model_validate(
        {"timezone": "Asia/Shanghai", "cells": [compact_cell(manual_count=6)]}
    )
    result = derive_climate_profile(request, now=datetime(2026, 2, 1, tzinfo=timezone.utc))
    learned = [cell for cell in result.rooms[0].cells if cell.status == "learned"]
    assert len(learned) == 1
    assert learned[0].timeWindow == "06-12"
    assert learned[0].ambientBand == "24-28"
    assert learned[0].derivedMode == "cool"
    assert learned[0].supportCount == 6


def test_conflicting_modes_stay_mode_less():
    result = derive_climate_profile(ClimateProfileRequest.model_validate({"cells": [compact_cell(manual_count=6, conflicting_mode=True)]}))
    cell = next(cell for cell in result.rooms[0].cells if cell.supportCount)
    assert cell.status == "learned"
    assert cell.derivedMode is None
    assert cell.supportCount == 6


def test_shared_room_observations_are_separated_by_controller():
    result = derive_climate_profile(
        ClimateProfileRequest.model_validate({"cells": [compact_cell(manual_count=6, mode="heat"), compact_cell(actuator="c", manual_count=6, mode="auto")]})
    )
    assert len(result.rooms) == 2
    learned = {
        room.actuatorRef: next(cell for cell in room.cells if cell.status == "learned")
        for room in result.rooms
    }
    assert learned["actuator_" + "b" * 24].derivedMode == "heat"
    assert learned["actuator_" + "c" * 24].derivedMode == "auto"


def test_setpoint_only_controller_learns_temperature_without_inventing_mode():
    result = derive_climate_profile(ClimateProfileRequest.model_validate({"cells": [compact_cell(manual_count=6, mode=None)]}))
    cell = next(cell for cell in result.rooms[0].cells if cell.status == "learned")
    assert cell.derivedTargetTemperature is not None
    assert cell.derivedMode is None


def test_periodic_history_produces_provisional_temperature_and_ac_mode_suggestion():
    result = derive_climate_profile(
        ClimateProfileRequest.model_validate({"cells": [compact_cell(history_count=4, mode="cool", target=23.0)]})
    )
    cell = next(cell for cell in result.rooms[0].cells if cell.status == "suggested")
    assert cell.derivedTargetTemperature == 23.0
    assert cell.derivedMode == "cool"
    assert cell.supportCount == 4
    assert cell.confidence < 0.7


def test_periodic_history_accepts_valid_boiler_thermostat_values_above_40():
    result = derive_climate_profile(
        ClimateProfileRequest.model_validate({"cells": [compact_cell(history_count=1, mode="heat", target=44.0)]})
    )
    cell = next(cell for cell in result.rooms[0].cells if cell.status == "suggested")
    assert cell.derivedTargetTemperature == 44.0
    assert cell.derivedMode == "heat"


def test_http_contract_rejects_identifiers_and_authenticates():
    config = settings()
    client = TestClient(create_app(config))
    assert (
        client.post("/internal/v1/climate-profile/derive", json={"cells": []}).status_code
        == 401
    )
    headers = {"Authorization": f"Bearer {config.internal_secret}"}
    assert (
        client.post(
            "/internal/v1/climate-profile/derive",
            headers=headers,
            json={"cells": [], "homeId": "must-not-enter-python"},
        ).status_code
        == 400
    )
    response = client.post(
        "/internal/v1/climate-profile/derive", headers=headers, json={"cells": []}
    )
    assert response.status_code == 200
    assert response.json()["rooms"] == []
