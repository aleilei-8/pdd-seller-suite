#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""temu_images.py —— Temu 全托管「商品图片素材包」本地处理(只读在线, 不碰平台)。

定位:
  把已采集的 1688 商品图(只有 URL)变成一套可直接照着上传 Temu 后台的素材包:
    1) 批量下载主图/详情图到 data/temu_images/<item_id>/
    2) 智能白底化: 把「接近边缘背景色且与边缘连通」的像素替换成纯白 RGB(255,255,255),
       复杂背景(渐变/场景/主体贴边)不硬抠, 明确标记 REVIEW, 由人工重拍或另行处理。
    3) 合规质检: 尺寸>=800、短边正方形、文件<=3MB、白底纯度、疑似文字/水印角标
    4) 导出「图片体检表」CSV + 「建品素材清单」CSV(图路径 + 标题 + 属性 + 供货价)

为什么不接 rembg/AI 抠图:
  rembg 需下载 ~176MB u2net 模型且 CPU 慢, 会让免安装包体积翻倍、首次运行卡住。
  美妆工具/小件货源图多为浅底或纯底, 纯 PIL+numpy 的边缘连通白底化已够用;
  复杂底图本来就该重拍而不是硬抠(硬抠边缘发白反而过不了审)。

白底化算法(保守):
  - 取图片四边若干像素估计背景色 (中位数, 抗单点水印干扰)
  - 计算每个像素到背景色的色距, < tol 的作为「背景候选」
  - 从四边做 BFS 连通域, 只把与边缘连通的候选染白 (保护主体内部同色区域)
  - 若染白后非白像素占比 > 主体上限(即几乎没抠掉背景=复杂底), 判为 REVIEW, 放弃该结果
  - 居中缩放到目标正方形, 白底填充, 保存 JPG 并控制 <=3MB

用法:
  from temu_images import build_package
  report = build_package(products, rows)   # products=采集商品, rows=temu.screen()结果
