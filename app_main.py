#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""免安装包入口 (PyInstaller 用)。

源码态也能直接运行: python app_main.py
支持 --selftest: 只做环境自检并打印结果, 不弹 GUI, 供打包验证使用。
"""
import os
import sys
import traceback
from pathlib import Path

# 源码态: 把 src 加入模块搜索路径; 打包态该目录不存在(模块已在 PYZ 内), 跳过即可
_src = Path(__file__).resolve().parent / "src"
if _src.is_dir():
    sys.path.insert(0, str(_src))

import paths
paths.setup_env()


def _selftest():
    print("FROZEN =", paths.FROZEN)
    print("ROOT   =", paths.ROOT)
    print("DATA   =", paths.DATA)
    print("PROFILE=", paths.PROFILE)
    print("cwd    =", Path.cwd())
    import customtkinter as ctk
    print("customtkinter =", ctk.__version__)
    import gui
    print("gui.ROOT =", gui.ROOT)
    print("CONFIG_PATH =", gui.CONFIG_PATH)
    import pdd_publish, pdd_session, pdd_store, freight_1688, collector
    import edition
    edition.selftest()
    import digital_employee
    digital_employee.selftest()
    if edition.ENHANCED:
        import company
        company.selftest()
        import digital_human
        digital_human.selftest()
        import cockpit
        cockpit.selftest()
        import backfill
        backfill.selftest()
        import licensing
        licensing.selftest()
        print("modules OK: pdd_publish / pdd_session / pdd_store / freight_1688 / collector / digital_employee / company / digital_human / cockpit / backfill / licensing")
    else:
        print("modules OK (community): pdd_publish / pdd_session / pdd_store / "
              f"freight_1688 / collector / digital_employee / edition; "
              f"enhanced skipped, missing={edition.missing()}")
    import jieba
    print("jieba OK")
    # 图片处理依赖 numpy: 必须在打包态验证可 import, 否则上架去水印/辅助图会静默失效
    try:
        import numpy as np
        import pdd_images, temu_images
        print("IMAGE_MODULES_OK numpy =", np.__version__)
    except Exception as e:
        print("IMAGE_MODULES_FAIL =", repr(e))
    # OCR 水印识别: 离线模型 + onnxruntime 必须能在打包态加载
    try:
        import ocr_watermark
        print("OCR_MODEL_OK =", ocr_watermark.available(),
              "path =", ocr_watermark.model_path())
    except Exception as e:
        print("OCR_MODEL_FAIL =", repr(e))
    # 真正 spawn 一次 driver (node.exe), 验证中文路径/打包环境下驱动可用
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    print("playwright driver spawned OK")
    try:
        cpath = Path(pw.chromium.executable_path)
        print("CHROMIUM_EXISTS =", cpath.is_file())
        print("BROWSERS_PATH =", os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""))
    except Exception as e:
        print("chromium path note:", e)
    pw.stop()
    # ASCII 安全标记: 控制台可能是 GBK, 中文目录名会乱码, 用转义串做机器校验
    print("ROOT_MARK =", paths.ROOT.as_posix().encode("unicode_escape").decode("ascii"))
    app = gui.Workbench()
    print("Workbench OK: pages =", len(app.tabs._pages), "active =", app.tabs._active)
    app.destroy()
    print("SELFTEST_OK")
    return 0


def _fix_taskbar_window(root):
    """让任务栏按钮一定绑定到 Tk 主窗口, 而不是被隐藏的控制台窗口。

    PDDWorkbench.spec 必须 console=True(Playwright driver 依赖控制台句柄),
    启动器又用 SW_HIDE 把控制台藏起来。Windows 仍会给这个隐藏控制台保留一个
    应用窗口, 于是最小化后点任务栏会去恢复控制台 —— 表现为「界面出不来」。
    这里把控制台标记为 WS_EX_TOOLWINDOW(不进任务栏), 把 Tk 主窗口标记为
    WS_EX_APPWINDOW(强制进任务栏), 两者互不抢焦点。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        gwl_exstyle = -20
        ws_ex_toolwindow = 0x00000080
        ws_ex_appwindow = 0x00040000

        raw = root.winfo_id()
        hwnd = int(str(raw), 0) if str(raw).lstrip("-").isdigit() else int(str(raw), 16)
        # customtkinter 的 winfo_id() 可能返回内部子窗口; 任务栏绑定的是 GA_ROOT
        hwnd = u.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT
        ex = u.GetWindowLongW(hwnd, gwl_exstyle)
        u.SetWindowLongW(hwnd, gwl_exstyle,
                         (ex | ws_ex_appwindow) & ~ws_ex_toolwindow)

        console = k.GetConsoleWindow()
        if console and console != hwnd:
            ex = u.GetWindowLongW(console, gwl_exstyle)
            # 控制台不再参与任务栏/Alt-Tab, 但仍保留句柄给 Playwright
            u.SetWindowLongW(console, gwl_exstyle,
                             (ex & ~ws_ex_appwindow) | ws_ex_toolwindow)
            u.ShowWindow(console, 0)  # SW_HIDE
        if os.environ.get("PDD_TASKBAR_DEBUG"):
            print("TASKBAR_FIX", hwnd, hex(u.GetWindowLongW(hwnd, gwl_exstyle)),
                  "console", console)
    except Exception as e:
        # 样式修正失败不应阻断启动; 最坏情况退回旧行为
        if os.environ.get("PDD_TASKBAR_DEBUG"):
            print("TASKBAR_FIX_FAIL", repr(e))


