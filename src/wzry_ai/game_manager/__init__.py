"""Public API, with legacy controllers and optional packages loaded on demand."""

from importlib import import_module

__version__ = "1.0.0"
_EXPORTS = {
    "GameStateDetector": ("state_detector", "GameStateDetector"),
    "DetectionResult": ("state_detector", "DetectionResult"),
    "TemplateMatcher": ("template_matcher", "TemplateMatcher"),
    "MatchResult": ("template_matcher", "MatchResult"),
    "ClickExecutor": ("click_executor", "ClickExecutor"),
    "GameState": ("state_definitions", "GameState"),
    "STATE_SIGNATURES": ("state_definitions", "STATE_SIGNATURES"),
    "get_state_flow": ("state_definitions", "get_state_flow"),
    "get_state_description": ("state_definitions", "get_state_description"),
    "is_startup_state": ("state_definitions", "is_startup_state"),
    "is_game_active": ("state_definitions", "is_game_active"),
    "TransitionRule": ("state_transitions", "TransitionRule"),
    "STATE_TRANSITION_RULES": ("state_transitions", "STATE_TRANSITION_RULES"),
    "get_transition_rules": ("state_transitions", "get_transition_rules"),
    "get_possible_next_states": ("state_transitions", "get_possible_next_states"),
    "is_valid_transition": ("state_transitions", "is_valid_transition"),
    "DetectionLevel": ("detection_strategies", "DetectionLevel"),
    "DetectionStrategy": ("detection_strategies", "DetectionStrategy"),
    "HierarchicalDetectionStrategy": ("detection_strategies", "HierarchicalDetectionStrategy"),
    "DeepDetectionStrategy": ("detection_strategies", "DeepDetectionStrategy"),
    "DetectionStrategyFactory": ("detection_strategies", "DetectionStrategyFactory"),
    "HERO_AVATAR_PARENT_MODES": ("detection_strategies", "HERO_AVATAR_PARENT_MODES"),
    "PARENT_MODE_TO_STATE": ("detection_strategies", "PARENT_MODE_TO_STATE"),
    "StateVisualizer": ("state_visualizer", "StateVisualizer"),
    "StateTransition": ("state_visualizer", "StateTransition"),
    "FlowProgress": ("state_visualizer", "FlowProgress"),
    "PopupHandler": ("popup_handler", "PopupHandler"),
    "PopupAction": ("popup_handler", "PopupAction"),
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
