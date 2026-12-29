from dataclasses import dataclass, asdict
import json
import pytest

from wzry_ai.learning.human_policy import extract_features


@dataclass
class Unit:
    health: float
    distance: float
    in_q_range: bool = True


@dataclass
class Snapshot:
    teammates: tuple
    enemies: tuple
    yao_state: str
    battle_state: str


@pytest.mark.parametrize(
    "shape,battle", [("attached", "retreat"), ("normal", "recall"), ("deer", "fight")]
)
def test_targets_survive_state_and_json_roundtrip(shape, battle):
    s = Snapshot((Unit(20, 30),), (Unit(80, 15),), shape, battle)
    live = extract_features(s)
    file_state = json.loads(json.dumps(asdict(s)))
    assert len(live) == 42
    assert live == extract_features(file_state) == extract_features(asdict(s))
    assert live != extract_features({**file_state, "teammates": None, "enemies": []})
    assert live[4:8].count(1) == 1


def test_legacy_battle_state_has_separate_schema():
    assert extract_features({"battle_state": "push"}, version=1)[7] == 1
    assert extract_features({"battle_state": "recall"}, version=2)[7] == 1
    with pytest.raises(ValueError):
        extract_features({}, version=10)
