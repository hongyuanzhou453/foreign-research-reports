#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
外资研报分类索引 — 配置文件
包含：券商归一化映射、行业分类体系、公司映射、评级关键词
"""

from lib.config_loader import brokers_config, classification_rules_config, entities_config

# ============================================================
# 一、券商归一化映射
# ============================================================
# key: 文件名中出现的券商变体（原始形式）
# value: 归一化后的券商名
BROKER_ALIASES = brokers_config().broker_aliases

# 券商识别的优先匹配顺序（长名优先，避免 "花旗" 先于 "花旗银行" 被匹配）
# 实际匹配时使用按长度降序排列的列表
BROKER_PATTERNS_SORTED = sorted(BROKER_ALIASES.keys(), key=len, reverse=True)


# ============================================================
# 二、分类规则体系
# ============================================================
# 行业关键词、ticker 行业映射、评级规则和输出顺序已外置到
# config/classification_rules.yaml；config.py 继续暴露原有常量名。

_classification_rules = classification_rules_config()
INDUSTRY_TAXONOMY = _classification_rules.industry_taxonomy
KEYWORD_WEIGHTS = _classification_rules.keyword_weights
TICKER_INDUSTRY = _classification_rules.ticker_industry
RATING_KEYWORDS = _classification_rules.rating_keywords
RATING_ACTION_KEYWORDS = _classification_rules.rating_action_keywords
INDUSTRY_ORDER = _classification_rules.industry_order
EXCLUDE_KEYWORDS = _classification_rules.exclude_keywords

# 默认权重
DEFAULT_KEYWORD_WEIGHT = 1.5

# ============================================================
# 三、实体识别规则
# ============================================================
# 公司名、ticker、噪声前缀和别名归一化规则已外置到
# config/entities.yaml；config.py 继续暴露原有常量名。

_entities = entities_config()
KNOWN_COMPANIES = _entities.known_companies
COMPANY_NOISE_PREFIXES = _entities.company_noise_prefixes
AMBIGUOUS_TEXT_TICKERS = _entities.ambiguous_text_tickers
NON_COMPANY_TICKERS = _entities.non_company_tickers
GENERIC_TICKER_CONTEXT_PATTERNS = _entities.generic_ticker_context_patterns
TICKER_COMPANY_ALIASES = _entities.ticker_company_aliases
COMPANY_ALIAS_CANONICAL = _entities.company_alias_canonical
COMPANY_SUB_INDUSTRY = _entities.company_sub_industry or {}

