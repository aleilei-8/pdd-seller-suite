# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 免安装包配置。

用法: pyinstaller PDDWorkbench.spec --noconfirm
输出: dist/PDD工作台_免安装版/  (整个文件夹拷走即用, 无需 Python / 无需安装)
注意: 必须保持 console=True, 由启动器隐藏窗口; 改成 windowed 会让 Playwright
      driver 因缺少控制台报 "Assertion failed: process_title"。
"""
import os
from PyInstaller.utils.hooks import collect_all

# 应用图标: SPECPATH 是 PyInstaller 注入的 spec 所在目录, 不依赖调用时的 cwd
APP_ICON = os.path.join(SPECPATH, "assets", "app.ico")

# 惰性导入 / 动态导入的模块, PyInstaller 静态分析抓不到, 必须显式声明
hidden = [
    "paths", "gui", "models", "pricing", "loader", "selector", "listing",
    "orders", "analysis", "shipping", "invoice", "sku_map", "title_opt",
    "suggest", "pdd_session", "pdd_store", "pdd_publish", "freight_1688",
    "collector", "cli", "score_tiers", "playwright.sync_api",
    # AI 助手 + 编排/客服只读模块(ai_assistant 内有函数级 import, 显式声明更稳妥)
    "ai_assistant", "monitor", "ad_roi", "finance", "competitor",
    "compliance", "active_words", "cs_scripts", "cs_qa", "cs_aftersales", "cs_sla",
    "daily_brief", "listing_audit", "text_menu", "temu", "temu_images", "pdd_images",
    "digital_employee",
    "ocr_watermark", "onnxruntime",
    # 图像去水印/抠白底依赖 numpy(之前误排除导致打包态图片功能不可用)
    "numpy", "numpy.core", "numpy._core",
]

datas = []
binaries = []
# 离线 OCR 模型必须随包携带, 否则打包态水印识别会静默降级
_OCR_MODEL = os.path.join(SPECPATH, "assets", "ocr", "PP-OCRv6_rec_small.onnx")
if os.path.isfile(_OCR_MODEL):
    datas.append((_OCR_MODEL, os.path.join("assets", "ocr")))
for _pkg in ("customtkinter", "jieba", "playwright", "onnxruntime"):
    _d, _b, _h = collect_all(_pkg)
    datas += _d
    binaries += _b
    hidden += _h

a = Analysis(
    ["app_main.py"],
    pathex=["src"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib", "pandas", "scipy", "PyQt5", "PySide2",
        "PySide6", "pytest", "IPython", "notebook", "tkinter.test",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=None)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PDDWorkbench",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,          # 关键: 不能改 windowed
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=APP_ICON,         # 自定义品牌图标(替代 PyInstaller 默认图标)
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PDD工作台_免安装版",
)
