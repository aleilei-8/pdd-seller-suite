#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成分发封面图(Ocean Gradient 科技蓝风格)。

输出:
  promo/covers/xhs_cover.png      小红书竖版 1080x1440 (3:4)
  promo/covers/wechat_cover.png   公众号头图 900x383 (2.35:1)
  promo/covers/square_cover.png   方图 1080x1080 (即刻/V2EX/知乎)
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter

OUT = Path(__file__).resolve().parent / "covers"
OUT.mkdir(parents=True, exist_ok=True)

FONT_BD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_RG = r"C:\Windows\Fonts\msyh.ttc"

# Ocean Gradient 配色
NAVY = (10, 22, 47)
DEEP = (16, 42, 82)
BLUE = (30, 96, 180)
CYAN = (34, 211, 238)
TEAL = (56, 189, 248)
WHITE = (240, 249, 255)
MUTED = (148, 178, 214)
GOLD = (253, 224, 71)


def f(size, bold=False):
    return ImageFont.truetype(FONT_BD if bold else FONT_RG, size)


def gradient(w, h, top=NAVY, bottom=DEEP):
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(top[0] * (1 - t) + bottom[0] * t)
        g = int(top[1] * (1 - t) + bottom[1] * t)
        b = int(top[2] * (1 - t) + bottom[2] * t)
        for x in range(w):
            px[x, y] = (r, g, b)
    return img


