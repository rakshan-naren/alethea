"""The optional `target_positions_mm` table of a task contract."""

import copy
import dataclasses
import pickle

import pytest
import yaml

from blindspot.core.contract import ContractValidationError, TaskContract, load_contract

SAMPLE = "contracts/place_samples.yaml"


def load_with(tmp_path, positions):
    with open(SAMPLE, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if positions is None:
        data.pop("target_positions_mm")
    else:
        data["target_positions_mm"] = positions
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_contract(path)


def test_sample_contract_has_a_distinct_position_for_every_target():
    contract = load_contract(SAMPLE)
    assert set(contract.target_positions_mm) == set(contract.allowed_targets)
    assert len(set(contract.target_positions_mm.values())) == len(contract.allowed_targets)


def test_positions_are_optional(tmp_path):
    assert load_with(tmp_path, None).target_positions_mm == {}


@pytest.mark.parametrize(
    "positions",
    [
        ["home"],
        {"elsewhere": [250, 0, 100]},
        {"home": [250, 0]},
        {"home": "250,0,100"},
        {"home": [250, 0, None]},
        {"home": [250, 0, True]},
        {"home": [250, 0, "100"]},
        {"home": [250, 0, float("nan")]},
        {"home": [250, 0, 300.1]},
        {"home": [149.9, 0, 100]},
    ],
)
def test_bad_positions_are_refused(tmp_path, positions):
    with pytest.raises(ContractValidationError, match="target_positions_mm"):
        load_with(tmp_path, positions)


def test_contract_can_be_copied_and_positions_stay_read_only():
    contract = load_contract("contracts/place_samples.yaml")
    copies = [
        copy.deepcopy(contract),
        pickle.loads(pickle.dumps(contract)),
        TaskContract(**{**dataclasses.asdict(contract), "workspace_mm": contract.workspace_mm}),
    ]
    for other in [contract, *copies]:
        assert other == contract
        with pytest.raises(TypeError):
            other.target_positions_mm["tray_A1"] = (0.0, 0.0, 0.0)
