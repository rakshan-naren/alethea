from pathlib import Path

import pytest
import yaml

from blindspot.core.contract import ContractValidationError, load_contract

REPO_ROOT = Path(__file__).resolve().parent.parent
GOOD_CONTRACT_PATH = REPO_ROOT / "contracts" / "place_samples.yaml"
BAD_CONTRACT_PATH = Path(__file__).parent / "fixtures" / "bad_contract.yaml"


def _good_contract_dict() -> dict:
    return {
        "task": "place-samples",
        "workspace_mm": {"x": [150, 450], "y": [-200, 200], "z": [20, 300]},
        "max_speed_pct": 30,
        "allowed_targets": [f"tray_A{i}" for i in range(1, 13)] + ["home"],
        "trials": 500,
        "tolerance_mm": 1.0,
        "on_block": "halt_and_notify",
        "on_alarm": "pause_and_recheck",
    }


def _write_yaml(tmp_path: Path, data: dict, name: str = "contract.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_load_place_samples_matches_spec_exactly():
    contract = load_contract(GOOD_CONTRACT_PATH)

    assert contract.task == "place-samples"

    assert contract.workspace_mm.x == (150.0, 450.0)
    assert contract.workspace_mm.y == (-200.0, 200.0)
    assert contract.workspace_mm.z == (20.0, 300.0)

    assert contract.max_speed_pct == 30.0

    expected_targets = [f"tray_A{i}" for i in range(1, 13)] + ["home"]
    assert contract.allowed_targets == expected_targets
    assert len(contract.allowed_targets) == 13  # 12 trays + home

    assert contract.trials == 500
    assert contract.tolerance_mm == 1.0
    assert contract.on_block == "halt_and_notify"
    assert contract.on_alarm == "pause_and_recheck"


def test_bad_contract_fixture_raises_with_field_name():
    with pytest.raises(ContractValidationError, match="workspace_mm.x"):
        load_contract(BAD_CONTRACT_PATH)


def test_bad_workspace_bounds_min_gte_max(tmp_path):
    data = _good_contract_dict()
    data["workspace_mm"]["y"] = [200, 200]  # min == max, invalid
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="workspace_mm.y"):
        load_contract(path)


def test_bad_max_speed_pct_out_of_range(tmp_path):
    data = _good_contract_dict()
    data["max_speed_pct"] = 0
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="max_speed_pct"):
        load_contract(path)

    data2 = _good_contract_dict()
    data2["max_speed_pct"] = 101
    path2 = _write_yaml(tmp_path, data2, name="contract2.yaml")
    with pytest.raises(ContractValidationError, match="max_speed_pct"):
        load_contract(path2)


def test_bad_trials_not_positive_int(tmp_path):
    data = _good_contract_dict()
    data["trials"] = 0
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="trials"):
        load_contract(path)

    data2 = _good_contract_dict()
    data2["trials"] = -5
    path2 = _write_yaml(tmp_path, data2, name="contract2.yaml")
    with pytest.raises(ContractValidationError, match="trials"):
        load_contract(path2)


def test_bad_tolerance_mm_not_positive(tmp_path):
    data = _good_contract_dict()
    data["tolerance_mm"] = 0
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="tolerance_mm"):
        load_contract(path)


def test_empty_allowed_targets(tmp_path):
    data = _good_contract_dict()
    data["allowed_targets"] = []
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="allowed_targets"):
        load_contract(path)


def test_bad_on_block_value(tmp_path):
    data = _good_contract_dict()
    data["on_block"] = "ignore_and_continue"
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="on_block"):
        load_contract(path)


def test_bad_on_alarm_value(tmp_path):
    data = _good_contract_dict()
    data["on_alarm"] = "do_nothing"
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="on_alarm"):
        load_contract(path)


def test_missing_required_field(tmp_path):
    data = _good_contract_dict()
    del data["task"]
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="task"):
        load_contract(path)


def test_bad_max_speed_pct_boolean_rejected(tmp_path):
    data = _good_contract_dict()
    data["max_speed_pct"] = True
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="max_speed_pct"):
        load_contract(path)


def test_bad_tolerance_mm_boolean_rejected(tmp_path):
    data = _good_contract_dict()
    data["tolerance_mm"] = True
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="tolerance_mm"):
        load_contract(path)


def test_bad_workspace_bound_boolean_rejected(tmp_path):
    data = _good_contract_dict()
    data["workspace_mm"]["x"] = [True, 450]
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="workspace_mm.x"):
        load_contract(path)


def test_trials_boolean_rejected(tmp_path):
    # Documented in DECISIONS.md as a deliberate guard; exercised here so the
    # behavior is actually tested rather than only manually verified.
    data = _good_contract_dict()
    data["trials"] = True
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="trials"):
        load_contract(path)


def test_duplicate_allowed_targets_rejected(tmp_path):
    data = _good_contract_dict()
    data["allowed_targets"] = ["home", "home", "tray_A1"]
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="allowed_targets"):
        load_contract(path)


def test_nan_workspace_bound_rejected(tmp_path):
    data = _good_contract_dict()
    data["workspace_mm"]["x"] = [float("nan"), 450]
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="workspace_mm.x"):
        load_contract(path)


def test_infinite_workspace_bound_rejected(tmp_path):
    data = _good_contract_dict()
    data["workspace_mm"]["z"] = [float("-inf"), float("inf")]
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="workspace_mm.z"):
        load_contract(path)


def test_infinite_tolerance_mm_rejected(tmp_path):
    data = _good_contract_dict()
    data["tolerance_mm"] = float("inf")
    path = _write_yaml(tmp_path, data)
    with pytest.raises(ContractValidationError, match="tolerance_mm"):
        load_contract(path)
