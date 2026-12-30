"""Map registration, field evidence and conservative distance tests."""

import itertools
from dataclasses import replace
from math import dist

from tests.test_episode_engine import D, Engine, actions, battle, board
from wzry_ai.movement.field import segment_distance
from wzry_ai.runtime.contracts import Event
from wzry_ai.runtime.contracts import MapCue as C


def run(cues=(), *, transform=None, events=(), nav=None, **kwargs):
    nav = nav or board()
    e = Engine(nav=nav, react_to_events=True)

    def sample(i):
        o = replace(battle(i, **kwargs), cues=tuple(cues), arena_map=nav.version, events=events)
        return transform(o) if transform else o

    for i in (1, 2):
        d = e.step(sample(i))
    return e, d, sample


base = C("base", "ally", 22, 145)
tower = C("tower", "enemy", 110, 130, radius=16)


def test_retreat_knows_home_and_not_the_opposite_lane():
    _, d, _ = run([base], enemy=True, hp=15)
    assert d.world["battle"] == "retreat"
    path = d.world["path"]
    assert path and dist(path[-1], base.point) < dist(path[0], base.point)


def test_unconfirmed_tower_never_turns_unknown_event_into_self():
    attack = Event("tower_attack", 1)
    _, d, _ = run(events=(attack,))
    assert d.world["battle"] != "retreat"
    _, d, _ = run([base], events=(replace(attack, owner="self"),))
    assert "move" in actions(d) and d.world["battle"] == "retreat"
    _, d, _ = run([tower])
    assert d.world["tower_danger"] and "move" in actions(d)
    assert dist(d.world["path"][-1], tower.point) > dist((100, 130), tower.point)


def test_tower_barrier_and_friendly_wave():
    t = C("tower", "enemy", 125, 130, radius=12)
    _, d, _ = run([t], ally_x=150, bars=False)
    route = d.world["path"]
    assert len(route) >= 3 and "move" in actions(d)
    assert all(segment_distance(t.point, a, b) > t.radius for a, b in itertools.pairwise(route))
    _, d, _ = run([tower, C("minion", "ally", 109, 134)])
    assert not d.world["tower_danger"]
    _, d, _ = run(
        [tower, C("minion", "ally", 109, 134)], events=(Event("tower_attack", 1, "self"),)
    )
    assert d.world["tower_danger"]


def test_tower_loss_needs_positive_confirmation_and_does_not_survive_new_episode():
    e, d, make = run([tower])
    for i in range(3, 5):
        d = e.step(replace(make(i), cues=(replace(tower, state="gone"),)))
        assert d.world["tower_danger"] == (i == 3)
    d = e.step(replace(make(5), cues=()))
    assert not d.world["tower_danger"]
    assert e.step(replace(make(6), arena_map="wrong")).blocked == "arena_mismatch"


def test_follow_invalidates_a_large_jump_after_hysteresis():
    e = Engine(nav=board())
    for n in range(1, 22):
        o = battle(n, bars=False)
        o = replace(
            o,
            minimap=(
                o.minimap[0],
                D("ally", 103 if n < 20 else 20, 130 if n < 20 else 300, "aoyin"),
                D("ally", 104, 130, "zhouyv"),
            ),
        )
        d = e.step(o)
        if n == 19:
            old = d.world["follow"]
        if n == 20:
            assert d.world["follow"] and d.world["follow"] != old
    assert d.world["switches"] == 1


def test_no_follow_choose_friendly_safe_tower_only_if_observed():
    allied = C("tower", "ally", 67, 115, radius=16)
    strip = lambda o: replace(o, bars=o.bars[:1], minimap=o.minimap[:1])
    _, d, _ = run([base, allied], transform=strip)
    assert d.world["navigation"] == "regroup" and "move" in actions(d)
    assert "move" not in actions(run(transform=strip)[1])


