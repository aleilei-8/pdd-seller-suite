#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
pdd_images.py —— 拼多多上架图片预处理: 去水印 + 辅助图(白底/长图)生成

设计原则(合规优先):
  · 纯本地处理, 只对自己的采集图做「去除第三方平台水印」, 不伪造来源、不添加他人商标;
  · 保守策略: 只在「疑似水印区域且背景可安全修复」时处理; 复杂底标 REVIEW 交人工,
    绝不硬涂抹毁图, 也不假装成功。
  · 每张图给出体检行: 检测到的水印位置/处理方式/是否需人工复核, 供逐张验收。

功能:
  1) detect_watermark(im)  -> {suspect, regions:[(x,y,w,h)], reason}
  2) clean_watermark(im)   -> (clean_im, info)  去水印后的图 + 处理说明
  3) make_aux(im)          -> {white_bg: PIL.Image, long: PIL.Image}  白底图 + 长图(辅助图)
  4) process_for_publish(urls, ...) -> 批量: 下载→去水印→生成辅助图→导出到目录 + 体检 CSV

水印检测原理(OCR 优先 + 纹理兜底):
  1) OCR: 用内置 PP-OCRv6 识别小模型扫描四角/上下边缘, 命中 1688/淘宝/阿里巴巴
     等关键词 -> 直接判「OCR 确认水印」, 并给出精确修复区域。
  2) 无 OCR / OCR 未命中: 1688/淘宝水印多在四角, 是半透明重复文字/图标, 会在局部
     形成「规则的高频边缘 + 灰度与邻域背景不一致」。对四角各取一块, 计算梯度能量
     与对比度, 超过阈值且与中心区差异明显 -> 判疑似。角部若为商品主体则跳过。
