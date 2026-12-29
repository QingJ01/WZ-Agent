"""Configuration examples must describe all live and legacy environment flags."""

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_environment_reference_matches_source():
    paths = [ROOT / "GUI.py", ROOT / "Master_Auto.py"]
    paths.extend((ROOT / "src").rglob("*.py"))
    paths.extend((ROOT / "scripts").rglob("*.py"))
    pattern = r"\bWZRY_[A-Z0-9_]+\b"
    keys = {key for p in paths for key in re.findall(pattern, p.read_text(encoding="utf-8"))}
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    settings = dict(re.findall(r"^(WZRY_[A-Z0-9_]+)=(.*)$", example, re.M))
    assert keys == settings.keys()
    assert keys == set(re.findall(pattern, (ROOT / "docs/CONFIGURATION.md").read_text(encoding="utf-8")))
    assert settings["WZRY_RUN_MODE"] == "observe"
    for name in (
        "AI_CONTROL_ENABLED",
        "DECISION_RECORDING",
        "PRACTICE_CONFIRMED",
        "GUI_MINIMAP_PREVIEW",
        "HUMAN_POLICY_ENABLED",
        "HUMAN_DEMO_ENABLED",
        "EVENT_REACTIONS",
    ):
        assert settings["WZRY_" + name] == "0"
    for name in ("CONTROL_SCOPES", "LIVE_PREVIEW", "ADB_DEVICE", "POLICY_ACTIONS"):
        assert not settings["WZRY_" + name]


def test_practice_scenarios_are_named_and_documented():
    import ast

    listed = {}
    for path in (ROOT / "tests").glob("test_*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if not isinstance(node, ast.FunctionDef):
                continue
            for mark in node.decorator_list:
                if isinstance(mark, ast.Call) and ast.unparse(mark.func) == "pytest.mark.practice":
                    case = ast.literal_eval(mark.args[0])
                    assert case not in listed
                    listed[case] = (node.name, path.name)
    assert len(listed) == 30
    text = (ROOT / "docs/upgrade/IMPLEMENTATION.md").read_text(encoding="utf-8")
    for case, (name, path) in listed.items():
        entry = next(row for row in text.splitlines() if row.startswith(f"| {case} | "))
        assert name in entry and path in entry