"""
from pathlib import Path
from collections import deque
import csv
import json
import re

try:
    from paths import ROOT, DATA
except Exception:
    _HERE = Path(__file__).resolve().parent
    ROOT = _HERE.parent
    DATA = ROOT / "data"

IMG_DIR = DATA / "temu_images"
CFG_PATH = ROOT / "temu_config.json"

DEFAULT_IMG_CFG = {
    "image_target_size": 1000,      # 输出正方形边长(Temu 常见规格; 1600 更清晰但体积大)
    "image_max_bytes": 3_000_000,   # Temu 单图上限 3MB
    "image_min_side": 800,          # Temu 最低分辨率
    "whiten_tol": 42,               # 背景色距离容差(越大抠得越狠, 越大越易伤主体)
    "max_white_ratio": 0.72,        # 非白像素占比上限: 超过说明主体太大/背景太复杂 -> REVIEW
    "max_images_per_item": 6,       # 每款最多处理几张(主图优先)
    "download_timeout": 20,
    # 场景图/品牌露出检测(保守): 真白底图灰白残留通常 <0.08, 杂志/场景图 >0.13
    "max_scene_residue": 0.10,      # 灰白残留占比上限, 超过判 REVIEW(场景背景, 非纯白底)
    "ocr_text_scan": True,          # 是否对全图做 OCR 文字/品牌风险扫描(命中即 REVIEW)
    "ocr_grid": 4,                  # 全图扫描网格数(NxN)
    "ocr_min_chars": 2,             # 单块 OCR 至少几个连续字符才算"有文字"(防单字母误报)
}

# 状态: OK=可直接用 / REVIEW=需人工(复杂底/带字/主体贴边) / FAIL=下载或解码失败
S_OK, S_REVIEW, S_FAIL = "OK", "REVIEW", "FAIL"

# 常见大牌/IP: 图片上印有这些会构成侵权, 人工验收时重点看(图片内文字需 OCR 才能自动抓)
BRAND_HINTS = ["sk-ii", "skii", "dior", "chanel", "lancome", "estee", "nike", "adidas",
               "apple", "disney", "marvel", "lv", "kitty", "雅诗兰黛", "兰蔻", "迪奥", "香奈儿"]


def brand_warning(p) -> str:
    """从商品标题/属性里找品牌露出风险(图片印刷的需人工看图)。"""
    txt = " ".join([getattr(p, "title", "") or getattr(p, "name", "") or "",
                    " ".join(str(v) for v in (getattr(p, "attributes", None) or {}).values())])
    low = txt.lower()
    hit = [b for b in BRAND_HINTS if b in low]
    return "标题/属性含大牌词: " + ",".join(hit) if hit else ""


def load_img_config() -> dict:
    cfg = dict(DEFAULT_IMG_CFG)
    try:
        if CFG_PATH.exists():
            cfg.update(json.loads(CFG_PATH.read_text(encoding="utf-8")).get("images", {}))
    except Exception:
        pass
    return cfg


# ---------- 工具 ----------
def _norm_url(u) -> str:
    if isinstance(u, dict):
        u = u.get("url") or u.get("original") or u.get("imageURI") or ""
    u = str(u or "").strip()
    return u.replace("http://", "https://")


def _image_urls(p) -> list:
    out = []
    for x in (getattr(p, "images", None) or []):
        u = _norm_url(x)
        if u and u not in out:
            out.append(u)
    return out


def _detail_urls(p) -> list:
    out = []
    for x in (getattr(p, "detail_images", None) or []):
        u = _norm_url(x)
        if u and u not in out:
            out.append(u)
    return out


def _edge_bg_color(a, k=12):
    """从四边像素估计背景色(中位数)。a: (h,w,3) uint8。"""
    import numpy as np
    h, w = a.shape[:2]
    k = max(4, min(k, h // 4, w // 4))
    strip = np.concatenate([
        a[:k].reshape(-1, 3), a[-k:].reshape(-1, 3),
        a[:, :k].reshape(-1, 3), a[:, -k:].reshape(-1, 3)])
    return np.median(strip, axis=0).astype(int)


def whiten(im, cfg=None):
    """保守白底化。返回 (新图 PIL.Image, 诊断 dict)。不修改原图。"""
    import numpy as np
    from PIL import Image
    cfg = cfg or load_img_config()
    src = im.convert("RGB")
    a = np.asarray(src).astype(np.int16)
    h, w = a.shape[:2]
    bg = _edge_bg_color(a)

    # 色距(加权亮度): 用 L1 更稳, 避免渐变底某通道漂移
    dist = np.abs(a - bg).sum(axis=2)
    tol = float(cfg["whiten_tol"])
    cand = dist < tol

    # 从四边 BFS, 只保留与边缘连通的背景候选
    seen = np.zeros((h, w), dtype=bool)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            if cand[y, x] and not seen[y, x]:
                seen[y, x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if cand[y, x] and not seen[y, x]:
                seen[y, x] = True
                q.append((y, x))
    while q:
        y, x = q.popleft()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < h and 0 <= nx < w and cand[ny, nx] and not seen[ny, nx]:
                seen[ny, nx] = True
                q.append((ny, nx))

    out = np.asarray(src).copy()
    out[seen] = 255
    # 非白占比: 判断抠图是否"没抠动"(复杂底/主体占满)
    nonwhite = (np.abs(out.astype(np.int16) - 255).sum(axis=2) > 24)
    ratio = float(nonwhite.mean())
    diag = {
        "bg": [int(x) for x in bg],
        "whitened_ratio": round(1 - ratio, 3),
        "nonwhite_ratio": round(ratio, 3),
        "connected": bool(seen.any()),
    }
    if not seen.any() or ratio > float(cfg["max_white_ratio"]):
        return src, {**diag, "verdict": S_REVIEW,
                     "reason": "复杂背景/主体贴边, 自动抠白底不可靠, 建议重拍或人工处理"}
    return Image.fromarray(out), {**diag, "verdict": S_OK, "reason": ""}


def _square_crop_center(im):
    w, h = im.size
    s = min(w, h)
    return im.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))


def _save_jpg(im, path, max_bytes):
    """保存 JPG, 自动降质直到 <=max_bytes。"""
    from PIL import Image
    q = 92
    while q >= 55:
        im.save(path, "JPEG", quality=q, optimize=True)
        if path.stat().st_size <= max_bytes:
            return q
        q -= 6
    # 仍太大 -> 缩边
    w, h = im.size
    small = im.resize((int(w * 0.8), int(h * 0.8)), Image.LANCZOS)
    small.save(path, "JPEG", quality=70, optimize=True)
    return 70


def scene_residue(im, cfg=None) -> float:
    """灰白残留占比: 偏白(m>=195)但带纹理/色偏(mx-mn>=6)的像素比例。

    真白底商品图背景是纯白(255,255,255), 灰白残留通常 <0.08;
    杂志/场景图(如商品摆在杂志上、旁边有 SK-II 瓶)有大量灰白纹理像素, >0.13。
    这是区分"假白底"最稳的单指标(四边白占比/整图白占比都无法区分)。
    """
    import numpy as np
    cfg = cfg or load_img_config()
    a = np.asarray(im.convert("RGB")).astype(np.int16)
    mx = a.max(axis=2)
    mn = a.min(axis=2)
    return float(((mn >= 195) & (mx - mn >= 6)).mean())


def scan_text_risk(im, cfg=None) -> dict:
    """全图分区 OCR 扫描文字/品牌风险。返回 {hit, words, reason}。

    复用 ocr_watermark 的单行识别模型, 把全图切 NxN 块逐块识别:
      · 命中平台词(1688/淘宝...) -> 平台水印风险
      · 命中 BRAND_HINTS(大牌/IP) -> 品牌侵权风险
      · 其余识别到的成词文字(>=ocr_min_chars) -> 疑似印刷文字, 人工确认
    OCR 不可用时静默降级(hit=False), 不阻断流程。
    保守: 逐块识别只对规整单行字可靠, 艺术字/竖排可能漏检 -> 需配合 scene_residue 与人工复核。
    """
    cfg = cfg or load_img_config()
    out = {"hit": False, "words": [], "reason": ""}
    if not cfg.get("ocr_text_scan", True):
        return out
    try:
        import ocr_watermark as ow
        if not ow.available():
            return out
    except Exception:
        return out
    rgb = im.convert("RGB")
    w, h = rgb.size
    n = max(2, int(cfg.get("ocr_grid", 4)))
    min_chars = max(2, int(cfg.get("ocr_min_chars", 2)))
    seen = set()
    for gy in range(n):
        for gx in range(n):
            crop = rgb.crop((int(gx * w / n), int(gy * h / n),
                             int((gx + 1) * w / n), int((gy + 1) * h / n)))
            try:
                r = ow.recognize_line(crop)
            except Exception:
                continue
            text = (r.get("text") or "").strip()
            if len(text) < min_chars:
                continue  # 单字母碎片(A/E/7)忽略, 避免误报
            norm = ow.normalize_text(text)
            if norm in seen:
                continue
            seen.add(norm)
            brand = [b for b in BRAND_HINTS if b in norm]
            plat = [k for k in ow.KEYWORDS if k in norm]
            kind = "品牌词" if brand else ("平台水印词" if plat else "疑似印刷文字")
            out["words"].append({"text": text, "kind": kind,
                                 "grid": f"{gx+1},{gy+1}",
                                 "brand": brand, "platform": plat,
                                 "score": round(float(r.get("score", 0)), 2)})
    out["hit"] = bool(out["words"])
    if out["hit"]:
        brand_words = [x["text"] for x in out["words"] if x["kind"] == "品牌词"]
        plat_words = [x["text"] for x in out["words"] if x["kind"] == "平台水印词"]
        other = [x["text"] for x in out["words"] if x["kind"] == "疑似印刷文字"]
        parts = []
        if brand_words:
            parts.append("品牌词:" + ",".join(brand_words))
        if plat_words:
            parts.append("平台水印:" + ",".join(plat_words))
        if other:
            parts.append("疑似文字:" + ",".join(other))
        out["reason"] = "OCR检出文字(" + "; ".join(parts) + ")"
    return out


def audit(path: Path, cfg=None) -> dict:
    """合规质检。返回 dict(verdict, issues, size, bytes, white_ratio, scene, ocr)。"""
    from PIL import Image
    import numpy as np
    cfg = cfg or load_img_config()
    d = {"path": str(path), "issues": [], "verdict": S_OK}
    try:
        with Image.open(path) as im:
            w, h = im.size
            d["size"] = [w, h]
            a = np.asarray(im.convert("RGB")).astype(np.int16)
    except Exception as e:
        d["verdict"] = S_FAIL
        d["issues"].append(f"无法解码: {e}")
        return d
    if min(w, h) < int(cfg["image_min_side"]):
        d["issues"].append(f"分辨率 {w}x{h} < {cfg['image_min_side']}")
    sz = path.stat().st_size
    d["bytes"] = sz
    if sz > int(cfg["image_max_bytes"]):
        d["issues"].append(f"文件 {sz/1024/1024:.1f}MB > 3MB")
    # 白底纯度: 沿四边细条采样(而非固定四角——主体贴边时四角会误落在主体上)。
    # 取每条边中段 60% 宽、向内 6% 深的带, 更贴近平台「背景是否纯白」的判定。
    k = max(6, int(min(w, h) * 0.06))
    ms, me = int(w * 0.2), int(w * 0.8)
    mks, mke = int(h * 0.2), int(h * 0.8)
    edges = np.concatenate([
        a[:k, ms:me].reshape(-1, 3), a[-k:, ms:me].reshape(-1, 3),
        a[mks:mke, :k].reshape(-1, 3), a[mks:mke, -k:].reshape(-1, 3)])
    white = (edges >= 246).all(axis=1).mean()
    d["white_ratio"] = round(float(white), 3)
    if white < 0.85:
        d["issues"].append(f"白底纯度 {white:.0%} < 85%")
    # 灰白残留: 场景图(杂志/布景/旁边摆产品)会被 whiten 误把浅色背景染白,
    # 四边/整图白占比都高, 但残留灰白纹理像素多 -> 这才是"假白底"的可靠信号。
    residue = scene_residue(Image.open(path), cfg)
    d["scene_residue"] = round(residue, 3)
    if residue > float(cfg.get("max_scene_residue", 0.10)):
        d["issues"].append(f"场景背景残留 {residue:.0%} > 10%(疑似杂志/布景, 非纯白底)")
    # OCR 文字/品牌风险: 命中品牌词/平台水印词/疑似印刷文字 -> 需人工确认
    trisk = scan_text_risk(Image.open(path), cfg)
    d["ocr"] = trisk
    d["ocr_text"] = trisk["reason"]
    if trisk["hit"]:
        d["issues"].append(trisk["reason"] + "; 需人工确认是否含他人商标/文字")
    if d["issues"]:
        d["verdict"] = S_REVIEW if d["verdict"] != S_FAIL else S_FAIL
    return d


# ---------- 主流程 ----------
def build_package(products: list, rows: list, progress=None, dest: Path = None) -> dict:
    """下载+抠白底+质检+导出。rows 为 temu.screen() 结果(只用推荐款)。"""
    import requests
    from PIL import Image
    from io import BytesIO
    cfg = load_img_config()
    dest = Path(dest) if dest else IMG_DIR
    dest.mkdir(parents=True, exist_ok=True)
    pbar = progress or (lambda *a, **k: None)

    rec = {r.item_id: r for r in rows if getattr(r, "recommend", False)}
    targets = [p for p in products if getattr(p, "item_id", "") in rec]
    if not targets and rec:
        # rows 来自 temu.screen() 时 item_id 可能未在 products 中, 仍按 rec 找
        targets = [p for p in products if str(getattr(p, "item_id", "")) in rec]
    pbar("info", f"素材包: 待处理 {len(targets)} 款(推荐款)")

    audit_rows, material_rows, stats = [], [], {S_OK: 0, S_REVIEW: 0, S_FAIL: 0}
    size = int(cfg["image_target_size"])
    per = int(cfg["max_images_per_item"])

    for p in targets:
        iid = str(getattr(p, "item_id", ""))
        r = rec.get(iid) or rec.get(getattr(p, "item_id", None))
        folder = dest / iid
        folder.mkdir(parents=True, exist_ok=True)
        bw = brand_warning(p)
        urls = (_image_urls(p) + _detail_urls(p))[:per]
        pbar("info", f"  {iid}: {len(urls)} 张")
        if not urls:
            audit_rows.append({"item_id": iid, "title": getattr(p, "title", "") or getattr(p, "name", ""), "file": "",
                               "raw_file": "", "verdict": S_FAIL, "issues": "该商品无图片 URL",
                               "size": "", "bytes": "", "white_ratio": "", "scene_residue": "", "ocr_text": ""})
            stats[S_FAIL] += 1
            continue
        made = 0
        for idx, u in enumerate(urls, 1):
            try:
                resp = requests.get(u, timeout=int(cfg["download_timeout"]),
                                    headers={"User-Agent": "Mozilla/5.0"})
                resp.raise_for_status()
                im = Image.open(BytesIO(resp.content))
                im.load()
            except Exception as e:
                audit_rows.append({"item_id": iid, "title": getattr(p, "title", "") or getattr(p, "name", ""), "file": "",
                                   "raw_file": "", "verdict": S_FAIL, "issues": f"下载/解码失败: {str(e)[:50]}",
                                   "size": "", "bytes": "", "white_ratio": "", "scene_residue": "", "ocr_text": ""})
                stats[S_FAIL] += 1
                continue
            # 保留原图: REVIEW 图供人工去背/重拍时参考, 不被处理后的正方形图替代
            raw_path = folder / f"raw_{idx:02d}.jpg"
            if not raw_path.exists():
                try:
                    im.save(raw_path, "JPEG", quality=88, optimize=True)
                except Exception:
                    pass
            # 白底化(保守) -> 正方形 -> 保存
            white_im, diag = whiten(im, cfg)
            sq = _square_crop_center(white_im).resize((size, size), Image.LANCZOS)
            fname = f"{'main' if idx == 1 else 'sub'}_{idx:02d}.jpg"
            out = folder / fname
            try:
                _save_jpg(sq, out, int(cfg["image_max_bytes"]))
            except Exception as e:
                audit_rows.append({"item_id": iid, "title": getattr(p, "title", "") or getattr(p, "name", ""), "file": "",
                                   "raw_file": "", "verdict": S_FAIL, "issues": f"保存失败: {str(e)[:50]}",
                                   "size": "", "bytes": "", "white_ratio": "", "scene_residue": "", "ocr_text": ""})
                stats[S_FAIL] += 1
                continue
            a = audit(out, cfg)
            verdict = S_OK if diag["verdict"] == S_OK and a["verdict"] == S_OK else S_REVIEW
            issues = "; ".join(x for x in [diag.get("reason", ""), *a["issues"],
                                            bw if idx == 1 else ""] if x)
            if bw and idx == 1 and verdict == S_OK:
                verdict = S_REVIEW
            audit_rows.append({
                "item_id": iid, "title": getattr(p, "title", "") or getattr(p, "name", ""), "file": str(out.relative_to(ROOT)),
                "raw_file": str(raw_path.relative_to(ROOT)) if raw_path.exists() else "",
                "verdict": verdict, "issues": issues,
                "size": f"{a.get('size', [0, 0])[0]}x{a.get('size', [0, 0])[1]}",
                "bytes": a.get("bytes", ""), "white_ratio": a.get("white_ratio", ""),
                "scene_residue": a.get("scene_residue", ""), "ocr_text": a.get("ocr_text", "")})
            stats[verdict] += 1
            made += 1
            if made == 1 and verdict == S_OK:
                material_rows.append({
                    "item_id": iid, "title": getattr(p, "title", "") or getattr(p, "name", ""),
                    "category": getattr(r, "category", "") if r else "",
                    "suggest_price": getattr(r, "quote_price", "") if r else "",
                    "main_image": str(out.relative_to(ROOT)),
                    "images_in_package": len(urls),
                    "issue": issues})
        pbar("info", f"    -> {made} 张")

    a_path = export_audit_csv(audit_rows)
    m_path = export_material_csv(material_rows)
    return {"stats": stats, "audit_csv": a_path, "material_csv": m_path,
            "audit_rows": audit_rows, "dir": dest}


AUDIT_HEADERS = ["item_id", "商品名称", "白底图文件", "原图文件", "结论", "问题/原因", "尺寸", "字节", "白底纯度", "场景残留", "OCR文字"]
MATERIAL_HEADERS = ["item_id", "商品名称", "类目", "建议供货价", "主图路径(白底)", "包内图数", "备注"]


def export_audit_csv(rows: list, path=None) -> Path:
    path = Path(path) if path else DATA / "temu_image_audit.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(AUDIT_HEADERS)
        for r in rows:
            w.writerow([r["item_id"], r["title"], r["file"], r.get("raw_file", ""), r["verdict"], r["issues"],
                        r["size"], r["bytes"], r["white_ratio"],
                        r.get("scene_residue", ""), r.get("ocr_text", "")])
    return path


def export_material_csv(rows: list, path=None) -> Path:
    path = Path(path) if path else DATA / "temu_material_list.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(MATERIAL_HEADERS)
        for r in rows:
            w.writerow([r["item_id"], r["title"], r["category"], r["suggest_price"],
                        r["main_image"], r["images_in_package"], r["issue"]])
    return path


def render_report(result: dict) -> str:
    s = result.get("stats", {})
    lines = [
        "【图片素材包处理完成】",
        f"  可直接用 OK      : {s.get(S_OK, 0)} 张",
        f"  需人工 REVIEW    : {s.get(S_REVIEW, 0)} 张 (复杂背景/分辨率不足/白底不纯)",
        f"  失败 FAIL        : {s.get(S_FAIL, 0)} 张",
        f"  素材目录         : {result.get('dir')}",
        f"  图片体检表       : {result.get('audit_csv')}",
        f"  建品素材清单     : {result.get('material_csv')}",
        "",
        "说明: REVIEW 的图不要直接传 Temu —— 按体检表原因重拍白底图,",
        "或用图片工具去背景后重新质检。主图第 1 张必须纯白底、>=800px、无文字水印 logo。",
        "体检表新增『场景残留』(偏白但有纹理的像素占比>10%=杂志/布景假白底),",
        "和『OCR文字』(全图分区识别到的品牌词/平台词/疑似印刷字)。",
        "每张图旁附 raw_ 原图供人工处理; 印刷在商品/道具上的品牌 logo(如 SK-II 红字)",
        "本地无法无损抹除, 必须换干净货源图或人工修图, 不要用带商标的图上传。",
    ]
    return "\n".join(lines)


def selftest():
    """不依赖网络的自测: 纯色底抠白 / 复杂底拒抠 / 质检。"""
    from PIL import Image
    import numpy as np
    cfg = dict(DEFAULT_IMG_CFG)
    # 纯色浅灰底 + 深色方块主体
    a = np.full((300, 300, 3), 238, dtype=np.uint8)
    a[110:190, 110:190] = [40, 60, 80]
    im = Image.fromarray(a)
    out, d = whiten(im, cfg)
    assert d["verdict"] == S_OK, d
    arr = np.asarray(out)
    assert arr[0, 0].tolist() == [255, 255, 255], "背景未染白"
    assert arr[150, 150].tolist() == [40, 60, 80], "主体被误抠"
    # 复杂渐变底 + 贴边主体 -> 应拒抠
    b = np.zeros((300, 300, 3), dtype=np.uint8)
    for y in range(300):
        b[y] = [y % 256, (y * 2) % 256, (y * 3) % 256]
    b[0:200, 0:200] = [30, 30, 30]
    _, d2 = whiten(Image.fromarray(b), cfg)
    assert d2["verdict"] == S_REVIEW, d2
    # 灰白残留: 纯白底低 / 杂志场景高
    pure_bg = Image.new("RGB", (300, 300), "white")
    assert scene_residue(pure_bg, cfg) < 0.02, "纯白底残留应接近0"
    scene = np.full((300, 300, 3), 228, dtype=np.uint8)
    scene[:, :, 2] += 12                      # 偏蓝灰的杂志底
    scene[100:200, 100:200] = [40, 60, 80]
    assert scene_residue(Image.fromarray(scene), cfg) > 0.5, "场景底残留应很高"
    # OCR 文字扫描: 不可用环境也应安全返回(不崩、hit=False)
    trisk = scan_text_risk(pure_bg, cfg)
    assert isinstance(trisk, dict) and "hit" in trisk, trisk
    # 体检表新列存在
    assert "场景残留" in AUDIT_HEADERS and "OCR文字" in AUDIT_HEADERS
    print("temu_images SELFTEST OK")
    return True


if __name__ == "__main__":
    selftest()
