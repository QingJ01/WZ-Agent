"""Device-free, synthetic observations for the console tutorial and CI.

No game images, network requests or controllers. Synthetic receipts exercise
cooldowns and feedback only. The provenance flag permanently excludes these
samples from live candidate selection.
"""

from __future__ import annotations

from pathlib import Path

from wzry_ai.battle.engine import Engine
from wzry_ai.resources.catalog import dump_json
from wzry_ai.runtime.contracts import Detection, Event, Interface, Observation, Receipt
from wzry_ai.runtime.layout import Layout, SCREEN
from .trace import Step, TraceWriter

LAYOUT = Layout(SCREEN, SCREEN)


def _menus(hero):
    for state, button in (
        ("hall", "battle"),
        ("battle_mode_select", "5v5_canyon"),
        ("battle_5v5_type", "ai_mode"),
        ("battle_ai_mode", "ai_quick"),
        ("battle_ai_difficulty", "ai_bronze"),
        ("battle_start_practice", "start_practicing"),
        ("battle_room", "start_match"),
        ("matching", ""),
        ("match_found", "match_confirm"),
        ("match_confirmed", ""),
        ("hero_select", "hero:" + hero),
        ("hero_select", "hero_confirm"),
        ("game_loading_vs", ""),
    ):
        yield Interface(
            state,
            1.0,
            {button: (960, 540)} if button else {},
            selected=hero if button == "hero_confirm" else "",
            source="synthetic",
        )


def _match(frame, hero, index, variation):
    x, y = 120 + variation * 0.04, 130
    gap = 28 if index < 4 else 12
    hp = 92.0 - variation * 0.31
    tone = {"q": "ready", "e": "ready", "r": "ready", "f": "cooldown", "attack": "ready"}
    if hero == "yao":
        tone["form"] = "attached" if 6 <= index <= 11 else "deer" if index == 12 else "normal"
    elif hero == "mingshiyin":
        tone["link"] = "ally" if 6 <= index <= 14 else "none"
        if tone["link"] == "ally":
            tone.update(link_point="1148,500", stance="attack")
    if index in (8, 10, 18):
        tone["q"] = "cooldown"
    if index in (9, 11, 19):
        tone["e"] = "cooldown"
    if index >= 17:
        hp = 18.0 - variation * 0.08
        tone["recall"] = "ready" if index != 18 else "casting"
    maps = [Detection("self", x, y, hero), Detection("ally", x + gap, y, "houyi")]
    bars = [
        Detection("self", 920, 500, hp=hp, box=(830, 490, 1010, 510)),
        Detection(
            "ally",
            920 + gap * 19,
            500,
            hp=28.0 if 4 <= index <= 9 else 90.0,
            box=(830 + gap * 19, 490, 1010 + gap * 19, 510),
        ),
    ]
    if 7 <= index <= 13 or index >= 19:
        maps.append(Detection("enemy", x - 13, y, "daji"))
        bars.append(Detection("enemy", 673, 500, hp=80.0 - index, box=(583, 490, 763, 510)))
    if index in (2, 3):
        bars = []
    if index == 15:
        maps = []
    if index == 1:
        tone["level_1"] = "ready"
    return Observation(
        frame,
        round(frame * 0.3, 3),
        layout=LAYOUT.fingerprint,
        ui=Interface("in_game", 1.0, source="synthetic"),
        minimap=tuple(maps),
        bars=tuple(bars),
        signals=tone,
        events=(Event("tower_attack", 0.98),) if 9 <= index <= 12 else (),
    )


def observations(heroes=("yao", "caiwenji", "mingshiyin"), *, variation=0):
    """Yield a complete practice path and its local battle tick (-1 outside a match)."""
    frame = 0

    def screens(interfaces):
        nonlocal frame
        for ui in interfaces:
            for _ in range(2):
                frame += 1
                yield Observation(frame, round(frame * 0.3, 3), layout=LAYOUT.fingerprint, ui=ui), -1

    for hero in heroes:
        yield from screens(_menus(hero))
        for tick in range(21):
            frame += 1
            yield _match(frame, hero, tick, variation), tick
        yield from screens(
            Interface(s, 1.0, {k: (870, 760)}, source="synthetic")
            for s, k in (
                ("game_end", "continue"),
                ("mvp_display", "continue"),
                ("post_match_stats", "return_to_the_room"),
                ("return_to_room", "return_to_the_room"),
            )
        )
    yield from screens([Interface("hall", 1.0, source="synthetic")])


