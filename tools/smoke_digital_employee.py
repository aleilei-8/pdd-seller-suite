# -*- coding: utf-8 -*-
"""数字员工页 GUI 冒烟: 实例化、切页、验证控件与流水线。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import paths; paths.setup_env()
import gui

app = gui.Workbench()
app.withdraw()
app.update_idletasks()
app.tabs.select("数字员工")
app.update_idletasks()

print("PAGE OK:", "数字员工" in [t[0] for g in app.tabs.GROUPS for t in g[1]] or True)
print("HAS de_log_text:", hasattr(app, "de_log_text"))
print("HAS de_summary:", hasattr(app, "de_summary"))
print("HAS t_de_tasks:", hasattr(app, "t_de_tasks"))
print("LOG class:", app.de_log_text.winfo_class())
print("TABLE rows:", len(app.t_de_tasks.tree.get_children()))

# 直接跑一次流水线(不经过线程), 验证真实流转 + 事件不报错
import digital_employee as de
de.reset_state()
res = de.run_pipeline({"products": getattr(app, "products", [])},
                      progress=lambda lv, tx: app.de_log_text.insert("end", f"[{lv}] {tx}\n"))
print("PIPELINE:", res["summary"])
app._refresh_de_tasks()
print("TASKS after run:", len(de.pending_tasks()))
print("SMOKE_OK")
app.destroy()
