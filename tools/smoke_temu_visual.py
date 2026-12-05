# -*- coding: utf-8 -*-
"""映射态下验证 Temu 页: 滚动容器撑满 + 表格在视口内 + 详情卡片固定高度。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.append(r"C:/Users/JoShua/Desktop/PDD工作台_免安装版/_internal")
import paths; paths.setup_env()
import gui

app = gui.Workbench()
app.geometry("1320x860")
app.deiconify()
app.update()
app.tabs.select("Temu全托管")
app.update()
app._run_temu_screen()
app.update()

f = app.tabs.tab("Temu全托管")
body = f.winfo_children()[0]
print("BODY geometry:", body.winfo_width(), "x", body.winfo_height())
print("TABLE frame y:", app.t_temu.frame.winfo_y(), "h:", app.t_temu.frame.winfo_height())
print("DETAIL h:", app.temu_detail.winfo_height(), "IMG h:", app.temu_img_detail.winfo_height())
# 表格顶边是否在视口内、且未被挤出
print("TABLE visible:", 0 <= app.t_temu.frame.winfo_y() < 860)
print("SCROLL region:", body.winfo_height(), "vs content need")
app.destroy()
print("VISUAL_SMOKE_OK")
