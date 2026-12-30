"""
英雄状态检测配置

功能说明：
    定义各英雄的状态检测区域和参考颜色
    用于AI识别英雄当前的状态（如附身、技能冷却等）
"""

# 从typing模块导入类型提示
from typing import Any, Dict, List, Optional, Tuple

from wzry_ai.config.hero_profiles import PROFILES, StateType as StateType

StateConfig = Dict[str, Any]
HERO_STATE_CONFIGS: Dict[str, StateConfig] = {p.display: p.state() for p in PROFILES.values()}


def get_hero_state_config(hero_name: str) -> Optional[StateConfig]:
    """
    获取英雄状态检测配置

    功能说明：
        根据英雄中文名获取其状态检测配置

    参数说明：
        hero_name: 英雄名称（中文），如"瑶"、"蔡文姬"

    返回值：
        Optional[StateConfig]: 该英雄的状态检测配置字典，如果不存在则返回None
    """
    # 使用字典的get方法获取配置
    return HERO_STATE_CONFIGS.get(hero_name)


def get_all_hero_names() -> List[str]:
    """
    获取所有已配置的英雄名称列表

    功能说明：
        返回当前已配置状态检测的所有英雄名称

    参数说明：
        无参数

    返回值：
        List[str]: 英雄中文名列表
    """
    # 将字典的键转换为列表返回
    return list(HERO_STATE_CONFIGS.keys())


def add_hero_state_config(hero_name: str, config: StateConfig) -> None:
    """
    添加新的英雄状态配置（运行时动态添加）

    功能说明：
        在程序运行期间动态添加新的英雄状态配置
        用于扩展支持新的英雄

    参数说明：
        hero_name: 英雄名称（中文）
        config: 状态配置字典，格式与HERO_STATE_CONFIGS中的配置相同
    """
    # 将新配置添加到全局配置字典中
    HERO_STATE_CONFIGS[hero_name] = config


def update_state_color(
    hero_name: str, state_name: str, color_name: str, bgr: Tuple[int, int, int]
) -> None:
    """
    更新状态颜色配置

    功能说明：
        更新指定英雄、指定状态、指定颜色的BGR值
        用于校准或调整颜色识别参数

    参数说明：
        hero_name: 英雄名称（中文）
        state_name: 状态名称，如"附身状态"
        color_name: 颜色名称，如"未附身"
        bgr: BGR颜色值，格式为(B, G, R)的元组
    """
    # 检查英雄是否存在于配置中
    if hero_name in HERO_STATE_CONFIGS:
        # 获取该英雄的所有状态配置
        states = HERO_STATE_CONFIGS[hero_name].get("states", {})
        # 检查状态是否存在
        if state_name in states:
            # 获取该状态的所有颜色配置
            colors = states[state_name].get("colors", {})
            # 检查颜色是否存在
            if color_name in colors:
                # 更新BGR颜色值
                colors[color_name]["bgr"] = bgr


# 校准工具默认配置
# 用于颜色校准工具的默认参数设置
CALIBRATION_CONFIG: Dict[str, Any] = {
    "window_title": "MuMu模拟器12",  # 模拟器窗口标题
    "preview_size": (400, 400),  # 预览窗口大小（像素）
    "click_delay": 0.1,  # 点击延迟（秒）
    "sample_size": (40, 40),  # 采样区域大小（宽, 高）
}