def test_fight_side_and_outnumbered_retreat():
    def contest(n):
        def enrich(o):
            pts = [(10, 0), (13, -4), (13, 4), (16, -2), (16, 2)][:n]
            return replace(
                o,
                minimap=(
                    *o.minimap,
                    *(D("enemy", 100 + x, 130 + y, str(i)) for i, (x, y) in enumerate(pts)),
                ),
                bars=(*o.bars, *(D("enemy", 920 + 19 * x, 500 + 19 * y, hp=100) for x, y in pts)),
            )

        return run(transform=enrich, hero="caiwenji", hp=45, ally_hp=20)[1]

    d = contest(1)
    assert d.world["battle"] == "fight" and d.world["navigation"] in {"position", "holding"}
    d = contest(5)
    assert d.world["battle"] == "retreat" and d.world["outnumbered"]
    assert next(i for i in d.accepted if i.action == "move").point[0] < 0
    assert "cast_r" in actions(d)


def test_opening_spawn_needs_three_nearby_samples_and_cannot_leak():
    from types import SimpleNamespace

    from wzry_ai.movement.field import Field

    for opening in (True, False):
        f = Field(board(), (19.0, 19.0), opening=opening)
        for n, p in enumerate(((20, 351), (100, 120), (21, 351), (20, 351), (21, 351)), 1):
            f.update(battle(n), SimpleNamespace(map=p), False)
            if n < 5:
                assert f.home is None
        assert f.home == ((21, 351) if opening else None)
        assert f.home_source == ("spawn" if opening else "unknown")
        f.update(replace(battle(6), cues=(base,)), SimpleNamespace(map=(20, 351)), False)
        assert f.home == base.point and f.home_source == "profile"


def test_blocked_tower_cell_can_still_offer_reachable_cover():
    from types import SimpleNamespace

    from wzry_ai.movement.field import Field

    nav = board()
    f = Field(nav, (19.0, 19.0))
    start = (100, 130)
    center = nav.pixel((40, 25))
    assert not nav.layers.is_walkable(*nav.cell(center))
    friendly = C("tower", "ally", *center, radius=24)
    me = SimpleNamespace(map=start)
    f.update(replace(battle(1), cues=(base, friendly)), me, False)
    targets = f.cover_points(start, center, 24)
    assert targets and all(
        dist(center, t) <= 24 and nav.layers.is_walkable(*nav.cell(t)) for t in targets
    )
    path = f.regroup(me).path
    assert path[0] == start and path[-1] in targets
    assert all(
        nav.finder._line_of_sight(nav.cell(a), nav.cell(b)) for a, b in itertools.pairwise(path)
    )


def test_incoming_tower_hit_without_heading_uses_recent_safe_trail_only():
    from types import SimpleNamespace

    from wzry_ai.movement.field import Field

    f = Field(board(), (19.0, 19.0))
    me = SimpleNamespace(map=(110, 130))
    f.update(battle(1), SimpleNamespace(map=(92, 130)), False)
    f.update(battle(4), me, True)
    escape = f.retreat(me, [], [])
    assert escape.reason == "tower_fallback" and escape.path[-1] == (92, 130)
    f.update(battle(65), me, True)
    assert not f.retreat(me, [], []).intent
    support = SimpleNamespace(map=(118, 141), hp=80)
    assert f.retreat(me, [], [support]).path[-1] == support.map


def test_follow_reappearance_after_brief_loss_is_still_checked_for_a_jump():
    engine = Engine(nav=board())
    for n in range(1, 6):
        obs = battle(n, "caiwenji", bars=False)
        friend = D("ally", 104 if n < 5 else 282, 130 if n < 5 else 310, "aoyin")
        team = [obs.minimap[0], D("ally", 130, 131, "zhouyv")]
        if n != 4:
            team.append(friend)
        d = engine.step(replace(obs, minimap=tuple(team)))
        if n == 3:
            original = d.world["follow"]
        if n == 4:
            assert d.world["selection"] == "missing_hold"
    assert d.world["follow_excluded"].get(original) == "jump"
    assert d.world["follow"] and d.world["follow"] != original


def test_follow_skips_recalling_and_spawn_teammates():
    def place(obs):
        return replace(
            obs,
            minimap=(
                obs.minimap[0],
                D("ally", 113, 130, "aoyin"),
                D("ally", 125, 130, "zhouyv"),
                D("ally", 22, 145, "houyi"),
            ),
        )

    _, d, _ = run(
        [base, C("recall", "ally", 113, 130)], hero="caiwenji", bars=False, transform=place
    )
    assert set(d.world["follow_excluded"].values()) == {"base", "recalling"}
    assert [c["key"] for c in d.world["follow_candidates"]] == ["zhouyv"]
