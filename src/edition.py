#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""edition.py —— 版本探测层(开源版 / 增强版共用同一份源码)。

设计目的:
  公开仓库(MIT)只放「开源版」需要的源码; 增强版专属模块(company /
  digital_human / cockpit / backfill / licensing / licensing_ui)通过
  .gitignore 排除, 只随私有增强包分发。

  但 gui.py / app_main.py 是公开仓库已有的文件, 里面硬引用了增强模块。
  若公开版 clone 后这些模块不存在, 直接 import 会崩溃。本模块统一探测
  增强模块是否齐全, 让同一份源码自动降级:

    · 增强模块齐全  -> ENHANCED=True  -> 经营驾驶舱/一人公司/数字人公司显示,
                                          启动走授权闸门。
    · 增强模块缺失  -> ENHANCED=False -> 上述 3 页从侧栏移除、构建跳过,
                                          启动不弹授权闸门, 核心功能照常用。

  判定标准: 6 个增强模块全部可导入才算增强版。缺任意一个即开源版,
  避免"半套增强"导致运行时 AttributeError。
"""
from __future__ import annotations

# 增强版专属模块(缺一即视为开源版)
ENHANCED_MODULES = (
    "company",
    "digital_human",
    "cockpit",
    "backfill",
    "licensing",
    "licensing_ui",
)


def _probe(name: str) -> bool:
    try:
        __import__(name)
        return True
    except Exception:
        return False


#: 各增强模块是否可用(便于诊断)
AVAILABLE = {name: _probe(name) for name in ENHANCED_MODULES}

#: 是否增强版(6 个模块齐全)
ENHANCED = all(AVAILABLE.values())

#: 仅增强版显示的侧栏页面名(从 GROUPS 动态过滤)
ENHANCED_PAGES = ("经营驾驶舱", "一人公司", "数字人公司")


def edition_name() -> str:
    return "enhanced" if ENHANCED else "community"


def missing() -> tuple[str, ...]:
    """返回缺失的增强模块名(开源版诊断用)。"""
    return tuple(n for n, ok in AVAILABLE.items() if not ok)


def filter_groups(groups):
    """过滤掉开源版不可用的页面分组/条目。"""
    if ENHANCED:
        return groups
    out = []
    for title, items in groups:
        kept = [(n, icon) for n, icon in items if n not in ENHANCED_PAGES]
        if kept:
            out.append((title, kept))
    return out


def selftest():
    assert isinstance(ENHANCED, bool)
    assert set(AVAILABLE) == set(ENHANCED_MODULES)
    filtered = filter_groups([("总览", [("经营驾驶舱", "x"), ("AI 助手", "y")])])
    if not ENHANCED:
        assert filtered == [("总览", [("AI 助手", "y")])]
    print(f"edition = {edition_name()}, enhanced={ENHANCED}, "
          f"available={AVAILABLE}, missing={missing()}")
    print("edition selftest OK")


if __name__ == "__main__":
    selftest()
