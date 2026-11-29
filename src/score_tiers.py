#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""选品评分档次(可配置) —— 打分、分组、上架建议的唯一口径。

默认四档，按最低分从高到低排列：
  强烈推荐 / 可上架  → 推荐上架
  谨慎 / 淘汰        → 不鼓励上架

用户可在 GUI「档次设置」里改阈值、名称、是否推荐；配置落 data/score_tiers.json，
随工作台本地保存，不随公开包分发。所有评级显示、清单分档、按档次上架都走这里。
"""
import json
from pathlib import Path

try:
    from paths import DATA
except Exception:  # 源码态直接运行本文件时
    DATA = Path(__file__).resolve().parent.parent / "data"

CFG_PATH = DATA / "score_tiers.json"

DEFAULT_TIERS = [
    {"key": "strong", "label": "强烈推荐", "min": 75, "recommend": True,
     "color": "#0f9d58", "advice": "优先上架"},
    {"key": "good", "label": "可上架", "min": 60, "recommend": True,
     "color": "#2563eb", "advice": "可上架"},
    {"key": "caution", "label": "谨慎", "min": 45, "recommend": False,
     "color": "#e0820c", "advice": "不鼓励上架"},
    {"key": "drop", "label": "淘汰", "min": 0, "recommend": False,
     "color": "#dd4444", "advice": "不建议上架"},
]


def _normalize(raw):
    """把用户配置规整为按 min 降序的档次列表，末尾兜底 0 分档。"""
    tiers = []
    for i, d in enumerate(raw or []):
        if not isinstance(d, dict):
            continue
        try:
            mn = float(d.get("min", 0))
        except (TypeError, ValueError):
            mn = 0.0
        tiers.append({
            "key": str(d.get("key") or f"tier{i}"),
            "label": str(d.get("label") or f"档次{i}"),
            "min": mn,
            "recommend": bool(d.get("recommend", False)),
            "color": str(d.get("color") or "#6d7d99"),
            "advice": str(d.get("advice") or ""),
        })
    tiers.sort(key=lambda x: -x["min"])
    if not tiers or tiers[-1]["min"] > 0:
        tiers.append(dict(DEFAULT_TIERS[-1]))
    # 最后一档强制兜底 0 分，保证任何分数都能归类
    tiers[-1]["min"] = 0.0
    return tiers


def load_tiers():
    try:
        raw = json.loads(CFG_PATH.read_text(encoding="utf-8")).get("tiers")
        if raw:
            return _normalize(raw)
    except Exception:
        pass
    return _normalize(DEFAULT_TIERS)


def save_tiers(tiers):
    DATA.mkdir(parents=True, exist_ok=True)
    cfg = {"tiers": _normalize(tiers)}
    CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    return cfg["tiers"]


def classify(total, tiers=None):
    """分数 → 档次 dict(含 label/advice/recommend/color)。"""
    tiers = tiers or load_tiers()
    try:
        score = float(total)
    except (TypeError, ValueError):
        score = 0.0
    for t in tiers:
        if score >= t["min"]:
            return t
    return tiers[-1]


def group_items(items, score_fn, tiers=None):
    """把任意对象按档次分组。score_fn(item) -> 分数。返回 [(tier, [item...])]。"""
    tiers = tiers or load_tiers()
    buckets = {t["key"]: [] for t in tiers}
    for it in items or []:
        buckets[classify(score_fn(it), tiers)["key"]].append(it)
    return [(t, buckets[t["key"]]) for t in tiers]


def summary(items, score_fn, tiers=None):
    """一行汇总：强烈推荐 3(推荐) / 可上架 5(推荐) / 谨慎 2(不鼓励) ..."""
    tiers = tiers or load_tiers()
    parts = []
    for t, rows in group_items(items, score_fn, tiers):
        flag = "推荐" if t["recommend"] else "不鼓励"
        parts.append(f"{t['label']} {len(rows)}({flag})")
    return " ｜ ".join(parts)


if __name__ == "__main__":
    for s in (92, 76, 60, 44, 0):
        t = classify(s)
        print(s, t["label"], t["advice"])