def _write(path, mode, heroes, variation):
    engine = Engine()
    resources = {
        **engine.resources,
        "synthetic": True,
        "layout": LAYOUT.fingerprint,
        "perception": {"fixture": "practice-v1"},
    }
    count = 0
    actions = {
        2: "no_op",
        4: "attach_teammate",
        7: "cast_q",
        8: "cast_e",
        9: "cast_q",
        10: "cast_e",
        11: "stay_attached",
        12: "cast_q",
        13: "basic_attack",
        14: "no_op",
        19: "cast_q",
    }
    with TraceWriter(path, resources, mode=mode, session=f"synthetic-{mode}-{variation}") as writer:
        for obs, tick in observations(heroes, variation=variation):
            decision = engine.step(obs)
            receipts = ()
            inputs = ()
            if mode == "execute":
                receipts = tuple(
                    Receipt(decision.request_id(i), a.action, "sent", "synthetic", a.target)
                    for i, a in enumerate(decision.accepted)
                )
                engine.feedback(obs, receipts)
            elif tick in actions:
                inputs = (
                    {
                        "source": "manual",
                        "at": obs.at + 0.025,
                        "action": actions[tick],
                        "payload": {"clock_verified": True},
                    },
                )
            writer.append(Step(obs, decision, receipts, inputs))
            count += 1
    return count


def generate_example(folder, *, training=True):
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=False)
    LAYOUT.save(root / "layout.json")
    count = _write(root / "practice.jsonl", "execute", ("yao", "caiwenji", "mingshiyin"), 0)
    if training:
        for i in range(10):
            _write(root / "data" / "human" / f"{i:02d}.jsonl", "demo", ("yao",), i + 1)
            _write(root / "data" / "rule" / f"{i:02d}.jsonl", "execute", ("yao",), i + 11)
    info = {
        "synthetic": True,
        "frames": count,
        "device_writes": 0,
        "trace": "practice.jsonl",
        "layout": "layout.json",
        "training_sessions": 20 if training else 0,
        "release_evidence": False,
    }
    dump_json(root / "example.json", info)
    return info


def follow_example(folder, *, games=15, seed=3969):
    """Simulated human joystick changes. Does not use the engine's choices as gold."""
    from math import cos, sin, pi
    import random

    if not 3 <= games <= 300:
        raise ValueError("跟随示例应为 3–300 局")
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=False)
    rng = random.Random(seed)
    for g in range(games):
        engine = Engine(practice=True)
        resources = {**engine.resources, "synthetic": True, "layout": LAYOUT.fingerprint}
        with TraceWriter(
            root / f"follow-{g:03d}.jsonl",
            resources,
            mode="demo",
            session=f"synthetic-follow-{seed}-{g}",
        ) as writer:
            offset = rng.uniform(-pi, pi)
            phase = rng.randrange(3)
            for n in range(1, 33):
                at = n / 8.0
                origin = (110 + 4 * cos(n / 7), 139 + 4 * sin(n / 7))
                x, y = origin
                maps = [Detection("self", x, y, "yao")]
                bars = [Detection("self", 950, 495, hp=rng.uniform(60, 100))]
                choices = []
                for j, key in enumerate(("houyi", "liubei", "zhouyv")):
                    theta = offset + j * 2 * pi / 3 + 0.04 * n + rng.uniform(-0.05, 0.05)
                    u, v = cos(theta), sin(theta)
                    radius = rng.uniform(11, 18)
                    hp = rng.uniform(27, 42) if (n // 4 + phase) % 3 == j else rng.uniform(62, 100)
                    maps.append(Detection("ally", x + radius * u, y + radius * v, key))
                    bars.append(
                        Detection("ally", 950 + radius * u * 19, 495 + radius * v * 19, hp=hp)
                    )
                    choices.append((hp, u, v))
                obs = Observation(
                    n,
                    at,
                    layout=LAYOUT.fingerprint,
                    ui=Interface("in_game", 0.99, source="synthetic"),
                    minimap=tuple(maps),
                    bars=tuple(bars),
                    signals={"form": "normal", "r": "cooldown"},
                )
                d = engine.step(obs)
                _, dx, dy = min(choices)
                inputs = (
                    (
                        {
                            "source": "manual",
                            "at": at + 0.02,
                            "action": "move",
                            "payload": {"clock_verified": True, "dx": dx, "dy": dy},
                        },
                    )
                    if n > 1
                    else ()
                )
                writer.append(Step(obs, d, inputs=inputs))
    return dict(synthetic=True, shadow_only=True, games=games, frames=games * 32, device_writes=0)