def glow(img, cx, cy, radius, color, alpha=90):
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=(*color, alpha))
    layer = layer.filter(ImageFilter.GaussianBlur(radius * 0.7))
    img.paste(Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB"))


def grid(img, step=48, color=(40, 70, 115), width=1):
    d = ImageDraw.Draw(img)
    w, h = img.size
    for x in range(0, w, step):
        d.line([(x, 0), (x, h)], fill=color, width=width)
    for y in range(0, h, step):
        d.line([(0, y), (w, y)], fill=color, width=width)


def tag(d, xy, text, fill, font, pad=14, radius=10):
    x, y = xy
    box = d.textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    d.rounded_rectangle([x, y, x + tw + pad * 2, y + th + pad], radius=radius, fill=fill)
    d.text((x + pad, y + pad // 2 - 2), text, font=font, fill=WHITE)
    return x + tw + pad * 2


def badge(d, x, y, num, label):
    d.rounded_rectangle([x, y, x + 210, y + 96], radius=14,
                        fill=(255, 255, 255), outline=CYAN, width=2)
    d.text((x + 16, y + 10), num, font=f(40, True), fill=BLUE)
    d.text((x + 16, y + 60), label, font=f(18), fill=(70, 90, 120))


def base(w, h):
    img = gradient(w, h)
    grid(img)
    glow(img, int(w * 0.78), int(h * 0.18), int(w * 0.28), CYAN, 55)
    glow(img, int(w * 0.12), int(h * 0.85), int(w * 0.3), BLUE, 45)
    return img


def draw_xhs():
    w, h = 1080, 1440
    img = base(w, h)
    d = ImageDraw.Draw(img)

    # 顶部标签
    d.rounded_rectangle([72, 70, 470, 124], radius=27, fill=(20, 60, 110),
                        outline=CYAN, width=2)
    d.text((100, 82), "开源 · MIT · 免费", font=f(24, True), fill=CYAN)

    # 主标题
    d.text((72, 190), "1688 搬砖", font=f(96, True), fill=WHITE)
    d.text((72, 310), "不想再手动？", font=f(96, True), fill=GOLD)
    d.text((72, 450), "这个开源工具", font=f(72, True), fill=WHITE)
    d.text((72, 540), "替你跑完全链路", font=f(72, True), fill=TEAL)

    # 分隔线
    d.rounded_rectangle([72, 690, 400, 696], radius=3, fill=CYAN)

    # 卖点列表
    items = [
        ("01", "采集 → 定价 → 上架 → 发布，一条龙"),
        ("02", "AI 助手 + 广告 ROI + 财务对账"),
        ("03", "客服话术护栏，违禁词自动拦"),
        ("04", "数字人公司 / 驾驶舱大屏"),
    ]
    for i, (num, txt) in enumerate(items):
        y = 760 + i * 92
        d.rounded_rectangle([72, y, 118, y + 46], radius=10, fill=BLUE)
        d.text((84, y + 6), num, font=f(22, True), fill=WHITE)
        d.text((140, y + 4), txt, font=f(34), fill=WHITE)

    # 底部数据条
    d.rounded_rectangle([72, 1180, 1008, 1300], radius=20, fill=(14, 38, 74),
                        outline=(40, 90, 150), width=2)
    d.text((100, 1200), "20+ 功能", font=f(36, True), fill=CYAN)
    d.text((360, 1200), "零上传 · 纯本地", font=f(36, True), fill=CYAN)
    d.text((720, 1200), "永久免费", font=f(36, True), fill=GOLD)

    # 底部引导
    d.text((72, 1350), "github.com/aleilei-8/pdd-seller-suite", font=f(26), fill=MUTED)

    img.save(OUT / "xhs_cover.png", quality=95)
    print("OK", OUT / "xhs_cover.png")


def draw_wechat():
    w, h = 900, 383
    img = base(w, h)
    d = ImageDraw.Draw(img)

    d.rounded_rectangle([40, 32, 300, 74], radius=21, fill=(20, 60, 110),
                        outline=CYAN, width=2)
    d.text((60, 40), "开源 · 永久免费", font=f(20, True), fill=CYAN)

    d.text((40, 100), "1688 搬砖不想再手动？", font=f(50, True), fill=WHITE)
    d.text((40, 175), "一个开源工具替你跑完全链路", font=f(38, True), fill=TEAL)

    d.text((40, 255), "采集 · 定价 · 上架 · AI · 合规 · 财务", font=f(24), fill=MUTED)
    d.text((40, 305), "github.com/aleilei-8/pdd-seller-suite", font=f(20), fill=CYAN)

    # 右侧装饰圆
    d.ellipse([700, 60, 860, 220], outline=CYAN, width=3)
    d.ellipse([740, 100, 820, 180], fill=(20, 70, 130))
    d.text((752, 122), "20+", font=f(28, True), fill=GOLD)

    img.save(OUT / "wechat_cover.png", quality=95)
    print("OK", OUT / "wechat_cover.png")


def draw_square():
    w, h = 1080, 1080
    img = base(w, h)
    d = ImageDraw.Draw(img)

    d.rounded_rectangle([70, 60, 400, 118], radius=29, fill=(20, 60, 110),
                        outline=CYAN, width=2)
    d.text((96, 72), "开源 · MIT · 免费", font=f(26, True), fill=CYAN)

    d.text((70, 180), "1688 搬全链路", font=f(84, True), fill=WHITE)
    d.text((70, 290), "一个工具全搞定", font=f(84, True), fill=GOLD)

    d.rounded_rectangle([70, 450, 400, 456], radius=3, fill=CYAN)

    lines = ["货源采集 / SKU 映射", "定价 / 上架 / 发布", "AI 助手 / ROI / 对账", "客服护栏 / 文案体检"]
    for i, line in enumerate(lines):
        d.text((70, 510 + i * 78), "▸ " + line, font=f(38), fill=WHITE)

    d.rounded_rectangle([70, 850, 1010, 968], radius=18, fill=(14, 38, 74),
                        outline=(40, 90, 150), width=2)
    d.text((100, 872), "纯本地 · 零上传", font=f(34, True), fill=CYAN)
    d.text((560, 872), "永久 MIT", font=f(34, True), fill=GOLD)
    d.text((100, 922), "github.com/aleilei-8/pdd-seller-suite", font=f(24), fill=MUTED)

    img.save(OUT / "square_cover.png", quality=95)
    print("OK", OUT / "square_cover.png")


if __name__ == "__main__":
    draw_xhs()
    draw_wechat()
    draw_square()
