"""Device-free long matches and measured target feedback.

Run as a module for the full 15-minute comparisons. The normal suite keeps the
multi-fault, hold/release and negative samples. Only fake device endpoints exist.
"""

import json
import random
from collections import Counter
from dataclasses import replace
from math import atan2, cos, pi
from unittest.mock import patch

from tests.test_action_writer import layout, writer
from tests.test_directed_support import decide, mock_writer
from tests.test_episode_engine import D, Engine, actions, battle, board, sent


def long_match(kind, frames=6750, seed=3969):
    rng = random.Random(seed)
    engine = Engine(nav=board(), practice=True)
    log, output = writer()
    pivot = frames // 2
    faults = {pivot: kind}
    if kind == "mixed":
        faults = {
            n: rng.choice(["wrong", "drop", "double", "late", "health", "minimap", "ui"])
            for n in range(19, frames - 10, 37)
        }
    if kind == "bursts":
        # Half-second identity bursts, 4 s respawn, partial occlusion, a late
        # inference burst and fluctuating enemy visibility, all in one match.
        faults = {}
        for start in range(0, frames - 200, 375):
            for offset, length, label in [
                (12, rng.randint(3, 9), rng.choice(("wrong", "double", "health"))),
                (40, 30, "respawn"),
                (145, 6, "late"),
            ]:
                faults.update(dict.fromkeys(range(start + offset, start + offset + length), label))
    if kind == "intermittent":
        # A declared hypothesis, not a measured rate: 1% drops, 0.1% identity
        # conflicts, 0.1% late decisions and 0.05% channel failures.
        faults = {}
        for k in range(3, frames - 3):
            p = rng.random()
            if p < 0.0005:
                faults[k] = "health"
            elif p < 0.0015:
                faults[k] = "wrong"
            elif p < 0.0025:
                faults[k] = "late"
            elif p < 0.0125:
                faults[k] = "drop"
    counts = Counter()
    now = 0.0
    with (
        patch("wzry_ai.control.dispatch.monotonic", lambda: now),
        patch("wzry_ai.control.permissions.monotonic", lambda: now),
    ):
        for n in range(1, frames + 1):
            x = 80 + abs(n % 40 - 20)
            fault = faults.get(n, "")
            hero = "daji" if fault == "wrong" else "yao"
            o = replace(
                battle(
                    n,
                    hero,
                    at=n / 7.5,
                    x=x,
                    ally_x=x + 13,
                    hp=92 + rng.uniform(-1.5, 1.5),
                    signals={"r": "cooldown"},
                ),
                layout=layout.fingerprint,
            )
            overlap = False
            if kind == "bursts":
                phase = n % 375
                if fault == "respawn":
                    o = replace(o, minimap=o.minimap[1:], bars=())
                if 87 <= phase < 132:
                    from tests.test_battle_memory import hidden_self

                    view = hidden_self(n, near=101)
                    o = replace(
                        view, at=o.at, layout=o.layout, signals={**view.signals, "r": "cooldown"}
                    )
                    if phase >= 90:
                        overlap = True
                        omitted = "ally" if (n // 375) % 2 else "self"
                        o = replace(o, minimap=tuple(m for m in o.minimap if m.team != omitted))
                else:
                    distant = tuple(
                        D("enemy", 200 + j * 13, 145 + 9 * j, key)
                        for j, key in enumerate(("daji", "liubei", "libai", "lubanqihao", "zhouyu"))
                        if rng.random() < 0.55
                    )
                    o = replace(o, minimap=(*o.minimap, *distant))
            if fault == "drop":
                o = replace(o, minimap=o.minimap[1:])
            if fault == "double":
                o = replace(o, minimap=(*o.minimap, D("self", x + 2, 130, "daji")))
            if fault == "manual":
                output.stop()
            if fault in {"ui", "minimap", "health"}:
                o = replace(o, status={fault: "error"})
            now = max(now + 0.001, o.at + (0.235 if fault == "late" else rng.uniform(0.03, 0.125)))
            d = engine.step(o)
            rs = output.apply(o, d)
            engine.feedback(o, rs)
            ok = any(r.outcome == "sent" for r in rs)
            if overlap:
                assert not log.hold
                assert set(r.action for r in rs if r.outcome == "sent") <= {"cast_q", "cast_e"}
                counts["single_portrait_frames"] += 1
                counts["single_portrait_casts"] += ok
            if fault and fault != "clean":
                assert not ok and not log.hold
                counts["faults"] += 1
            if n > 1:
                counts["eligible"] += 1
                counts["authorized"] += output.gate.allows("battle")
                counts["suspended"] += output.gate.suspended
                counts["success"] += ok
            counts["after"] += ok and n > pivot
            counts["stale_sent"] += sum(
                r.outcome == "sent" and now >= o.at + i.ttl_ms / 1000
                for r, i in zip(rs, d.accepted)
            )
    counts["recoveries"] = output.recoveries
    counts["revoked"] = output.gate.revoked
    output.stop()
    assert not log.hold
    return {
        **counts,
        "online_rate": round(counts["authorized"] / counts["eligible"], 6),
        "send_rate": round(counts["success"] / counts["eligible"], 6),
        "injected": dict(Counter(faults.values())) if kind != "clean" else {},
    }


def recall_trials(n=120, seed=3969):
    nav = board()
    rng = random.Random(seed)
    counts = Counter()
    for trial in range(n):
        e = Engine(practice=True, nav=nav)
        for k in range(1, 63):
            hp = 24 + rng.choice([-1, 0, 0, 1])
            signal = "casting" if trial % 2 and 3 <= k <= 6 else "ready" if k < 3 else "unknown"
            o = battle(k, hp=hp, at=k * 0.132, signals={"r": "cooldown", "recall": signal})
            d = e.step(o)
            if k == 2:
                assert actions(d) == {"recall"}
                sent(e, d, o)
            if k >= 3:
                counts["moves"] += "move" in actions(d)
                counts["interrupted"] += d.world["battle"] != "recall"
        counts["trials"] += 1
    return dict(counts)


def aim_trials(hero, n=90, seed=3969, *, negative=True):
    """Decode the actual second pointer, including synthetic misses, wrong hits and occlusion."""
    rng = random.Random(seed)
    counts = Counter()
    for trial in range(n):
        angle = rng.uniform(-pi, pi)
        angles = tuple(angle + i * 2 * pi / 3 + rng.uniform(-0.05, 0.05) for i in range(3))
        chosen = trial % 3
        e, o, d = decide(hero, protect=chosen, angles=angles)
        w, events = mock_writer()
        rs = w.apply(o, d)
        e.feedback(o, rs)
        w.stop()
        directed = next((i for i in d.accepted if i.aim), None)
        vx, vy = (a - b for a, b in zip(o.bars[chosen + 1].point, o.bars[0].point))
        rx, ry = (599, 316 if vy < 0 else 496) if hero == "yao" else (600, 350 if vy < 0 else 550)
        legal = (vx / rx) ** 2 + (vy / ry) ** 2 <= 1
        if not directed:
            assert not legal
            counts["out_of_range"] += 1
            continue
        assert legal
        assert all(r.outcome == "sent" for r in rs)
        touches = [evt for evt in events if evt[1] == events[2][1]]
        assert [v[0] for v in touches] == [0, 2, 1]
        dx, dy = (touches[-1][j] - touches[0][j] for j in (2, 3))
        drag = atan2(dy, dx)
        hit = max(range(3), key=lambda i: cos(drag - angles[i]))
        counts["direction_correct"] += hit == chosen
        counts["sent"] += 1
        outcome = trial % 10 if negative else 0
        if outcome == 8:
            hit = (hit + 1) % 3
        maps = list(o.minimap)
        bars = list(o.bars)
        if hero == "yao":
            maps[hit + 1] = replace(maps[hit + 1], x=100, y=130)
            bars[hit + 1] = replace(bars[hit + 1], x=960, y=475)
            bars.pop(0)
            if outcome == 9:
                bars = []
            signals = {"form": "attached"}
        else:
            p = bars[hit + 1].point
            signals = {"link": "ally"}
            if outcome != 9:
                signals["link_point"] = f"{round(p[0])},{round(p[1])}"
        feedback = []
        for j in range(1, 10):
            view = e.step(
                replace(
                    o,
                    frame=2 + j,
                    at=o.at + j * 0.125,
                    minimap=tuple(maps),
                    bars=tuple(bars),
                    signals=signals,
                )
            )
            feedback.extend(
                r for r in view.world.get("feedback", []) if r["action"] == directed.action
            )
            if feedback:
                break
        assert len(feedback) == 1
        result = feedback[0]["target_feedback"]
        counts[result] += 1
        assert result == (
            "unknown" if outcome == 9 else "wrong_target" if outcome == 8 else "correct"
        )
    return dict(counts)


def test_fifteen_minutes_with_random_jitter_drops_and_conflicts():
    run = long_match("intermittent")
    assert run["online_rate"] > 0.99 and run["stale_sent"] == 0
    assert not run["revoked"] and run["recoveries"] > 0 and run["suspended"] > 0
    assert set(run["injected"]) == {"drop", "health", "wrong", "late"}


def test_five_minutes_intermittent_faults_still_have_control():
    run = long_match("mixed", 2250)
    assert not run["revoked"] and run["success"] > 2000 and run["recoveries"] >= 40
    assert not run["stale_sent"] and run["suspended"] > 0


def test_recall_noise_and_interrupted_cast_marker():
    result = recall_trials(24)
    assert result == {"trials": 24, "moves": 0, "interrupted": 0}


def test_target_metrics_include_known_misses_and_unknown():
    for key in ("yao", "mingshiyin"):
        result = aim_trials(key, n=20)
        valid = 18 if key == "yao" else 20
        assert result["sent"] == result["direction_correct"] == valid
        assert result.get("out_of_range", 0) == 20 - valid
        assert result["correct"] == valid - 4 and result["unknown"] == result["wrong_target"] == 2


def test_bursts_respawn_and_overlapping_portraits_in_one_match():
    report = long_match("bursts", frames=750)
    assert report["single_portrait_frames"] == 84 and report["single_portrait_casts"] > 10
    assert report["recoveries"] == 6 and report["after"] > 0
    assert not report["revoked"] and not report["stale_sent"]


def repeated_matches(start_seed=3969, count=20, kind="intermittent"):
    from statistics import mean, median

    runs = [dict(seed=i, **long_match(kind, seed=i)) for i in range(start_seed, start_seed + count)]
    rates = [r["online_rate"] for r in runs]
    return {
        "runs": runs,
        "total": len(runs),
        "mean": mean(rates),
        "median": median(rates),
        "low": min(rates),
        "high": max(rates),
        "above99": sum(r > 0.99 for r in rates),
        "revoked": sum(r["revoked"] for r in runs),
        "stale_sent": sum(r["stale_sent"] for r in runs),
        "mean_send_rate": mean(r["send_rate"] for r in runs),
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="运行模拟设备上的等效十五分钟回归")
    parser.add_argument(
        "--replicates", type=int, default=0, help="额外间歇故障对局数，种子从 3969 开始"
    )
    parser.add_argument("--bursts", type=int, default=0, help="额外成串故障、复活及附身遮挡对局数")
    args = parser.parse_args()
    if not (0 <= args.replicates <= 1000 and 0 <= args.bursts <= 1000):
        parser.error("对局数应在 0–1000 之间")
    print(
        json.dumps(
            {
                "synthetic": True,
                "device_writes": 0,
                "intermittent_replicates": repeated_matches(count=args.replicates)
                if args.replicates
                else None,
                "burst_replicates": repeated_matches(count=args.bursts, kind="bursts")
                if args.bursts
                else None,
                "matches": {
                    k: long_match(k)
                    for k in ("clean", "drop", "wrong", "late", "intermittent", "mixed", "manual")
                },
                "recall": recall_trials(),
                "direction_only": {h: aim_trials(h, negative=False) for h in ("yao", "mingshiyin")},
                "targets": {h: aim_trials(h) for h in ("yao", "mingshiyin")},
            },
            indent=2,
            sort_keys=True,
        )
    )
