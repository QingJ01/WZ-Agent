"""Public API, with legacy controllers and optional packages loaded on demand."""

from importlib import import_module

_EXPORTS = {
    "SkillBase": ("skill_base", "SkillBase"),
    "SkillType": ("skill_base", "SkillType"),
    "TriggerCondition": ("skill_base", "TriggerCondition"),
    "CooldownType": ("skill_base", "CooldownType"),
    "SkillContext": ("skill_context", "SkillContext"),
    "DamageSkill": ("skill_types", "DamageSkill"),
    "ControlSkill": ("skill_types", "ControlSkill"),
    "HealShieldSkill": ("skill_types", "HealShieldSkill"),
    "BuffSkill": ("skill_types", "BuffSkill"),
    "AttachSkill": ("skill_types", "AttachSkill"),
    "ActiveItemSkill": ("skill_types", "ActiveItemSkill"),
    "SummonerSkill": ("skill_types", "SummonerSkill"),
    "HeroSkillLogicBase": ("hero_skill_logic_base", "HeroSkillLogicBase"),
    "YaoSkillLogic": ("yao_skill_logic_v2", "YaoSkillLogic"),
    "CaiwenjiSkillLogic": ("caiwenji_skill_logic_v2", "CaiwenjiSkillLogic"),
    "MingshiyinSkillLogic": ("mingshiyin_skill_logic_v2", "MingshiyinSkillLogic"),
    "GenericSkillManager": ("generic_skill_manager", "GenericSkillManager"),
    "GenericSkillContext": ("generic_skill_manager", "SkillContext"),
}

__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    module, attr = _EXPORTS[name]
    result = getattr(import_module(f".{module}", __name__), attr)
    globals()[name] = result
    return result


def __dir__():
    return sorted(set(globals()) | set(__all__))
