"""Public API, with legacy controllers and optional packages loaded on demand."""

from importlib import import_module

_EXPORTS = {
    "UnifiedMovement": ("unified_movement", "UnifiedMovement"),
    "StuckDetector": ("unified_movement", "StuckDetector"),
    "get_movement_controller": ("unified_movement", "get_movement_controller"),
    "MIN_FOLLOW_DISTANCE": ("unified_movement", "MIN_FOLLOW_DISTANCE"),
    "run_fusion_logic_v2": ("movement_logic_yao", "run_fusion_logic_v2"),
    "move_direction": ("movement_logic_yao", "move_direction"),
    "latest_model1_data": ("movement_logic_yao", "latest_model1_data"),
    "_locked_target_for_model1": ("movement_logic_yao", "_locked_target_for_model1"),
    "BaseSupportHero": ("base_follow_logic", "BaseSupportHero"),
    "YaoFollowLogic": ("base_follow_logic", "YaoFollowLogic"),
    "CaiwenjiFollowLogic": ("base_follow_logic", "CaiwenjiFollowLogic"),
    "MingshiyinFollowLogic": ("base_follow_logic", "MingshiyinFollowLogic"),
    "create_support_hero": ("base_follow_logic", "create_support_hero"),
    "SUPPORTED_SUPPORT_HEROES": ("base_follow_logic", "SUPPORTED_SUPPORT_HEROES"),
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
