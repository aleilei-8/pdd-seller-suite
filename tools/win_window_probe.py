#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Windows 窗口状态探针（只读）：列出进程相关顶层窗口的可见/最小化状态。

用法：
    python tools/win_window_probe.py [关键字 ...]
默认关键字：拼多多 PDD Workbench Tk
"""
import ctypes
import sys
from ctypes import wintypes

u = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def get_text(hwnd):
    n = u.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def get_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(hwnd, buf, 256)
    return buf.value


def pid_of(hwnd):
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def main():
    keys = sys.argv[1:] or ["拼多多", "PDD", "Workbench", "Tk"]
    rows = []

    def cb(hwnd, _):
        title = get_text(hwnd)
        cls = get_class(hwnd)
        if any(k.lower() in (title + " " + cls).lower() for k in keys):
            rows.append({
                "hwnd": hwnd,
                "pid": pid_of(hwnd),
                "title": title,
                "class": cls,
                "visible": bool(u.IsWindowVisible(hwnd)),
                "iconic": bool(u.IsIconic(hwnd)),
                "enabled": bool(u.IsWindowEnabled(hwnd)),
            })
        return True

    u.EnumWindows(EnumWindowsProc(cb), 0)
    for r in rows:
        print(f"hwnd={r['hwnd']} pid={r['pid']} vis={int(r['visible'])} "
              f"icon={int(r['iconic'])} en={int(r['enabled'])} "
              f"class={r['class']!r} title={r['title']!r}")
    print("TOTAL", len(rows))


if __name__ == "__main__":
    main()