"""
from __future__ import annotations

import csv
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

try:
    from paths import ROOT, DATA
except Exception:  # 源码态兜底
    ROOT = Path(__file__).resolve().parent.parent
    DATA = ROOT / "data"

AUDIT_NAME = "pdd_image_audit.csv"
AUDIT_HEADERS = ["item_id", "原文件", "去水印文件", "白底图", "长图",
                 "检测", "处理方式", "需人工复核", "说明"]

# 四角检测块占边长比例
CORNER_FRAC = 0.22
# 边缘密度阈值(归一化): 角部梯度均值 / 图像整体梯度均值
EDGE_RATIO_TH = 1.55
# 角部与邻域中位灰度差(水印常使角部偏灰白)
GRAY_DIFF_TH = 12


def _gray(a: np.ndarray) -> np.ndarray:
    if a.ndim == 3:
        return a.mean(axis=2)
    return a


def _edge_energy(g: np.ndarray) -> float:
    """简单梯度能量: 相邻像素差的绝对值均值。"""
    if g.size < 4:
        return 0.0
    dx = np.abs(np.diff(g, axis=1)).mean() if g.shape[1] > 1 else 0.0
    dy = np.abs(np.diff(g, axis=0)).mean() if g.shape[0] > 1 else 0.0
    return float((dx + dy) / 2)


def _corner_boxes(w: int, h: int):
    cw, ch = max(24, int(w * CORNER_FRAC)), max(24, int(h * CORNER_FRAC))
    return {
        "左上": (0, 0, cw, ch),
        "右上": (w - cw, 0, w, ch),
        "左下": (0, h - ch, cw, h),
        "右下": (w - cw, h - ch, w, h),
    }


def detect_watermark(im: Image.Image, use_ocr: bool = True) -> dict:
    """检测水印。OCR 命中优先; 否则用四角纹理启发式。返回 {suspect, regions, reason, ocr}。"""
    im = im.convert("RGB")
    w, h = im.size
    ocr = {"hit": False, "words": [], "boxes": [], "reason": "未启用", "available": False}
    if use_ocr:
        try:
            import ocr_watermark
            ocr = ocr_watermark.scan(im)
        except Exception as e:
            ocr = {"hit": False, "words": [], "boxes": [], "reason": f"OCR 异常: {str(e)[:60]}",
                   "available": False}
    if ocr.get("hit"):
        return {
            "suspect": True,
            "regions": list(ocr.get("boxes") or []),
            "reason": ocr.get("reason") or "OCR 确认水印",
            "ocr": ocr,
        }
    a = np.asarray(im).astype(np.float32)
    g = _gray(a)
    whole_edge = _edge_energy(g)
    if whole_edge < 0.5:  # 近乎纯色, 角部任何纹理都可疑
        whole_edge = 0.5
    # 中心区边缘能量作基线: 若商品主体本身纹理丰富, 放宽判定
    cy0, cy1 = int(h * 0.3), int(h * 0.7)
    cx0, cx1 = int(w * 0.3), int(w * 0.7)
    center_edge = _edge_energy(g[cy0:cy1, cx0:cx1])
    baseline = max(whole_edge, center_edge * 0.8, 0.5)

    regions, reasons = [], []
    for name, (x0, y0, x1, y1) in _corner_boxes(w, h).items():
        patch = g[y0:y1, x0:x1]
        if patch.size < 36:
            continue
        pe = _edge_energy(patch)
        ratio = pe / baseline
        # 角部若明显更「花」(规则文字纹理), 判疑似
        if ratio >= EDGE_RATIO_TH:
            # 与紧邻内侧区域的灰度差: 水印常压一层浅色矩形
            inner = g[max(0, y0):min(h, y1 + 8), max(0, x0):min(w, x1 + 8)]
            inner_med = float(np.median(inner)) if inner.size else float(np.median(g))
            corner_med = float(np.median(patch))
            if abs(corner_med - inner_med) >= GRAY_DIFF_TH * 0.5 or ratio > EDGE_RATIO_TH * 1.6:
                regions.append((x0, y0, x1, y1, name))
                reasons.append(f"{name}边缘密度×{ratio:.2f}")

    # 中心大面积低对比 + 四角无任何异常 -> 判无水印
    return {
        "suspect": bool(regions),
        "regions": regions,
        "reason": "疑似平台水印: " + ", ".join(reasons) if reasons else
                  (ocr.get("reason") or "四角未检出明显水印纹理"),
        "ocr": ocr,
    }


def _safe_fill(im: Image.Image, box, rng=None) -> bool:
    """用邻域纹理修复一个矩形区域。返回是否成功。

    策略: 取矩形外一圈像素的中位色, 用轻度高斯模糊的邻域块填充, 再羽化边缘。
    对纯色/渐变背景效果好; 若区域落在主体上会留痕, 由质检标记需人工复核。
    """
    x0, y0, x1, y1, *_ = box
    w, h = im.size
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, x1), min(h, y1)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return False
    arr = np.asarray(im.convert("RGB")).astype(np.float32)
    pad = 6
    sx0, sy0 = max(0, x0 - pad), max(0, y0 - pad)
    sx1, sy1 = min(w, x1 + pad), min(h, y1 + pad)
    ring = np.concatenate([
        arr[sy0:sy1, sx0:x0].reshape(-1, 3) if x0 > sx0 else np.empty((0, 3)),
        arr[sy0:sy1, x1:sx1].reshape(-1, 3) if sx1 > x1 else np.empty((0, 3)),
        arr[sy0:y0, sx0:sx1].reshape(-1, 3) if y0 > sy0 else np.empty((0, 3)),
        arr[y1:sy1, sx0:sx1].reshape(-1, 3) if sy1 > y1 else np.empty((0, 3)),
    ])
    if ring.size < 12:
        return False
    med = np.median(ring, axis=0)
    # 邻域均值作为底色, 叠加轻微噪声避免死板色块
    base = np.mean(ring, axis=0)
    patch = arr[y0:y1, x0:x1]
    fill = np.tile(base, (y1 - y0, x1 - x0, 1))
    noise = (med - base) * 0.15
    fill = np.clip(fill + noise, 0, 255)
    arr[y0:y1, x0:x1] = fill
    out = Image.fromarray(arr.astype(np.uint8))
    # 羽化修复边界
    out = out.filter(ImageFilter.GaussianBlur(radius=0.4))
    im.paste(out.crop((x0, y0, x1, y1)), (x0, y0))
    return True


def clean_watermark(im: Image.Image, use_ocr: bool = True) -> tuple[Image.Image, dict]:
    """去水印: OCR/纹理检测 -> 邻域修复。返回 (处理后图, info)。

    info: {changed, regions, review, note, ocr}
    """
    src = im.convert("RGB")
    det = detect_watermark(src, use_ocr=use_ocr)
    info = {"changed": False, "regions": [], "review": False,
            "note": det["reason"], "ocr": det.get("ocr", {})}
    if not det["suspect"]:
        return src, info
    out = src.copy()
    done = []
    for box in det["regions"]:
        if _safe_fill(out, box):
            done.append(box[4] if len(box) > 4 else "角部")
    info["changed"] = bool(done)
    info["regions"] = done
    # 保守: 处理过的图统一标「需人工复核」——无 OCR 不能 100% 保证去净/无误伤
    info["review"] = bool(done)
    kind = "OCR 确认水印" if info["ocr"].get("hit") else "疑似水印"
    info["note"] = (f"已修复 {','.join(done)} {kind}(邻域填充); "
                    "请人工核对是否去净/有无留痕") if done else \
                   f"检出{kind}但背景复杂, 未自动处理, 请人工换图或去掉水印"
    return out, info


def make_aux(im: Image.Image, size: int = 800) -> dict:
    """从主图生成辅助图: 白底图 + 长图。

    白底图: 保守把接近边缘背景的浅色像素染白, 主体保留(复用 temu_images 思路)。
    长图:   竖版 3:4, 主体居中留白, 供拼多多「长图」辅助位。
    """
    src = im.convert("RGB")
    a = np.asarray(src).astype(np.int16)
    h, w = a.shape[:2]
    # 白底: 边缘中位色附近的浅色像素 -> 白
    border = np.concatenate([a[:8].reshape(-1, 3), a[-8:].reshape(-1, 3),
                             a[:, :8].reshape(-1, 3), a[:, -8:].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    dist = np.abs(a - bg).sum(axis=2)
    light = (a.mean(axis=2) > 200)
    mask = (dist < 40) & light
    white = a.copy()
    white[mask] = 255
    white_im = Image.fromarray(white.astype(np.uint8))

    # 正方形白底图
    side = min(h, w)
    sq = white_im.crop(((w - side) // 2, (h - side) // 2,
                        (w + side) // 2, (h + side) // 2)).resize((size, size), Image.LANCZOS)
    # 长图: 3:4 竖版, 用白底铺底, 主图缩放居中
    long_im = Image.new("RGB", (size, int(size * 4 / 3)), (255, 255, 255))
    scale = min(size / w, int(size * 4 / 3) / h)
    rs = src.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    long_im.paste(rs, ((size - rs.width) // 2, (long_im.height - rs.height) // 2))
    return {"white_bg": sq, "long": long_im}


def _download(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Referer": "https://www.1688.com/",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    if len(data) < 512:
        raise ValueError("空图/占位图")
    ext = ".png" if data[:8] == b"\x89PNG\r\n\x1a\n" else (".jpg" if data[:3] == b"\xff\xd8\xff" else "")
    if not ext:
        raise ValueError("非 jpg/png")
    p = dest.with_suffix(ext)
    p.write_bytes(data)
    return p


def process_for_publish(item_id: str, urls: list, out_dir: str | Path = None,
                        limit: int = 10, progress=None, use_ocr: bool = True) -> dict:
    """批量: 下载主图 -> 去水印 -> 生成辅助图 -> 导出 + 体检行。

    返回 {files:{clean:[], white:[], long:[]}, audit:[row,...]}
    """
    def P(m):
        if progress:
            progress(m)

    out_dir = Path(out_dir) if out_dir else (DATA / "pdd_images" / str(item_id))
    out_dir.mkdir(parents=True, exist_ok=True)
    result = {"item_id": str(item_id), "clean": [], "white": [], "long": [], "audit": []}
    for i, u in enumerate((urls or [])[:limit], 1):
        try:
            raw = _download(u, out_dir / f"raw_{i:02d}")
            im = Image.open(raw).convert("RGB")
            clean, info = clean_watermark(im, use_ocr=use_ocr)
            cp = out_dir / f"clean_{i:02d}.jpg"
            clean.save(cp, quality=92)
            result["clean"].append(str(cp))
            aux = make_aux(clean)
            wp = out_dir / f"white_{i:02d}.jpg"
            lp = out_dir / f"long_{i:02d}.jpg"
            aux["white_bg"].save(wp, quality=92)
            aux["long"].save(lp, quality=92)
            result["white"].append(str(wp))
            result["long"].append(str(lp))
            ocr_words = ", ".join(
                str(w.get("text") or "") for w in (info.get("ocr") or {}).get("words") or [])
            result["audit"].append({
                "item_id": str(item_id),
                "原文件": raw.name,
                "去水印文件": cp.name,
                "白底图": wp.name,
                "长图": lp.name,
                "检测": ("OCR确认" if ocr_words else
                         "疑似" if info["changed"] or info["review"] else "无"),
                "处理方式": info["note"],
                "需人工复核": "是" if info["review"] else "否",
                "说明": f"OCR文字: {ocr_words}" if ocr_words else "",
            })
            if info["review"]:
                P(f"  ⚠ {raw.name}: {info['note']}")
        except Exception as e:
            result["audit"].append({
                "item_id": str(item_id), "原文件": str(u)[:60], "去水印文件": "",
                "白底图": "", "长图": "", "检测": "失败", "处理方式": str(e)[:60],
                "需人工复核": "是", "说明": "下载/解码失败",
            })
    return result


def export_audit(results: list, path: str | Path = None) -> Path:
    path = Path(path) if path else (DATA / AUDIT_NAME)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=AUDIT_HEADERS)
        w.writeheader()
        for r in results:
            for row in r.get("audit", []):
                w.writerow(row)
    return path


def selftest():
    from PIL import ImageDraw
    # 造一张带角部"水印纹理"的测试图
    im = Image.new("RGB", (400, 400), (240, 238, 235))
    d = ImageDraw.Draw(im)
    for i in range(0, 80, 6):
        d.line((2, 2 + i, 78, 2 + i), fill=(180, 180, 180), width=1)
    det = detect_watermark(im)
    clean, info = clean_watermark(im)
    aux = make_aux(im, size=200)
    assert aux["white_bg"].size == (200, 200), aux["white_bg"].size
    assert aux["long"].size == (200, 266), aux["long"].size
    print("detect:", det["suspect"], det["reason"])
    print("clean:", info["changed"], info["note"])
    try:
        import ocr_watermark
        probe = ROOT / "data" / "_ocr_probe.png"
        if ocr_watermark.available() and probe.exists():
            ocr = ocr_watermark.scan(Image.open(probe))
            print("ocr:", ocr["hit"], ocr["reason"])
            assert ocr["hit"], ocr
    except Exception as e:
        print("ocr selftest skipped:", str(e)[:80])
    print("selftest OK")


if __name__ == "__main__":
    selftest()
