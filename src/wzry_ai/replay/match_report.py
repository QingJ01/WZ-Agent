"""Outcome diagnostics with explicit coverage. Never infer wins, hits or deaths from gaps."""

from __future__ import annotations

from collections import Counter
from math import isfinite

import numpy as np

from wzry_ai.config.hero_profiles import PROFILES

from .trace import read_trace


def ratio(n, d):
    return round(n / d, 6) if d else None


def _percentiles(values):
    if not values:
        return None
    return {f"p{q}": round(float(np.percentile(values, q)), 3) for q in (50, 95, 99)}


class EpisodeMetrics:
    def __init__(self, episode, mode):
        self.episode = episode
        self.mode = mode
        self.hero = ""
        self.count = Counter()
        self.times = Counter()
        self.previous = None
        self.receipts = {}
        self.ages = []
        self.gaps = []
        self.alive = False
        self.zeroes = 0
        self.recall_at = None
        self.casting_seen = False
        self.move_seen = False

    def observe_recall(self, o, w, used, fresh_icons):
        # Only explicit HUD outcomes can prove completion or cancellation.
        # Eight quiet seconds or a missing bar are not outcome evidence.
        counts = self.count
        if self.recall_at is not None:
            dt = o["at"] - self.recall_at
            signal = o.get("signals", {}).get("recall") if fresh_icons else None
            if not 0 < dt <= 10:
                self.recall_at = None
            elif signal in ("finished", "cancelled"):
                counts["recall_" + signal] += 1
                self.recall_at = None
            else:
                if signal == "casting" and not self.casting_seen:
                    counts["casting_seen"] += 1
                    self.casting_seen = True
                if dt < 8 and "move" in used and not self.move_seen:
                    counts["early_move"] += 1
                    self.move_seen = True
        if "recall" in used:
            counts["recall_sent"] += 1
            counts["recall_clear"] += w.get("recall_clear") is True
            self.recall_at = o["at"]
            self.casting_seen = self.move_seen = False

    def update(self, row):
        o, d = row["observation"], row["decision"]
        w = d["world"]
        self.hero = w.get("hero_key") or self.hero
        mode = self.mode
        counts = self.count
        counts["frames"] += 1
        counts["blocked"] += bool(d["blocked"])
        counts["confirmed"] += bool(d["hero"] and not d["blocked"])
        if self.previous:
            prev, tracked = self.previous
            dt = o["at"] - prev["at"]
            if o["generation"] == prev["generation"] and 0 < dt <= 0.5:
                self.times["valid"] += dt
                for key in tracked:
                    self.times[key] += dt
            else:
                self.alive = False
                self.zeroes = 0
                self.recall_at = None
                counts["time_gaps"] += 1
                if dt > 0:
                    self.gaps.append(dt)
        telemetry = row.get("telemetry") or {}
        if mode == "execute" and type(telemetry.get("authorized")) is bool:
            counts["gate_observed"] += 1
            counts["online"] += telemetry["authorized"]
            counts["suspended"] += bool(telemetry.get("suspended"))
        age = telemetry.get("decision_age_ms")
        if type(age) in (float, int) and isfinite(age) and age >= 0:
            self.ages.append(age)
        used = set()
        for r in row.get("receipts", []):
            counts["expired"] += r["reason"] == "expired"
            if r["outcome"] != "sent":
                continue
            used.add(r["action"])
            counts["sent"] += 1
            if r.get("target") and (
                r["action"] == "attach_teammate"
                or self.hero == "mingshiyin"
                and r["action"] == "cast_q"
            ):
                self.receipts[r["request_id"]] = (r["action"], r["target"], "unknown")
        for item in w.get("feedback", []):
            rid = item.get("request_id")
            if rid not in self.receipts:
                continue
            action, target, _ = self.receipts[rid]
            actual = item.get("actual_target") or item.get("observed_target")
            if actual:
                self.receipts[rid] = (action, target, "correct" if target == actual else "wrong")
        if mode == "demo":
            used.update(item.get("action") for item in row.get("inputs", []))
        counts["sent_frames"] += bool(used and mode == "execute")
        if (shadow := w.get("follow_shadow", {})).get("candidate"):
            counts["compared"] += 1
            counts["agreed"] += shadow["agree"] is True
        own = [b for b in o.get("bars", []) if b["team"] == "self" and b["confidence"] >= 0.9]
        fresh = lambda k: (
            o.get("status", {}).get(k, "ok") == "ok" and o.get("age_ms", {}).get(k, 0) <= 250
        )
        if mode == "execute":
            self.observe_recall(o, w, used, fresh("icons") and not d["blocked"])
        hp = own[0].get("hp") if len(own) == 1 and fresh("health") else None
        counts["hp_known"] += hp is not None
        if hp == 0 and self.alive:
            self.zeroes += 1
            if self.zeroes == 2:
                counts["observed_deaths"] += 1
                self.alive = False
        else:
            self.zeroes = 0
            if hp is not None and hp > 0:
                self.alive = True
        tracked = []
        if not d["blocked"] and d["hero"]:
            if w.get("form") == "attached" and fresh("icons"):
                tracked.append("attached")
                if w.get("host_id") and any(
                    e["id"] == w["host_id"] and e["team"] == "ally" and e.get("hp") not in (None, 0)
                    for e in w.get("entities", [])
                ):
                    tracked.append("host")
            if (
                w.get("form") != "attached"
                and w.get("battle") == "follow"
                and self.hero in PROFILES
                and w.get("follow")
                and fresh("minimap")
            ):
                target = next(
                    (v for v in w.get("follow_candidates", []) if v["id"] == w["follow"]), None
                )
                if target:
                    counts["follow_seen"] += 1
                    counts["in_range"] += target["distance"] <= 1.5 * PROFILES[self.hero].spacing[0]
            if fresh("icons"):
                for name in ("q", "e", "r"):
                    if o.get("signals", {}).get(name) != "ready":
                        continue
                    tracked.append(name + "_ready")
                    if mode not in {"execute", "demo"}:
                        continue
                    actions = {"cast_" + name}
                    if name == "r":
                        actions.update({"attach_teammate", "detach"})
                    if not actions & used:
                        tracked.append(name + "_idle")
        self.previous = (o, tracked)

    def report(self):
        c, t = self.count, self.times
        outcomes = Counter(value for _, _, value in self.receipts.values())
        known = outcomes["correct"] + outcomes["wrong"]
        distance = 1.5 * PROFILES[self.hero].spacing[0] if self.hero in PROFILES else None
        return {
            "episode": self.episode,
            "hero": self.hero,
            "frames": c["frames"],
            "blocked": c["blocked"],
            "observed_s": round(t["valid"], 3),
            "gap_count": c["time_gaps"],
            "excluded_gap_s": round(sum(self.gaps), 3),
            "self_hp_coverage": ratio(c["hp_known"], c["frames"]),
            "observed_death_lower_bound": c["observed_deaths"],
            "attached_s": round(t["attached"], 3),
            "verified_host_s": round(t["host"], 3),
            "follow": {
                "evaluable_frames": c["follow_seen"],
                "within_px": distance,
                "within_rate": ratio(c["in_range"], c["follow_seen"]),
                "shadow_compared": c["compared"],
                "shadow_agreement": ratio(c["agreed"], c["compared"]),
            },
            "control": {
                "online_rate": ratio(c["online"], c["gate_observed"]),
                "measured_frames": c["gate_observed"],
                "suspended_frames": c["suspended"],
                "sent_frames": c["sent_frames"],
                "expired": c["expired"],
            },
            "decision_age_ms": _percentiles(self.ages),
            "recall": {
                "sent": c["recall_sent"],
                "clear_at_request": c["recall_clear"],
                "casting_seen": c["casting_seen"],
                "finished": c["recall_finished"],
                "cancelled": c["recall_cancelled"],
                "unknown": c["recall_sent"] - c["recall_finished"] - c["recall_cancelled"],
                "moved_before_8s": c["early_move"],
            }
            if self.mode == "execute"
            else None,
            "targets": {
                "sent": len(self.receipts),
                "correct": outcomes["correct"],
                "wrong": outcomes["wrong"],
                "unknown": outcomes["unknown"],
                "known_accuracy": ratio(outcomes["correct"], known),
                "unknown_rate": ratio(outcomes["unknown"], len(self.receipts)),
            },
            "skills": {
                k: {
                    "ready_s": round(t[k + "_ready"], 3),
                    "idle_s": round(t[k + "_idle"], 3)
                    if self.mode in {"execute", "demo"}
                    else None,
                }
                for k in ("q", "e", "r")
            },
        }


def match_report(path):
    stream = read_trace(path)
    head = next(stream)
    games = {}
    mode = head["mode"]
    if mode == "replay":
        mode = head["resources"].get("recorded_mode", "replay")
    for row in stream:
        d = row["decision"]
        episode = d["episode"]
        if d["stage"] != "in_game" or episode < 1:
            continue
        if episode not in games:
            games[episode] = EpisodeMetrics(episode, mode)
        games[episode].update(row)
    return {
        "synthetic": bool(head["resources"].get("synthetic")),
        "redacted": bool(head["resources"].get("redacted")),
        "mode": head["mode"],
        "clock_basis": head["resources"].get("clock_basis", "unknown"),
        "evidence_mode": mode,
        "frame_source": head["resources"].get("frame_source", "unknown"),
        "episodes": [g.report() for g in games.values()],
        "device_writes": 0,
    }
