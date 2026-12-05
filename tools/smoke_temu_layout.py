# -*- coding: utf-8 -*-
"""Temu 页布局冒烟: 验证可滚动容器 + 详情卡片固定高度 + 表格可见。"""
import sys, os, tkinter as tk
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.append(r"C:/Users/JoShua/Desktop/PDD工作台_免安装版/_internal")
import paths; paths.setup_env()
import gui, customtkinter as ctk

app = gui.Workbench()
app.withdraw()
app.update_idletasks()
app.tabs.select("Temu全托管")
app.update_idletasks()

f = app.tabs.tab("Temu全托管")
children = f.winfo_children()
print("PAGE children:", [c.winfo_class() for c in children])
body = children[0]
print("BODY class:", body.winfo_class(), "h:", body.winfo_height())

# 递归找 CTkScrollableFrame 的内层画布, 估算内容高度
def scan(w, depth=0):
    out=[]
    try:
        for c in w.winfo_children():
            out.append((depth, c.winfo_class(), c.winfo_height()))
            out += scan(c, depth+1)
    except Exception:
        pass
    return out
rows = scan(f)
scrolls=[r for r in rows if 'Canvas' in r[1] or 'Frame' in r[1] and r[2]>900]
print("TALL widgets:", scrolls[:12])

# 触发测算
app._run_temu_screen()
app.update_idletasks()
tree = app.t_temu.tree
print("TABLE rows:", len(tree.get_children()))
print("DETAIL is ScrollText:", app.temu_detail.winfo_class(), "h:", app.temu_detail.winfo_height())
print("IMG DETAIL is ScrollText:", app.temu_img_detail.winfo_class(), "h:", app.temu_img_detail.winfo_height())
print("DETAIL text len:", len(app.temu_detail.get("1.0","end")))
# 验证 configure(text=) 兼容
app.temu_detail.configure(text="TEST-OVERRIDE")
print("OVERRIDE OK:", app.temu_detail.get("1.0","end").strip())
print("SMOKE_OK")
app.destroy()
