#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""离线 OCR 水印识别 (仅识别文字, 不做文字区域检测)。

设计取舍:
  · 复用 PP-OCRv6 识别小模型 (ONNX, 21MB), 只用 numpy + PIL + onnxruntime,
    不依赖 OpenCV/Paddle, 源码版与 PyInstaller 免安装包都能离线跑。
  · 只扫描图片四角/上下边缘的条带 —— 平台水印几乎都落在这些位置;
    识别到 1688/淘宝/阿里巴巴 等关键词即判「OCR 确认水印」, 直接给出可修复区域。
  · OCR 不可用时返回 hit=False, 由 pdd_images 的边缘纹理启发式兜底, 不阻断上架。

合规: 仅用于识别并清除第三方平台水印, 不伪造来源、不添加他人商标。
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

try:
    from paths import ROOT, BUNDLE
except Exception:  # 源码态兜底
    ROOT = Path(__file__).resolve().parent.parent
    BUNDLE = ROOT / "src"

try:
    import onnxruntime as ort
except Exception:  # OCR 为可选能力, 缺依赖时静默降级
    ort = None

MODEL_NAME = "PP-OCRv6_rec_small.onnx"
IMG_H = 48
MAX_W = IMG_H * 16
CONF_TH = 0.55

# 归一化后匹配; 这些词出现在商品图边缘即视作第三方平台水印
KEYWORDS = (
    "1688", "阿里巴巴", "alibaba", "淘宝", "taobao", "天猫", "tmall",
    "拼多多", "pinduoduo", "京东", "jdcom", "苏宁", "唯品会",
    "抖音", "快手", "小红书", "1688com", "alicdn",
)
_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)


def model_path() -> Path | None:
    for base in (BUNDLE, ROOT):
        p = Path(base) / "assets" / "ocr" / MODEL_NAME
        if p.is_file():
            return p
    return None


def normalize_text(s: str) -> str:
    """NFKC + 去标点空白 + 小写, 让『1688.COM』『１６８８』也能命中。"""
    s = unicodedata.normalize("NFKC", s or "").lower()
    return _PUNCT.sub("", s)


@lru_cache(maxsize=1)
def _engine():
    """惰性加载并缓存 (sess, chars); 不可用时返回 None。"""
    p = model_path()
    if ort is None or p is None:
        return None
    try:
        sess = ort.InferenceSession(str(p), providers=["CPUExecutionProvider"])
        meta = sess.get_modelmeta().custom_metadata_map or {}
        raw = meta.get("character") or ""
        if not raw:
            return None
        chars = ["blank"] + raw.split("\n") + [" "]
        out_n = sess.get_outputs()[0].shape[-1]
        if isinstance(out_n, int) and len(chars) != out_n:
            return None
        return sess, chars
    except Exception:
        return None


def available() -> bool:
    return _engine() is not None


def recognize_line(im: Image.Image, conf_th: float = CONF_TH) -> dict:
    """识别一行/一块图为文字。返回 {text, score}。"""
    eng = _engine()
    if eng is None:
        return {"text": "", "score": 0.0}
    sess, chars = eng
    rgb = im.convert("RGB")
    w = min(MAX_W, max(IMG_H, int(np.ceil(rgb.width / max(1, rgb.height) * IMG_H))))
    rs = rgb.resize((w, IMG_H), Image.Resampling.LANCZOS)
    arr = np.asarray(rs, dtype=np.float32).transpose(2, 0, 1) / 127.5 - 1.0
    pad = np.zeros((3, IMG_H, MAX_W), dtype=np.float32)
    pad[:, :, :w] = arr
    try:
        pred = sess.run(None, {"x": pad[None, ...]})[0][0]
    except Exception:
        return {"text": "", "score": 0.0}
    idx = pred.argmax(axis=1)
    prob = pred.max(axis=1)
    sel = np.ones(len(idx), dtype=bool)
    sel[1:] = idx[1:] != idx[:-1]
    sel &= idx != 0                      # CTC blank
    if not sel.any():
        return {"text": "", "score": 0.0}
    text = "".join(chars[int(i)] for i in idx[sel])
    score = float(prob[sel].mean())
    if score < conf_th:
        return {"text": "", "score": score}
    return {"text": text.strip(), "score": score}


def scan_boxes(w: int, h: int) -> list[tuple[int, int, int, int, str]]:
    """水印常驻区域: 四角 + 上/下边缘中段。"""
    cw = min(w, max(140, int(w * 0.26)))
    ch = min(h, max(70, int(h * 0.20)))
    boxes = [
        (0, 0, cw, ch, "左上"),
        (w - cw, 0, w, ch, "右上"),
        (0, h - ch, cw, h, "左下"),
        (w - cw, h - ch, w, h, "右下"),
    ]
    if w >= 300:
        x0, x1 = int(w * 0.30), int(w * 0.70)
        boxes += [
            (x0, 0, x1, max(48, int(h * 0.12)), "顶部中间"),
            (x0, max(0, h - max(48, int(h * 0.12))), x1, h, "底部中间"),
        ]
    return boxes


def scan(im: Image.Image, conf_th: float = CONF_TH) -> dict:
    """扫描疑似水印文字。返回 {hit, words, boxes, reason, available}。"""
    out = {"hit": False, "words": [], "boxes": [], "reason": "", "available": available()}
    if not out["available"]:
        out["reason"] = "OCR 模型不可用, 已回退纹理启发式"
        return out
    rgb = im.convert("RGB")
    w, h = rgb.size
    seen = set()
    for x0, y0, x1, y1, name in scan_boxes(w, h):
        crop = rgb.crop((x0, y0, x1, y1))
        r = recognize_line(crop, conf_th=conf_th)
        text = r.get("text") or ""
        if not text:
            continue
        norm = normalize_text(text)
        hits = [k for k in KEYWORDS if k in norm]
        if not hits:
            continue
        key = (norm, x0 // 20, y0 // 20)
        if key in seen:
            continue
        seen.add(key)
        out["words"].append({"text": text, "score": round(r["score"], 3),
                             "keywords": hits, "name": name})
        out["boxes"].append((x0, y0, x1, y1, name))
    out["hit"] = bool(out["boxes"])
    out["reason"] = ("OCR 命中水印文字: " + ", ".join(
        f"{x['text']}({x['name']})" for x in out["words"])) if out["hit"] else \
        "OCR 未在水印常见区域识别到平台文字"
    return out


def selftest():
    from PIL import ImageDraw, ImageFont
    p = Path(__file__).resolve().parent.parent / "data" / "_ocr_probe.png"
    if p.exists():
        im = Image.open(p)
    else:
        im = Image.new("RGB", (600, 180), "white")
        d = ImageDraw.Draw(im)
        try:
            f = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 42)
            d.text((20, 20), "1688 阿里巴巴", font=f, fill=(60, 60, 60))
        except Exception:
            pass
    r = recognize_line(im.crop((0, 0, im.width, min(im.height, 100))))
    print("OCR available:", available())
    print("recognize:", r)
    print("scan:", scan(im)["reason"])
    assert not available() or "1688" in normalize_text(r["text"]), r
    print("ocr_watermark selftest OK")


if __name__ == "__main__":
    selftest()
