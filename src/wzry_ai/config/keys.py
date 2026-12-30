"""
统一按键映射配置模块

功能说明：
    集中管理游戏中所有按键映射，避免分散在各个模块中硬编码。
    所有需要发送键盘按键的模块都应从此处导入按键常量。

分类：
    - 技能按键：Q/E/R 等技能释放按键
    - 召唤师技能按键：F/C 等召唤师技能按键
    - 装备/升级按键：1/2/3/4 等装备和升级按键
    - 移动按键：W/A/S/D 方向控制
    - 攻击按键：Space 普通攻击
"""

# ===== 技能释放按键 =====
KEY_SKILL_1 = "q"  # 一技能按键
KEY_SKILL_2 = "e"  # 二技能按键
KEY_SKILL_ULT = "r"  # 大招按键

# ===== 召唤师技能按键 =====
KEY_SUMMONER_F = "f"  # 召唤师技能F（治疗术/汇流为兵等）
KEY_SUMMONER_C = "c"  # 召唤师技能C（恢复等）

# ===== 装备主动技能按键 =====
KEY_ACTIVE_ITEM = "t"  # 主动装备技能按键（救赎/星泉等）

# ===== 升级技能按键 =====
KEY_LEVEL_ULT = "3"  # 升级大招
KEY_LEVEL_1 = "1"  # 升级一技能
KEY_LEVEL_2 = "2"  # 升级二技能

# ===== 购买装备按键 =====
KEY_BUY_ITEM = "4"  # 购买装备

# ===== 攻击按键 =====
KEY_ATTACK = "space"  # 普通攻击

# ===== 移动方向按键（WASD） =====
KEY_MOVE_UP = "w"  # 向上移动
KEY_MOVE_LEFT = "a"  # 向左移动
KEY_MOVE_DOWN = "s"  # 向下移动
KEY_MOVE_RIGHT = "d"  # 向右移动

KEY_RECALL = "b"
ACTION_KEYS = {
    "cast_q": KEY_SKILL_1,
    "cast_e": KEY_SKILL_2,
    "cast_r": KEY_SKILL_ULT,
    "attach_teammate": KEY_SKILL_ULT,
    "detach": KEY_SKILL_ULT,
    "cast_f": KEY_SUMMONER_F,
    "cast_active_item": KEY_ACTIVE_ITEM,
    "recover": KEY_SUMMONER_C,
    "recall": KEY_RECALL,
    "basic_attack": KEY_ATTACK,
    "level_ult": KEY_LEVEL_ULT,
    "level_1": KEY_LEVEL_1,
    "level_2": KEY_LEVEL_2,
    "buy_item": KEY_BUY_ITEM,
}
TOUCH_RATIOS = {
    KEY_ATTACK: (0.91, 0.80),
    KEY_SKILL_1: (0.755, 0.865),
    KEY_SKILL_2: (0.81, 0.735),
    KEY_SKILL_ULT: (0.89, 0.625),
    KEY_SUMMONER_F: (0.685, 0.895),
    KEY_SUMMONER_C: (0.62, 0.895),
    KEY_ACTIVE_ITEM: (0.645, 0.77),
    KEY_RECALL: (0.565, 0.895),
    KEY_LEVEL_1: (0.708, 0.765),
    KEY_LEVEL_2: (0.751, 0.595),
    KEY_LEVEL_ULT: (0.858, 0.51),
    KEY_BUY_ITEM: (0.88, 0.1482),
}
