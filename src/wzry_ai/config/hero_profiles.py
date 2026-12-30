"""Ordered, device-independent source of hero capabilities and observation parameters.

Legacy tables are projections. A policy can propose a subset of these actions;
transport, user grants and the rule-only aim checks still apply independently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType


class StateType(Enum):
    ULT_ICON = "ult_icon"
    PASSIVE_ICON = "passive_icon"
    BUFF_ICON = "buff_icon"
    HP_BAR_COLOR = "hp_bar_color"
    MANA_BAR_COLOR = "mana_bar_color"
    CUSTOM_REGION = "custom_region"


class SkillType(str, Enum):
    AREA = "self_area"
    ALLY = "target_ally"
    ENEMY = "target_enemy"
    DIRECTION = "direction"
    FORM = "change_form"


@dataclass(frozen=True)
class HeroProfile:
    key: str
    display: str
    policy: str
    skills: dict[str, SkillType]
    ranges: dict[str, tuple[int, int, int]]
    spacing: tuple[int, int, float]
    priority: tuple[str, ...]
    signal: str
    label: str
    colors: dict[str, tuple[str, tuple[int, int, int], str]]
    attached_ranges: dict = field(default_factory=dict)
    region: tuple[int, int, int, int] = (1738, 608, 40, 40)
    threshold: float = 40.0

    def __post_init__(self):
        if not (
            re.fullmatch(r"[a-z][a-z0-9_]*", self.key)
            and self.display
            and self.policy.isidentifier()
            and self.signal
            and self.colors
            and all(isinstance(s, SkillType) for s in self.skills.values())
            and set(self.ranges) == {"q", "e", "r"}
            and all(
                len(t) == 3 and min(t) > 0
                for t in [*self.ranges.values(), *self.attached_ranges.values()]
            )
        ):
            raise ValueError("英雄描述不完整")
        if bool(self.attached_ranges) != ("attach_teammate" in self.skills):
            raise ValueError("附身能力与技能范围不一致")
        for key in ("skills", "ranges", "attached_ranges", "colors"):
            object.__setattr__(self, key, MappingProxyType(dict(getattr(self, key))))

    @property
    def condition(self):
        return self.signal, {name: spec[0] for name, spec in self.colors.items()}

    def registry(self):
        attach = bool(self.attached_ranges)
        return {
            "key": self.key,
            "policy": self.policy,
            "has_attach": attach,
            "skill_module": f"wzry_ai.skills.{self.key}_skill_logic_v2",
            "skill_class": f"{self.key.capitalize()}SkillLogic",
            "decision_module": "wzry_ai.battle."
            + ("yao_decision" if attach else "generic_support_decision"),
            "decision_class": "YaoDecisionMaker" if attach else "GenericSupportDecisionMaker",
        }

    def state(self):
        return {
            "description": f"{self.display} - {self.label}检测",
            "states": {
                self.label: {
                    "type": StateType.ULT_ICON,
                    "region": self.region,
                    "description": self.label,
                    "colors": {
                        name: {"bgr": bgr, "description": desc}
                        for name, (_, bgr, desc) in self.colors.items()
                    },
                    "threshold": self.threshold,
                }
            },
        }

    def support(self, lanes):
        follow, safe, avoid = self.spacing
        attach = bool(self.attached_ranges)
        config = {
            "follow_distance": follow,
            "safe_distance": safe,
            "avoid_weight": avoid,
            "has_attach_skill": attach,
            "attach_protect_duration": 5.0 if attach else 0.0,
            "priority_heroes": list(self.priority)
            or [
                h
                for lane in ("lane_adc", "lane_mid", "lane_jungle", "lane_top")
                for h in lanes.get(lane, ())
            ],
            "auto_maintenance": {
                "buy_item": {"enabled": True, "interval": 3, "key": "4"},
                "level_up": {"enabled": True, "interval": 5, "priority": ["R", "Q", "E"]},
            },
            "basic_attack": {
                "enabled": "basic_attack" in self.skills,
                "interval": 0.5,
                "can_attack_when_attached": self.signal == "link",
            },
        }
        if self.signal == "link":
            config.update(
                has_link_skill=True,
                link_range=self.ranges["q"][0],
                special_mechanics={"link_timeout": 12.0, "link_priority": "team"},
            )
        return config


_ADC = (
    "敖隐",
    "莱西奥",
    "戈娅",
    "艾琳",
    "蒙犽",
    "伽罗",
    "公孙离",
    "黄忠",
    "虞姬",
    "李元芳",
    "后羿",
    "狄仁杰",
    "马可波罗",
    "鲁班七号",
    "孙尚香",
)
_PROFILES = (
    HeroProfile(
        "yao",
        "瑶",
        "YaoPolicy",
        {
            "cast_q": SkillType.DIRECTION,
            "cast_e": SkillType.AREA,
            "attach_teammate": SkillType.ALLY,
            "detach": SkillType.FORM,
            "basic_attack": SkillType.ENEMY,
        },
        {"q": (689, 364, 571), "e": (599, 316, 496), "r": (599, 316, 496)},
        (50, 200, 0.5),
        (),
        "form",
        "附身状态",
        {
            "未附身": ("normal", (151, 181, 83), "普通状态，绿色图标"),
            "附身": ("attached", (150, 155, 109), "附身队友状态，黄绿色图标"),
            "鹿灵": ("deer", (107, 84, 213), "鹿灵状态，蓝色图标"),
        },
        attached_ranges={"q": (827, 437, 685), "e": (719, 379, 595), "r": (599, 316, 496)},
    ),
    HeroProfile(
        "caiwenji",
        "蔡文姬",
        "CaiPolicy",
        {"cast_q": SkillType.AREA, "cast_e": SkillType.DIRECTION, "cast_r": SkillType.AREA},
        {"q": (600, 300, 450), "e": (500, 250, 400), "r": (700, 350, 550)},
        (80, 250, 0.6),
        _ADC + ("张飞", "牛魔", "廉颇", "项羽", "刘邦", "白起"),
        "r",
        "大招状态",
        {
            "冷却中": ("cooldown", (128, 128, 128), "灰色，技能冷却中"),
            "可用": ("ready", (255, 200, 100), "金黄色，技能可用"),
            "释放中": ("casting", (100, 255, 255), "亮黄色，技能释放中"),
        },
    ),
    HeroProfile(
        "mingshiyin",
        "明世隐",
        "MingPolicy",
        {
            "cast_q": SkillType.ALLY,
            "cast_e": SkillType.FORM,
            "cast_r": SkillType.ALLY,
            "basic_attack": SkillType.ENEMY,
        },
        {"q": (600, 350, 550), "e": (400, 250, 400), "r": (800, 400, 600)},
        (100, 200, 0.5),
        _ADC + ("李白", "韩信", "露娜", "裴擒虎", "镜", "云缨"),
        "link",
        "链接状态",
        {
            "未链接": ("none", (128, 128, 128), "未链接任何目标"),
            "链接队友": ("ally", (100, 255, 100), "绿色，链接队友"),
            "链接敌人": ("enemy", (100, 100, 255), "红色，链接敌人"),
        },
    ),
)
PROFILES = MappingProxyType({h.key: h for h in _PROFILES})
if len(PROFILES) != len(_PROFILES) or len({h.display for h in _PROFILES}) != len(_PROFILES):
    raise ValueError("英雄描述重复")
HERO_KEYS = tuple(PROFILES)
HERO_TARGETS = frozenset(f"hero:{key}" for key in HERO_KEYS)
DEFAULT_HEROES = ",".join(HERO_KEYS)