def _fatal(exc):
    """启动失败时把堆栈写到包内 data, 并弹窗, 避免隐藏窗口下静默失败。"""
    txt = "拼多多工作台启动失败:\n" + "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__))
    try:
        log = paths.DATA / "launch_error.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(txt, encoding="utf-8")
    except Exception:
        pass
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("启动失败", txt[-1500:])
        r.destroy()
    except Exception:
        pass
    print(txt)
    return 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        try:
            sys.exit(_selftest())
        except Exception as e:
            sys.exit(_fatal(e))

    import edition
    if not edition.ENHANCED:
        # 开源版: 无授权层, 直接进主界面(增强模块未随包分发)
        try:
            from gui import Workbench
            app = Workbench()
            _fix_taskbar_window(app)
            app.after(300, lambda: _fix_taskbar_window(app))
            app.mainloop()
        except Exception as e:
            sys.exit(_fatal(e))
        sys.exit(0)

    import licensing
    if "--license-info" in sys.argv:
        s = licensing.check()
        print(f"state={s.state} allowed={s.allowed} days_left={s.days_left:.2f} "
              f"expire={s.expire_at} machine={s.machine_id} key={s.key}")
        print(s.message)
        sys.exit(0 if s.allowed else 2)
    if "--activate" in sys.argv:
        i = sys.argv.index("--activate")
        key = sys.argv[i + 1] if len(sys.argv) > i + 1 else ""
        ok, msg, s = licensing.activate(key)
        print(msg)
        sys.exit(0 if ok else 1)

    try:
        # 增强版收费闸门: 主窗口创建前检查 3 天体验期 / 授权码。
        # 到期不进入主界面, 但 data/ 下的业务数据一律不动, 可打开目录自取。
        import licensing_ui
        st = licensing.check()
        if not licensing_ui.show_gate(st):
            sys.exit(0)
        from gui import Workbench
        app = Workbench()
        try:
            app.set_license_status(st)
        except Exception:
            pass
        _fix_taskbar_window(app)
        # customtkinter 会在 after(0) 里再 deiconify 一次, 可能覆盖刚设的扩展样式;
        # 主循环启动后再补一次, 确保任务栏绑定的是 Tk 主窗口。
        app.after(300, lambda: _fix_taskbar_window(app))
        app.mainloop()
    except Exception as e:
        sys.exit(_fatal(e))
