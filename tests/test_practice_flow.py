import pytest
from wzry_ai.game_manager.practice_flow import PracticeFlow, coverage
from wzry_ai.runtime.contracts import Interface, Observation


def stepper(verified=False):
    flow = PracticeFlow(practice=verified)
    i = 0

    def step(state, *hits, selected="", blocked="", repeat=2, at=None):
        nonlocal i
        for _ in range(repeat):
            i += 1
            ui = Interface(state, 0.98, {k: (100, 110) for k in hits}, selected, blocked)
            result = flow.step(Observation(i, i * 0.4 if at is None else at, ui=ui))
        return result

    return flow, step


@pytest.mark.practice("U1")
def test_catalog_and_successful_flow():
    assert len(coverage()) == 28
    assert all(
        {"allowed_from", "expected", "timeout", "action", "supported", "source"} <= row.keys()
        for row in coverage().values()
    )
    flow, step = stepper()
    for state, target in [
        ("hall", "battle"),
        ("battle_mode_select", "5v5_canyon"),
        ("battle_5v5_type", "ai_mode"),
        ("battle_ai_mode", "ai_quick"),
        ("battle_ai_difficulty", "ai_bronze"),
        ("battle_start_practice", "start_practicing"),
        ("battle_room", "start_match"),
        ("match_found", "match_confirm"),
        ("hero_select", "hero:yao"),
    ]:
        result = step(state, target)
        assert result.intent and result.intent.target == target, (state, result)
    assert step("hero_select", "hero_confirm", selected="yao").intent.target == "hero_confirm"
    assert not step("game_loading_vs").intent
    assert step("in_game").stage == "in_game"
    assert flow.selected == "yao" and flow.practice
    assert step("game_end", "continue").intent.target == "continue"
    assert not flow.selected
    assert step("post_match_stats", "return_to_the_room").intent
    assert step("return_to_room", "return_to_the_room").intent


@pytest.mark.practice("U2")
def test_alternate_pick_and_preconditions():
    flow, step = stepper(True)
    assert step("hero_select", "hero:caiwenji", "hero:mingshiyin").intent.target == "hero:caiwenji"
    assert not step("hero_select", "hero_confirm", selected="houyi").intent
    assert step("hero_select", "hero_confirm", selected="caiwenji").intent.target == "hero_confirm"
    assert flow.selected == "caiwenji"
    assert not step("battle_start_practice", "start_practicing").intent


def test_requires_verified_practice_and_visible_target():
    flow, step = stepper()
    assert not step("battle_room", "start_match").intent
    assert not step("hero_select", "hero:yao").intent
    flow, step = stepper()
    assert not step("hall").intent
    assert not step("hall", "battle", repeat=1).intent
    assert step("hall", "battle", repeat=1).intent
    assert not step("hall", "battle", repeat=1).intent


@pytest.mark.parametrize(
    "state",
    [
        "update_log",
        "launcher",
        "unknown",
        "health_cooldown",
        "rest_popup",
        "ranking_ban_pick",
        "ranking_match_select",
        "ranking_hero_select",
        "select_zone",
        "login",
        "paid",
    ],
)
def test_no_unexpected_taps(state):
    flow, step = stepper(True)
    assert not step(state, "confirm", "battle").intent
    assert step("hall", "battle", blocked="purchase").blocked


@pytest.mark.practice("U3")
def test_timeout_retry_budget_and_cancel():
    flow, step = stepper(True)
    assert step("battle_room", "start_match").intent
    step("matching")
    result = step("battle_room", "start_match")
    assert not result.intent and result.blocked == "match_cancelled"
    flow, step = stepper()
    for _ in range(8):
        step("hall", "battle")
    assert step("hall", "battle").blocked == "retry_budget"
    assert step("hall", "battle", at=200).blocked == "stage_timeout"
