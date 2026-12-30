"""
辅助英雄特定配置模块

功能说明：
    本模块定义各辅助英雄的详细配置参数，包括跟随距离、安全距离、
    优先跟随的英雄列表、自动维护设置等，用于AI控制辅助英雄的行为决策。

参数说明：
    无直接参数，通过导入变量和调用函数使用

返回值说明：
    无直接返回值，提供配置字典和查询函数
"""

# 从基础配置模块导入相关阈值参数
from wzry_ai.config.base import FOLLOW_THRESHOLD, SAFE_ENEMY_DISTANCE, AVOID_ENEMY_WEIGHT

# 从英雄映射模块导入分路英雄配置
from wzry_ai.config.heroes.mapping import LANE_HEROES

from wzry_ai.config.hero_profiles import PROFILES

SUPPORT_HERO_CONFIG = {p.display: p.support(LANE_HEROES) for p in PROFILES.values()}
SUPPORTED_SUPPORT_HEROES = list(SUPPORT_HERO_CONFIG)


def get_hero_config(hero_name: str) -> dict:
    """
    获取指定英雄的配置，如果不存在则返回默认配置
    
    功能说明：
        查询指定辅助英雄的详细配置，如果该英雄没有特定配置，
        则返回基于基础配置生成的默认配置
    
    参数说明：
        hero_name: 英雄中文名字符串，如"瑶"、"蔡文姬"等
        
    返回值说明：
        dict: 英雄配置字典，包含跟随距离、安全距离、技能设置等参数
    """
    # 定义默认配置，使用从base模块导入的阈值参数
    default_config = {
        "follow_distance": FOLLOW_THRESHOLD,      # 默认跟随距离
        "safe_distance": SAFE_ENEMY_DISTANCE,     # 默认安全距离
        "avoid_weight": AVOID_ENEMY_WEIGHT,       # 默认避敌权重
        "has_attach_skill": False,                # 默认没有附身技能
        "attach_protect_duration": 0,             # 默认附身保护时长为0
        "priority_heroes": [],                    # 默认优先英雄列表为空
    }
    # 从配置字典中获取指定英雄的配置，不存在则返回默认配置
    return SUPPORT_HERO_CONFIG.get(hero_name, default_config)
