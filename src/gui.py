#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gui.py —— 拼多多全链路工作台(数据驱动为主)

八个 Tab:
  选品评分 | 标题优化 | 定价利润(核心) | 店铺分析 | 上架导出 | 下架 | 发货 | 开票

设计:
  - 全部数据驱动(导入 CSV/JSON/1688缓存), 不强制登录;
  - 长任务(导入/抓推流词/扫描店铺)走子线程 + queue, 主线程 after 轮询渲染, 避免卡死;
  - 定价利润页是核心: 逐商品展示 进货/进货运费/发货运费/佣金 → 实时净利与建议售价。
"""
import os
import sys
import re
import json
import time
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox, filedialog, simpledialog

import customtkinter as ctk

import text_menu

import paths as _paths
_paths.setup_env()
from paths import ROOT, DATA, SRC

HERE = SRC
CONFIG_PATH = (ROOT / "pricing_config.json").as_posix()

# 让 GUI 可 import 同目录模块 (打包后 SRC 指向解压目录, 依然可用)
sys.path.insert(0, HERE.as_posix())

import models
import pricing
import loader
import selector
import score_tiers
import listing
import orders as orders_mod
import analysis
import shipping as shipping_mod
import invoice as invoice_mod
import ai_assistant
import monitor as monitor_mod
import ad_roi
import finance as finance_mod
import competitor as competitor_mod
import digital_employee as de_mod   # 数字员工编排层(全链路流转 + 人工审批闸门)

# ---- 版本探测: 增强模块缺失时自动降级为开源版, 不影响核心功能 ----
import edition as edition_mod
if edition_mod.ENHANCED:
    import company as company_mod        # 一人公司组织编排层(高管派活 + 反馈闭环 + 多轮迭代)
    import digital_human as dh_mod       # 数字人公司(人设 + 工作群对话 + 虚拟办公室场景)
    import cockpit as cockpit_mod        # 经营驾驶舱(大屏数据聚合 + 一键全链路)
else:
    company_mod = dh_mod = cockpit_mod = None
from PIL import Image as PILImage    # 数字人头像加载
# 客服折中方案(只读, 合规护栏): 惰性业务模块, import 轻量, 启动无副作用
import compliance as compliance_mod
import active_words as active_words_mod
import cs_scripts as cs_scripts_mod
import cs_qa as cs_qa_mod
import cs_aftersales as cs_aftersales_mod
import cs_sla as cs_sla_mod
import daily_brief as daily_brief_mod
import listing_audit as listing_audit_mod
import temu as temu_mod
import temu_images as temu_img_mod
# 注意: title_opt(jieba) 与 suggest(playwright) 体积大, 改为按需惰性导入, 不阻塞启动
# (用到时再 import, 见 _on_optimize / _build_title_profile / _fetch_suggest)

ctk.set_appearance_mode("Light")
ctk.set_default_color_theme("blue")

# 数字人公司: 智能场景匹配 + 选角模式
AUTO_SCENE_LABEL = "🤖 智能匹配场景"
CAST_MODES = ("自动选角", "指定人员")

# 等级配色
GRADE_COLORS = {"强烈推荐": "#0f9d58", "可上架": "#2563eb",
                "谨慎": "#e0820c", "淘汰": "#dd4444", "": "#6d7d99"}


def _tier_colors():
    """档次颜色以本地配置为准(兼容旧 GRADE_COLORS)。"""
    c = {t["label"]: t["color"] for t in score_tiers.load_tiers()}
    c.update(GRADE_COLORS)   # 内置档名兜底
    return c


def _tier_rank(label):
    for i, t in enumerate(score_tiers.load_tiers()):
        if t["label"] == label:
            return i
    return 99


def _tier_filter_values():
    return ["全部"] + [t["label"] for t in score_tiers.load_tiers()]


def _tier_listing_values():
    return (_tier_filter_values()
            + ["仅推荐上架", "仅不鼓励上架"])

# ======================= 统一设计系统 (v2 视觉重构) =======================
UI_BG       = "#f4f7fc"   # 窗口/内容区底色
UI_CARD     = "#ffffff"   # 卡片
UI_BORDER   = "#dfe8f5"   # 描边
UI_TEXT     = "#1b2b45"   # 主文字
UI_MUTED    = "#6d7d99"   # 次要文字
UI_BLUE     = "#2563eb"
UI_BLUE_D   = "#1d4ed8"
UI_PURPLE   = "#7c3aed"
UI_GREEN    = "#0f9d58"
UI_ORANGE   = "#e0820c"
UI_RED      = "#dd4444"
UI_SOFT     = "#eaf2ff"
UI_SOFT_WARN= "#fff4e5"
UI_SOFT_RED = "#fff0ee"
UI_SOFT_GRN = "#eafaf1"

TONE = {"blue": UI_BLUE, "purple": UI_PURPLE, "green": UI_GREEN,
        "orange": UI_ORANGE, "red": UI_RED}


def F(size=12, bold=False):
    """统一字体(微软雅黑), 全局字号比旧版大 1~2 号。"""
    return ctk.CTkFont(family="Microsoft YaHei UI", size=size,
                       weight="bold" if bold else "normal")


_TREE_STYLE_READY = False


def _init_tree_style():
    """ttk.Treeview 统一皮肤: 大字号 / 高行距 / 蓝色表头 / 选中高亮。"""
    global _TREE_STYLE_READY
    if _TREE_STYLE_READY:
        return
    st = ttk.Style()
    try:
        st.theme_use("clam")       # clam 下 heading 背景/内边距才完全生效
    except Exception:
        pass
    st.configure("WB.Treeview", font=("Microsoft YaHei UI", 11), rowheight=30,
                 background=UI_CARD, fieldbackground=UI_CARD, foreground=UI_TEXT,
                 borderwidth=0, relief="flat")
    st.configure("WB.Treeview.Heading", font=("Microsoft YaHei UI", 11, "bold"),
                 background="#e7f0fd", foreground="#1d4ed8",
                 borderwidth=0, relief="flat", padding=(9, 9))
    st.map("WB.Treeview", background=[("selected", UI_BLUE)],
           foreground=[("selected", "#ffffff")])
    st.map("WB.Treeview.Heading", background=[("active", "#d7e6fb")])
    try:
        st.configure("TScrollbar", troughcolor=UI_BG, background="#c8d7ec",
                     bordercolor=UI_BG, arrowcolor=UI_MUTED, width=12)
    except Exception:
        pass
    _TREE_STYLE_READY = True
# ======================================================================



class Table:
    """统一表格: 大字号 / 高行距 / 斑马纹 / 双向滚动条 / 固定可视高度。

    固定可视高度是关键 —— 表格不再无限占满整屏, 显示不下的行用滚动条查看,
    腾出的空间留给分区标题、说明与详情卡片。
    """
    ROW_H = 30
    MAX_ROWS = 14

    def __init__(self, master, columns, widths=None, height=18):
        _init_tree_style()
        rows = max(4, min(int(height or 12), self.MAX_ROWS))
        self.frame = ctk.CTkFrame(master, fg_color=UI_CARD, corner_radius=12,
                                  border_width=1, border_color=UI_BORDER)
        # 固定高度内容层: 外部即使 expand=True, 表格也只占这么多
        self.inner = ctk.CTkFrame(self.frame, fg_color=UI_CARD,
                                  height=rows * self.ROW_H + 42)
        self.inner.pack(fill="x", padx=3, pady=3)
        self.inner.pack_propagate(False)
        hsb = ttk.Scrollbar(self.inner, orient="horizontal")
        hsb.pack(side="bottom", fill="x")
        box = ctk.CTkFrame(self.inner, fg_color=UI_CARD)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=columns, show="headings",
                                 height=rows, style="WB.Treeview")
        for i, c in enumerate(columns):
            self.tree.heading(c, text=c)
            self.tree.column(c, width=(widths[i] if widths else 110),
                             minwidth=60, anchor="center", stretch=True)
        vsb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        hsb.configure(command=self.tree.xview)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.tag_configure("alt", background="#f4f8ff")
        for _g, _c in _tier_colors().items():
            self.tree.tag_configure(_g, foreground=_c)

    def clear(self):
        for r in self.tree.get_children():
            self.tree.delete(r)

    def add(self, values, tag=None):
        tags = tag if isinstance(tag, (tuple, list)) else (tag or "",)
        self.tree.insert("", "end", values=values, tags=tuple(tags))

    def rows(self):
        return [self.tree.item(r)["values"] for r in self.tree.get_children()]

    def selected(self):
        sel = self.tree.selection()
        return self.tree.item(sel[0])["values"] if sel else None

class ScrollText(ctk.CTkTextbox):
    """固定高度、内部可滚动的文本框。

    兼容原 _info_card 标签的 .configure(text=...) 调用: 检测到 text 参数时
    自动 delete+insert, 这样长报告不会撑开页面、把下面的表格挤出可视区。
    """

    def configure(self, **kwargs):
        txt = kwargs.pop("text", None)
        if txt is not None:
            self.delete("1.0", "end")
            self.insert("1.0", str(txt))
            self.see("1.0")
        # 纯文字更新不触发外观重配置, 避免无谓重绘与光标跳动
        if kwargs:
            super().configure(**kwargs)
        return self


# ======================= 侧栏式导航容器 =======================
class _NavTip:
    """折叠态的轻量文字提示: 只剩图标时告诉用户这是什么功能。"""

    def __init__(self, widget, text, enabled):
        self.widget, self.text, self.enabled = widget, text, enabled
        self.tip = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _show(self, _=None):
        if self.tip or not self.enabled():
            return
        try:
            w = self.widget
            x = w.winfo_rootx() + w.winfo_width() + 10
            y = w.winfo_rooty() + max(0, (w.winfo_height() - 26) // 2)
            self.tip = tk.Toplevel(w)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry(f"+{x}+{y}")
            tk.Label(self.tip, text=self.text, bg="#1b2b45", fg="#ffffff",
                     font=("Microsoft YaHei", 11), padx=10, pady=5).pack()
        except Exception:
            self.tip = None

    def _hide(self, _=None):
        if self.tip:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None


class _TabHost:
    """左侧竖向分组图标侧栏(可折叠) + 右侧堆叠内容区。

    对外只暴露 .tab(name) 接口, 返回内容容器 frame, 让既有 _tab_* 填充函数
    一行都不用改; 切换 tab 由侧栏按钮驱动 (hide/show 用 lift/lower 控制层叠)。
    折叠态只留图标(64px), 展开态图标+文字+分组标题(204px)。
    """

    W_OPEN = 204
    W_MINI = 64
    UI_STATE = ROOT / "ui_state.json"   # 便携包下 ROOT = exe 目录, 保证可写

    GROUPS = [
        ("总览", [
            ("经营驾驶舱", "🛰"),
        ]),
        ("AI 中心", [
            ("AI 助手", "🤖"),
            ("广告投产", "📣"),
            ("财务对账", "📒"),
            ("竞品监控", "🎯"),
            ("客服助手", "💬"),
        ]),
        ("智能编排", [
            ("数字员工", "🤖"),
            ("一人公司", "🏢"),
            ("数字人公司", "👥"),
            ("全店早报", "📰"),
            ("文案体检", "🛡"),
        ]),
        ("运营分析", [
            ("选品评分", "🌟"),
            ("标题优化", "✏️"),
            ("定价利润", "💰"),
            ("Temu全托管", "🌍"),
            ("店铺分析", "📊"),
        ]),
        ("执行操作", [
            ("上架导出", "📤"),
            ("下架",     "⬇️"),
            ("发货",     "🚚"),
            ("开票",     "🧾"),
        ]),
    ]

    def __init__(self, master):
        self._pages = {}
        self._btns = {}          # name -> (button, icon)
        self._group_labels = []
        self._active = None
        self._collapsed = False

        self.root = ctk.CTkFrame(master, fg_color="transparent")
        self.root.pack(fill="both", expand=True, padx=14, pady=(0, 14))

        # 左侧竖向侧栏
        self.sidebar = ctk.CTkFrame(self.root, width=self.W_OPEN, fg_color=UI_CARD,
                                    corner_radius=14, border_width=1,
                                    border_color=UI_BORDER)
        self.sidebar.pack(side="left", fill="y", padx=(0, 14))
        self.sidebar.pack_propagate(False)

        # 品牌行 + 折叠开关(始终可见)
        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.pack(fill="x", padx=16, pady=(14, 6))
        self._brand1 = ctk.CTkLabel(brand, text="拼多多", font=F(15, True),
                                    text_color=UI_BLUE)
        self._brand1.pack(side="left")
        self._brand2 = ctk.CTkLabel(brand, text="工作台", font=F(15, True),
                                    text_color=UI_TEXT)
        self._brand2.pack(side="left", padx=(2, 0))
        self._toggle = ctk.CTkButton(brand, text="«", width=28, height=26,
                                     font=F(14, True), corner_radius=7,
                                     fg_color="#eef3fb", hover_color="#dbe6f5",
                                     text_color=UI_BLUE, command=self.toggle)
        self._toggle.pack(side="right")
        self._brand_line = ctk.CTkFrame(self.sidebar, height=1, fg_color=UI_BORDER)
        self._brand_line.pack(fill="x", padx=16, pady=(0, 4))

        # 侧栏底部: 授权状态入口(仅增强版显示; 开源版无需授权)
        if edition_mod.ENHANCED:
            foot = ctk.CTkFrame(self.sidebar, fg_color="transparent")
            foot.pack(side="bottom", fill="x", padx=8, pady=(0, 10))
            self._license_text = ctk.StringVar(value="🔑 授权状态")
            self.license_btn = ctk.CTkButton(
                foot, textvariable=self._license_text, height=34, anchor="w",
                font=F(11, True), corner_radius=8, fg_color=UI_SOFT,
                hover_color="#dbe6f5", text_color=UI_BLUE,
                command=lambda: (getattr(master, "_open_license_panel", None) or (lambda: None))())
            self.license_btn.pack(fill="x")
        else:
            foot = ctk.CTkFrame(self.sidebar, fg_color="transparent")
            foot.pack(side="bottom", fill="x", padx=8, pady=(0, 10))
            ctk.CTkLabel(foot, text="开源版 · MIT", font=F(10),
                         text_color=UI_MUTED).pack(anchor="w", padx=8)

        # 侧栏导航区可滚动: 16 个入口在 720px 高的窗口里会超出屏幕,
        # 旧版用普通 Frame 直接 pack, 下面的『执行操作』整组根本点不到。
        self.nav = ctk.CTkScrollableFrame(
            self.sidebar, fg_color=UI_CARD, corner_radius=0,
            scrollbar_button_color="#c9d6ea",
            scrollbar_button_hover_color="#9db4d4")
        self.nav.pack(fill="both", expand=True)

        # 右侧内容堆叠区
        self.content = ctk.CTkFrame(self.root, fg_color="transparent")
        self.content.pack(side="left", fill="both", expand=True)

        for g_title, items in edition_mod.filter_groups(self.GROUPS):
            lab = ctk.CTkLabel(self.nav, text=g_title, font=F(11, True),
                               text_color=UI_MUTED)
            lab.pack(anchor="w", padx=16, pady=(14, 4))
            self._group_labels.append((lab, g_title))
            for name, icon in items:
                self._add_page(name, icon)

        # 默认选中第一组第一个(开源版用过滤后的分组, 避选已移除的增强页)
        _groups = edition_mod.filter_groups(self.GROUPS)
        self.select(_groups[0][1][0][0])
        self._load_state()

    def set_license(self, text: str, state: str = ""):
        """更新侧栏底部授权状态(体验倒计时 / 已授权)。开源版无此控件, 静默跳过。"""
        if not hasattr(self, "_license_text"):
            return
        self._license_label = text
        collapsed = getattr(self, "_collapsed", False)
        self._license_text.set("🔑" if collapsed else text)
        if state == "expired":
            self.license_btn.configure(text_color=UI_ORANGE)

    def _add_page(self, name, icon):
        pg = ctk.CTkFrame(self.content, fg_color="transparent")
        pg.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._pages[name] = pg

        btn = ctk.CTkButton(
            self.nav, text=f"  {icon}  {name}", height=50, anchor="w",
            font=F(13, True), corner_radius=10, fg_color="transparent",
            hover_color="#eaf2ff", text_color=UI_TEXT, border_width=0,
            command=lambda n=name: self.select(n))
        btn.pack(fill="x", padx=12, pady=4)
        self._btns[name] = (btn, icon)
        _NavTip(btn, f"{icon}  {name}", lambda: self._collapsed)

    def toggle(self):
        self._collapsed = not self._collapsed
        self._apply()
        self._save_state()

    def _apply(self):
        mini = self._collapsed
        self.sidebar.configure(width=self.W_MINI if mini else self.W_OPEN)
        self._toggle.configure(text="»" if mini else "«")
        self._brand1.configure(text="" if mini else "拼多多")
        self._brand2.configure(text="" if mini else "工作台")
        self._license_text.set("🔑" if mini else getattr(self, "_license_label", "🔑 授权状态"))
        self.license_btn.configure(anchor="center" if mini else "w",
                                   font=F(15) if mini else F(11, True))
        self._brand_line.pack_configure(padx=10 if mini else 16)
        for lab, title in self._group_labels:
            lab.configure(text="" if mini else title)
            lab.pack_configure(padx=0 if mini else 16,
                               pady=(8, 2) if mini else (14, 4))
        for name, (btn, icon) in self._btns.items():
            btn.configure(text=icon if mini else f"  {icon}  {name}",
                          anchor="center" if mini else "w",
                          font=F(18) if mini else F(13, True),
                          height=46 if mini else 50)
            btn.pack_configure(padx=6 if mini else 12, pady=3 if mini else 4)
        self.root.update_idletasks()

    def _load_state(self):
        try:
            self._collapsed = bool(json.loads(
                self.UI_STATE.read_text(encoding="utf-8")).get("sidebar_collapsed"))
        except Exception:
            self._collapsed = False
        if self._collapsed:
            self._apply()

    def _save_state(self):
        try:
            try:
                d = json.loads(self.UI_STATE.read_text(encoding="utf-8"))
            except Exception:
                d = {}
            d["sidebar_collapsed"] = self._collapsed
            self.UI_STATE.write_text(json.dumps(d, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
        except Exception:
            pass

    def select(self, name):
        if name not in self._pages:
            return
        for n, pg in self._pages.items():
            (pg.lift if n == name else pg.lower)()
        for n, (btn, _icon) in self._btns.items():
            if n == name:
                btn.configure(fg_color=UI_BLUE, text_color="#ffffff",
                              hover_color=UI_BLUE_D)
            else:
                btn.configure(fg_color="transparent", text_color=UI_TEXT,
                              hover_color="#eaf2ff")
        self._active = name

    def tab(self, name):
        return self._pages[name]


class Workbench(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("拼多多全链路工作台  v2.0  ·  全链路数据驱动")
        self.geometry("1320x860")
        self.minsize(1100, 720)
        self.configure(fg_color=UI_BG)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        # 全局右键菜单: 所有文本框/输入框/标签文字都能复制(见 text_menu.py)
        text_menu.install(self)

        self.config = self._load_config()
        self.products = []
        self.orders = []
        self.terms_map = {}     # item_id -> [kept 推流词]
        self.drop_map = {}      # item_id -> [(term, score)]
        self._best_title = ""   # 当前商品的推荐标题(供『复制推荐标题』使用)
        self.cost_map_path = ""
        self.selected_item = None
        self._price_province = "非偏远(默认)"
        # 客服助手缓存(只读分析用; 数据均来自用户手动导入的 CSV, 不入库)
        self.cs_chat_rows = []      # list[cs_qa.ChatRow]
        self.cs_after_rows = []     # list[cs_aftersales.AfterSaleRow]
        self.cs_chat_path = ""
        self.cs_after_path = ""

        self._q = queue.Queue()
        self.busy = False
        self._busy_label = ""

        self._build_topbar()
        self._build_tabs()
        self._pump()
        self._restore_collected()

    # ---------- 配置持久化 ----------
    def _load_config(self):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                return pricing.PricingConfig.from_dict(json.load(f))
        except Exception:
            return pricing.PricingConfig()

    def _save_config(self):
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.config.to_dict(), f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # ---------- 顶栏: 品牌行 + 参数卡片 ----------
    def _build_topbar(self):
        head = ctk.CTkFrame(self, fg_color=UI_BG, corner_radius=0)
        head.pack(fill="x")

        brand = ctk.CTkFrame(head, fg_color="transparent")
        brand.pack(fill="x", padx=18, pady=(12, 4))
        ctk.CTkLabel(brand, text="拼多多全链路工作台", font=F(19, True),
                     text_color=UI_TEXT).pack(side="left")
        ctk.CTkLabel(brand, text="  选品 · 优化 · 定价 · 上架 · 下架 · 发货 · 开票",
                     font=F(11), text_color=UI_MUTED).pack(side="left", padx=12)
        self.status = ctk.CTkLabel(brand, text="就绪", font=F(11),
                                   text_color=UI_BLUE, anchor="e")
        self.status.pack(side="right", padx=8)

        card = ctk.CTkFrame(head, fg_color=UI_CARD, corner_radius=12,
                            border_width=1, border_color=UI_BORDER)
        card.pack(fill="x", padx=16, pady=(2, 10))
        ctk.CTkLabel(card, text="全局定价参数", font=F(12, True),
                     text_color=UI_TEXT).pack(side="left", padx=(16, 8))
        self._mk_entry(card, "目标净利率%", str(int(self.config.target_net_margin * 100)), 8, self._on_cfg)
        self._mk_entry(card, "点击成本上限¥", str(self.config.max_cpc), 8, self._on_cfg)
        self._mk_entry(card, "平台佣金率%", str(self.config.commission_rate * 100), 8, self._on_cfg)
        self._mk_entry(card, "支付费率%", str(self.config.payment_fee_rate * 100), 8, self._on_cfg)
        ctk.CTkFrame(card, width=1, height=38, fg_color=UI_BORDER).pack(side="left", padx=12)
        self._btn(card, "⚙ 运费/佣金", self._open_settings, "ghost", 120)
        self._btn(card, "保存参数", self._save_config, "green", 92)

    def _mk_entry(self, master, label, val, w, cb):
        f = ctk.CTkFrame(master, fg_color="transparent")
        f.pack(side="left", padx=8, pady=6)
        ctk.CTkLabel(f, text=label, font=F(11), text_color=UI_MUTED).pack(anchor="w")
        e = ctk.CTkEntry(f, width=w * 10, height=30, font=F(12), corner_radius=8,
                         border_width=1, border_color=UI_BORDER)
        e.insert(0, val)
        e.pack(pady=(3, 0))
        e.bind("<FocusOut>", cb)
        e.bind("<Return>", cb)
        setattr(self, f"_cfg_{label}", e)

    def _cfg_val(self, label):
        return getattr(self, f"_cfg_{label}").get().strip()

    def _on_cfg(self, ev=None):
        try:
            self.config.target_net_margin = float(self._cfg_val("目标净利率%")) / 100
            self.config.max_cpc = float(self._cfg_val("点击成本上限¥"))
            self.config.commission_rate = float(self._cfg_val("平台佣金率%")) / 100
            self.config.payment_fee_rate = float(self._cfg_val("支付费率%")) / 100
        except ValueError:
            self._set_status("参数格式错误, 已忽略")
            return
        self._save_config()
        self._set_status("全局参数已更新")

    # ---------- 导航(左侧竖向图标侧栏) ----------
    def _build_tabs(self):
        # 用侧栏式容器替换顶部横向 Tabview: 左侧分组图标导航 + 右侧堆叠内容区。
        # _TabHost.tab(name) 与原 CTkTabview.tab(name) 行为一致, 既有 _tab_* 无需改动。
        self.tabs = _TabHost(self)
        # 增强版专属页: 模块缺失时跳过构建, 与 GROUPS 过滤保持一致
        if edition_mod.ENHANCED:
            self._tab_cockpit()
        self._tab_ai()
        self._tab_ad()
        self._tab_finance()
        self._tab_competitor()
        self._tab_cs()
        self._tab_digital_employee()
        if edition_mod.ENHANCED:
            self._tab_virtual_company()
            self._tab_digital_company()
        self._tab_brief()
        self._tab_audit()
        self._tab_select()
        self._tab_title()
        self._tab_price()
        self._tab_temu()
        self._tab_analysis()
        self._tab_listing()
        self._tab_delist()
        self._tab_ship()
        self._tab_invoice()

    # ---------- Tab 经营驾驶舱(大数据大屏 + 一键全链路) ----------
    def _tab_cockpit(self):
        f = self.tabs.tab("经营驾驶舱")
        self.ck_payload = None

        self._hint(f, "🛰 经营驾驶舱 = 全店一屏总览: 大屏实时看 GMV/净利/ROI/达成度 + 趋势与类目分布; "
                      "「一键全链路」顺序跑 评分→定价→采购回填→快递单号回填→分析→早报 —— "
                      "采购成本/货源自动写回订单、本地抓取的快递单号按订单号自动回填(纯本地, 不碰平台); "
                      "今日待办与待拍板闸门就地处理。没数据就明确标注。"
                      "🔐 下单付款/平台发货/登录/申报必须你本人操作, 工具只备料不代劳。", "purple")

        # 控制条
        bar = self._section(f, "实时经营驾驶舱", "数据来自订单/广告/财务/公司引擎, 刷新即联动", "blue")
        self._btn(bar, "🔄 刷新数据", self._ck_refresh, "blue", 104)
        self._btn(bar, "⚡ 一键全链路", self._ck_run_chain, "purple", 118)
        self._btn(bar, "📤 导出早报", self._ck_export_brief, "ghost", 100)
        self.ck_status = ctk.CTkLabel(bar, text="就绪", font=F(11), text_color=UI_MUTED)
        self.ck_status.pack(side="left", padx=10)

        # === 深色大数据大屏(Canvas 自绘, 无 matplotlib 依赖) ===
        screen = ctk.CTkFrame(f, fg_color="#0b1220", corner_radius=14)
        screen.pack(fill="x", padx=14, pady=(10, 4))
        self.ck_canvas = tk.Canvas(screen, height=372, bg="#0b1220",
                                   highlightthickness=0, bd=0)
        self.ck_canvas.pack(fill="x", padx=2, pady=2)
        self.ck_canvas.bind("<Configure>", lambda e: self._ck_draw_screen())

        # === 详情区: 左(今日待办 + 待拍板闸门) / 右(人工红线 + 交易流水) ===
        lower = ctk.CTkFrame(f, fg_color="transparent")
        lower.pack(fill="both", expand=True, padx=14, pady=(6, 10))

        left = ctk.CTkFrame(lower, fg_color=UI_CARD, corner_radius=12,
                            border_width=1, border_color=UI_BORDER)
        left.pack(side="left", fill="both", expand=True, padx=(0, 6))
        lh = ctk.CTkFrame(left, fg_color="transparent")
        lh.pack(fill="x", padx=12, pady=(10, 2))
        ctk.CTkLabel(lh, text="🔥 今日待办 · 待你拍板", font=F(13, True),
                     text_color=UI_TEXT).pack(side="left")
        ctk.CTkLabel(lh, text="一处看全, 闸门就地批准/驳回", font=F(10),
                     text_color=UI_MUTED).pack(side="left", padx=10)
        self.ck_todos = ctk.CTkScrollableFrame(left, fg_color="transparent")
        self.ck_todos.pack(fill="both", expand=True, padx=8, pady=(2, 10))

        right = ctk.CTkFrame(lower, fg_color=UI_CARD, corner_radius=12,
                             border_width=1, border_color=UI_BORDER, width=430)
        right.pack(side="right", fill="both", padx=(6, 0))
        right.pack_propagate(False)
        rh = ctk.CTkFrame(right, fg_color="transparent")
        rh.pack(fill="x", padx=12, pady=(10, 2))
        ctk.CTkLabel(rh, text="🔐 人工红线 · 必须你本人", font=F(13, True),
                     text_color=UI_ORANGE).pack(side="left")
        self.ck_redline = ctk.CTkFrame(right, fg_color=UI_SOFT_WARN, corner_radius=8)
        self.ck_redline.pack(fill="x", padx=10, pady=(2, 8))
        ctk.CTkLabel(right, text="💹 实时交易流水", font=F(12, True),
                     text_color=UI_BLUE).pack(anchor="w", padx=12, pady=(4, 2))
        self.ck_live = ctk.CTkScrollableFrame(right, fg_color="transparent")
        self.ck_live.pack(fill="both", expand=True, padx=8, pady=(0, 10))

        self._ck_refresh()

    def _ck_ctx(self):
        """从工作台真实状态组装驾驶舱上下文。"""
        st = {}
        try:
            st = company_mod.load_state()
        except Exception:
            pass
        return {
            "products": getattr(self, "products", []),
            "orders": getattr(self, "orders", []),
            "ad_rows": getattr(self, "ad_rows", []),
            "finance_result": getattr(self, "fin_result", None),
            "competitor_result": getattr(self, "comp_result", None),
            "cs_chat_rows": getattr(self, "cs_chat_rows", []),
            "config": getattr(self, "config", None),
            "company_state": {
                "achievement_history": st.get("achievement_history"),
                "goal": st.get("goal"),
            },
        }

    def _ck_refresh(self):
        try:
            self.ck_payload = cockpit_mod.build_payload(self._ck_ctx())
            self._ck_draw_screen()
            self._ck_render_lower()
            n = len(self.ck_payload.get("todos") or [])
            g = len(self.ck_payload.get("gates") or [])
            self.ck_status.configure(
                text=f"✅ 已刷新 · {self.ck_payload['generated_at']} · 待办 {n} · 闸门 {g}")
        except Exception as e:
            self.ck_status.configure(text=f"刷新出错: {e}")

    # ---------- 大屏 Canvas 自绘 ----------
    def _ck_draw_screen(self):
        dp = self.ck_payload or cockpit_mod.build_payload(self._ck_ctx())
        self._paint_bigscreen(self.ck_canvas, dp, 372)

    def _paint_bigscreen(self, cv, dp, H=372):
        """深色大数据大屏通用绘制(驾驶舱页与数字人业绩看板共用)。"""
        cv.delete("all")
        W = cv.winfo_width() or 1100
        # 主题色(仅大屏内部使用, 不影响 App 浅色主题)
        C = {
            "bg": "#0b1220", "grid": "#15233c", "ring": "#2c4470",
            "text": "#e8f0ff", "muted": "#8fa5c9",
            "blue": "#3d8bff", "green": "#22c98a", "orange": "#f5a623",
            "purple": "#a06bff", "red": "#ff5c6c", "cyan": "#39d6e0",
        }

        # 标题栏
        cv.create_rectangle(0, 0, W, 44, fill="#0e1a30", outline="")
        cv.create_text(18, 22, anchor="w", text="◤ 全店经营作战大屏",
                       fill=C["text"], font=("Microsoft YaHei UI", 16, "bold"))
        cv.create_text(W - 18, 22, anchor="e",
                       text=f"LIVE  {dp['generated_at']}   ● 数据驱动",
                       fill=C["cyan"], font=("Consolas", 11, "bold"))
        cv.create_line(0, 44, W, 44, fill=C["blue"], width=2)

        # KPI 大数字(顶部一排 4 个)
        kpis = dp["kpis"][:4]
        n = max(len(kpis), 1)
        cw = W / n
        for i, kp in enumerate(kpis):
            cx = cw * i + cw / 2
            color = C.get(kp["tone"], C["blue"])
            val = kp["value"] if kp.get("ok") else "—"
            cv.create_text(cx, 66, anchor="w" if n > 2 else "center",
                           text=kp["title"], fill=C["muted"],
                           font=("Microsoft YaHei UI", 10))
            x0 = cx - cw / 2 + 16
            cv.create_text(x0, 96, anchor="w", text=val, fill=color,
                           font=("Consolas", 21, "bold"))
            cv.create_text(x0, 118, anchor="w", text=kp["sub"], fill=C["muted"],
                           font=("Microsoft YaHei UI", 9))

        # 环形仪表(4 个)
        gy = 216
        gr = 40
        gauges = dp["gauges"]
        gn = max(len(gauges), 1)
        gw = W / gn
        for i, g in enumerate(gauges):
            cx = gw * i + gw / 2
            color = C.get(g["tone"], C["blue"])
            val = g["value"] if g.get("ok") else 0
            self._ck_ring(cv, cx, gy, gr, val, color, C)
            disp = g["display"] if g.get("ok") else "—"
            cv.create_text(cx, gy - 4, text=disp, fill=color,
                           font=("Consolas", 14, "bold"))
            cv.create_text(cx, gy + 16, text=g["label"], fill=C["muted"],
                           font=("Microsoft YaHei UI", 9))

        # 下半: GMV 趋势折线(左 58%) + 类目分布条形(右 42%)
        top = 268
        bottom = H - 12
        cv.create_line(W * 0.57, top, W * 0.57, bottom, fill=C["grid"], width=1)
        self._ck_trend(cv, 18, top, W * 0.56 - 18, bottom, dp.get("trend") or [], C,
                       has=dp.get("has_orders"))
        self._ck_bars(cv, W * 0.58, top, W - 18, bottom, dp.get("dist") or [], C,
                      has=dp.get("has_orders"))

    def _ck_ring(self, cv, cx, cy, r, val, color, C):
        # tkinter 的 extent=-360 会画不出整圆, 用 -359.5 代替; 底环用 -359.5
        cv.create_arc(cx - r, cy - r, cx + r, cy + r, start=90, extent=-359.5,
                      style="arc", outline=C["ring"], width=9)
        if val > 0:
            ext = -max(1, min(val, 100) / 100 * 360)
            if ext <= -359:
                ext = -359.5
            cv.create_arc(cx - r, cy - r, cx + r, cy + r, start=90,
                          extent=ext, style="arc", outline=color, width=9)

    def _ck_trend(self, cv, x0, y0, x1, y1, trend, C, has=True):
        cv.create_text(x0, y0, anchor="nw", text="GMV 趋势（近 12 日）",
                       fill=C["muted"], font=("Microsoft YaHei UI", 10))
        if not has or not trend:
            cv.create_text((x0 + x1) / 2, (y0 + y1) / 2 + 10,
                           text="待导入订单 CSV", fill=C["muted"],
                           font=("Microsoft YaHei UI", 11))
            return
        vals = [v for _, v in trend]
        vmax = max(vals) or 1
        vmin = min(vals)
        span = max(vmax - vmin, vmax * 0.1, 1)
        base = y1 - 6
        usable = base - (y0 + 26)
        pts = []
        step = (x1 - x0 - 30) / max(len(vals) - 1, 1)
        for i, v in enumerate(vals):
            px = x0 + 24 + i * step
            py = base - (v - vmin) / span * usable * 0.85
            pts.append((px, py))
        # 网格线
        for k in range(3):
            yy = y0 + 26 + usable * k / 2
            cv.create_line(x0 + 20, yy, x1, yy, fill=C["grid"], dash=(2, 4))
        # 面积 + 折线
        if len(pts) >= 2:
            cv.create_polygon(pts + [(pts[-1][0], base), (pts[0][0], base)],
                              fill="#132b4a", outline="")
            flat = [c for pt in pts for c in pt]
            cv.create_line(flat, fill=C["blue"], width=2)
        for i, (px, py) in enumerate(pts):
            cv.create_oval(px - 3, py - 3, px + 3, py + 3, fill=C["cyan"], outline="")
            if i % max(1, len(pts) // 5) == 0:
                cv.create_text(px, base + 10, text=trend[i][0], fill=C["muted"],
                               font=("Consolas", 8))
        cv.create_text(x1, y0, anchor="ne", text=f"峰值 ¥{vmax:,.0f}",
                       fill=C["green"], font=("Consolas", 9))

    def _ck_bars(self, cv, x0, y0, x1, y1, dist, C, has=True):
        cv.create_text(x0, y0, anchor="nw", text="类目净利分布",
                       fill=C["muted"], font=("Microsoft YaHei UI", 10))
        if not has or not dist:
            cv.create_text((x0 + x1) / 2, (y0 + y1) / 2 + 10,
                           text="待导入订单 CSV", fill=C["muted"],
                           font=("Microsoft YaHei UI", 11))
            return
        vmax = max(abs(v) for _, v in dist) or 1
        row_h = min(26, (y1 - y0 - 24) / max(len(dist), 1))
        for i, (label, v) in enumerate(dist):
            yy = y0 + 22 + i * row_h
            cv.create_text(x0, yy, anchor="w", text=label[:8], fill=C["muted"],
                           font=("Microsoft YaHei UI", 9))
            bw = abs(v) / vmax * (x1 - x0 - 100)
            color = C["green"] if v >= 0 else C["red"]
            cv.create_rectangle(x0 + 72, yy - 6, x0 + 72 + bw, yy + 6,
                                fill=color, outline="")
            cv.create_text(x1, yy, anchor="e", text=f"¥{v:,.0f}", fill=color,
                           font=("Consolas", 9))

    # ---------- 下方详情渲染 ----------
    def _ck_render_lower(self):
        p = self.ck_payload or {}
        for w in list(self.ck_todos.winfo_children()):
            w.destroy()
        for w in list(self.ck_live.winfo_children()):
            w.destroy()
        for w in list(self.ck_redline.winfo_children()):
            w.destroy()

        # 人工红线
        for title, desc in p.get("redlines") or []:
            ctk.CTkLabel(self.ck_redline, text=f"{title} — {desc}", font=F(9),
                         text_color="#8a5a00", wraplength=380,
                         justify="left", anchor="w").pack(fill="x", padx=8, pady=2)

        # 今日待办
        todos = p.get("todos") or []
        if not todos:
            ctk.CTkLabel(self.ck_todos, text="✅ 暂无待办。导入订单/广告数据后自动生成异常提醒; "
                                            "跑「一键全链路」也会产出待办。",
                         font=F(11), text_color=UI_MUTED, wraplength=520,
                         justify="left").pack(padx=10, pady=16)
        for prio, txt in todos:
            color = UI_RED if prio == "高" else (UI_ORANGE if prio == "中" else UI_MUTED)
            row = ctk.CTkFrame(self.ck_todos, fg_color=UI_BG, corner_radius=6)
            row.pack(fill="x", padx=4, pady=2)
            ctk.CTkLabel(row, text=f"[{prio}]", font=F(10, True), text_color=color,
                         width=34, anchor="w").pack(side="left", padx=(8, 2), pady=5)
            ctk.CTkLabel(row, text=txt, font=F(10), text_color=UI_TEXT,
                         wraplength=560, justify="left", anchor="w").pack(side="left", padx=2, pady=5)

        # 闸门就地处理(聚合自 company + digital_employee)
        gates = p.get("gates") or []
        if gates:
            ctk.CTkLabel(self.ck_todos, text="🔒 待你拍板的闸门（批准后数字人回执, 平台提交仍本人）",
                         font=F(11, True), text_color=UI_ORANGE).pack(anchor="w", padx=6, pady=(8, 2))
            for t in gates:
                tid = t.get("id", "")
                title = t.get("title") or t.get("desc") or tid
                src = t.get("_src", "")
                row = ctk.CTkFrame(self.ck_todos, fg_color=UI_SOFT_WARN, corner_radius=6)
                row.pack(fill="x", padx=4, pady=3)
                ctk.CTkLabel(row, text=f"🔒 {str(title)[:36]}", font=F(10),
                             text_color="#8a5a00", anchor="w", wraplength=380).pack(
                                 fill="x", padx=8, pady=(5, 0))
                bb = ctk.CTkFrame(row, fg_color="transparent")
                bb.pack(fill="x", padx=6, pady=(0, 5))
                self._btn(bb, "✅ 批准", lambda i=tid, s=src: self._ck_gate(i, s, "approve"), "green", 78)
                self._btn(bb, "❌ 驳回", lambda i=tid, s=src: self._ck_gate(i, s, "reject"), "ghost", 78)
                ctk.CTkLabel(bb, text=f"[{src}]", font=F(8),
                             text_color=UI_MUTED).pack(side="left", padx=6)

        # 实时交易流水
        live = p.get("live") or []
        if not live:
            ctk.CTkLabel(self.ck_live, text="暂无交易流水, 导入订单 CSV 后显示。",
                         font=F(10), text_color=UI_MUTED).pack(padx=8, pady=12)
        for o in live:
            row = ctk.CTkFrame(self.ck_live, fg_color=UI_BG, corner_radius=4)
            row.pack(fill="x", padx=2, pady=1)
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x")
            ctk.CTkLabel(top, text=o["time"][-16:], font=F(9), text_color=UI_MUTED,
                         width=112, anchor="w").pack(side="left", padx=6)
            ctk.CTkLabel(top, text=o["name"][:12], font=F(9), text_color=UI_TEXT,
                         width=104, anchor="w").pack(side="left", padx=4)
            ctk.CTkLabel(top, text=f"¥{o['amount']:,}", font=F(9), text_color=UI_BLUE,
                         width=64, anchor="e").pack(side="left", padx=4)
            pc = UI_GREEN if o["profit"] >= 0 else UI_RED
            ctk.CTkLabel(top, text=f"¥{o['profit']:,}", font=F(9, True), text_color=pc,
                         width=60, anchor="e").pack(side="right", padx=6)
            # 回填单号子行: 有快递单号才显示, 否则显示订单号(灰)
            track = o.get("tracking_no") or ""
            if track:
                sub = f"🚚 {track}" + (f" · {o.get('order_sn','')[:16]}" if o.get("order_sn") else "")
                ctk.CTkLabel(row, text=sub, font=F(8), text_color=UI_GREEN,
                             anchor="w").pack(fill="x", padx=6, pady=(0, 3))

    def _ck_gate(self, task_id, src, action):
        """驾驶舱就地拍板: 复用数字人拍板链路, 真执行 + 回执 + 刷新。"""
        word = "批准" if action == "approve" else "驳回"
        try:
            cfg = dh_mod.load_cfg()
            msgs, v, eff = dh_mod.boss_rule(f"{word} {task_id}", pending=[{"id": task_id}],
                                            cfg=cfg, stats=self._dh_real_stats(), use_llm=False)
            self.ck_status.configure(text=f"✅ 已{word}闸门 · {eff['detail'][:40]}")
        except Exception as e:
            self.ck_status.configure(text=f"拍板出错: {e}")
        # 同步刷新待拍板与本页
        try:
            self._dh_render_gates()
        except Exception:
            pass
        self._ck_refresh()

    # ---------- 一键全链路 ----------
    def _ck_run_chain(self):
        self.ck_status.configure(text="⚡ 全链路运行中: 评分→定价→采购回填→快递回填→分析→早报…")
        ctx = self._ck_ctx()

        def worker():
            try:
                res = cockpit_mod.run_chain(ctx)
                self._emit("ck_chain", res)
            except Exception as e:
                self._emit("ck_chain", {"error": str(e)})

        threading.Thread(target=worker, daemon=True).start()

    def _handle_ck_chain(self, res):
        if not res or res.get("error"):
            self.ck_status.configure(text=f"全链路失败: {(res or {}).get('error', '?')}")
            return
        steps = res.get("steps") or []
        lines = [f"⚡ 全链路完成 {res.get('ok_count', 0)}/{res.get('total', 0)} · {res.get('ts', '')}"]
        for s in steps:
            lines.append(f"  {'✅' if s['ok'] else '⚠'} {s['name']}: {s['detail']}")
        msg = "\n".join(lines)
        self.ck_status.configure(text=lines[0])
        self._set_status(msg)
        self._ck_refresh()

    def _ck_export_brief(self):
        """导出全店早报为 Markdown(本地), 不触碰平台。"""
        try:
            import daily_brief
            res = daily_brief.build(self._ck_ctx(), use_llm=False)
            txt = daily_brief.render_report(res)
            out = _paths.DATA / "全店早报.md"
            out.write_text(txt, encoding="utf-8")
            self.ck_status.configure(text=f"✅ 早报已导出: {out.name}")
            messagebox.showinfo("早报已导出", f"已保存到:\n{out}")
        except Exception as e:
            self.ck_status.configure(text=f"导出失败: {e}")

    # ---------- Tab AI 助手 ----------
    def _tab_ai(self):
        f = self.tabs.tab("AI 助手")
        top = self._section(f, "AI 员工 · 自然语言调度",
                            "一句话调用: 定价测算 / 选品报告 / 经营分析 / 库存预警 / 采集预填", "purple")
        self._btn(top, "💰 算保本价", lambda: self._ai_quick("帮我算保本价: 进货8 运费2 想每件赚3块"), "blue", 108)
        self._btn(top, "🌟 选品报告", lambda: self._ai_quick("给我一份选品评分报告"), "purple", 108)
        self._btn(top, "📊 经营分析", lambda: self._ai_quick("分析一下店铺订单数据"), "green", 108)
        self._btn(top, "📦 库存预警", lambda: self._ai_quick("检查库存, 列出预警商品"), "orange", 108)
        self._btn(top, "📝 AI点评", lambda: self._ai_quick("点评这几个商品"), "green", 100)
        self._btn(top, "⚙️ 模型设置", self._ai_settings, "ghost", 104)

        self._ai_log = ctk.CTkTextbox(f, font=F(12), wrap="word")
        self._ai_log.pack(fill="both", expand=True, padx=14, pady=(4, 6))
        self._ai_log.insert("end", ai_assistant.WELCOME)
        self._ai_log.configure(state="disabled")

        row = ctk.CTkFrame(f, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 12))
        self._ai_entry = ctk.CTkEntry(
            row, placeholder_text="输入指令, 如: 进货8运费2想每件赚3块 ／ 直接粘贴1688链接",
            font=F(13), height=40)
        self._ai_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._ai_entry.bind("<Return>", lambda _e: self._ai_send())
        self._ai_send_btn = self._btn(row, "发送 ▶", self._ai_send, "blue", 100)
        self._ai_running = False

        # 定时监控: 第二行(无人值守入口)
        row2 = ctk.CTkFrame(f, fg_color="transparent")
        row2.pack(fill="x", padx=14, pady=(0, 8))
        self._monitor_btn = self._btn(row2, "⏰ 定时监控", self._open_monitor_dialog, "orange", 112)
        self._monitor_status = ctk.CTkLabel(row2, text="未启用", font=F(11), text_color=UI_MUTED)
        self._monitor_status.pack(side="left", padx=8)
        self.monitor = monitor_mod.MonitorThread(self._emit, lambda: self.products)
        self.competitor = competitor_mod.CompetitorThread(self._emit,
                                                          lambda: competitor_mod.load_table())

    def _ai_append(self, who, text):
        self._ai_log.configure(state="normal")
        self._ai_log.insert("end", f"\n{who} {text}\n")
        self._ai_log.see("end")
        self._ai_log.configure(state="disabled")

    def _ai_quick(self, text):
        self._ai_entry.delete(0, "end")
        self._ai_entry.insert(0, text)
        self._ai_send()

    def _ai_send(self):
        text = self._ai_entry.get().strip()
        if not text or self._ai_running:
            return
        self._ai_entry.delete(0, "end")
        self._ai_append("🧑 你:", text)
        self._ai_running = True
        self._ai_send_btn.configure(state="disabled", text="思考中…")

        def worker():
            try:
                intent = ai_assistant.parse(text)
                intent["_text"] = text
                result = ai_assistant.run_action(intent, {
                    "products": self.products,
                    "config": self.config,
                    "orders": self.orders,
                    "ad_rows": getattr(self, "ad_rows", []),
                    "finance_result": getattr(self, "fin_result", None),
                    "competitor_result": getattr(self, "comp_result", None),
                    "cs_chat_rows": getattr(self, "cs_chat_rows", []),
                    "cs_after_rows": getattr(self, "cs_after_rows", []),
                })
            except Exception as e:
                result = {"reply": f"出错了: {e}"}
            self._emit("ai_reply", result)

        threading.Thread(target=worker, daemon=True).start()

    def _ai_settings(self):
        cfg = ai_assistant.load_config()
        d = ctk.CTkToplevel(self)
        d.title("AI 模型设置 (OpenAI 兼容)")
        d.geometry("540x340")
        d.transient(self)
        try:
            d.grab_set()
        except Exception:
            pass
        ctk.CTkLabel(d, text="接入 DeepSeek / 通义 / Kimi 等 OpenAI 兼容接口后, 可自由问答。\n"
                             "不配置则使用本地规则解析, 核心功能(定价/选品/分析/库存)不受影响。",
                     justify="left", font=F(11)).pack(anchor="w", padx=16, pady=(14, 6))
        rows = {}
        for key, label in (("api_base", "API 地址"), ("model", "模型名"), ("api_key", "API Key")):
            fr = ctk.CTkFrame(d, fg_color="transparent")
            fr.pack(fill="x", padx=16, pady=6)
            ctk.CTkLabel(fr, text=label, width=76, anchor="w", font=F(12)).pack(side="left")
            ent = ctk.CTkEntry(fr, font=F(12), width=340)
            ent.insert(0, str(cfg.get(key) or ""))
            ent.pack(side="left", fill="x", expand=True)
            rows[key] = ent

        def _save():
            for k, ent in rows.items():
                cfg[k] = ent.get().strip()
            ai_assistant.save_config(cfg)
            d.destroy()
            self._set_status("AI 模型配置已保存"
                             + ("(已接入)" if cfg.get("api_key") else "(未配置, 使用本地规则)"))

        self._btn(d, "保存", _save, "green", 110)

    def _open_monitor_dialog(self):
        """定时无人值守监控配置: 价格变化/库存预警, 异常才叫人。"""
        cfg = monitor_mod.load_config()
        d = ctk.CTkToplevel(self)
        d.title("定时无人值守监控")
        d.geometry("620x560")
        d.minsize(560, 500)
        d.transient(self)
        try:
            d.grab_set()
        except Exception:
            pass

        ctk.CTkLabel(d, text="后台定期检查货源价格变化与 SKU 库存, 只在异常时通知你。\n"
                             "价格监控会重采 1688 链接(较慢, 需登录态); 库存检查纯本地。",
                     justify="left", font=F(11)).pack(anchor="w", padx=16, pady=(12, 6))

        state_row = ctk.CTkFrame(d, fg_color="#eef3fb", corner_radius=8)
        state_row.pack(fill="x", padx=16, pady=(0, 8))
        state_lab = ctk.CTkLabel(state_row, text="监控状态: 运行中" if self.monitor.running
                                 else "监控状态: 已停止", font=F(12, True),
                                 text_color="#1f9d55" if self.monitor.running else "#999")
        state_lab.pack(side="left", padx=12, pady=8)
        nxt_lab = ctk.CTkLabel(state_row, text=f"下次检查约 {self.monitor.next_check}"
                               if self.monitor.next_check else "", font=F(11), text_color=UI_MUTED)
        nxt_lab.pack(side="left", padx=8)

        fields = {}
        for key, label, width in (("interval_min", "检查周期(分钟)", 110),
                                  ("price_change_pct", "价格变动阈值%", 110),
                                  ("low_stock", "低库存阈值", 110),
                                  ("max_items", "最多重采数", 110)):
            fr = ctk.CTkFrame(d, fg_color="transparent")
            fr.pack(fill="x", padx=16, pady=4)
            ctk.CTkLabel(fr, text=label, width=120, anchor="w", font=F(12)).pack(side="left")
            ent = ctk.CTkEntry(fr, font=F(12), width=width)
            ent.insert(0, str(cfg.get(key, "")))
            ent.pack(side="left")
            fields[key] = ent

        ctk.CTkLabel(d, text="指定监控链接(每行一个, 留空=自动取当前货源)",
                     anchor="w", font=F(11), text_color=UI_MUTED).pack(anchor="w", padx=16, pady=(10, 2))
        urls_tb = ctk.CTkTextbox(d, height=110, font=F(11))
        urls_tb.pack(fill="x", padx=16, pady=(0, 6))
        urls_tb.insert("0.0", "\n".join(cfg.get("urls") or []))

        btn_row = ctk.CTkFrame(d, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=10)

        def _collect_cfg():
            for k, ent in fields.items():
                try:
                    cfg[k] = int(float(ent.get())) if k in ("interval_min", "low_stock", "max_items") \
                        else float(ent.get())
                except Exception:
                    pass
            cfg["urls"] = [u.strip() for u in urls_tb.get("0.0", "end").splitlines() if u.strip()]
            return cfg

        def _start():
            c = _collect_cfg()
            c["enabled"] = True
            monitor_mod.save_config(c)
            if not self.monitor.running:
                self.monitor.start(c)
            state_lab.configure(text="监控状态: 运行中", text_color="#1f9d55")
            self._monitor_status.configure(text="运行中", text_color="#1f9d55")
            self._set_status("定时监控已启动(首次检查在后台立即执行)")
            d.destroy()

        def _stop():
            self.monitor.stop()
            c = _collect_cfg()
            c["enabled"] = False
            monitor_mod.save_config(c)
            state_lab.configure(text="监控状态: 已停止", text_color="#999")
            self._monitor_status.configure(text="未启用", text_color=UI_MUTED)
            self._set_status("定时监控已停止")

        def _once():
            self._set_status("立即执行一次监控检查(后台)...")
            def worker():
                rep = monitor_mod.check_once(self.products, _collect_cfg(), self._emit)
                self._emit("monitor_info", f"检查完成: {rep['time']} 异常 {len(rep['alerts'])} 个")
            threading.Thread(target=worker, daemon=True).start()
            d.destroy()

        self._btn(btn_row, "▶ 启动", _start, "green", 96)
        self._btn(btn_row, "⏹ 停止", _stop, "red", 96)
        self._btn(btn_row, "🔍 立即检查一次", _once, "blue", 130)
        self._btn(btn_row, "关闭", d.destroy, "ghost", 80)

        if cfg.get("enabled") and not self.monitor.running:
            self.monitor.start(cfg)
            self._monitor_status.configure(text="运行中", text_color="#1f9d55")

    # ---------- Tab 广告投产 ----------
    def _tab_ad(self):
        f = self.tabs.tab("广告投产")
        top = self._section(f, "① 导入推广报表", "拼多多后台 → 推广 → 报表导出 CSV", "purple")
        self._btn(top, "导入推广CSV", self._load_ad_csv, "purple", 130)
        self._btn(top, "刷新分析", self._render_ad, "ghost", 100)
        self._btn(top, "问 AI 分析", lambda: self._ai_quick("分析一下广告投产数据"), "blue", 110)
        self.ad_rows = []
        self.ad_csv_path = ""

        self._section_label(f, "② 整体投产概览", "花费 → 成交额 → ROI", "green")
        kpi = ctk.CTkFrame(f, fg_color=UI_CARD, corner_radius=10,
                           border_width=1, border_color=UI_BORDER)
        kpi.pack(fill="x", padx=14, pady=(2, 4))
        self._ad_kpis = {}
        keys = ["花费", "成交额", "ROI", "点击率%", "转化率%", "点击成本", "成交单"]
        for i, k in enumerate(keys):
            kpi.grid_columnconfigure(i, weight=1)
            cell = ctk.CTkFrame(kpi, fg_color=UI_SOFT, corner_radius=8)
            cell.grid(row=0, column=i, padx=6, pady=10, sticky="nsew")
            ctk.CTkLabel(cell, text=k, font=F(11), text_color=UI_MUTED).pack(pady=(9, 0))
            lab = ctk.CTkLabel(cell, text="—", font=F(16, True), text_color=UI_BLUE)
            lab.pack(pady=(1, 9))
            self._ad_kpis[k] = lab

        self._section_label(f, "③ 按计划/商品拆解", "按花费排序, 含诊断建议", "blue")
        self.t_ad = Table(f, ["计划/商品", "花费", "成交额", "ROI", "点击率%", "转化率%", "点击成本", "建议"],
                          widths=[150, 78, 88, 60, 70, 70, 76, 300], height=12)
        self.t_ad.frame.pack(fill="both", expand=True, padx=14, pady=(2, 12))

    def _load_ad_csv(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if not p:
            return
        try:
            self.ad_rows = ad_roi.parse_ad_csv(p)
            self.ad_csv_path = p
            self._render_ad()
            self._set_status(f"推广报表导入 {len(self.ad_rows)} 条"
                             + (" | 未识别到关键列, 请检查 CSV 格式" if not self.ad_rows else ""))
        except Exception as e:
            messagebox.showerror("导入失败", str(e))

    def _render_ad(self):
        if not getattr(self, "ad_rows", None):
            return
        # 点击成本上限来自全局定价参数(可在顶部卡片或设置对话框调整), 超过它意味着点击越多亏越多
        max_cpc = None
        try:
            max_cpc = float(self.config.max_cpc)
        except Exception:
            pass
        o = ad_roi.overall(self.ad_rows, max_cpc)
        for k, v in (("花费", f"¥{o.spend:.2f}"), ("成交额", f"¥{o.gmv:.2f}"),
                     ("ROI", o.roi), ("点击率%", o.ctr), ("转化率%", o.cvr),
                     ("点击成本", f"¥{o.cpc}"), ("成交单", int(o.orders))):
            self._ad_kpis[k].configure(text=str(v))
        self.t_ad.clear()
        for s in ad_roi.aggregate(self.ad_rows, "campaign", max_cpc):
            self.t_ad.add([s.name[:22], f"¥{s.spend:.2f}", f"¥{s.gmv:.2f}",
                           s.roi, s.ctr, s.cvr, f"¥{s.cpc}", s.advice],
                          tag=("alt" if s.roi < 1 else ""))

    # ---------- Tab 财务对账 ----------
    def _tab_finance(self):
        f = self.tabs.tab("财务对账")
        top = self._section(f, "① 导入数据", "订单CSV(店铺分析页导入后自动关联成本) + 推广CSV(广告投产页导入)", "purple")
        self._btn(top, "导入订单CSV", self._load_finance_orders, "purple", 130)
        self._btn(top, "刷新对账", self._render_finance, "ghost", 100)
        self._btn(top, "问 AI 对账", lambda: self._ai_quick("算一下广告费扣掉后的真实利润"), "blue", 120)
        self._fin_dim = ctk.StringVar(value="商品")
        ctk.CTkComboBox(top, values=["商品", "日期", "计划", "整体"],
                        variable=self._fin_dim, width=100,
                        command=lambda _: self._render_finance()).pack(side="left", padx=8)

        self._section_label(f, "② 全成本概览", "净利已扣进货/运费/佣金/手续费/广告费", "green")
        kpi = ctk.CTkFrame(f, fg_color=UI_CARD, corner_radius=10,
                           border_width=1, border_color=UI_BORDER)
        kpi.pack(fill="x", padx=14, pady=(2, 4))
        self._fin_kpis = {}
        keys = ["成交额", "广告费", "广告前净利", "广告后净利", "真实净利率"]
        for i, k in enumerate(keys):
            kpi.grid_columnconfigure(i, weight=1)
            cell = ctk.CTkFrame(kpi, fg_color=UI_SOFT, corner_radius=8)
            cell.grid(row=0, column=i, padx=6, pady=10, sticky="nsew")
            ctk.CTkLabel(cell, text=k, font=F(11), text_color=UI_MUTED).pack(pady=(9, 0))
            lab = ctk.CTkLabel(cell, text="—", font=F(16, True), text_color=UI_BLUE)
            lab.pack(pady=(1, 9))
            self._fin_kpis[k] = lab

        self._section_label(f, "③ 逐项拆解", "广告前净利 → 扣广告费 → 广告后真实净利", "blue")
        self.t_fin = Table(f, ["商品/计划", "订单", "成交额", "广告费", "广告前净利", "广告后净利", "真实净利率", "诊断"],
                           widths=[130, 50, 82, 78, 92, 92, 80, 280], height=12)
        self.t_fin.frame.pack(fill="both", expand=True, padx=14, pady=(2, 12))
        self.fin_result = None

    def _load_finance_orders(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if not p:
            return
        try:
            self.orders = orders_mod.parse_orders(p)
            cost_map = (orders_mod.load_cost_map(self.cost_map_path)
                        if getattr(self, "cost_map_path", "") else None)
            self.orders = orders_mod.enrich_orders(self.orders, self.products, self.config, cost_map)
            self._render_finance()
            self._set_status(f"订单导入 {len(self.orders)} 条(已关联成本) | 点「刷新对账」合并广告数据")
        except Exception as e:
            messagebox.showerror("导入失败", str(e))

    def _render_finance(self):
        orders = getattr(self, "orders", None) or []
        ads = getattr(self, "ad_rows", None) or []
        if not orders and not ads:
            return
        dim = {"商品": "goods", "日期": "date", "计划": "campaign", "整体": "all"}.get(
            self._fin_dim.get() if getattr(self, "_fin_dim", None) else "商品", "goods")
        try:
            target = float(self.config.target_net_margin)
        except Exception:
            target = 0.0
        res = finance_mod.reconcile(orders, ads, dim, target)
        self.fin_result = res
        ov = res["overall"]
        for k, v in (("成交额", f"¥{ov.revenue:.2f}"), ("广告费", f"¥{ov.ad_spend:.2f}"),
                     ("广告前净利", f"¥{ov.net_before:.2f}"),
                     ("广告后净利", f"¥{ov.net_after:.2f}"),
                     ("真实净利率", f"{ov.margin_after}%")):
            self._fin_kpis[k].configure(text=str(v))
        self.t_fin.clear()
        for r in res["rows"]:
            self.t_fin.add([r.name[:20], str(r.orders), f"¥{r.revenue:.2f}",
                            f"¥{r.ad_spend:.2f}", f"¥{r.net_before:.2f}",
                            f"¥{r.net_after:.2f}", f"{r.margin_after}%", r.advice],
                           tag=("alt" if r.net_after < 0 else ""))

    # ---------- Tab 竞品监控 ----------
    def _tab_competitor(self):
        f = self.tabs.tab("竞品监控")
        top = self._section(f, "① 竞品台账",
                            "登记我方售价与竞品售价; 系统算价差并结合保本线判断能否跟价", "purple")
        self._btn(top, "＋ 添加商品/竞品", self._open_competitor_add, "purple", 150)
        self._btn(top, "EDIT 编辑选中", self._open_competitor_edit, "ghost", 120)
        self._btn(top, "删除选中", self._delete_competitor, "red", 100)
        self._btn(top, "刷新分析", self._render_competitor, "ghost", 100)
        self._btn(top, "🔄 抓价", self._fetch_competitor_prices, "ghost", 90)
        self._btn(top, "问 AI 比价", lambda: self._ai_quick("分析一下竞品价格"), "blue", 110)
        self._comp_status = ctk.CTkLabel(top, text="定时复查: 未启用", font=F(11), text_color=UI_MUTED)
        self._comp_status.pack(side="left", padx=8)
        self._btn(top, "⏰ 定时复查", self._toggle_competitor_monitor, "orange", 110)

        self._section_label(f, "② 比价与跟价建议", "竞品最低价 vs 我方售价; 保本线内才建议跟价", "green")
        self.t_comp = Table(f, ["我方商品", "我方价", "竞品最低", "价差%", "竞争力", "跟价", "建议"],
                            widths=[130, 66, 74, 60, 82, 96, 320], height=12)
        self.t_comp.frame.pack(fill="both", expand=True, padx=14, pady=(2, 12))
        self.comp_watches = competitor_mod.load_table()

    def _render_competitor(self):
        self.comp_watches = competitor_mod.load_table()
        try:
            target = float(self.config.target_net_margin)
        except Exception:
            target = 0.0
        res = competitor_mod.analyze_all(self.comp_watches, target)
        rows = res["rows"]
        self.comp_result = res
        self.t_comp.clear()
        for r in rows:
            tag = "alt" if r["level"] in ("严重劣势", "价格偏高") else ""
            self.t_comp.add([
                r["my_name"][:20], f"¥{r['my_price']}",
                f"¥{r['lowest']}" if r.get("lowest") else "—",
                f"{r.get('gap_pct', 0)}%",
                r["level"], r["follow"], r["advice"],
            ], tag=tag)

    def _selected_watch(self):
        sel = getattr(self.t_comp, "selection", None)
        idx = sel() if callable(sel) else None
        if not idx:
            messagebox.showinfo("提示", "请先在表格里选中一个商品")
            return None, None
        try:
            row = self.t_comp._rows[idx[0]]
        except Exception:
            row = None
        if not row:
            return None, None
        key = str(row[0])
        for w in self.comp_watches:
            if w.key == key or w.my_name[:20] == key:
                return w, self.comp_watches
        return None, None

    def _open_competitor_add(self):
        self._competitor_dialog(None)

    def _open_competitor_edit(self):
        w, _ = self._selected_watch()
        if w:
            self._competitor_dialog(w)

    def _competitor_dialog(self, watch):
        d = ctk.CTkToplevel(self)
        d.title("竞品台账" if watch else "添加竞品")
        d.geometry("620x560")
        d.transient(self)
        rows = {}

        def mk(label, val, w=180):
            ctk.CTkLabel(d, text=label, font=F(11), text_color=UI_MUTED).pack(anchor="w", padx=16, pady=(8, 0))
            e = ctk.CTkEntry(d, width=w, font=F(12))
            e.insert(0, str(val or ""))
            e.pack(anchor="w", padx=16)
            rows[label] = e
            return e

        mk("我方商品ID", watch.key if watch else "")
        mk("我方商品名", watch.my_name if watch else "")
        mk("我方售价¥", watch.my_price if watch else "")
        mk("进货价¥", watch.cost_price if watch else "")
        mk("进货运费¥", watch.inbound if watch else "")
        mk("发货运费¥", watch.outbound if watch else "")
        ctk.CTkLabel(d, text="竞品(每行一个: 名称,售价,链接(可选),备注(可选))",
                     font=F(12, True), text_color="#2f80ed").pack(anchor="w", padx=16, pady=(14, 0))
        comp_txt = ctk.CTkTextbox(d, height=150, font=F(11))
        comp_txt.pack(fill="both", expand=True, padx=16, pady=6)
        if watch:
            for c in watch.competitors or []:
                comp_txt.insert("end", f"{c.get('name','')},{c.get('price','')},"
                                       f"{c.get('url','')},{c.get('note','')}\n")
        else:
            comp_txt.insert("end", "对手A,32.9,,示例\n")

        def save():
            try:
                key = rows["我方商品ID"].get().strip()
                name = rows["我方商品名"].get().strip() or key
                if not key:
                    messagebox.showwarning("提示", "请填我方商品ID")
                    return
                comps = []
                for line in comp_txt.get("1.0", "end").strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if not parts[0]:
                        continue
                    try:
                        price = float(parts[1]) if len(parts) > 1 else 0.0
                    except ValueError:
                        price = 0.0
                    comps.append({"name": parts[0], "price": price,
                                  "url": parts[2] if len(parts) > 2 else "",
                                  "note": parts[3] if len(parts) > 3 else "",
                                  "time": competitor_mod._now()})
                w = competitor_mod.Watch(
                    key=key, my_name=name,
                    my_price=float(rows["我方售价¥"].get() or 0),
                    cost_price=float(rows["进货价¥"].get() or 0),
                    inbound=float(rows["进货运费¥"].get() or 0),
                    outbound=float(rows["发货运费¥"].get() or 0),
                    competitors=comps, updated=competitor_mod._now())
                watches = competitor_mod.load_table()
                if watch:
                    watches = [w if x.key == watch.key else x for x in watches]
                else:
                    watches = [x for x in watches if x.key != key]
                    watches.append(w)
                competitor_mod.save_table(watches)
                self._render_competitor()
                self._set_status(f"竞品台账已保存: {name} ({len(comps)} 个竞品)")
                d.destroy()
            except ValueError:
                messagebox.showerror("格式错误", "价格请填数字")
            except Exception as e:
                messagebox.showerror("保存失败", str(e))

        self._btn(d, "保存", save, "green", 100)
        self._btn(d, "取消", d.destroy, "ghost", 80)

    def _delete_competitor(self):
        w, watches = self._selected_watch()
        if not w:
            return
        if not messagebox.askyesno("确认删除", f"删除竞品监控项「{w.my_name}」?"):
            return
        competitor_mod.save_table([x for x in watches if x.key != w.key])
        self._render_competitor()
        self._set_status("已删除")

    def _fetch_competitor_prices(self):
        def worker():
            self._emit("competitor_info", "正在尝试抓取竞品价格(公开页面, 可能失败)...")
            try:
                r = competitor_mod.refresh_prices()
                self._emit("competitor_info",
                           f"抓价完成: 成功 {r['updated']} / 失败 {r['failed']} / 无链接 {r['skipped']}"
                           " (失败的竞品请手动录入售价)")
                self._emit("competitor_refresh", None)
            except Exception as e:
                self._emit("competitor_info", f"抓价出错: {e}")
        threading.Thread(target=worker, daemon=True).start()

    def _toggle_competitor_monitor(self):
        if self.competitor.running:
            self.competitor.stop()
            self._comp_status.configure(text="定时复查: 未启用", text_color=UI_MUTED)
            self._set_status("竞品定时复查已停止")
        else:
            if not competitor_mod.load_table():
                messagebox.showinfo("提示", "请先在台账添加至少一个竞品商品")
                return
            cfg = competitor_mod.DEFAULT_CFG.copy()
            cfg["enabled"] = True
            self.competitor.start(cfg)
            self._comp_status.configure(text="定时复查: 运行中", text_color="#1f9d55")
            self._set_status("竞品定时复查已启动(每120分钟, 异常才提醒)")

    # ===== Tab 客服助手 (折中方案: 只读建议 + 合规护栏, 绝不自动发送) =====
    def _tab_cs(self):
        f = self.tabs.tab("客服助手")
        self._hint(f, "🛡 合规声明: 本页所有功能只生成『建议』或『统计』,"
                      "不登录店铺、不自动回复、不点同意/拒绝任何售后单。"
                      "买家信息在送模型前已脱敏, 请人工确认后复制使用。", "danger")

        # 用子 Tabview 承载 4 个面板
        tv = ctk.CTkTabview(f, corner_radius=12, fg_color=UI_CARD,
                            segmented_button_fg_color="#eef3fb",
                            segmented_button_selected_color=UI_BLUE,
                            segmented_button_selected_hover_color=UI_BLUE_D)
        tv.pack(fill="both", expand=True, padx=14, pady=(6, 14))
        self.cs_tv = tv
        t_script = tv.add("① 话术台")
        t_qa = tv.add("② 客服质检")
        t_after = tv.add("③ 售后建议")
        t_sla = tv.add("④ 响应时效")

        self._cs_build_script(t_script)
        self._cs_build_qa(t_qa)
        self._cs_build_after(t_after)
        self._cs_build_sla(t_sla)

    def _cs_build_script(self, parent):
        top = self._section(parent, "话术台 · 生成建议回复",
                            "买家问题 → 脱敏 → [可选AI] → 合规护栏 → 人工复制", "purple")
        self._btn(top, "📚 话术管理", self._cs_manage_faq, "ghost", 120)
        self._btn(top, "🧹 清空", self._cs_clear_script, "ghost", 90)
        self._btn(top, "问 AI 助手", lambda: self._ai_quick("帮我写客服话术"), "blue", 110)

        ctk.CTkLabel(parent, text="买家问题(可含手机号/地址, 会自动脱敏):",
                     font=F(12, True), text_color=UI_TEXT).pack(anchor="w", padx=16, pady=(8, 2))
        self.cs_q_text = ctk.CTkTextbox(parent, height=90, font=F(12), wrap="word")
        self.cs_q_text.pack(fill="x", padx=16, pady=(0, 6))

        ctk.CTkLabel(parent, text="商品公开信息(可选, 如规格/活动, 请勿填买家隐私):",
                     font=F(11), text_color=UI_MUTED).pack(anchor="w", padx=16, pady=(2, 2))
        self.cs_info_text = ctk.CTkTextbox(parent, height=46, font=F(11), wrap="word")
        self.cs_info_text.pack(fill="x", padx=16, pady=(0, 6))

        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 4))
        self._btn(row, "✨ 生成建议回复", self._cs_generate, "purple", 150)
        self._btn(row, "📋 复制话术", self._cs_copy_reply, "green", 120)

        self.cs_reply_status = ctk.CTkLabel(parent, text="", font=F(11),
                                            text_color=UI_MUTED, wraplength=1150, justify="left", anchor="w")
        self.cs_reply_status.pack(fill="x", padx=16, pady=(2, 2))
        self.cs_reply_text = ctk.CTkTextbox(parent, font=F(12), wrap="word")
        self.cs_reply_text.pack(fill="both", expand=True, padx=16, pady=(0, 12))

    def _cs_build_qa(self, parent):
        top = self._section(parent, "客服质检 · 聊天记录分析",
                            "导入 CSV → 脱敏 → 高频问题/情绪/过度承诺", "orange")
        self._btn(top, "📂 导入聊天 CSV", self._cs_import_chat, "blue", 150)
        self._btn(top, "🔍 开始质检", self._cs_run_qa, "orange", 120)
        self._btn(top, "问 AI 分析", lambda: self._ai_quick("客服质检"), "ghost", 110)
        self.cs_qa_file = ctk.CTkLabel(top, text="未导入", font=F(11), text_color=UI_MUTED)
        self.cs_qa_file.pack(side="left", padx=8)
        self.cs_qa_text = ctk.CTkTextbox(parent, font=F(12), wrap="word")
        self.cs_qa_text.pack(fill="both", expand=True, padx=16, pady=(10, 12))

    def _cs_build_after(self, parent):
        top = self._section(parent, "售后建议 · 处理决策参考",
                            "导入退款 CSV → 规则判定 → 同意/协商/拒绝/提交平台(只出建议)", "green")
        self._btn(top, "📂 导入售后 CSV", self._cs_import_after, "blue", 150)
        self._btn(top, "🛠 生成建议", self._cs_run_after, "green", 120)
        self._btn(top, "问 AI 分析", lambda: self._ai_quick("售后建议"), "ghost", 110)
        self.cs_after_file = ctk.CTkLabel(top, text="未导入", font=F(11), text_color=UI_MUTED)
        self.cs_after_file.pack(side="left", padx=8)
        self.cs_after_text = ctk.CTkTextbox(parent, font=F(12), wrap="word")
        self.cs_after_text.pack(fill="both", expand=True, padx=16, pady=(10, 12))

    def _cs_build_sla(self, parent):
        top = self._section(parent, "响应时效 · 纯统计看板",
                            "首响时长/达标率/未回复/咨询高峰(复用已导入的聊天CSV)", "blue")
        self._btn(top, "📂 导入聊天 CSV", self._cs_import_chat, "blue", 150)
        self._btn(top, "⏱ 生成看板", self._cs_run_sla, "blue", 120)
        self._btn(top, "问 AI 分析", lambda: self._ai_quick("客服时效"), "ghost", 110)
        self.cs_sla_target = ctk.CTkEntry(top, width=70, font=F(11))
        self.cs_sla_target.insert(0, "5")
        self.cs_sla_target.pack(side="left", padx=4)
        ctk.CTkLabel(top, text="首响目标(分钟)", font=F(11), text_color=UI_MUTED).pack(side="left")
        self.cs_sla_text = ctk.CTkTextbox(parent, font=F(12), wrap="word")
        self.cs_sla_text.pack(fill="both", expand=True, padx=16, pady=(10, 12))

    # ---- 话术台 actions ----
    def _cs_clear_script(self):
        try:
            self.cs_q_text.delete("1.0", "end")
            self.cs_info_text.delete("1.0", "end")
            self.cs_reply_text.delete("1.0", "end")
            self.cs_reply_status.configure(text="")
        except Exception:
            pass

    def _cs_generate(self):
        q = self.cs_q_text.get("1.0", "end").strip()
        info = self.cs_info_text.get("1.0", "end").strip()
        if not q:
            messagebox.showinfo("提示", "请先输入买家问题")
            return
        self.cs_reply_status.configure(text="生成中…")
        self.cs_reply_text.delete("1.0", "end")

        def worker():
            try:
                res = cs_scripts_mod.generate(q, info, use_llm=True)
                self._emit("cs_script_result", res)
            except Exception as e:
                self._emit("cs_script_result", {"reply": "", "summary": f"生成出错: {e}"})

        threading.Thread(target=worker, daemon=True).start()

    def _cs_copy_reply(self):
        text = self.cs_reply_text.get("1.0", "end").strip()
        if not text:
            messagebox.showinfo("提示", "还没有可复制的话术")
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self._set_status("✅ 建议话术已复制, 请人工确认后再发送到拼多多后台")

    def _cs_manage_faq(self):
        """增删本地标准话术(data/cs_faq.json, 不入库)。"""
        d = ctk.CTkToplevel(self)
        d.title("本地话术库管理 (仅本机保存)")
        d.geometry("720x560")
        d.transient(self)
        try:
            d.grab_set()
        except Exception:
            pass
        ctk.CTkLabel(d, text="每行一个话术: 触发词|回复话术。系统按触发词匹配, 未接入模型时离线可用。",
                     font=F(11), text_color=UI_MUTED).pack(anchor="w", padx=16, pady=(12, 6))
        items = cs_scripts_mod.load_faq()
        lines = [f"{'|'.join(it.get('keys', []))}|{it.get('answer','')}" for it in items]
        tb = ctk.CTkTextbox(d, font=F(11), wrap="word")
        tb.pack(fill="both", expand=True, padx=16, pady=6)
        tb.insert("1.0", "\n".join(lines) if lines
                  else "什么时候发货|亲, 一般48小时内发出, 请留意物流更新~\n"
                       "怎么退款|亲, 请在订单页提交售后申请, 我们会尽快处理~")

        def save():
            parsed = []
            for line in tb.get("1.0", "end").strip().splitlines():
                if "|" not in line:
                    continue
                parts = line.split("|")
                keys = [k.strip() for k in parts[:-1] if k.strip()]
                ans = parts[-1].strip()
                if keys and ans:
                    parsed.append({"keys": keys, "answer": ans})
            if cs_scripts_mod.save_faq(parsed):
                self._set_status(f"✅ 已保存 {len(parsed)} 条本地话术")
                d.destroy()
            else:
                messagebox.showerror("保存失败", "无法写入 data/cs_faq.json")

        self._btn(d, "保存话术", save, "green", 110)
        self._btn(d, "取消", d.destroy, "ghost", 80)

    # ---- 通用 CSV 导入 ----
    def _cs_import_chat(self):
        p = filedialog.askopenfilename(title="选择客服聊天记录 CSV",
                                        filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not p:
            return
        try:
            rows, st = cs_qa_mod.parse_chat_csv(p)
            self.cs_chat_rows = rows
            self.cs_chat_path = p
            tip = (f"已导入 {Path(p).name} · {st['total']} 条 "
                   f"(脱敏 {st['privacy_masked']} 条)")
            self.cs_qa_file.configure(text=tip)
            self._set_status("✅ " + tip)
        except Exception as e:
            messagebox.showerror("导入失败", f"读取 CSV 出错: {e}\n请确认是 UTF-8 编码的客服聊天记录。")

    def _cs_import_after(self):
        p = filedialog.askopenfilename(title="选择售后/退款 CSV",
                                        filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not p:
            return
        try:
            rows = cs_aftersales_mod.parse_aftersales_csv(p)
            self.cs_after_rows = rows
            self.cs_after_path = p
            tip = f"已导入 {Path(p).name} · {len(rows)} 单"
            self.cs_after_file.configure(text=tip)
            self._set_status("✅ " + tip)
        except Exception as e:
            messagebox.showerror("导入失败", f"读取 CSV 出错: {e}")

    # ---- 质检 / 售后 / 时效 actions ----
    def _cs_run_qa(self):
        if not self.cs_chat_rows:
            messagebox.showinfo("提示", "请先导入客服聊天 CSV")
            return
        self.cs_qa_text.delete("1.0", "end")
        self.cs_qa_text.insert("1.0", "质检中…")
        def worker():
            try:
                res = cs_qa_mod.analyze(self.cs_chat_rows)
                self._emit("cs_qa_result", cs_qa_mod.render_report(res))
            except Exception as e:
                self._emit("cs_qa_result", f"质检出错: {e}")
        threading.Thread(target=worker, daemon=True).start()

    def _cs_run_after(self):
        if not self.cs_after_rows:
            messagebox.showinfo("提示", "请先导入售后 CSV")
            return
        try:
            res = cs_aftersales_mod.analyze_all(self.cs_after_rows)
            self.cs_after_text.delete("1.0", "end")
            self.cs_after_text.insert("1.0", cs_aftersales_mod.render_report(res))
            self._set_status("✅ 售后建议已生成(仅供决策参考, 不会自动执行)")
        except Exception as e:
            messagebox.showerror("生成失败", str(e))

    def _cs_run_sla(self):
        if not self.cs_chat_rows:
            messagebox.showinfo("提示", "请先导入客服聊天 CSV")
            return
        try:
            target = float(self.cs_sla_target.get().strip() or 5)
        except ValueError:
            target = 5.0
        try:
            res = cs_sla_mod.analyze(self.cs_chat_rows, first_reply_target_min=target)
            self.cs_sla_text.delete("1.0", "end")
            self.cs_sla_text.insert("1.0", cs_sla_mod.render_report(res))
            self._set_status("✅ 响应时效看板已生成(纯统计)")
        except Exception as e:
            messagebox.showerror("生成失败", str(e))

    # ===== Tab 全店早报 (编排层: 跨模块聚合, 纯只读) =====
    # ===== Tab 数字员工 (全链路编排 + 人工审批闸门) =====
    def _tab_digital_employee(self):
        f = self.tabs.tab("数字员工")
        # 可滚动容器: 日志/待办/说明较长, 避免顶出视口(Temu 页曾踩此坑)
        body = ctk.CTkScrollableFrame(f, fg_color="transparent")
        body.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._hint(body, "🤖 数字员工把「采集→评分→合规→建品→采购计划→物流→开票→对账→日报」串成一条自动流水线,"
                         "上一步结果自动喂给下一步, 消灭手动搬 CSV。涉及上架提交/采购打款/开票申报的节点只生成待办,"
                         "由你本人在浏览器确认——数字员工绝不代提交、代付款、代申报。", "info")
        top = self._section(body, "流水线控制台", "全程本地读写 · 默认 dry-run · 全程留痕", "purple")
        self._btn(top, "▶ 运行全流程", self._run_digital_employee, "purple", 130)
        self._btn(top, "🔄 刷新待办", self._refresh_de_tasks, "blue", 110)
        self._btn(top, "📄 查看留痕", self._open_de_log, "ghost", 110)
        self._btn(top, "问 AI 助手", lambda: self._ai_quick("数字员工能帮我做哪些重复工作"), "ghost", 110)
        self.de_summary = ctk.CTkLabel(top, text="尚未运行; 点「运行全流程」开始", font=F(11), text_color=UI_MUTED)
        self.de_summary.pack(side="left", padx=10)

        # 流水线运行日志
        self._section_label(body, "运行日志", "每步耗时/产出/跳过原因一目了然", "green")
        self.de_log_text = ctk.CTkTextbox(body, font=F(11), wrap="word", height=200)
        self.de_log_text.pack(fill="both", padx=16, pady=(2, 8))
        self.de_log_text.insert("1.0", "点「运行全流程」后, 这里逐步显示执行过程…")

        # 待办闸门
        sec = self._section(body, "人工审批闸门", "机器备好料 · 你确认后才算完成(平台操作仍由你本人执行)", "orange")
        self._btn(sec, "✅ 确认选中待办", self._approve_de_task, "green", 130)
        de_cols = ["任务ID", "类型", "标题", "数量", "状态", "说明"]
        self.t_de_tasks = Table(body, de_cols, widths=[90, 70, 150, 60, 70, 420], height=6)
        self.t_de_tasks.frame.pack(fill="both", padx=16, pady=(2, 14))
        self._refresh_de_tasks()

    def _run_digital_employee(self):
        self.de_log_text.delete("1.0", "end")
        self.de_summary.configure(text="运行中…")
        def emit(level, text):
            self._emit("de_log", f"[{str(level).upper():5s}] {text}")
        def worker():
            try:
                ctx = {
                    "products": getattr(self, "products", []),
                    "orders": getattr(self, "orders", []),
                    "config": getattr(self, "config", None),
                    "cost_map": getattr(self, "cost_map", {}),
                    "ad_rows": getattr(self, "ad_rows", []),
                }
                res = de_mod.run_pipeline(ctx, progress=emit)
                self._emit("de_done", res["summary"])
            except Exception as e:
                self._emit("de_log", f"[ERROR] 运行失败: {e}")
                self._emit("de_done", f"运行失败: {e}")
        threading.Thread(target=worker, daemon=True).start()

    def _refresh_de_tasks(self):
        try:
            tasks = de_mod.pending_tasks()
        except Exception:
            tasks = []
        if hasattr(self, "t_de_tasks"):
            self.t_de_tasks.clear()
            for t in tasks:
                self.t_de_tasks.add([
                    t.get("id", ""), t.get("kind", ""), t.get("title", ""),
                    str(t.get("count", 0)), t.get("status", ""), t.get("detail", "")[:120],
                ])
        if hasattr(self, "de_summary"):
            self.de_summary.configure(text=f"待办闸门 {len(tasks)} 项; 运行后自动生成")

    def _approve_de_task(self):
        sel = self.t_de_tasks.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在待办表格选中一行, 再点确认。")
            return
        vals = self.t_de_tasks.tree.item(sel[0], "values")
        task_id = vals[0]
        if not messagebox.askyesno("确认人工闸门",
                                   f"确认任务 [{task_id}] 已由你本人在浏览器完成?\n\n"
                                   "注意: 这只是标记『已处理』, 数字员工不会替你提交/付款/申报。"
                                   "务必先在对应平台真正完成操作。"):
            return
        ok = de_mod.approve_task(task_id, note="GUI确认")
        self._emit("info", f"待办 {task_id} 已标记为完成" if ok else f"未找到待办 {task_id}")
        self._refresh_de_tasks()

    def _open_de_log(self):
        import os as _os
        p = de_mod.LOG_PATH
        if not p.exists():
            messagebox.showinfo("提示", "还没有留痕记录; 先运行一次全流程。")
            return
        try:
            _os.startfile(str(p))
        except Exception:
            messagebox.showinfo("留痕文件", str(p))

    # ===== Tab 一人公司 (组织编排: 高管派活 + 反馈闭环 + 多轮迭代) =====
    def _tab_virtual_company(self):
        f = self.tabs.tab("一人公司")
        body = ctk.CTkScrollableFrame(f, fg_color="transparent")
        body.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._hint(body, "🏢 一人公司 = 数字员工的组织化升级: CEO 拆目标 → 高管派活 → 岗位执行 → "
                         "经营结果(净利/客服/竞品/广告)回流驱动调价跟价 → 多轮迭代。老板只做三件事: 设目标、过闸门、看早报。"
                         "默认每轮停下等你批准; 上架/采购/开票仍只生成待办, 绝不代提交。", "info")

        # 控制台
        top = self._section(body, "公司控制台", "设目标 → 运行一轮 → 审批 → 下一轮", "purple")
        self.vc_goal_entry = ctk.CTkEntry(top, font=F(12), width=220,
                                          placeholder_text="如: 把净利提到15%")
        self.vc_goal_entry.pack(side="left", padx=5, pady=7)
        self._btn(top, "🎯 设定目标", self._set_vc_goal, "blue", 100)
        self._btn(top, "▶ 运行一轮", self._run_vc, "purple", 100)
        self._btn(top, "✅ 批准下一轮", self._approve_vc_round, "green", 110)
        self._btn(top, "🔄 刷新状态", self._refresh_vc, "blue", 100)
        self._btn(top, "📄 查看留痕", self._open_vc_log, "ghost", 100)
        self.vc_summary = ctk.CTkLabel(top, text="尚未运行", font=F(11), text_color=UI_MUTED)
        self.vc_summary.pack(side="left", padx=10)

        # 组织架构
        self._section_label(body, "组织架构", "5 高管 + 9 岗位 · CEO 派活给高管, 高管调度岗位", "blue")
        org_txt = ("CEO 首席执行官\n"
                   "├─ COO 运营总监  → 选品 / 内容 / 上架 / 采购 / 物流\n"
                   "├─ CFO 首席财务官 → 订单 / 财务对账 / 开票\n"
                   "├─ CMO 首席营销官 → 广告 / 竞品 / 出价\n"
                   "├─ CCO 客户合规官 → 客服质检 / 风控\n"
                   "└─ 数据专员      → 全店早报 / 异动汇总")
        self.vc_org = ctk.CTkTextbox(body, font=F(11), height=150, wrap="word")
        self.vc_org.pack(fill="both", padx=16, pady=(2, 8))
        self.vc_org.insert("1.0", org_txt)
        self.vc_org.configure(state="disabled")

        # 运行日志
        self._section_label(body, "运行日志", "岗位执行 / 反馈信号 / 高管决策逐步显示", "green")
        self.vc_log = ctk.CTkTextbox(body, font=F(11), wrap="word", height=200)
        self.vc_log.pack(fill="both", padx=16, pady=(2, 8))
        self.vc_log.insert("1.0", "点「运行一轮」后, 这里逐步显示执行过程…")

        # 反馈与决策
        self._section_label(body, "高管决策", "经营结果回流 → 规则/LLM 产出决策 → 落到本地策略(不碰平台)", "orange")
        vc_dec_cols = ["轮次", "来源", "角色", "决策动作", "信号", "理由"]
        self.t_vc_dec = Table(body, vc_dec_cols, widths=[50, 60, 60, 140, 110, 420], height=6)
        self.t_vc_dec.frame.pack(fill="both", padx=16, pady=(2, 8))

        # 待办闸门
        sec = self._section(body, "人工审批闸门", "机器备好料 · 你确认后才算完成(平台操作仍由你本人执行)", "orange")
        self._btn(sec, "✅ 确认选中待办", self._approve_vc_task, "green", 130)
        vc_task_cols = ["任务ID", "类型", "标题", "数量", "状态", "说明"]
        self.t_vc_tasks = Table(body, vc_task_cols, widths=[90, 70, 150, 60, 70, 420], height=5)
        self.t_vc_tasks.frame.pack(fill="both", padx=16, pady=(2, 14))

        self._refresh_vc()

    def _set_vc_goal(self):
        txt = (self.vc_goal_entry.get() or "").strip()
        if not txt:
            messagebox.showinfo("提示", "请先输入目标, 例如: 把净利提到15%")
            return
        try:
            g = company_mod.set_goal(txt)
            self._emit("info", f"目标已设定: {g.title} (类型={g.kind})")
            self._refresh_vc()
        except Exception as e:
            messagebox.showerror("错误", f"设定目标失败: {e}")

    def _approve_vc_round(self):
        try:
            company_mod.approve_round()
            self._emit("info", "已批准进入下一轮, 点「运行一轮」继续")
            self._refresh_vc()
        except Exception as e:
            messagebox.showerror("错误", f"批准失败: {e}")

    def _run_vc(self):
        if not company_mod.current_goal():
            messagebox.showinfo("提示", "请先在上方设定目标。")
            return
        self.vc_log.delete("1.0", "end")
        self.vc_summary.configure(text="运行中…")
        def emit(level, text):
            self._emit("vc_log", f"[{str(level).upper():5s}] {text}")
        def worker():
            try:
                ctx = {
                    "products": getattr(self, "products", []),
                    "orders": getattr(self, "orders", []),
                    "config": getattr(self, "config", None),
                    "cost_map": getattr(self, "cost_map", {}),
                    "ad_rows": getattr(self, "ad_rows", []),
                    "finance_result": getattr(self, "fin_result", None),
                    "competitor_result": getattr(self, "comp_result", None),
                    "cs_chat_rows": getattr(self, "cs_chat_rows", []),
                }
                res = company_mod.run_cycle(ctx, progress=emit)
                self._emit("vc_done", res)
            except Exception as e:
                self._emit("vc_log", f"[ERROR] 运行失败: {e}")
                self._emit("vc_done", None)
        threading.Thread(target=worker, daemon=True).start()

    def _refresh_vc(self):
        try:
            st = company_mod.load_state()
        except Exception:
            st = {}
        try:
            g = company_mod.current_goal()
            goal_txt = g.title if g else "未设定"
            rnd = st.get("round", 0)
            wait = " · 等待批准进下一轮" if st.get("awaiting_approval") else ""
            if hasattr(self, "vc_summary"):
                self.vc_summary.configure(text=f"目标: {goal_txt} | 第 {rnd} 轮{wait}")
        except Exception:
            pass
        try:
            tasks = company_mod.pending_tasks()
        except Exception:
            tasks = []
        if hasattr(self, "t_vc_tasks"):
            self.t_vc_tasks.clear()
            for t in tasks:
                self.t_vc_tasks.add([
                    t.get("id", ""), t.get("kind", ""), t.get("title", ""),
                    str(t.get("count", 0)), t.get("status", ""), (t.get("detail", ""))[:120],
                ])
        self._vc_render_decisions((st.get("decisions") or [])[-8:])

    def _vc_render_decisions(self, decisions):
        if not hasattr(self, "t_vc_dec"):
            return
        self.t_vc_dec.clear()
        for d in decisions or []:
            self.t_vc_dec.add([
                str(d.get("round", "")), d.get("source", ""), d.get("by", ""),
                d.get("action", ""), d.get("signal", ""), (d.get("reason", "") or "")[:120],
            ])

    def _approve_vc_task(self):
        sel = self.t_vc_tasks.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在待办表格选中一行, 再点确认。")
            return
        task_id = self.t_vc_tasks.tree.item(sel[0], "values")[0]
        if not messagebox.askyesno("确认人工闸门",
                                   f"确认任务 [{task_id}] 已由你本人在平台完成?\n\n"
                                   "注意: 这只是标记『已处理』, 一人公司不会替你提交/付款/申报。"):
            return
        ok = company_mod.approve_task(task_id, note="GUI确认")
        self._emit("info", f"待办 {task_id} 已标记为完成" if ok else f"未找到待办 {task_id}")
        self._refresh_vc()

    def _open_vc_log(self):
        import os as _os
        p = company_mod.LOG_PATH
        if not p.exists():
            messagebox.showinfo("提示", "还没有留痕记录; 先运行一次。")
            return
        try:
            _os.startfile(str(p))
        except Exception:
            messagebox.showinfo("留痕文件", str(p))

    # ---------- Tab 数字人公司 (虚拟办公室 + 工作群对话) ----------
    def _dh_avatar(self, hid, size=40):
        """加载数字人头像 CTkImage; 找不到时用占位色块, 绝不因缺图崩溃。"""
        h = dh_mod.BY_ID.get(hid)
        path = dh_mod.AVATAR_DIR / (h.avatar if h else "ceo.png")
        try:
            if path.exists():
                img = PILImage.open(path).convert("RGB")
                return ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))
        except Exception:
            pass
        return None

    def _tab_digital_company(self):
        f = self.tabs.tab("数字人公司")
        self.dh_chat_log = dh_mod.ChatLog()
        self.dh_cards = {}       # hid -> (frame, img_label, name_label, role_label, state_label, color)
        self.dh_round = 1
        self.dh_manual_cast = set()   # 「指定人员」模式下勾选的角色
        self.dh_cast_plan = None      # 本轮选角方案
        self.dh_last_stats = {}       # 最近一次真实数据快照(人设卡/选角复用)
        # 群聊逐条播放状态(让开会像真实聊天一样一条条蹦出, 而非整屏刷出)
        self._dh_play_queue = []      # 待播放的本轮消息
        self._dh_play_after = None    # after 句柄, 用于打断/跳过
        self._dh_play_total = 0
        self._dh_play_shown = 0

        body = ctk.CTkFrame(f, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=6, pady=4)

        # 顶部: 标题 + 说明
        self._hint(body, "👥 数字人公司 = 把真人换成数字人的真实公司: 左侧虚拟办公室(点头像看人设), "
                         "右侧工作群——他们第一人称开会、@汇报、请示、争论。你以老板身份发话可真拍板:"
                         "在「🔒 待拍板」页批准/驳回闸门, 或说『预算折中』『中止投放』, 数字人据此执行并回执。"
                         "周报会读真实达成度历史、绩效面谈读岗位真实完成率。点头像看履历/短板/关系/当下状态; "
                         "选角可『自动按场景+真实数据挑人』或『指定人员』。平台提交/付款/申报仍由你本人完成。", "purple")

        # 控制台: 第一行 目标+场景
        top = self._section(body, "公司控制台", "选场景 → 开会议 → 老板发话; 或跑完整一天", "purple")
        self.dh_goal = ctk.CTkEntry(top, font=F(12), width=180,
                                    placeholder_text="目标/主题(如: 把净利提到15%)")
        self.dh_goal.pack(side="left", padx=(5, 4), pady=7)
        self.dh_scene_var = ctk.StringVar(value=AUTO_SCENE_LABEL)
        scene_labels = [lab for lab, _ in dh_mod.SCENES.values()]
        self.dh_scene_box = ctk.CTkComboBox(top, variable=self.dh_scene_var,
                                             values=[AUTO_SCENE_LABEL] + scene_labels,
                                             font=F(11), width=160)
        self.dh_scene_box.pack(side="left", padx=4, pady=7)
        self._btn(top, "▶ 开会议", self._dh_run_scene, "blue", 88)
        self._btn(top, "▶ 跑一天", self._dh_run_day, "purple", 88)
        self._btn(top, "🧹 清空群", self._dh_clear, "ghost", 78)
        self.dh_status = ctk.CTkLabel(top, text="就绪", font=F(11), text_color=UI_MUTED)
        self.dh_status.pack(side="left", padx=8)

        # 第二行: 场景快捷按钮(一键开常见会议)
        quick = ctk.CTkFrame(body, fg_color="transparent")
        quick.pack(fill="x", padx=18, pady=(2, 2))
        for lab in scene_labels:
            key = next(k for k, (l, _) in dh_mod.SCENES.items() if l == lab)
            self._btn(quick, lab, lambda k=key: self._dh_run_scene(preset=k), "ghost", 104)
        self._btn(quick, AUTO_SCENE_LABEL, lambda: self._dh_run_scene(preset=AUTO_SCENE_LABEL),
                  "blue", 124)

        # 第三行: 选角方式(按业务场景自动挑人 / 老板指定) + 本轮名单依据
        cast_row = ctk.CTkFrame(body, fg_color="transparent")
        cast_row.pack(fill="x", padx=18, pady=(2, 4))
        ctk.CTkLabel(cast_row, text="🎭 参会人员", font=F(11, True),
                     text_color=UI_TEXT).pack(side="left", padx=(0, 6))
        self.dh_cast_var = ctk.StringVar(value=CAST_MODES[0])
        ctk.CTkComboBox(cast_row, variable=self.dh_cast_var, values=list(CAST_MODES),
                        font=F(11), width=110, command=lambda _: self._dh_refresh_cast_tags(),
                        ).pack(side="left", padx=4)
        self._btn(cast_row, "👥 选人", self._dh_open_cast_dialog, "ghost", 76)
        self.dh_cast_hint = ctk.CTkLabel(
            cast_row, text="自动选角：按场景核心岗 + 真实数据触发补位",
            font=F(10), text_color=UI_MUTED, anchor="w")
        self.dh_cast_hint.pack(side="left", fill="x", expand=True, padx=8)

        # 主体左右分栏
        main = ctk.CTkFrame(body, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=8, pady=6)

        # ===== 左: 虚拟办公室场景 (可滚动, 保证 14 人全部可见) =====
        left = ctk.CTkScrollableFrame(main, fg_color=UI_CARD, corner_radius=12,
                                      border_width=1, border_color=UI_BORDER, width=390)
        left.pack(side="left", fill="both", padx=(0, 6))
        ctk.CTkLabel(left, text="🏢 虚拟办公室", font=F(13, True),
                     text_color=UI_TEXT).pack(anchor="w", padx=12, pady=(6, 2))
        ctk.CTkLabel(left, text="点头像看人设 · 发言时高亮", font=F(10),
                     text_color=UI_MUTED).pack(anchor="w", padx=12, pady=(0, 6))

        # 人设详情卡置顶: 履历/专长/短板/雷区/关系/当下状态, 不用滚动就能看到
        self.dh_profile = ctk.CTkTextbox(left, font=F(10), height=168, wrap="word")
        self.dh_profile.pack(fill="x", padx=10, pady=(0, 8))
        self.dh_profile.insert("1.0", "点任一头像 → 查看履历/专长/短板/习惯/雷区/关系/当下状态。")
        self.dh_profile.configure(state="disabled")

        # 高管区(会议室): 5 人
        exec_wrap = ctk.CTkFrame(left, fg_color=UI_MUTED, corner_radius=8)
        exec_wrap.pack(fill="x", padx=10, pady=(2, 6))
        ctk.CTkLabel(exec_wrap, text="🏛 会议室 · 高管层 (5)", font=F(11, True),
                     text_color=UI_BLUE).pack(anchor="w", padx=8, pady=(5, 2))
        exec_grid = ctk.CTkFrame(exec_wrap, fg_color="transparent")
        exec_grid.pack(fill="x", padx=6, pady=4)
        for i, h in enumerate([x for x in dh_mod.ROSTER if x.tier == "exec"]):
            self._dh_person_card(exec_grid, h, i, cols=3)

        # 岗位区(工位): 9 人
        staff_wrap = ctk.CTkFrame(left, fg_color=UI_MUTED, corner_radius=8)
        staff_wrap.pack(fill="x", padx=10, pady=(2, 8))
        ctk.CTkLabel(staff_wrap, text="🪑 开放工位 · 岗位员工 (9)", font=F(11, True),
                     text_color=UI_GREEN).pack(anchor="w", padx=8, pady=(5, 2))
        staff_grid = ctk.CTkFrame(staff_wrap, fg_color="transparent")
        staff_grid.pack(fill="x", padx=6, pady=4)
        for i, h in enumerate([x for x in dh_mod.ROSTER if x.tier == "staff"]):
            self._dh_person_card(staff_grid, h, i, cols=3)

        # ===== 右: 工作群对话 =====
        right = ctk.CTkFrame(main, fg_color=UI_CARD, corner_radius=12,
                             border_width=1, border_color=UI_BORDER)
        right.pack(side="right", fill="both", expand=True, padx=(6, 0))
        hdr = ctk.CTkFrame(right, fg_color="transparent")
        hdr.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(hdr, text="💬 工作群", font=F(13, True),
                     text_color=UI_TEXT).pack(side="left")
        self.dh_msg_count = ctk.CTkLabel(hdr, text="0 条消息", font=F(10), text_color=UI_MUTED)
        self.dh_msg_count.pack(side="right")

        # 视图切换: 工作群 / 业绩看板 / 实时交易 / 公司动态
        self.dh_views = {}
        seg = ctk.CTkSegmentedButton(
            right, font=F(11),
            values=["💬 工作群", "📊 业绩看板", "💹 实时交易", "📢 公司动态", "🔒 待拍板"],
            command=self._dh_switch_view)
        seg.pack(fill="x", padx=10, pady=(2, 6))
        seg.set("💬 工作群")
        views = ctk.CTkFrame(right, fg_color="transparent")
        views.pack(fill="both", expand=True, padx=0, pady=0)

        # --- 视图1: 工作群(聊天气泡流) ---
        v_chat = ctk.CTkFrame(views, fg_color="transparent")
        self.dh_chat_area = ctk.CTkScrollableFrame(v_chat, fg_color=UI_BG, corner_radius=10)
        self.dh_chat_area.pack(fill="both", expand=True, padx=10, pady=(2, 4))
        # 气泡配色: kind -> (文字色, 气泡底色, 头像描边色)
        self.dh_bubble_style = {
            "boss":     (UI_PURPLE, "#ede4ff", UI_PURPLE),
            "exec":     (UI_BLUE,   UI_SOFT,   UI_BLUE),
            "staff":    (UI_TEXT,   UI_CARD,   UI_GREEN),
            "gate":     (UI_ORANGE, UI_SOFT_WARN, UI_ORANGE),
            "decision": (UI_GREEN,  UI_SOFT_GRN, UI_GREEN),
            "system":   (UI_MUTED,  UI_BG,     UI_BORDER),
        }
        say = ctk.CTkFrame(v_chat, fg_color="transparent")
        say.pack(fill="x", padx=10, pady=(2, 8))
        self.dh_say = ctk.CTkEntry(say, font=F(12),
                                   placeholder_text="以老板身份说句话, 如: 成本太高了, 谁负责?")
        self.dh_say.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.dh_say.bind("<Return>", lambda e: self._dh_send())
        self._btn(say, "📤 发话", self._dh_send, "green", 80)
        self.dh_views["chat"] = v_chat

        # --- 视图2: 业绩看板(真实订单/财务/广告数据) ---
        self.dh_board = ctk.CTkScrollableFrame(views, fg_color=UI_BG, corner_radius=10)
        self.dh_views["board"] = self.dh_board

        # --- 视图3: 实时交易(订单流水) ---
        v_trade = ctk.CTkFrame(views, fg_color="transparent")
        ctk.CTkLabel(v_trade, text="💹 实时交易流水（来自已导入的订单 CSV，最新在前）",
                     font=F(11, True), text_color=UI_MUTED).pack(anchor="w", padx=12, pady=(8, 2))
        self.dh_trade_area = ctk.CTkScrollableFrame(v_trade, fg_color=UI_BG, corner_radius=10)
        self.dh_trade_area.pack(fill="both", expand=True, padx=10, pady=(2, 8))
        self.dh_views["trade"] = v_trade

        # --- 视图4: 公司动态(事件流) ---
        self.dh_feed = ctk.CTkScrollableFrame(views, fg_color=UI_BG, corner_radius=10)
        self.dh_views["feed"] = self.dh_feed

        # --- 视图5: 待拍板(闸门 + 争论结论, 老板真决策) ---
        v_gate = ctk.CTkFrame(views, fg_color="transparent")
        ctk.CTkLabel(v_gate, text="🔒 待你拍板 · 批准/驳回只确认「我已备料」, 平台提交仍由你本人完成",
                     font=F(11, True), text_color=UI_MUTED).pack(anchor="w", padx=12, pady=(8, 2))
        self.dh_gate_area = ctk.CTkScrollableFrame(v_gate, fg_color=UI_BG, corner_radius=10)
        self.dh_gate_area.pack(fill="both", expand=True, padx=10, pady=(2, 8))
        self.dh_views["gate"] = v_gate

        # 叠放视图(place 重叠), 由 segmented 控制前后
        for v in self.dh_views.values():
            v.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._dh_switch_view("💬 工作群")
        self._dh_render_recent()

    def _dh_person_card(self, parent, h, idx, cols=3):
        """虚拟办公室里的一个数字人卡片: 头像 + 姓名 + 职务 + 当下状态, 点击看立体人设。"""
        card = ctk.CTkFrame(parent, fg_color=UI_CARD, corner_radius=8,
                            border_width=1, border_color=UI_BORDER, width=100, height=112)
        card.grid(row=idx // cols, column=idx % cols, padx=4, pady=4, sticky="nsew")
        card.grid_propagate(False)
        img = self._dh_avatar(h.id, 40)
        if img:
            il = ctk.CTkLabel(card, image=img, text="")
        else:
            il = ctk.CTkLabel(card, text=h.name[:1], font=F(20, True),
                              text_color=h.color, width=40, height=40)
        il.pack(pady=(5, 1))
        nl = ctk.CTkLabel(card, text=h.name, font=F(11, True), text_color=UI_TEXT)
        nl.pack()
        rl = ctk.CTkLabel(card, text=h.title.split()[-1], font=F(9), text_color=UI_MUTED)
        rl.pack()
        sl = ctk.CTkLabel(card, text="○ 在岗", font=F(8), text_color=UI_MUTED)
        sl.pack(pady=(0, 3))
        for w in (card, il, nl, rl, sl):
            w.bind("<Button-1>", lambda e, hid=h.id: self._dh_show_profile(hid))
        self.dh_cards[h.id] = (card, il, nl, rl, sl, h.color)

    def _dh_show_profile(self, hid):
        """从「一张标签」升级为「一个活人」: 履历/短板/关系/实时状态。"""
        if hid not in dh_mod.BY_ID:
            return
        self.dh_profile.configure(state="normal")
        self.dh_profile.delete("1.0", "end")
        self.dh_profile.insert("1.0", dh_mod.persona_card_text(
            hid, self.dh_last_stats or None))
        self.dh_profile.configure(state="disabled")

    def _dh_highlight(self, hid):
        """发言人在办公室高亮(描边变色), 其余复位。"""
        for k, (card, il, nl, rl, sl, color) in self.dh_cards.items():
            if k == hid:
                card.configure(border_color=color, border_width=2)
            else:
                card.configure(border_color=UI_BORDER, border_width=1)

    def _dh_refresh_cast_tags(self):
        """卡片上标出本轮参会人, 让"自动选角"看得见。"""
        plan = self.dh_cast_plan or {}
        ids = set(plan.get("ids") or [])
        for hid, (card, il, nl, rl, sl, color) in self.dh_cards.items():
            sl.configure(text="● 参会" if hid in ids else "○ 在岗",
                         text_color=UI_GREEN if hid in ids else UI_MUTED)

    def _dh_scene_key(self, label, stats=None):
        """下拉标签 -> 场景 key; 智能匹配则按真实数据推荐。"""
        s = stats or {}
        if label == AUTO_SCENE_LABEL:
            return dh_mod.suggest_scene(s, s.get("goal", ""))
        return next((k for k, (l, _) in dh_mod.SCENES.items() if l == label), "standup")

    @staticmethod
    def _dh_pick_who(stats):
        """绩效面谈对象: 从目标框猜人名/岗位, 否则默认郭勇。"""
        goal_text = (stats or {}).get("goal", "")
        for h in dh_mod.ROSTER:
            if h.name in goal_text or h.title.split()[-1] in goal_text:
                return h.id
        return "lister"

    def _dh_open_cast_dialog(self):
        """选人面板: 14 人可勾选, 旁边附场景推荐理由, 让用户既能自动也能手动。"""
        if getattr(self, "_dh_cast_win", None) is not None and self._dh_cast_win.winfo_exists():
            self._dh_cast_win.lift()
            return
        stats = self.dh_last_stats or {}
        key = self._dh_scene_key(self.dh_scene_var.get(), stats)
        rec = dh_mod.auto_cast(key, stats, stats.get("goal", ""),
                               who=self._dh_pick_who(stats))
        saved = set(self.dh_manual_cast or rec["ids"])

        win = ctk.CTkToplevel(self)
        win.title("🎭 选择参会数字人")
        win.geometry("760x620")
        win.transient(self)
        self._dh_cast_win = win

        head = ctk.CTkFrame(win, fg_color="transparent")
        head.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(head, text=f"当前场景：{dh_mod.SCENES.get(key, dh_mod.SCENES['standup'])[0]}",
                     font=F(13, True), text_color=UI_TEXT).pack(side="left")
        ctk.CTkLabel(head, text="按真实数据推荐；勾选后按「保存」，开会时只让在场的人发言",
                     font=F(10), text_color=UI_MUTED).pack(side="left", padx=12)

        area = ctk.CTkScrollableFrame(win, fg_color=UI_CARD, corner_radius=10)
        area.pack(fill="both", expand=True, padx=14, pady=6)
        self.dh_cast_vars = {}
        for tier, title in (("exec", "🏛 高管层"), ("staff", "🪑 岗位员工")):
            ctk.CTkLabel(area, text=title, font=F(12, True),
                         text_color=UI_BLUE if tier == "exec" else UI_GREEN).pack(
                             anchor="w", padx=10, pady=(8, 4))
            for h in [x for x in dh_mod.ROSTER if x.tier == tier]:
                d = dh_mod.persona_detail(h.id)
                reason = rec["reasons"].get(h.id, "—") if h.id in rec["ids"] else "本轮未入选"
                strength = str(d.get("strength", "")).split("、")[0][:10]
                var = ctk.BooleanVar(value=h.id in saved)
                self.dh_cast_vars[h.id] = var
                ctk.CTkCheckBox(
                    area, variable=var,
                    text=f"{h.name}（{h.title.split()[-1]}）· {strength}｜{reason}",
                    font=F(11)).pack(anchor="w", fill="x", padx=14, pady=2)

        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=14, pady=10)
        def recommend():
            for hid, var in self.dh_cast_vars.items():
                var.set(hid in rec["ids"])
        def save():
            chosen = {hid for hid, var in self.dh_cast_vars.items() if var.get()}
            if not chosen:
                chosen = set(rec["ids"])
            self.dh_manual_cast = chosen
            self.dh_cast_var.set(CAST_MODES[1])
            plan = dh_mod.make_cast(chosen, "老板指定", key)
            self.dh_cast_plan = plan
            self.dh_cast_hint.configure(text="指定参会：" + dh_mod.cast_summary(plan))
            self._dh_refresh_cast_tags()
            win.destroy()
        self._btn(bar, "↻ 按场景推荐", recommend, "ghost", 108)
        self._btn(bar, "✅ 保存并用这些人开会", save, "green", 172)
        self._btn(bar, "取消", win.destroy, "ghost", 70)

    @staticmethod
    def _dh_kind_of(msg):
        """根据 Message 判定气泡样式 kind。"""
        if msg.speaker == "boss":
            return "boss"
        if msg.speaker == "system":
            return "system"
        if msg.kind in ("gate", "decision"):
            return msg.kind
        if msg.speaker in dh_mod.BY_ID and dh_mod.BY_ID[msg.speaker].tier == "exec":
            return "exec"
        return "staff"

    def _dh_bubble(self, msg):
        """渲染一条聊天气泡: 头像 + 姓名 + 气泡。老板靠右, 其他人靠左。"""
        kind = self._dh_kind_of(msg)
        fg_color, bubble_bg, border = self.dh_bubble_style[kind]
        is_boss = kind == "boss"

        # 显示名
        if is_boss:
            who = "你（老板）"
        elif msg.speaker == "system":
            who = "系统播报"
        elif msg.speaker in dh_mod.BY_ID:
            h = dh_mod.BY_ID[msg.speaker]
            who = f"{h.name} · {h.title.split()[-1]}"
        else:
            who = str(msg.speaker)
        # @提及
        at = " ".join(f"@{dh_mod.BY_ID[m].name}" for m in (msg.mentions or []) if m in dh_mod.BY_ID)
        text = msg.text + (f"\n{at}" if at else "")
        # 角色小标记
        mark = {"gate": "🔒 待拍板", "decision": "📌 决策", "system": ""}.get(kind, "")

        row = ctk.CTkFrame(self.dh_chat_area, fg_color="transparent")
        row.pack(fill="x", padx=6, pady=(3, 5))

        # 头像(小圆), 老板用👑占位, 系统用⚙️
        if is_boss:
            av = ctk.CTkLabel(row, text="👑", font=F(18), width=34, height=34,
                              fg_color=UI_PURPLE, corner_radius=17)
        elif msg.speaker == "system":
            av = ctk.CTkLabel(row, text="⚙️", font=F(16), width=34, height=34,
                              fg_color=UI_BORDER, corner_radius=17)
        else:
            img = self._dh_avatar(msg.speaker, 34)
            if img:
                av = ctk.CTkLabel(row, image=img, text="", width=34, height=34,
                                  corner_radius=17, fg_color="transparent")
            else:
                av = ctk.CTkLabel(row, text=who[:1], font=F(16, True), width=34, height=34,
                                  fg_color=border, corner_radius=17, text_color="white")

        # 内容: 姓名行 + 气泡
        content = ctk.CTkFrame(row, fg_color="transparent")
        header = ctk.CTkLabel(content, text=f"{mark} {who}  ·  {msg.ts}",
                              font=F(10, True), text_color=fg_color)
        header.pack(anchor="e" if is_boss else "w", padx=6)
        bubble = ctk.CTkLabel(content, text=text, font=F(12), fg_color=bubble_bg,
                              text_color=UI_TEXT, corner_radius=12, wraplength=560,
                              justify="left", padx=12, pady=8)
        bubble.pack(fill="x" if is_boss else "none", anchor="e" if is_boss else "w",
                    padx=4, pady=(1, 0))
        bubble.bind("<Button-1>", lambda e, t=text: self._dh_copy(t))

        # 老板靠右: 内容在左、头像在右; 其余头像在左
        if is_boss:
            content.pack(side="right", padx=(4, 2))
            av.pack(side="right", padx=(2, 4))
        else:
            av.pack(side="left", padx=(2, 4), anchor="n")
            content.pack(side="left", padx=(2, 4), anchor="n")

    def _dh_copy(self, text):
        """点气泡复制文本到剪贴板。"""
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.dh_status.configure(text="✅ 已复制该条发言")
        except Exception:
            pass

    def _dh_scroll_bottom(self):
        try:
            self.dh_chat_area._parent_canvas.yview_moveto(1.0)
        except Exception:
            pass

    def _dh_append(self, msg):
        """把一条 Message 追加到工作群气泡流 + 发言人高亮 + 计数。"""
        # 清掉空态提示(若还在)
        tip = getattr(self, "_dh_tip_widget", None)
        if tip is not None:
            try:
                tip.destroy()
            except Exception:
                pass
            self._dh_tip_widget = None
        self._dh_bubble(msg)
        self._dh_scroll_bottom()
        if msg.speaker in self.dh_cards:
            self._dh_highlight(msg.speaker)
        cnt = len(self.dh_chat_log.recent(999))
        self.dh_msg_count.configure(text=f"{cnt} 条消息")

    def _dh_render_recent(self):
        for w in list(self.dh_chat_area.winfo_children()):
            w.destroy()
        msgs = self.dh_chat_log.recent(60)
        if not msgs:
            tip = ctk.CTkLabel(self.dh_chat_area,
                               text="工作群已就绪。点「开晨会」看数字人开会，或在下方直接发话…",
                               font=F(11), text_color=UI_MUTED, wraplength=520)
            tip.pack(pady=24)
            self._dh_tip_widget = tip
            return
        self._dh_tip_widget = None
        for m in msgs:
            self._dh_bubble(m)
        self._dh_scroll_bottom()

    # ---------------- 群聊逐条播放(开会像真实聊天: 一条条蹦出 + 正在输入) ----------------
    def _dh_stop_play(self):
        """取消未播完的动画并清掉『正在输入』提示; 不删已落盘的记录。"""
        if getattr(self, "_dh_play_after", None):
            try:
                self.after_cancel(self._dh_play_after)
            except Exception:
                pass
            self._dh_play_after = None
        typ = getattr(self, "_dh_typing_widget", None)
        if typ is not None:
            try:
                typ.destroy()
            except Exception:
                pass
            self._dh_typing_widget = None

    def _dh_play_messages(self, msgs):
        """逐条播放一批新消息: 每条先显示『XX 正在输入…』再出气泡。
        若上一批还在播, 先把历史全部铺出来再播新的一批(可打断, 不丢消息)。"""
        self._dh_stop_play()
        # 先把落盘的所有历史一次性铺好(不含本轮), 本轮交给动画逐条播
        for w in list(self.dh_chat_area.winfo_children()):
            w.destroy()
        self._dh_tip_widget = None
        history = list(self.dh_chat_log.recent(60))
        n = len(msgs)
        for m in (history[:-n] if n and n <= len(history) else history):
            self._dh_bubble(m)
        if not msgs:
            self._dh_scroll_bottom()
            return
        self._dh_play_queue = list(msgs)
        self._dh_play_total = n
        self._dh_play_shown = 0
        self.dh_msg_count.configure(text=f"0/{n} 条 · 播放中")
        self._dh_play_step()

    def _dh_play_step(self):
        """播放下一条: 先显示 typing 提示, 延时后出气泡, 再递归下一条。"""
        if not self._dh_play_queue:
            self._dh_typing_widget = None
            self._dh_play_after = None
            self.dh_msg_count.configure(text=f"{len(self.dh_chat_log.recent(999))} 条消息")
            self.dh_status.configure(text=f"✅ 完成 · 本轮 {self._dh_play_total} 条对话")
            return
        msg = self._dh_play_queue.pop(0)
        self._dh_scroll_bottom()
        # 系统播报不装"正在输入"; 数字人/老板都装, 更像真人聊天
        if msg.speaker != "system":
            who = "你（老板）" if msg.speaker == "boss" else (
                  dh_mod.BY_ID[msg.speaker].name if msg.speaker in dh_mod.BY_ID else str(msg.speaker))
            typ = ctk.CTkLabel(self.dh_chat_area, text=f"  {who} 正在输入…",
                               font=F(9), text_color=UI_MUTED, anchor="w")
            typ.pack(anchor="w", padx=14, pady=(2, 0))
            self._dh_typing_widget = typ
            self._dh_scroll_bottom()
        # 按字数给一个自然的打字延时(短句快, 长句慢), 避免机械等间隔
        delay = 320 if msg.speaker == "system" else min(1100, 380 + len(msg.text) * 6)

        def _reveal():
            typ = getattr(self, "_dh_typing_widget", None)
            if typ is not None:
                try:
                    typ.destroy()
                except Exception:
                    pass
                self._dh_typing_widget = None
            self._dh_append_bubble_only(msg)
            self._dh_play_shown += 1
            self.dh_msg_count.configure(
                text=f"{self._dh_play_shown}/{self._dh_play_total} 条 · 播放中")
            self._dh_play_after = self.after(90, self._dh_play_step)  # 气泡之间留一点呼吸

        self._dh_play_after = self.after(delay, _reveal)

    def _dh_append_bubble_only(self, msg):
        """播放时只渲染气泡 + 高亮(消息落盘已由 worker 完成, 这里不重复 append)。"""
        self._dh_bubble(msg)
        self._dh_scroll_bottom()
        if msg.speaker in self.dh_cards:
            self._dh_highlight(msg.speaker)

    # ---------------- 视图切换 + 业绩/交易/动态看板 ----------------
    def _dh_switch_view(self, label):
        key = ("chat" if "工作群" in label else "board" if "业绩" in label else
               "trade" if "实时交易" in label else "gate" if "待拍板" in label else "feed")
        for k, v in self.dh_views.items():
            if k == key:
                v.lift()
            else:
                v.lower()
        if key == "board":
            self._dh_render_board()
        elif key == "trade":
            self._dh_render_trade()
        elif key == "feed":
            self._dh_render_feed()
        elif key == "gate":
            self._dh_render_gates()

    def _dh_render_gates(self):
        """待拍板区 = ①已拍板记录(追溯决策闭环) + ②待批准闸门(可直接批准/驳回)。"""
        for w in list(self.dh_gate_area.winfo_children()):
            w.destroy()

        # ① 已拍板/派活记录(来自 boss_decisions.jsonl): 让决策闭环可见可追溯
        try:
            records = dh_mod.load_decision_records(12)
        except Exception:
            records = []
        hist = ctk.CTkFrame(self.dh_gate_area, fg_color=UI_SOFT, corner_radius=8)
        hist.pack(fill="x", padx=8, pady=(6, 4))
        h = ctk.CTkFrame(hist, fg_color="transparent")
        h.pack(fill="x", padx=10, pady=(7, 2))
        ctk.CTkLabel(h, text=f"📌 已拍板 / 已派活记录（{len(records)}）", font=F(11, True),
                     text_color=UI_PURPLE).pack(side="left")
        ctk.CTkLabel(h, text="仅本地留痕, 平台操作由你本人完成", font=F(9),
                     text_color=UI_MUTED).pack(side="right")
        if not records:
            ctk.CTkLabel(hist, text="还没有拍板记录。批准闸门、对争论下结论、或一句话派活后, 会留痕在这里。",
                         font=F(10), text_color=UI_MUTED, wraplength=560, justify="left").pack(
                             anchor="w", padx=10, pady=(0, 8))
        else:
            act_icon = {"approve": "✅", "reject": "❌", "rule": "📌", "task": "👤"}
            act_name = {"approve": "批准", "reject": "驳回", "rule": "拍板", "task": "派活"}
            for rec in records:
                a = rec.get("action", "")
                summary = rec.get("note") or rec.get("detail") or rec.get("target", "")
                detail = rec.get("detail", "")
                ts = (rec.get("ts", "") or "")[-16:]
                row = ctk.CTkFrame(hist, fg_color=UI_CARD, corner_radius=6)
                row.pack(fill="x", padx=6, pady=2)
                ctk.CTkLabel(row, text=f"{act_icon.get(a, '•')} {act_name.get(a, a)}",
                             font=F(10, True), text_color=UI_PURPLE, width=44, anchor="w").pack(
                                 side="left", padx=(8, 2), pady=5)
                ctk.CTkLabel(row, text=summary[:46], font=F(10), text_color=UI_TEXT,
                             wraplength=380, anchor="w").pack(side="left", padx=2, pady=5)
                if ts:
                    ctk.CTkLabel(row, text=ts, font=F(8), text_color=UI_MUTED).pack(side="right", padx=8)

        # ② 待批准闸门
        items = []
        try:
            for task in company_mod.pending_tasks():
                items.append({**task, "_src": "company"})
        except Exception:
            pass
        try:
            import digital_employee as de
            for task in de.pending_tasks():
                if not any(i.get("id") == task.get("id") for i in items):
                    items.append({**task, "_src": "de"})
        except Exception:
            pass
        if not items:
            ctk.CTkLabel(self.dh_gate_area,
                         text="✅ 暂无待拍板闸门。跑完「跑一天」或一场会议后, 上架/采购/开票等闸门会汇总到这里, "
                              "你可以直接批准或驳回——数字人据此回执, 但平台提交仍由你本人完成。",
                         font=F(11), text_color=UI_MUTED, wraplength=560, justify="left").pack(pady=20, padx=16)
            return
        ctk.CTkLabel(self.dh_gate_area, text="🔒 待你批准的闸门", font=F(11, True),
                     text_color=UI_ORANGE).pack(anchor="w", padx=12, pady=(10, 2))
        for t in items:
            tid = t.get("id", "")
            title = t.get("title") or t.get("desc") or tid
            kind = t.get("kind", "")
            cnt = t.get("count", "")
            src = t.get("_src", "")
            row = ctk.CTkFrame(self.dh_gate_area, fg_color=UI_CARD, corner_radius=8,
                               border_width=1, border_color=UI_ORANGE)
            row.pack(fill="x", padx=8, pady=5)
            head = ctk.CTkFrame(row, fg_color="transparent")
            head.pack(fill="x", padx=10, pady=(8, 2))
            ctk.CTkLabel(head, text=f"🔒 {title}", font=F(11, True),
                         text_color=UI_ORANGE, anchor="w").pack(side="left")
            meta = f"{kind} · {cnt}项" if cnt else kind
            ctk.CTkLabel(head, text=f"{meta} [{src}]", font=F(9),
                         text_color=UI_MUTED).pack(side="right")
            btns = ctk.CTkFrame(row, fg_color="transparent")
            btns.pack(fill="x", padx=10, pady=(2, 8))
            self._btn(btns, "✅ 批准", lambda i=tid: self._dh_rule_gate(i, "approve"), "green", 82)
            self._btn(btns, "❌ 驳回", lambda i=tid: self._dh_rule_gate(i, "reject"), "ghost", 82)
            ctk.CTkLabel(btns, text="批准=本地确认已备料, 不代提交", font=F(9),
                         text_color=UI_MUTED).pack(side="left", padx=10)

    def _dh_rule_gate(self, task_id, action):
        """老板对某闸门拍板: 真执行 + 数字人回执, 结果进工作群。"""
        word = "批准" if action == "approve" else "驳回"
        item = {"id": task_id}
        try:
            cfg = dh_mod.load_cfg()
            msgs, v, eff = dh_mod.boss_rule(f"{word} {task_id}", pending=[item], cfg=cfg, use_llm=False)
            for m in msgs:
                self.dh_chat_log.append(m)
            self._emit("dh_done", msgs)
            self.dh_status.configure(text=f"✅ 已{word}闸门 · {eff['detail'][:36]}")
        except Exception as e:
            self._emit("dh_err", str(e))

    def _dh_kpi_card(self, parent, title, value, sub="", tone="blue"):
        color = {"blue": UI_BLUE, "green": UI_GREEN, "orange": UI_ORANGE,
                 "red": UI_RED, "purple": UI_PURPLE}.get(tone, UI_BLUE)
        card = ctk.CTkFrame(parent, fg_color=UI_CARD, corner_radius=10,
                            border_width=1, border_color=UI_BORDER)
        ctk.CTkLabel(card, text=title, font=F(10), text_color=UI_MUTED).pack(anchor="w", padx=12, pady=(9, 0))
        ctk.CTkLabel(card, text=value, font=F(20, True), text_color=color).pack(anchor="w", padx=12, pady=(2, 0))
        if sub:
            ctk.CTkLabel(card, text=sub, font=F(9), text_color=UI_MUTED).pack(anchor="w", padx=12, pady=(0, 9))
        else:
            ctk.CTkLabel(card, text=" ", font=F(6)).pack(pady=(0, 2))
        return card

    def _dh_render_board(self):
        """业绩看板: 深色大数据大屏(与经营驾驶舱共用绘制), 读真实数据。"""
        for w in list(self.dh_board.winfo_children()):
            w.destroy()
        orders = getattr(self, "orders", []) or []
        ad_rows = getattr(self, "ad_rows", []) or []
        fin = getattr(self, "fin_result", None)
        # 大屏(共用绘制)
        screen = ctk.CTkFrame(self.dh_board, fg_color="#0b1220", corner_radius=12)
        screen.pack(fill="x", padx=8, pady=(8, 4))
        cv = tk.Canvas(screen, height=360, bg="#0b1220", highlightthickness=0, bd=0)
        cv.pack(fill="x", padx=2, pady=2)
        self._paint_bigscreen(cv, cockpit_mod.build_payload(self._ck_ctx()), 360)
        ctk.CTkLabel(self.dh_board,
                     text=("📊 大屏指标来自已导入的订单/广告/财务/公司引擎 · 实时联动" if orders else
                           "⚠ 尚未导入订单, 请到「财务对账」导入 CSV 后大屏自动显示真实指标"),
                     font=F(10), text_color=UI_MUTED if orders else UI_ORANGE,
                     wraplength=680, justify="left").pack(anchor="w", padx=14, pady=(6, 2))
        has_orders = bool(orders)

        if has_orders:
            try:
                import analysis
                k = analysis.store_kpi(orders)
            except Exception as e:
                k = {}
            try:
                import ad_roi
                ov = ad_roi.overall(ad_rows) if ad_rows else None
            except Exception:
                ov = None
        else:
            k, ov = {}, None

        banner = ctk.CTkLabel(
            self.dh_board,
            text=("📊 业绩数据来自已导入的订单/广告/财务模块" if has_orders else
                  "⚠️ 尚未导入订单数据 —— 请先在「财务对账 / 订单」页导入订单 CSV，指标将自动显示"),
            font=F(11, True), text_color=UI_MUTED if has_orders else UI_ORANGE,
            wraplength=680)
        banner.pack(anchor="w", padx=14, pady=(12, 8))

        fin_summary = (fin.get("summary") or {}) if isinstance(fin, dict) else {}
        net_after = fin_summary.get("net_profit_after_ad", fin_summary.get("net_profit"))
        roi_val = getattr(ov, "roi", None) if ov else None

        cards = [
            ("总成交额 GMV", f"¥{k.get('revenue', 0):,.0f}", f"{k.get('orders', 0)} 单 / {k.get('units', 0)} 件", "blue", has_orders),
            ("订单净利", f"¥{k.get('net_profit', 0):,.0f}", f"净利率 {k.get('net_margin', 0)}%", "green" if k.get('net_profit', 0) >= 0 else "red", has_orders),
            ("客单价", f"¥{k.get('avg_order_value', 0):,.0f}", "平均每单", "purple", has_orders),
            ("广告投产 ROI", f"{roi_val:.2f}" if roi_val is not None else "待导入", "低于 1 即亏损" if roi_val is not None else "导入广告CSV", "orange" if (roi_val or 0) < 1.5 else "green", roi_val is not None),
            ("扣广告后净利", f"¥{net_after:,.0f}" if net_after is not None else "待导入", "财务对账真实口径", "green" if (net_after or 0) >= 0 else "red", net_after is not None),
            ("货源关联率", f"{k.get('linked_rate', 0)}%", "关联 1688 才能算真利润", "blue", has_orders),
        ]
        grid = ctk.CTkFrame(self.dh_board, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=4)
        for i, (title, value, sub, tone, ok) in enumerate(cards):
            disp_v = value if ok else "—"
            self._dh_kpi_card(grid, title, disp_v, sub if ok else "待导入数据", tone).grid(
                row=i // 3, column=i % 3, padx=6, pady=6, sticky="nsew")
            grid.grid_columnconfigure(i % 3, weight=1)

        # 待办提示(复用早报逻辑)
        try:
            import daily_brief
            ctx = {
                "products": getattr(self, "products", []),
                "orders": orders, "ad_rows": ad_rows,
                "finance_result": fin,
                "competitor_result": getattr(self, "comp_result", None),
                "cs_chat_rows": getattr(self, "cs_chat_rows", []),
                "config": getattr(self, "config", None),
            }
            brief = daily_brief.build(ctx, use_llm=False)
            todos = brief.get("todos") or []
            if todos:
                ttl = ctk.CTkLabel(self.dh_board, text="🔥 今日优先待办", font=F(12, True), text_color=UI_ORANGE)
                ttl.pack(anchor="w", padx=14, pady=(14, 4))
                for pr, txt in todos[:8]:
                    ctk.CTkLabel(self.dh_board, text=f"  [{pr}] {txt}", font=F(11),
                                 text_color=UI_TEXT, wraplength=680, anchor="w").pack(anchor="w", padx=16, pady=2)
        except Exception:
            pass

    def _dh_render_trade(self):
        """实时交易: 订单流水(最新在前)。"""
        for w in list(self.dh_trade_area.winfo_children()):
            w.destroy()
        orders = getattr(self, "orders", []) or []
        if not orders:
            ctk.CTkLabel(self.dh_trade_area,
                         text="暂无订单流水。请先在「财务对账 / 订单」页导入订单 CSV。",
                         font=F(12), text_color=UI_ORANGE, wraplength=520).pack(pady=30)
            return
        # 表头
        hdr = ctk.CTkFrame(self.dh_trade_area, fg_color=UI_SOFT, corner_radius=6)
        hdr.pack(fill="x", padx=4, pady=4)
        # 右侧面板较窄: 主行 5 列(单号放数据行子行显示, 避免第6列被裁切)
        for txt, wd in [("成交时间", 92), ("订单号", 108), ("商品", 118),
                        ("金额", 58), ("净利", 58)]:
            ctk.CTkLabel(hdr, text=txt, font=F(10, True), text_color=UI_BLUE,
                         width=wd, anchor="w").pack(side="left", padx=4, pady=6)
        # 按 pay_time 倒序, 取前 30
        try:
            rows = sorted(orders, key=lambda o: str(getattr(o, "pay_time", "")), reverse=True)[:30]
        except Exception:
            rows = list(reversed(orders))[:30]
        for o in rows:
            r = ctk.CTkFrame(self.dh_trade_area, fg_color=UI_CARD, corner_radius=4)
            r.pack(fill="x", padx=4, pady=1)
            profit = getattr(o, "net_profit", 0) or 0
            pcolor = UI_GREEN if profit >= 0 else UI_RED
            track = getattr(o, "tracking_no", "") or ""
            top = ctk.CTkFrame(r, fg_color="transparent")
            top.pack(fill="x")
            cells = [
                (str(getattr(o, "pay_time", ""))[-16:], 92, UI_MUTED),
                (str(getattr(o, "order_sn", ""))[:16], 108, UI_TEXT),
                (str(getattr(o, "goods_name", ""))[:12], 118, UI_TEXT),
                (f"¥{(getattr(o, 'price', 0) or 0):,.0f}", 58, UI_TEXT),
                (f"¥{profit:,.0f}", 58, pcolor),
            ]
            for txt, wd, color in cells:
                ctk.CTkLabel(top, text=txt, font=F(10), text_color=color,
                             width=wd, anchor="w").pack(side="left", padx=4, pady=4)
            if track:
                ctk.CTkLabel(r, text=f"🚚 快递单号 {track}", font=F(8), text_color=UI_GREEN,
                             anchor="w").pack(fill="x", padx=6, pady=(0, 3))

    def _dh_render_feed(self):
        """公司动态: 从决策/待办/聊天/引擎状态派生的事件流。"""
        for w in list(self.dh_feed.winfo_children()):
            w.destroy()
        events = []

        # 1) 公司引擎决策
        try:
            st = company_mod.load_state()
            for d in (st.get("decisions") or [])[-8:]:
                events.append((d.get("ts", ""), "📌",
                               f"{d.get('source', 'rule')} 决策：{d.get('action', '')}",
                               str(d.get("reason", ""))[:60], UI_GREEN))
        except Exception:
            pass
        # 2) 数字员工待办
        try:
            import digital_employee
            for t in digital_employee.pending_tasks()[:6]:
                events.append(("", "🔒",
                               f"待办：{t.get('title', t.get('kind', '任务'))}",
                               "等待老板确认，数字人不会代为提交", UI_ORANGE))
        except Exception:
            pass
        # 3) 最近聊天(取高管/决策类)
        for m in self.dh_chat_log.recent(40):
            if m.kind in ("decision", "gate") or (m.speaker in dh_mod.BY_ID and
                    dh_mod.BY_ID[m.speaker].tier == "exec"):
                who = dh_mod.BY_ID[m.speaker].name if m.speaker in dh_mod.BY_ID else m.speaker
                events.append((m.ts, "💬", f"{who}：{m.text[:42]}", "", UI_BLUE))

        # 按时间倒序展示
        if not events:
            ctk.CTkLabel(self.dh_feed,
                         text="暂无动态。点「开晨会」或「跑一天」，公司的决策与协作会实时汇入这里。",
                         font=F(12), text_color=UI_MUTED, wraplength=520).pack(pady=30)
            return
        events.reverse()
        for ts, icon, title, sub, color in events:
            row = ctk.CTkFrame(self.dh_feed, fg_color=UI_CARD, corner_radius=8,
                               border_width=1, border_color=UI_BORDER)
            row.pack(fill="x", padx=8, pady=4)
            ctk.CTkLabel(row, text=icon, font=F(16)).pack(side="left", padx=(10, 4), pady=10)
            txtf = ctk.CTkFrame(row, fg_color="transparent")
            txtf.pack(side="left", fill="x", expand=True, pady=6)
            ctk.CTkLabel(txtf, text=title, font=F(11, True), text_color=color,
                         wraplength=560, anchor="w").pack(anchor="w")
            if sub:
                ctk.CTkLabel(txtf, text=sub, font=F(9), text_color=UI_MUTED,
                             wraplength=560, anchor="w").pack(anchor="w")
            if ts:
                ctk.CTkLabel(row, text=ts[-16:], font=F(9), text_color=UI_MUTED).pack(side="right", padx=10)

    def _dh_real_stats(self):
        """从已导入的真实业务数据组装场景指标; 缺数据用合理占位并标注。"""
        stats = {"goal": self.dh_goal.get().strip() or "把净利提到15%"}
        # 真实经营里程碑(company_state): 轮次/达成度历史/策略/待办, 供周报会/绩效面谈引用
        try:
            stats["milestones"] = dh_mod.load_milestones()
        except Exception:
            pass
        # 数据质询用: 达成度 / 待拍板数 / 订单数(与场景共用同一份真实口径)
        try:
            ms = stats.get("milestones", {})
            if ms.get("has_real"):
                stats["achievement"] = {"round": ms.get("round", 0),
                                        "history": ms.get("history", []),
                                        "delta": ms.get("delta", 0)}
        except Exception:
            pass
        try:
            import company as co
            stats["pending"] = len(co.pending_tasks())
        except Exception:
            try:
                import digital_employee as de
                stats["pending"] = len(de.pending_tasks())
            except Exception:
                pass
        # 选品评审会: 用 selector 的真实评分结果(档位分布 + 最高分款)
        products = getattr(self, "products", []) or []
        if products:
            try:
                import selector
                scored = selector.score_all(products, getattr(self, "config", None))
                grades = {}
                for s in scored:
                    g = s.get("grade", "?")
                    grades[g] = grades.get(g, 0) + 1
                tier_summary = "、".join(f"{g}档 {c}款" for g, c in sorted(grades.items()))
                top = max(scored, key=lambda s: s.get("total", 0)) if scored else None
                stats["selection"] = {
                    "has_real": True, "total": len(scored),
                    "tier_summary": tier_summary,
                    "top_n": sum(1 for s in scored if s.get("recommend")),
                    "top_item": str(top.get("item_id", ""))[:24] if top else "",
                    "top_reason": f"评分 {top.get('total', 0)}、净利 {top.get('net_margin', 0)}%" if top else "",
                }
            except Exception:
                stats["selection"] = {"has_real": False}
        # GMV / 净利率 / 关联率
        orders = getattr(self, "orders", []) or []
        stats["orders"] = len(orders)
        if orders:
            try:
                import analysis
                k = analysis.store_kpi(orders)
                stats["gmv"] = f"¥{k.get('revenue', 0):,.0f}"
                stats["net_margin"] = f"{k.get('net_margin', 0)}"
            except Exception:
                pass
        # 广告 ROI
        ad_rows = getattr(self, "ad_rows", []) or []
        if ad_rows:
            try:
                import ad_roi
                ov = ad_roi.overall(ad_rows)
                stats["roi"] = f"{getattr(ov, 'roi', 0):.2f}"
            except Exception:
                pass
        # 负评率
        cs = getattr(self, "cs_chat_rows", []) or []
        if cs:
            try:
                import cs_qa
                q = cs_qa.analyze(cs)
                rate = q.get("negative_rate")
                if rate is not None:
                    stats["negative_rate"] = (f"{rate}%" if isinstance(rate, (int, float)) else str(rate))
            except Exception:
                pass
        return stats

    def _dh_run_scene(self, preset: str = None):
        """开会: 场景可智能匹配, 参会人可按真实数据自动挑或老板指定, 后台线程跑。"""
        label = preset or self.dh_scene_var.get()
        stats = self._dh_real_stats()
        self.dh_last_stats = stats
        key = self._dh_scene_key(label, stats)
        who = self._dh_pick_who(stats)
        scene_label = dh_mod.SCENES.get(key, dh_mod.SCENES["standup"])[0]
        if self.dh_cast_var.get() == CAST_MODES[1] and self.dh_manual_cast:
            plan = dh_mod.make_cast(self.dh_manual_cast, "老板指定", key)
        else:
            plan = dh_mod.auto_cast(key, stats, stats.get("goal", ""), who=who)
        self.dh_cast_plan = plan
        self.dh_cast_hint.configure(
            text=f"{scene_label} · {len(plan['ids'])}人参会：" + dh_mod.cast_summary(plan))
        self._dh_refresh_cast_tags()
        self.dh_status.configure(text=f"{scene_label}（{len(plan['ids'])}人）进行中…")
        def worker():
            try:
                cfg = dh_mod.load_cfg()
                msgs = dh_mod.run_scene(key, self.dh_round, stats, who=who,
                                        use_llm=True, cfg=cfg, cast=plan)
                for m in msgs:
                    self.dh_chat_log.append(m)
                self._emit("dh_done", msgs)
            except Exception as e:
                self._emit("dh_err", str(e))
        threading.Thread(target=worker, daemon=True).start()

    def _dh_standup(self):
        """兼容旧入口: 等同于开晨会。"""
        self._dh_run_scene(preset="🌅 晨会")

    def _dh_send(self):
        text = self.dh_say.get().strip()
        if not text:
            return
        self.dh_say.delete("0", "end")

        def _all_pending():
            out = []
            try:
                out += list(company_mod.pending_tasks())
            except Exception:
                pass
            try:
                import digital_employee as de
                out += list(de.pending_tasks())
            except Exception:
                pass
            return out

        def worker():
            try:
                cfg = dh_mod.load_cfg()
                # 老板发话走决策引擎: 数据质询(真实数据回答)/一句话派活/批准驳回闸门/争论拍板
                stats = self._dh_real_stats()
                msgs, v, eff = dh_mod.boss_rule(text, pending=_all_pending(), cfg=cfg,
                                                use_llm=True, stats=stats)
                for m in msgs:
                    self.dh_chat_log.append(m)
                self._emit("dh_done", msgs)
                kind = eff.get("kind", "")
                if kind == "query":
                    self._emit("dh_log", f"数据质询: {eff['detail'][:50]}")
                elif kind == "task":
                    self._emit("dh_log", f"派活: {eff['detail'][:50]}")
                elif v.action != "chat":
                    self._emit("dh_log", f"拍板[{v.source}] {v.action}: {eff['detail'][:50]}")
            except Exception as e:
                self._emit("dh_err", str(e))
        threading.Thread(target=worker, daemon=True).start()

    def _dh_clear(self):
        if not messagebox.askyesno("确认", "清空工作群所有对话记录?"):
            return
        self._dh_stop_play()
        self.dh_chat_log.clear()
        self._dh_render_recent()
        self.dh_msg_count.configure(text="0 条消息")
        self.dh_status.configure(text="已清空")

    def _dh_run_day(self):
        goal = self.dh_goal.get().strip() or (
            (company_mod.current_goal() or {}).get("text") if company_mod.current_goal() else None
        ) or "把净利提到15%"
        self.dh_status.configure(text="公司运转中…")
        def emit(level, text):
            self._emit("dh_log", f"[{str(level).upper():5s}] {text}")
        def worker():
            try:
                ctx = {
                    "products": getattr(self, "products", []),
                    "orders": getattr(self, "orders", []),
                    "config": getattr(self, "config", None),
                    "cost_map": getattr(self, "cost_map", {}),
                    "ad_rows": getattr(self, "ad_rows", []),
                    "finance_result": getattr(self, "fin_result", None),
                    "competitor_result": getattr(self, "comp_result", None),
                    "cs_chat_rows": getattr(self, "cs_chat_rows", []),
                }
                res = company_mod.run_cycle(ctx, progress=emit)
                # 用真实决策/待办驱动数字人对话
                st = company_mod.load_state()
                decisions = st.get("decisions", [])[-6:]
                tasks = __import__("digital_employee").pending_tasks()
                stats = {}
                if getattr(self, "fin_result", None):
                    s = self.fin_result.get("summary", {}) if isinstance(self.fin_result, dict) else {}
                    stats["negative_rate"] = "—"
                msgs = dh_mod.simulate_day(
                    goal, self.dh_round, decisions, tasks, stats,
                    use_llm=False, log=self.dh_chat_log)
                self.dh_round += 1
                self._emit("dh_done", msgs)
            except Exception as e:
                self._emit("dh_log", f"[ERROR] 运转失败: {e}")
                self._emit("dh_done", None)
        threading.Thread(target=worker, daemon=True).start()

    def _tab_brief(self):
        f = self.tabs.tab("全店早报")
        self._hint(f, "📰 一句话汇总全店经营状况(订单/广告/财务/竞品/库存/客服)并列出今日优先待办。"
                      "只读聚合, 不抓取、不修改任何数据; 数据来自各功能页已导入的内容。", "info")
        top = self._section(f, "全店经营早报", "老板视角 · 全店体检 + 今日待办", "purple")
        self._btn(top, "📰 生成早报", self._run_brief, "purple", 130)
        self._btn(top, "问 AI 助手", lambda: self._ai_quick("今日待办"), "blue", 110)
        brief_status = ctk.CTkLabel(top, text="数据来自已导入模块; 缺数据的模块会标注『待导入』",
                                    font=F(11), text_color=UI_MUTED)
        brief_status.pack(side="left", padx=8)
        self.brief_text = ctk.CTkTextbox(f, font=F(12), wrap="word")
        self.brief_text.pack(fill="both", expand=True, padx=16, pady=(10, 14))

    def _run_brief(self):
        self.brief_text.delete("1.0", "end")
        self.brief_text.insert("1.0", "正在聚合全店数据…")
        def worker():
            try:
                ctx = {
                    "products": self.products, "orders": self.orders,
                    "config": self.config,
                    "ad_rows": getattr(self, "ad_rows", []),
                    "finance_result": getattr(self, "fin_result", None),
                    "competitor_result": getattr(self, "comp_result", None),
                    "cs_chat_rows": getattr(self, "cs_chat_rows", []),
                }
                res = daily_brief_mod.build(ctx)
                self._emit("brief_result", daily_brief_mod.render_report(res))
            except Exception as e:
                self._emit("brief_result", f"生成早报出错: {e}")
        threading.Thread(target=worker, daemon=True).start()

    # ===== Tab 文案体检 (复用合规护栏, 纯只读扫描) =====
    def _tab_audit(self):
        f = self.tabs.tab("文案体检")
        self._hint(f, "🛡 上架前扫一遍: 广告法极限词 / 虚假承诺 / 平台违禁词, 给出安全替换文案。"
                      "叠加语义等价检测(最好→最佳/首选/顶级)和你的私有活清单。"
                      "纯本地规则扫描, 不修改商品; 替换仅供参考, 上架前请人工复核。", "danger")
        top = self._section(f, "文案体检", "可手动粘贴文案, 或一键扫描全部已采集商品", "orange")
        self._btn(top, "🔍 扫描已采集商品", self._run_audit_products, "orange", 150)
        self._btn(top, "📝 体检下方文案", self._run_audit_manual, "blue", 130)
        self._btn(top, "问 AI 助手", self._audit_ask_ai, "ghost", 110)
        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(2, 0))
        self._btn(bar, "🔒 生成活清单", self._create_active_words, "ghost", 118)
        self._btn(bar, "➕ 记录驳回词", self._add_active_word, "orange", 118)
        self._btn(bar, "🔄 重载活清单", self._reload_active_words, "blue", 118)
        self._btn(bar, "📄 打开活清单", self._open_active_words, "ghost", 118)
        self.audit_active_label = ctk.CTkLabel(
            f, text="", font=F(11), text_color=UI_TEXT, anchor="w", justify="left")
        self.audit_active_label.pack(fill="x", padx=16, pady=(0, 2))
        self._refresh_active_label()
        ctk.CTkLabel(f, text="手动文案(一行一条, 可粘贴标题/卖点/详情):",
                     font=F(12, True), text_color=UI_TEXT).pack(anchor="w", padx=16, pady=(8, 2))
        self.audit_input = ctk.CTkTextbox(f, height=120, font=F(12), wrap="word")
        self.audit_input.pack(fill="x", padx=16, pady=(0, 6))
        self.audit_text = ctk.CTkTextbox(f, font=F(12), wrap="word")
        self.audit_text.pack(fill="both", expand=True, padx=16, pady=(0, 14))

    def _run_audit_products(self):
        if not self.products:
            messagebox.showinfo("提示", "还没有采集商品。请先采集 1688 货源, 或在上方粘贴文案手动体检。")
            return
        results = listing_audit_mod.audit_products(self.products)
        sm = listing_audit_mod.summarize(results)
        self.audit_text.delete("1.0", "end")
        self.audit_text.insert("1.0", listing_audit_mod.render_report(results, sm))
        self._refresh_active_label()
        self._set_status(f"✅ 文案体检完成: {sm['total']} 条, 高风险 {sm['high']} 条, "
                         f"语义等价 {sm['semantic_hits']} 处")

    def _run_audit_manual(self):
        lines = [x.strip() for x in self.audit_input.get("1.0", "end").splitlines() if x.strip()]
        if not lines:
            messagebox.showinfo("提示", "请先在上方粘贴要体检的文案")
            return
        results = [listing_audit_mod.audit_text(t, f"文案{i+1}") for i, t in enumerate(lines)]
        sm = listing_audit_mod.summarize(results)
        self.audit_text.delete("1.0", "end")
        self.audit_text.insert("1.0", listing_audit_mod.render_report(results, sm))
        self._refresh_active_label()
        self._set_status(f"✅ 文案体检完成: {sm['total']} 条, 高风险 {sm['high']} 条, "
                         f"语义等价 {sm['semantic_hits']} 处")

    def _audit_ask_ai(self):
        text = self.audit_input.get("1.0", "end").strip().splitlines()
        if text and text[0].strip():
            self._ai_quick("合规检查: " + text[0].strip())
        else:
            self._ai_quick("文案体检")

    # ---------- 私有活清单: 只在本机读写, 不入库不上传 ----------
    def _refresh_active_label(self):
        label = getattr(self, "audit_active_label", None)
        if label is None:
            return
        st = active_words_mod.stats()
        if st["error"]:
            msg = (f"🔒 私有活清单: 未创建 — 点『生成活清单』开始记录你的被驳回词 "
                   f"({st['path']})") if not st["exists"] else f"⚠ 私有活清单: {st['error']}"
            color = UI_ORANGE if not st["exists"] else UI_RED
        else:
            msg = (f"🔒 私有活清单: 已加载 {st['loaded']} 条 — 命中会标注『私有活清单』, "
                   f"数据只在本机, 不入库不上传")
            color = UI_GREEN
        label.configure(text=msg, text_color=color)

    def _create_active_words(self):
        ok, msg = active_words_mod.create_template()
        self._refresh_active_label()
        (messagebox.showinfo if ok else messagebox.showwarning)("私有活清单", msg)

    def _add_active_word(self):
        term = simpledialog.askstring("记录驳回词", "输入被平台驳回/被罚过的词：", parent=self)
        if term is None:
            return
        term = term.strip()
        if not term:
            return
        ok, msg = active_words_mod.append_word(term, source="GUI 手工记录")
        self._refresh_active_label()
        if ok:
            self._set_status(f"✅ {msg}")
        else:
            messagebox.showwarning("私有活清单", msg)

    def _reload_active_words(self):
        active_words_mod.load(force=True)
        st = active_words_mod.stats()
        self._refresh_active_label()
        self._set_status(f"✅ 私有活清单已重载: {st['loaded']} 条")

    def _open_active_words(self):
        st = active_words_mod.stats()
        p = Path(st["path"])
        if not p.exists():
            ok, msg = active_words_mod.create_template()
            if not ok:
                messagebox.showerror("打开活清单", msg)
                return
            p = Path(active_words_mod.stats()["path"])
        try:
            os.startfile(str(p))
        except Exception as exc:
            messagebox.showerror("打开活清单", f"无法打开: {exc}\n路径: {p}")

    # ---------- 统一布局组件 ----------
    def _btn(self, parent, text, command, tone="blue", width=110):
        """统一按钮: 按功能配色, 自动排布(不再逐条写 pack)。"""
        pal = {
            "blue":   (UI_BLUE,   UI_BLUE_D,  "#ffffff"),
            "purple": (UI_PURPLE, "#6d28d9", "#ffffff"),
            "green":  (UI_GREEN,  "#0b7a43", "#ffffff"),
            "orange": (UI_ORANGE, "#bd6a08", "#ffffff"),
            "red":    (UI_RED,    "#b73333", "#ffffff"),
            "ghost":  ("#eef3fb", "#dbe6f5", UI_TEXT),
        }.get(tone, (UI_BLUE, UI_BLUE_D, "#ffffff"))
        b = ctk.CTkButton(parent, text=text, width=width, height=32, font=F(12),
                          corner_radius=8, fg_color=pal[0], hover_color=pal[1],
                          text_color=pal[2], command=command)
        b.pack(side="left", padx=5, pady=7)
        return b

    def _section(self, parent, title, subtitle="", tone="blue"):
        """功能分区: 彩色标题条 + 白色操作/内容容器。返回容器。"""
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        wrap.pack(fill="x", padx=14, pady=(10, 2))
        h = ctk.CTkFrame(wrap, fg_color="transparent")
        h.pack(fill="x")
        ctk.CTkFrame(h, width=4, height=18, fg_color=TONE.get(tone, UI_BLUE),
                     corner_radius=2).pack(side="left", padx=(0, 9))
        ctk.CTkLabel(h, text=title, font=F(13, True), text_color=UI_TEXT).pack(side="left")
        if subtitle:
            ctk.CTkLabel(h, text=subtitle, font=F(11), text_color=UI_MUTED).pack(side="left", padx=12)
        bar = ctk.CTkFrame(wrap, fg_color=UI_CARD, corner_radius=10,
                           border_width=1, border_color=UI_BORDER)
        bar.pack(fill="x", pady=(7, 0))
        return bar

    def _section_label(self, parent, title, subtitle="", tone="green"):
        """只要标题条(表格/内容区上方), 不创建容器。"""
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        wrap.pack(fill="x", padx=14, pady=(10, 3))
        h = ctk.CTkFrame(wrap, fg_color="transparent")
        h.pack(fill="x")
        ctk.CTkFrame(h, width=4, height=18, fg_color=TONE.get(tone, UI_BLUE),
                     corner_radius=2).pack(side="left", padx=(0, 9))
        ctk.CTkLabel(h, text=title, font=F(13, True), text_color=UI_TEXT).pack(side="left")
        if subtitle:
            ctk.CTkLabel(h, text=subtitle, font=F(11), text_color=UI_MUTED).pack(side="left", padx=12)
        return wrap

    def _hint(self, parent, text, tone="info"):
        """说明/警示卡片(替代原来挤在角落的小灰字)。"""
        pal = {"info": (UI_SOFT, UI_BLUE), "warn": (UI_SOFT_WARN, "#b45309"),
               "danger": (UI_SOFT_RED, UI_RED), "ok": (UI_SOFT_GRN, UI_GREEN)}
        bg, fg = pal.get(tone, pal["info"])
        box = ctk.CTkFrame(parent, fg_color=bg, corner_radius=9)
        box.pack(fill="x", padx=14, pady=(4, 2))
        ctk.CTkLabel(box, text=text, font=F(11), text_color=fg, wraplength=1200,
                     justify="left", anchor="w").pack(fill="x", padx=14, pady=9)
        return box

    def _info_card(self, parent, initial="", min_h=90):
        """底部详情卡片: 占满剩余空间, 让表格不再『一头独大』。"""
        card = ctk.CTkFrame(parent, fg_color=UI_CARD, corner_radius=10,
                            border_width=1, border_color=UI_BORDER)
        card.pack(fill="both", expand=True, padx=14, pady=(6, 14))
        lab = ctk.CTkLabel(card, text=initial, font=F(12), text_color=UI_TEXT,
                           justify="left", anchor="nw", wraplength=1180)
        lab.pack(fill="both", expand=True, padx=16, pady=13)
        return lab

    def _scroll_card(self, parent, initial="", height=86):
        """固定高度、内部可滚动的报告卡片: 长文本不再撑开页面把表格推出视口。

        返回 ScrollText, 兼容 .configure(text=...) 调用方式, 调用方无需改动。
        """
        card = ctk.CTkFrame(parent, fg_color=UI_CARD, corner_radius=10,
                            border_width=1, border_color=UI_BORDER)
        card.pack(fill="x", padx=14, pady=(6, 8))
        box = ScrollText(card, height=height, font=F(12), wrap="word",
                         fg_color=UI_CARD, text_color=UI_TEXT,
                         scrollbar_button_color="#c9d6ea",
                         scrollbar_button_hover_color="#9db4d4")
        box.pack(fill="x", padx=8, pady=8)
        box.insert("1.0", initial)
        # 让全局右键复制菜单也覆盖到这个文本框
        try:
            text_menu.install(box)
        except Exception:
            pass
        return box

    # ===== Tab 1 选品评分 =====
    def _tab_select(self):
        f = self.tabs.tab("选品评分")
        top = self._section(f, "① 货源导入与采集", "导入 1688 货源 → 抓推流词 → 自动评分排序", "blue")
        self._btn(top, "导入1688缓存", lambda: self._run_bg(self._load_cache, "导入1688缓存"), "blue", 124)
        self._btn(top, "导入JSON", self._load_json, "ghost", 92)
        self._btn(top, "导入商品CSV", self._load_prod_csv, "ghost", 110)
        self._btn(top, "采集1688链接", self._open_collector, "purple", 124)
        self._btn(top, "抓推流词并优化", self._fetch_suggest, "purple", 134)
        self._btn(top, "刷新评分", self._render_select, "green", 96)
        self._btn(top, "档次设置", self._open_tier_dialog, "ghost", 92)
        self._hint(f, "提示：导入后自动评分；「抓推流词并优化」会抓取拼多多下拉词并改进标题。"
                      "表格按档次和分数排序，可筛选档次，单击一行查看该商品明细。", "info")
        self._section_label(f, "② 选品评分结果（按档次分组）", "颜色区分档次，末列标明推荐/不鼓励上架", "green")

        filt = ctk.CTkFrame(f, fg_color="transparent")
        filt.pack(fill="x", padx=14, pady=(2, 2))
        ctk.CTkLabel(filt, text="档次筛选", font=F(11, True),
                     text_color=UI_MUTED).pack(side="left", padx=(0, 6))
        self.select_tier_filter = ctk.CTkComboBox(
            filt, width=150, height=30, font=F(11),
            values=_tier_filter_values(), command=lambda _v: self._render_select())
        self.select_tier_filter.pack(side="left", padx=(0, 10))
        self.select_summary = ctk.CTkLabel(
            filt, text="各档数量：—", font=F(11), text_color=UI_MUTED, anchor="w")
        self.select_summary.pack(side="left", fill="x", expand=True)

        cols = ["等级", "综合分", "商品ID", "标题", "成本", "建议售价", "单件净利", "净利率%", "类目", "上架建议"]
        self.t_select = Table(f, cols,
                              widths=[76, 68, 104, 300, 68, 84, 84, 70, 82, 104], height=12)
        self.t_select.frame.pack(fill="both", expand=False, padx=14, pady=(2, 4))
        self.t_select.tree.bind("<<TreeviewSelect>>", self._on_select_row)
        self.select_detail = self._info_card(f, "👆 在上面表格单击任一行，这里会显示该商品的完整评分依据与明细。")

    def _load_cache(self):
        self.products = loader.load_from_cyj_cache()
        self._emit("loaded", f"缓存导入 {len(self.products)} 个")

    def _load_json(self):
        p = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if p:
            self.products = loader.load_from_json_file(p)
            self._emit("loaded", f"JSON导入 {len(self.products)} 个")

    def _load_prod_csv(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if p:
            self.products = loader.load_from_csv(p)
            self._emit("loaded", f"CSV导入 {len(self.products)} 个")

    def _restore_collected(self):
        """启动时自动恢复上次『采集1688链接』的结果(collected_1688.json),
        避免重开工作台后已采集的商品丢失; 没有该文件则提示先导入/采集。"""
        try:
            p = (ROOT / "data" / "collected_1688.json").as_posix()
            if os.path.exists(p):
                prods = loader.load_from_json_file(p)
                if prods:
                    self.products = prods
                    # 旧版采集器只存了主图+规格名, 缺 SKU 组合/详情图; 明确提示升级,
                    # 避免用户拿旧数据上架却发现「没搬全」。
                    try:
                        raw = json.load(open(p, encoding="utf-8"))
                        stale = sum(1 for d in raw if isinstance(d, dict)
                                    and (not d.get("sku_combos") or not d.get("detail_images")))
                    except Exception:
                        stale = 0
                    msg = f"已自动恢复上次采集 {len(prods)} 个(来自 data/collected_1688.json)"
                    if stale:
                        msg += (f" ｜ ⚠ {stale} 条商品缺 SKU 组合/详情图(数据不全, 非程序旧版), "
                                "登录态有效时可到『上架导出』点『升级旧采集数据』重采补齐")
                    self._emit("loaded", msg)
                    return
        except Exception:
            pass
        self._set_status("就绪。请先到『选品评分』导入 1688 货源, 或点『采集1688链接』在线抓取。")

    def _render_select(self):
        self.t_select.clear()
        tiers = score_tiers.load_tiers()

        # 先统一打分，保证筛选、排序、汇总都用同一份分数
        for p in self.products:
            p.score = selector.score_product(p, self.config)

        self.select_summary.configure(
            text="各档数量：" + score_tiers.summary(
                self.products, lambda p: (p.score or {}).get("total", 0), tiers))

        wanted = self.select_tier_filter.get() if hasattr(self, "select_tier_filter") else "全部"
        rows = []
        for p in self.products:
            s = p.score
            tier = score_tiers.classify(s["total"], tiers)
            if wanted != "全部" and tier["label"] != wanted:
                continue
            rows.append((_tier_rank(tier["label"]), -float(s["total"]), p, s, tier))
        rows.sort(key=lambda x: (x[0], x[1]))

        for i, (_rank, _neg, p, s, tier) in enumerate(rows):
            g = tier["label"]
            tags = (g, "alt") if i % 2 else (g,)
            self.t_select.add([
                g, s["total"], p.item_id, p.title[:40], s["cost"],
                s["suggest_price"], s["net_profit"], s["net_margin"], s["category"],
                tier["advice"] or ("推荐上架" if tier["recommend"] else "不鼓励上架"),
            ], tag=tags)
        self._color_grades(self.t_select)

    def _color_grades(self, tbl):
        colors = _tier_colors()
        for it in tbl.tree.get_children():
            g = tbl.tree.item(it)["values"][0]
            tbl.tree.tag_configure(str(g), foreground=colors.get(str(g), "#666"))

    def _open_tier_dialog(self):
        """编辑评分档次：名称 / 最低分 / 上架建议 / 是否推荐。"""
        dlg = ctk.CTkToplevel(self)
        dlg.title("评分档次设置")
        dlg.geometry("620x520")
        dlg.minsize(580, 460)
        dlg.transient(self)
        dlg.grab_set()

        ctk.CTkLabel(dlg, text="按综合分从高到低排列；最后一档自动作为 0 分兜底。",
                     font=F(12), text_color=UI_MUTED).pack(anchor="w", padx=18, pady=(14, 6))
        box = ctk.CTkScrollableFrame(dlg, fg_color=UI_SOFT)
        box.pack(fill="both", expand=True, padx=18, pady=4)

        tiers = score_tiers.load_tiers()
        vars_list = []
        for idx, t in enumerate(tiers):
            row = ctk.CTkFrame(box, fg_color=UI_CARD, corner_radius=10,
                               border_width=1, border_color=UI_BORDER)
            row.pack(fill="x", padx=6, pady=6)
            head = ctk.CTkFrame(row, fg_color="transparent")
            head.pack(fill="x", padx=10, pady=(8, 2))
            ctk.CTkLabel(head, text=f"档次 {idx + 1}", font=F(12, True),
                         text_color=t["color"]).pack(side="left")

            line = ctk.CTkFrame(row, fg_color="transparent")
            line.pack(fill="x", padx=10, pady=3)
            ctk.CTkLabel(line, text="名称", width=52, font=F(11),
                         text_color=UI_MUTED).pack(side="left")
            e_name = ctk.CTkEntry(line, width=120, font=F(11))
            e_name.insert(0, t["label"]); e_name.pack(side="left", padx=(0, 10))
            ctk.CTkLabel(line, text="最低分", width=58, font=F(11),
                         text_color=UI_MUTED).pack(side="left")
            e_min = ctk.CTkEntry(line, width=70, font=F(11))
            e_min.insert(0, str(int(t["min"]))); e_min.pack(side="left", padx=(0, 10))
            ctk.CTkLabel(line, text="建议", width=40, font=F(11),
                         text_color=UI_MUTED).pack(side="left")
            e_advice = ctk.CTkEntry(line, width=150, font=F(11))
            e_advice.insert(0, t["advice"]); e_advice.pack(side="left", padx=(0, 10))
            var_rec = ctk.BooleanVar(value=bool(t["recommend"]))
            ctk.CTkCheckBox(line, text="推荐上架", variable=var_rec,
                            font=F(11)).pack(side="left")
            vars_list.append((t["key"], e_name, e_min, e_advice, var_rec, t["color"]))

        def do_save():
            new = []
            for key, e_name, e_min, e_advice, var_rec, color in vars_list:
                try:
                    mn = float(e_min.get())
                except ValueError:
                    messagebox.showerror("参数错误", "最低分必须是数字", parent=dlg)
                    return
                new.append({"key": key, "label": e_name.get().strip() or key,
                            "min": mn, "advice": e_advice.get().strip(),
                            "recommend": bool(var_rec.get()), "color": color})
            score_tiers.save_tiers(new)
            self.select_tier_filter.configure(values=_tier_filter_values())
            self.select_tier_filter.set("全部")
            if hasattr(self, "listing_tier_combo"):
                self.listing_tier_combo.configure(values=_tier_listing_values())
                self.listing_tier_combo.set("全部")
            self._render_select()
            if hasattr(self, "t_listing") and self._listings:
                self._render_listing_table()
            self._set_status("评分档次已保存，评分页/上架清单已按新档次刷新")
            dlg.destroy()

        btns = ctk.CTkFrame(dlg, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=12)
        ctk.CTkButton(btns, text="保存并应用", width=130, font=F(12),
                      command=do_save).pack(side="right", padx=6)
        ctk.CTkButton(btns, text="取消", width=90, font=F(12),
                      command=dlg.destroy).pack(side="right", padx=6)
        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)

    def _on_select_row(self, ev):
        v = self.t_select.selected()
        if not v:
            return
        item_id = v[2]
        p = next((x for x in self.products if x.item_id == item_id), None)
        if not p:
            return
        s = p.score or selector.score_product(p, self.config)
        detail = (f"【{s['grade']}】综合{s['total']}  |  进货¥{s['cost_price']} + 进货运费¥{s['inbound_shipping']}"
                  f" + 发货¥{s['outbound_shipping']}  →  建议售价 ¥{s['suggest_price']}\n"
                  f"单件净利 ¥{s['net_profit']} ({s['net_margin']}%)  |  佣金率 {s['commission_rate']*100:.1f}%  |  需求信号 {s['demand_level']}\n"
                  f"建议: {' ; '.join(s['notes']) or '无明显风险'}")
        self.select_detail.configure(text=detail)

    # ===== Tab 2 标题优化 =====
    def _tab_title(self):
        f = self.tabs.tab("标题优化")
        top = self._section(f, "① 选择商品与操作", "推流词会参与标题重组，可随时微调", "blue")
        ctk.CTkLabel(top, text="选择商品", font=F(12, True), text_color=UI_TEXT).pack(side="left", padx=(14, 4))
        self.title_picker = ctk.CTkComboBox(top, width=360, height=32, font=F(12),
                                            values=[], command=self._on_title_pick)
        self.title_picker.pack(side="left", padx=6, pady=7)
        self._btn(top, "重新优化", self._reopt_title, "ghost", 96)
        self._btn(top, "复制推荐标题", self._copy_best_title, "green", 122)

        # 就近进度区(不用去顶部状态栏盲等)
        prog_f = ctk.CTkFrame(f, fg_color=UI_CARD, corner_radius=10,
                              border_width=1, border_color=UI_BORDER)
        prog_f.pack(fill="x", padx=14, pady=(6, 2))
        self.title_prog = ctk.CTkProgressBar(prog_f, height=12, corner_radius=6,
                                             fg_color="#e7eef9", progress_color=UI_BLUE)
        self.title_prog.set(0)
        self.title_prog.pack(side="left", fill="x", expand=True, padx=(14, 10), pady=11)
        self.title_prog_label = ctk.CTkLabel(
            prog_f, text="空闲 · 在「选品评分」点『抓推流词并优化』后可在此微调",
            font=F(11), text_color=UI_MUTED, anchor="w")
        self.title_prog_label.pack(side="right", padx=12)

        # 主体: 左推流词 / 右标题结果(两张独立卡片, 分区清晰)
        body = ctk.CTkFrame(f, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=(8, 14))
        body.grid_columnconfigure(0, weight=1, uniform="cols")
        body.grid_columnconfigure(1, weight=1, uniform="cols")
        body.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(body, fg_color=UI_CARD, corner_radius=10,
                            border_width=1, border_color=UI_BORDER)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        ctk.CTkLabel(left, text="② 推流词管理", font=F(13, True),
                     text_color=UI_TEXT).pack(anchor="w", padx=14, pady=(12, 2))
        ctk.CTkLabel(left, text="✅ 保留（双击移除，会进入标题）", font=F(12, True),
                     text_color=UI_GREEN).pack(anchor="w", padx=14, pady=(6, 2))
        self.t_kept = Table(left, ["推流词"], widths=[300], height=7)
        self.t_kept.frame.pack(fill="x", padx=10, pady=2)
        ctk.CTkLabel(left, text="🗑 已剔除（双击回捞）", font=F(12, True),
                     text_color=UI_RED).pack(anchor="w", padx=14, pady=(12, 2))
        self.t_dropped = Table(left, ["推流词", "相关性分"], widths=[220, 100], height=7)
        self.t_dropped.frame.pack(fill="x", padx=10, pady=2)

        right = ctk.CTkFrame(body, fg_color=UI_CARD, corner_radius=10,
                             border_width=1, border_color=UI_BORDER)
        right.grid(row=0, column=1, sticky="nsew", padx=(7, 0))
        ctk.CTkLabel(right, text="③ 标题优化结果", font=F(13, True),
                     text_color=UI_TEXT).pack(anchor="w", padx=14, pady=(12, 4))
        rec = ctk.CTkFrame(right, fg_color=UI_SOFT, corner_radius=10,
                           border_color=UI_BLUE, border_width=1)
        rec.pack(fill="x", padx=12, pady=4)
        ctk.CTkLabel(rec, text="🏆 优先推荐（综合分最高，建议直接上架）",
                     font=F(12, True), text_color=UI_BLUE_D).pack(anchor="w", padx=12, pady=(10, 3))
        self.title_rec_title = ctk.CTkLabel(rec, text="（请选择商品）", font=F(16, True),
                                            wraplength=520, justify="left", anchor="w",
                                            text_color=UI_TEXT)
        self.title_rec_title.pack(anchor="w", padx=12, pady=(0, 4))
        self.title_rec_meta = ctk.CTkLabel(rec, text="", font=F(11), text_color=UI_MUTED,
                                           wraplength=520, justify="left", anchor="w")
        self.title_rec_meta.pack(anchor="w", padx=12, pady=(0, 8))
        ctk.CTkButton(rec, text="复制推荐标题", width=124, height=30, font=F(12),
                      corner_radius=8, fg_color=UI_GREEN, hover_color="#0b7a43",
                      command=self._copy_best_title).pack(anchor="e", padx=12, pady=(0, 10))

        ctk.CTkLabel(right, text="📋 备用标题（双击可提为优先推荐）", font=F(12, True),
                     text_color=UI_TEXT).pack(anchor="w", padx=14, pady=(10, 3))
        self.title_backup = ctk.CTkScrollableFrame(right, height=170, fg_color="#f8fbff",
                                                   corner_radius=8)
        self.title_backup.pack(fill="both", expand=True, padx=12, pady=(2, 6))
        self.title_hint = ctk.CTkLabel(right, text="", font=F(11), text_color=UI_RED,
                                       wraplength=520, justify="left")
        self.title_hint.pack(anchor="w", padx=14, pady=(0, 10))

        self.t_kept.tree.bind("<Double-1>", lambda e: self._move_term("kept"))
        self.t_dropped.tree.bind("<Double-1>", lambda e: self._move_term("dropped"))

    def _rebuild_title_picker(self):
        vals = [f"{p.item_id} | {p.title[:24]}" for p in self.products]
        self.title_picker.configure(values=vals)
        if vals:
            self.title_picker.set(vals[0])
            self._on_title_pick(vals[0])

    def _on_title_pick(self, key):
        if not key:
            return
        item_id = key.split("|")[0].strip()
        p = next((x for x in self.products if x.item_id == item_id), None)
        if not p:
            return
        self.selected_item = p
        terms = self.terms_map.get(item_id, [])
        dropped = self.drop_map.get(item_id, [])
        self.t_kept.clear()
        for t in terms:
            self.t_kept.add([t])
        self.t_dropped.clear()
        for t, sc in dropped:
            self.t_dropped.add([t, sc])
        self._render_title_preview()

    def _move_term(self, src):
        if src == "kept":
            v = self.t_kept.selected()
            if not v:
                return
            self.t_kept.tree.delete(self.t_kept.tree.selection()[0])
            self.t_dropped.add([v[0], "回捞"])
        else:
            v = self.t_dropped.selected()
            if not v:
                return
            self.t_dropped.tree.delete(self.t_dropped.tree.selection()[0])
            self.t_kept.add([v[0]])
        self._render_title_preview()

    def _render_title_preview(self, prefer=None):
        p = self.selected_item
        if not p:
            return
        kept = [r[0] for r in self.t_kept.rows()]
        self.terms_map[p.item_id] = kept
        dropped = [r[0] for r in self.t_dropped.rows()]
        self.drop_map[p.item_id] = [(t, "") for t in dropped]
        # 清空旧备用卡片
        for w in list(self.title_backup.winfo_children()):
            w.destroy()
        try:
            import title_opt
            r = title_opt.optimize(p, extra_terms=kept)
            cands = r.get("candidates", []) or []
            if prefer and cands:
                cands.sort(key=lambda x: (x["title"] != prefer, -x["score"]))
            if not cands:
                self._best_title = p.title
                self.title_rec_title.configure(text=p.title)
                self.title_rec_meta.configure(text="（无候选，已用原标题）")
                self.title_hint.configure(text="")
                return
            best = cands[0]
            self._best_title = best["title"]
            self.title_rec_title.configure(text=best["title"])
            bd = best.get("breakdown", {}) or {}
            self.title_rec_meta.configure(
                text=f"综合评分 {best['score']}　|　" + "　".join(f"{k}:{v}" for k, v in bd.items()))
            # 备用: 其余候选, 每条一张小卡片
            for c in cands[1:]:
                self._add_backup_card(c)
            # 提示 / 建议
            advice = list(r.get("advice") or [])
            if not kept and not dropped:
                advice = [
                    "⚠ 当前未抓取推流词，以上仅按原标题重组，没有注入拼多多爆款下拉词。",
                    "   若要真正优化：回『选品评分』页点『抓推流词并优化』，跑完再来本页微调保留/剔除词。",
                ] + advice
            self.title_hint.configure(text=("\n".join(advice)) if advice else "")
        except Exception as e:
            self._best_title = ""
            self.title_rec_title.configure(text="优化失败")
            self.title_rec_meta.configure(text=str(e))
            self.title_hint.configure(text="")

    def _add_backup_card(self, c):
        card = ctk.CTkFrame(self.title_backup, fg_color="#ffffff", corner_radius=9,
                            border_color=UI_BORDER, border_width=1)
        card.pack(fill="x", padx=5, pady=4)
        head = ctk.CTkLabel(card, text=f"[{c['score']}] {c['label']}", font=F(11, True),
                            text_color=UI_BLUE, width=140, anchor="w")
        head.pack(side="left", padx=10, pady=9)
        body = ctk.CTkLabel(card, text=c["title"], font=F(12), text_color=UI_TEXT,
                            wraplength=340, justify="left", anchor="w")
        body.pack(side="left", fill="x", expand=True, padx=6, pady=9)
        btn = ctk.CTkButton(card, text="复制", width=58, height=28, font=F(11),
                            corner_radius=7, fg_color=UI_GREEN, hover_color="#0b7a43",
                            command=lambda t=c["title"]: self._copy_text(t))
        btn.pack(side="right", padx=8, pady=8)
        # 双击整卡 / 标题 / 头部 均可设为优先推荐
        for wgt in (card, head, body):
            wgt.bind("<Double-1>", lambda e, t=c["title"]: self._promote(t))

    def _promote(self, title):
        if self.selected_item:
            self._render_title_preview(prefer=title)
            self._set_status("已将该标题设为优先推荐")

    def _copy_text(self, txt):
        if txt:
            try:
                self.clipboard_clear()
                self.clipboard_append(txt)
                self._set_status("已复制标题到剪贴板")
            except Exception:
                self._set_status("复制失败(剪贴板不可用)")

    def _copy_best_title(self):
        if not getattr(self, "_best_title", ""):
            self._render_title_preview()
        txt = getattr(self, "_best_title", "") or (self.selected_item.title if self.selected_item else "")
        if txt:
            try:
                self.clipboard_clear()
                self.clipboard_append(txt)
                self._set_status("已复制推荐标题到剪贴板")
            except Exception:
                self._set_status("复制失败(剪贴板不可用)")
        else:
            self._set_status("请先选择一个商品")

    def _reopt_title(self):
        if self.selected_item:
            self._render_title_preview()
            self._set_status("已按当前保留词重算标题")

    # ===== Tab 3 定价利润(核心) =====
    def _tab_price(self):
        f = self.tabs.tab("定价利润")
        self._hint(f, "逐商品利润拆解：售价 − 进货 − 进货运费 − 发货运费 − 佣金 − 支付费 = 净利。"
                      "单击表格任一行，可在下方「单品精算」里改参数即时重算。", "info")

        region = self._section(f, "① 运费区域", "切换偏远地区，观察运费对利润的冲击", "orange")
        ctk.CTkLabel(region, text="运费区域", font=F(12), text_color=UI_TEXT).pack(side="left", padx=(14, 4))
        self._price_region = ctk.CTkComboBox(region, width=220, height=32, font=F(12),
                                             values=["非偏远(默认)", "偏远(新疆/西藏/内蒙等)"],
                                             command=self._on_price_region)
        self._price_region.pack(side="left", padx=6, pady=7)
        self._price_region.set(self._price_province)
        self._btn(region, "查1688地区运费", self._probe_freight, "purple", 140)

        self._section_label(f, "② 逐商品利润明细", "表格可滚动；单击行载入下方精算区", "green")
        self.t_price = Table(f, ["商品ID", "标题", "进货", "进货运费", "发货运费", "佣金%",
                                 "建议售价", "单件净利", "净利率%"],
                             widths=[100, 260, 64, 80, 80, 64, 84, 84, 70], height=11)
        self.t_price.frame.pack(fill="both", expand=False, padx=14, pady=(2, 4))
        self.t_price.tree.bind("<<TreeviewSelect>>", self._on_price_row)

        edit = self._section(f, "③ 单品精算", "修改任一参数即时重算（失焦或回车生效）", "blue")
        self._pe = {}
        for i, (lab, key) in enumerate([("进货价¥", "cost"), ("进货运费¥", "inb"),
                                        ("发货运费¥", "out"), ("佣金率%", "cr"),
                                        ("目标净利率%", "tm"), ("建议售价¥", "sp")]):
            ctk.CTkLabel(edit, text=lab, font=F(11), text_color=UI_MUTED).grid(row=0, column=i, padx=7, pady=(9, 0))
            e = ctk.CTkEntry(edit, width=86, height=30, font=F(12), corner_radius=8)
            e.grid(row=1, column=i, padx=7, pady=(2, 4))
            e.bind("<FocusOut>", self._recalc_price)
            e.bind("<Return>", self._recalc_price)
            self._pe[key] = e
        for j, (lab, key) in enumerate([("重量kg", "wt"), ("其他费(包装)¥", "oth")]):
            ctk.CTkLabel(edit, text=lab, font=F(11), text_color=UI_MUTED).grid(row=2, column=j, padx=7)
            e = ctk.CTkEntry(edit, width=86, height=30, font=F(12), corner_radius=8)
            e.grid(row=3, column=j, padx=7, pady=(2, 9))
            e.bind("<FocusOut>", self._recalc_price)
            e.bind("<Return>", self._recalc_price)
            self._pe[key] = e
        b = ctk.CTkButton(edit, text="应用建议价", width=100, height=32, font=F(12),
                          corner_radius=8, fg_color=UI_GREEN, hover_color="#0b7a43",
                          command=self._apply_suggest)
        b.grid(row=2, column=4, rowspan=2, padx=12, pady=6, sticky="w")
        self.price_detail = self._info_card(f, "👆 单击上方表格任一行，这里显示完整的利润拆解与建议售价依据。")

    def _probe_freight(self):
        """探测 1688 各商品按收货地区计算的运费, 生成 JSON/CSV/HTML 报告。"""
        import os
        import threading
        import freight_1688

        dlg = ctk.CTkToplevel(self)
        dlg.configure(fg_color=UI_BG)
        dlg.title("1688 分地区运费规则")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(760, max(660, sw - 140))
        h = min(500, max(400, int((sh - 80) / 1.25)))
        dlg.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+16")
        dlg.transient(self)
        dlg.grab_set()

        # 按钮区最先固定到底部, 避免被日志框挤到屏幕外(1107 实测教训)
        btn_frame = ctk.CTkFrame(dlg, fg_color="transparent", height=52)
        btn_frame.pack(side="bottom", fill="x", padx=16, pady=(0, 12))
        btn_frame.pack_propagate(False)
        btn_close = ctk.CTkButton(btn_frame, text="关闭", width=100, height=36,
                                  font=F(12), corner_radius=8, fg_color="#e7eef9",
                                  hover_color="#d6e3f6", text_color=UI_TEXT)
        btn_close.pack(side="right", padx=6)
        btn_open = ctk.CTkButton(btn_frame, text="打开报告", width=110, height=36,
                                 font=F(12), corner_radius=8, state="disabled",
                                 fg_color=UI_GREEN, hover_color="#0b7a43")
        btn_open.pack(side="right", padx=6)
        btn_start = ctk.CTkButton(btn_frame, text="开始查询", width=120, height=36,
                                  font=F(13, True), corner_radius=8,
                                  fg_color=UI_BLUE, hover_color=UI_BLUE_D)
        btn_start.pack(side="right", padx=6)

        ctk.CTkLabel(dlg, text="按收货地址查询 1688 官方运费接口 · 会弹出浏览器，请勿手动关闭",
                     font=F(13, True), text_color=UI_TEXT).pack(anchor="w", padx=18, pady=(16, 2))
        status = ctk.CTkLabel(dlg, text="点「开始查询」后运行；只记录省市与运费，不保存收货人信息。",
                              font=F(11), text_color=UI_MUTED, anchor="w")
        status.pack(fill="x", padx=18, pady=(0, 8))
        txt = ctk.CTkTextbox(dlg, height=140, font=("Consolas", 11),
                             fg_color="#ffffff", corner_radius=10,
                             border_width=1, border_color=UI_BORDER)
        txt.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        txt.insert("0.0", "（等待开始…）\n")

        state = {"alive": True, "started": False}

        def log(msg):
            if not state["alive"]:
                return
            self._safe_ui(lambda: (txt.insert("end", str(msg) + "\n"), txt.see("end")))

        def set_status(s):
            if state["alive"]:
                self._safe_ui(lambda: status.configure(text=s))

        def open_report():
            p = str(freight_1688.OUT_HTML)
            if os.path.exists(p):
                try:
                    os.startfile(p)   # noqa: S606 - Windows 打开本地 HTML 报告
                except Exception:
                    import webbrowser
                    webbrowser.open("file:///" + p.replace("\\", "/"))

        def run():
            try:
                items = freight_1688._load_items()
                if not items:
                    raise RuntimeError("没有已采集的 1688 商品，请先采集链接")
                res = freight_1688.probe(items, max_addr=30, progress=log)
                s = freight_1688.export(res)
                def done():
                    if not state["alive"]:
                        return
                    btn_start.configure(state="normal", text="重新查询")
                    btn_open.configure(state="normal")
                    status.configure(text=(
                        f"✅ 完成：{s['items']} 个商品 / {s['records']} 条地区记录 / "
                        f"{s['provinces']} 个省级行政区；"
                        f"运费 ¥{s['fee_min']:g}~¥{s['fee_max']:g}，中位 ¥{s['fee_median']:g}"
                        if s["fee_min"] is not None else "完成，但未取到运费数据"))
                self._safe_ui(done)
            except Exception as e:
                def fail():
                    if not state["alive"]:
                        return
                    btn_start.configure(state="normal", text="重新查询")
                    status.configure(text="⚠ 查询失败：" + str(e)[:110])
                    txt.insert("end", "错误：" + repr(e) + "\n")
                self._safe_ui(fail)

        def do_start():
            if state["started"] or not state["alive"]:
                return
            state["started"] = True
            btn_start.configure(state="disabled", text="查询中…")
            btn_open.configure(state="disabled")
            set_status("正在启动浏览器并逐个切换收货地址，请稍候…")
            txt.insert("end", "▶ 已开始查询\n")
            threading.Thread(target=run, daemon=True).start()

        def do_close():
            state["alive"] = False
            dlg.destroy()

        btn_start.configure(command=do_start)
        btn_open.configure(command=open_report)
        btn_close.configure(command=do_close)
        dlg.protocol("WM_DELETE_WINDOW", do_close)

    def _render_price(self):
        self.t_price.clear()
        for i, p in enumerate(self.products):
            pb = pricing.suggest_price(p.price, p.express_fee, 0.0, self.config, category=p.category,
                                      weight_kg=p.weight_kg, province=self._price_province)
            p.pricing = pb.to_dict()
            cr = pricing.commission_rate_for(p.category)
            self.t_price.add([p.item_id, p.title[:32], p.price, p.express_fee,
                              pb.outbound_shipping, round(cr * 100, 1),
                              pb.revenue, pb.net_profit, pb.net_margin],
                             tag=("alt" if i % 2 else ""))

    def _on_price_row(self, ev):
        v = self.t_price.selected()
        if not v:
            return
        item_id = v[0]
        p = next((x for x in self.products if x.item_id == item_id), None)
        if not p:
            return
        pb = pricing.suggest_price(p.price, p.express_fee, 0.0, self.config, category=p.category,
                                  weight_kg=p.weight_kg, province=self._price_province)
        self._price_cur = p
        self._populate_price_edit(p, pb)

    def _populate_price_edit(self, p, pb):
        cr = pricing.commission_rate_for(p.category)
        self._pe["cost"].delete(0, "end"); self._pe["cost"].insert(0, p.price)
        self._pe["inb"].delete(0, "end"); self._pe["inb"].insert(0, p.express_fee)
        self._pe["out"].delete(0, "end"); self._pe["out"].insert(0, pb.outbound_shipping)
        self._pe["cr"].delete(0, "end"); self._pe["cr"].insert(0, round(cr * 100, 1))
        self._pe["tm"].delete(0, "end"); self._pe["tm"].insert(0, int(self.config.target_net_margin * 100))
        self._pe["sp"].delete(0, "end"); self._pe["sp"].insert(0, pb.revenue)
        self._pe["wt"].delete(0, "end"); self._pe["wt"].insert(0, p.weight_kg)
        self._pe["oth"].delete(0, "end"); self._pe["oth"].insert(0, self.config.default_other_fee)
        self._show_price_breakdown(pb, p)

    def _on_price_region(self, choice):
        self._price_province = choice
        if not self.products:
            return
        self._render_price()
        p = getattr(self, "_price_cur", None)
        if p:
            pb = pricing.suggest_price(p.price, p.express_fee, 0.0, self.config, category=p.category,
                                      weight_kg=p.weight_kg, province=self._price_province)
            self._populate_price_edit(p, pb)

    def _recalc_price(self, ev=None):
        p = getattr(self, "_price_cur", None)
        if not p:
            return
        try:
            cost = float(self._pe["cost"].get() or 0)
            inb = float(self._pe["inb"].get() or 0)
            out = float(self._pe["out"].get() or 0)
            cr = float(self._pe["cr"].get() or 0) / 100
            tm = float(self._pe["tm"].get() or 0) / 100
            sp = float(self._pe["sp"].get() or 0)
            wt = float(self._pe["wt"].get() or 0)
            oth = float(self._pe["oth"].get() or 0)
        except ValueError:
            return
        # 发货运费: 用户在编辑区清空/置0时, 按"重量×区域"模板重估
        if out <= 0:
            out = self.config.shipping.estimate(wt, self._price_province)
        # 若用户改了建议售价 → 复盘利润; 否则用目标净利率反算
        if ev and getattr(ev, "widget", None) is self._pe["sp"] and sp > 0:
            pb = pricing.compute_profit(cost, inb, sp, out, cr, self.config.payment_fee_rate, other_fee=oth)
        else:
            sp = pricing.price_for_target(cost, inb, out, cr, self.config.payment_fee_rate,
                                         other_fee=oth, target_margin=tm)
            self._pe["sp"].delete(0, "end"); self._pe["sp"].insert(0, sp)
            pb = pricing.compute_profit(cost, inb, sp, out, cr, self.config.payment_fee_rate, other_fee=oth)
        p.pricing = pb.to_dict()
        self._show_price_breakdown(pb, p)
        self._render_price()

    def _apply_suggest(self):
        if getattr(self, "_price_cur", None):
            self._recalc_price()

    def _show_price_breakdown(self, pb, p):
        self.price_detail.configure(text=(
            f"售价 ¥{pb.revenue} 拆解:  进货 ¥{pb.cost_price}  −  进货运费 ¥{pb.inbound_shipping}"
            f"  −  发货运费 ¥{pb.outbound_shipping}  −  佣金 ¥{pb.commission}  −  支付费 ¥{pb.payment_fee}\n"
            f"= 单件净利 ¥{pb.net_profit}  (净利率 {pb.net_margin}%)"
        ))

    # ===== Tab Temu 全托管 =====
    def _tab_temu(self):
        f = self.tabs.tab("Temu全托管")
        # 整页可滚动: 之前是普通 Frame + place 定高, 长报告/表格会把下方内容顶出视口,
        # 满屏后测算结果完全看不到。改为可滚动内容容器, 任何屏高都能滚到。
        body = ctk.CTkScrollableFrame(
            f, fg_color="transparent", corner_radius=0,
            scrollbar_button_color="#c9d6ea",
            scrollbar_button_hover_color="#9db4d4")
        body.pack(fill="both", expand=True, padx=(0, 2), pady=(0, 2))

        self._hint(body, "🌍 跨境全托管: 你只报供货价 + 把货发到国内仓, 平台管定价/翻译/物流/售后。"
                         "本页只做本地测算与记录, 不登录、不建品、不报价、不备货。"
                         "液体/膏霜/带电/品牌IP会被前置拦截(个人店基本过不了合规)。", "danger")
        top = self._section(body, "供货价测算", "从已采集 1688 商品筛选适合全托管的轻小件", "blue")
        self._btn(top, "🔍 筛选并测算", self._run_temu_screen, "blue", 130)
        self._btn(top, "📋 导出建品清单", self._run_temu_build, "green", 140)
        self._btn(top, "📝 导出核价记录表", self._run_temu_record, "orange", 150)
        self._btn(top, "问 AI 助手", self._temu_ask_ai, "ghost", 110)

        # 测算结果前置, 放在素材包之前: 打开页面第一眼就能看到结果表格, 不必再往下翻。
        self._hint(body, "核价底线净利率 8%: 买手回价扣完成本后低于此线就弃款。"
                         "截图/后台操作请用桌面浏览器打开 seller.temu.com。", "info")
        self._section_label(body, "测算结果", "绿=推荐 · 灰=不推荐(附风险原因)", "green")
        cols = ["分", "商品ID", "标题", "成本", "建议报价", "核价底线", "砍后净利", "净利率%", "状态"]
        self.t_temu = Table(body, cols,
                            widths=[56, 112, 320, 66, 84, 84, 80, 68, 170], height=10)
        self.t_temu.frame.pack(fill="x", padx=14, pady=(2, 4))
        # 报告固定高度 + 内部滚动, 不再 expand 抢空间
        self.temu_detail = self._scroll_card(body, "👆 点「筛选并测算」查看供货价拆解; 先到「选品评分」采集 1688 货源。", height=78)

        # 图片素材包: 下载 -> 保守抠白底 -> 合规质检 -> 导出清单
        sec = self._section(body, "📷 商品图片素材包", "下载推荐款主图, 自动抠白底 + 质检, 不合格明确标记", "purple")
        self._btn(sec, "⬇️ 生成素材包", self._run_temu_images, "blue", 130)
        self._btn(sec, "📂 打开素材目录", self._open_temu_images, "ghost", 140)
        self._btn(sec, "⚠️ 查看图片体检表", self._open_temu_audit, "ghost", 150)
        self._hint(body, "OK=可直接用 · REVIEW=复杂底/带字/贴边, 需重拍或人工去背; 主图必须纯白底≥800px。", "info")
        self.temu_img_detail = self._scroll_card(body, "先点「筛选并测算」, 再生成素材包; 只处理推荐款。", height=70)

    def _temu_rows(self):
        products = self.products or temu_mod.load_products()
        if not products:
            return None
        return temu_mod.screen(products)

    def _run_temu_screen(self):
        rows = self._temu_rows()
        if rows is None:
            self.temu_detail.configure(text="还没有采集数据。请先到「选品评分」采集 1688 商品, 或导入 JSON/CSV。")
            self._set_status("⚠ 无采集数据")
            return
        self.temu_rows_cache = rows
        for i in self.t_temu.tree.get_children():
            self.t_temu.tree.delete(i)
        for r in rows:
            self.t_temu.tree.insert("", "end", values=(
                f"{r.score:.0f}" if r.recommend else "—",
                r.item_id, r.title[:40], f"¥{r.cost_total}", f"¥{r.quote_price}",
                f"¥{r.floor_price}", f"¥{r.estimated_net}", f"{r.estimated_margin}%",
                "✓推荐" if r.recommend else ("✗ " + r.risks[:22]),
            ))
        self.temu_detail.configure(text=temu_mod.render_report(rows))
        self._set_status(f"✅ Temu 测算完成: {len(rows)} 款, 推荐 {sum(1 for r in rows if r.recommend)} 款")

    def _run_temu_build(self):
        rows = getattr(self, "temu_rows_cache", None) or self._temu_rows()
        if not rows:
            self.temu_detail.configure(text="请先点「筛选并测算」。")
            return
        try:
            p = temu_mod.export_build_list(rows)
            self.temu_detail.configure(text=f"✅ 建品清单已导出:\n{p}\n\n用 Excel 打开, 按列填 Temu 后台。")
            self._set_status(f"✅ 建品清单: {p.name}")
        except Exception as e:
            self.temu_detail.configure(text=f"导出失败: {e}")

    def _run_temu_record(self):
        rows = getattr(self, "temu_rows_cache", None) or self._temu_rows()
        if not rows:
            self.temu_detail.configure(text="请先点「筛选并测算」。")
            return
        try:
            p = temu_mod.export_quote_record(rows)
            self.temu_detail.configure(text=f"✅ 核价记录表已导出:\n{p}\n\n买手回价/寄样/备货状态留空供你手填。")
            self._set_status(f"✅ 核价记录表: {p.name}")
        except Exception as e:
            self.temu_detail.configure(text=f"导出失败: {e}")

    def _run_temu_images(self):
        rows = getattr(self, "temu_rows_cache", None) or self._temu_rows()
        if not rows:
            self.temu_img_detail.configure(text="请先点「筛选并测算」。")
            return
        products = self.products or temu_mod.load_products()
        if not products:
            self.temu_img_detail.configure(text="没有采集数据, 请先到「选品评分」采集 1688 商品。")
            return
        rec_n = sum(1 for r in rows if getattr(r, "recommend", False))
        if not rec_n:
            self.temu_img_detail.configure(text="没有推荐款, 素材包为空。请调整测算条件或换货源。")
            return
        self.temu_img_detail.configure(text=f"正在处理 {rec_n} 款推荐商品图片...\n下载 → 抠白底 → 质检, 请稍候。")
        self.update_idletasks()
        try:
            def pbar(level, msg):
                self._set_status(msg)
                self.update_idletasks()

            result = temu_img_mod.build_package(products, rows, progress=pbar)
            self.temu_img_result = result
            self.temu_img_detail.configure(text=temu_img_mod.render_report(result))
            self._set_status(f"✅ 素材包完成: OK {result['stats'].get('OK',0)} / REVIEW "
                             f"{result['stats'].get('REVIEW',0)} / FAIL {result['stats'].get('FAIL',0)}")
        except Exception as e:
            self.temu_img_detail.configure(text=f"素材包处理失败: {e}")
            self._set_status("⚠ 素材包处理失败")

    def _open_temu_images(self):
        import os
        p = temu_img_mod.IMG_DIR
        p.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(p))
        except Exception:
            import webbrowser
            webbrowser.open("file:///" + str(p).replace("\\", "/"))

    def _open_temu_audit(self):
        import os
        p = getattr(self, "temu_img_result", {}).get("audit_csv") or (temu_img_mod.DATA / "temu_image_audit.csv")
        if not Path(p).exists():
            self.temu_img_detail.configure(text="还没有体检表, 请先点「生成素材包」。")
            return
        try:
            os.startfile(str(p))
        except Exception:
            import webbrowser
            webbrowser.open("file:///" + str(p).replace("\\", "/"))

    def _temu_ask_ai(self):
        self._ai_quick("Temu全托管选品测算") if hasattr(self, "_ai_quick") else None

    # ===== Tab 4 店铺分析 =====
    def _tab_analysis(self):
        f = self.tabs.tab("店铺分析")
        top = self._section(f, "① 数据导入与成本关联", "订单/结算 CSV + 1688 成本映射 → 真实净利", "blue")
        self._btn(top, "导入订单/结算CSV", self._load_orders, "blue", 150)
        self._btn(top, "导入成本映射CSV", self._load_costmap, "ghost", 142)
        self._btn(top, "关联1688成本", self._link_orders, "green", 124)

        self._section_label(f, "② 核心经营指标", "关联成本后自动刷新", "green")
        kpi = ctk.CTkFrame(f, fg_color=UI_CARD, corner_radius=10,
                           border_width=1, border_color=UI_BORDER)
        kpi.pack(fill="x", padx=14, pady=(2, 4))
        self._kpi_labels = {}
        keys = ["订单数", "件数", "成交额", "总成本", "发货运费", "净利", "净利率%", "成本关联率"]
        for i, k in enumerate(keys):
            kpi.grid_columnconfigure(i, weight=1)
            cell = ctk.CTkFrame(kpi, fg_color=UI_SOFT, corner_radius=8)
            cell.grid(row=0, column=i, padx=6, pady=10, sticky="nsew")
            ctk.CTkLabel(cell, text=k, font=F(11), text_color=UI_MUTED).pack(pady=(9, 0))
            lab = ctk.CTkLabel(cell, text="—", font=F(16, True), text_color=UI_BLUE)
            lab.pack(pady=(1, 9))
            self._kpi_labels[k] = lab

        self._section_label(f, "③ 分类目 / 按日期拆解", "两张表可分别滚动", "purple")
        nb = ctk.CTkFrame(f, fg_color="transparent")
        nb.pack(fill="x", padx=14, pady=(2, 4))
        self.t_cat = Table(nb, ["类目", "订单", "件数", "成交额", "成本", "发货运费", "净利", "净利率%"],
                           widths=[92, 58, 58, 92, 82, 82, 92, 70], height=10)
        self.t_cat.frame.pack(side="left", fill="both", expand=True, padx=(0, 6))
        self.t_date = Table(nb, ["日期", "订单", "件数", "成交额", "净利", "净利率%"],
                            widths=[110, 58, 58, 92, 92, 70], height=10)
        self.t_date.frame.pack(side="left", fill="both", expand=True, padx=(6, 0))

    def _load_orders(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if p:
            self.orders = orders_mod.parse_orders(p)
            self._emit("orders", f"订单导入 {len(self.orders)} 条")

    def _load_costmap(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if p:
            self.cost_map_path = p
            self._emit("info", f"成本映射: {p}")

    def _link_orders(self):
        if not self.orders:
            self._set_status("请先导入订单 CSV")
            return
        cost_map = orders_mod.load_cost_map(self.cost_map_path) if self.cost_map_path else None
        self.orders = orders_mod.enrich_orders(self.orders, self.products, self.config, cost_map)
        self._render_analysis()

    def _render_analysis(self):
        k = analysis.store_kpi(self.orders)
        self._kpi_labels["订单数"].configure(text=k["orders"])
        self._kpi_labels["件数"].configure(text=k["units"])
        self._kpi_labels["成交额"].configure(text=k["revenue"])
        self._kpi_labels["总成本"].configure(text=k["cost"])
        self._kpi_labels["发货运费"].configure(text=k["shipping_out"])
        self._kpi_labels["净利"].configure(text=k["net_profit"])
        self._kpi_labels["净利率%"].configure(text=k["net_margin"])
        self._kpi_labels["成本关联率"].configure(text=f"{k['linked_rate']}%")
        self.t_cat.clear()
        for r in analysis.aggregate(self.orders, "category"):
            self.t_cat.add([r.key, r.orders, r.units, r.revenue, r.cost, r.shipping_out, r.net_profit, r.net_margin])
        self.t_date.clear()
        for r in analysis.aggregate(self.orders, "date"):
            self.t_date.add([r.key, r.orders, r.units, r.revenue, r.net_profit, r.net_margin])
        self._set_status("店铺分析已刷新")

    # ===== Tab 5 上架导出 =====
    def _tab_listing(self):
        f = self.tabs.tab("上架导出")
        g1 = self._section(f, "① 生成上架清单", "优化标题 + 每款 SKU 按自身进价单独反算售价", "blue")
        self._btn(g1, "采集1688新链接", lambda: self._open_collector(auto_listing=True), "purple", 132)
        self._btn(g1, "升级旧采集数据", self._upgrade_stale_collected, "ghost", 132)
        self._btn(g1, "生成上架清单", self._gen_listing, "blue", 130)
        self._btn(g1, "导出CSV", self._export_listing, "ghost", 96)

        g2 = self._section(f, "② 发布到拼多多", "支持单条 / 多条 / 全部 / 按评分档次上架", "purple")
        self._btn(g2, "发布配置", self._open_publish_config_dialog, "purple", 100)
        self._btn(g2, "单条上架", self._publish_single, "ghost", 92)
        self._btn(g2, "多条上架", self._publish_multi, "green", 92)
        self._btn(g2, "全部上架", self._publish_all, "blue", 92)
        self.listing_tier_combo = ctk.CTkComboBox(
            g2, width=140, height=32, font=F(11), values=_tier_listing_values())
        self.listing_tier_combo.set("全部")
        self.listing_tier_combo.pack(side="left", padx=(8, 4), pady=7)
        self._btn(g2, "按档次上架", self._publish_by_tier, "purple", 108)

        self._hint(f, "默认只填写表单不提交，务必在浏览器里核对后再点提交；"
                      "按住 Ctrl/Shift 可多选行，双击行查看该商品资料概况。", "info")
        self._section_label(f, "③ 上架候选清单（按评分档次分组）", "末列显示该商品已采集到的资料概况", "green")
        self.listing_path = ""
        self.t_listing = Table(
            f, ["档次", "综合分", "上架建议", "商品ID", "优化标题", "进货",
                "进货运费", "发货", "建议售价", "净利", "净利率%", "资料概况"],
            widths=[76, 64, 92, 98, 240, 64, 82, 64, 84, 74, 70, 190], height=12)
        self.t_listing.frame.pack(fill="both", expand=False, padx=14, pady=(2, 12))
        self.t_listing.tree.configure(selectmode="extended")
        self.t_listing.tree.bind("<Double-1>", lambda e: self._show_listing_detail())
        self._listings = []
        self._listing_rows = []

    def _gen_listing(self):
        if not self.products:
            self._set_status("请先导入 1688 货源")
            return
        # 清单生成前统一评分，确保档次字段随清单一起带出
        for p in self.products:
            if not p.score:
                p.score = selector.score_product(p, self.config)
        self._listings = listing.build_listings(self.products, self.config, self.terms_map)
        self._render_listing_table()
        self._set_status(f"已生成 {len(self._listings)} 条上架候选（按评分档次分组，双击行可查看资料）")

    def _render_listing_table(self):
        """按档次 + 分数排序渲染清单，并保持表格行与 _listing_rows 一一对应。"""
        self.t_listing.clear()
        ordered = sorted(
            self._listings,
            key=lambda c: (_tier_rank(c.grade or c.tier_key), -float(c.score_total or 0)))
        self._listing_rows = list(ordered)
        for i, c in enumerate(ordered):
            brief = (f"主图{len(c.images or [])} 详情{len(c.detail_images or [])} "
                     f"SKU{len(c.sku_combos or [])} 属性{len(c.attributes or {})}")
            advice = c.tier_advice or ("推荐上架" if c.recommend else "不鼓励上架")
            tags = (c.grade, "alt") if i % 2 else (c.grade,)
            self.t_listing.add([c.grade, c.score_total, advice, c.item_id, c.title[:40],
                                c.cost_price, c.inbound_shipping, c.outbound_shipping,
                                c.suggest_price, c.net_profit, c.net_margin, brief],
                               tag=tags)
        self._color_grades(self.t_listing)

    # ---------- 选择性发布 ----------
    def _publish_subset(self, items, label):
        items = list(items or [])
        if not items:
            messagebox.showinfo("无可发布商品", f"{label}：没有符合条件的商品。")
            return
        self._open_publish_dialog(candidates=items, label=label)

    def _publish_single(self):
        sel = self.t_listing.tree.selection()
        if len(sel) != 1:
            messagebox.showinfo("单条上架", "请恰好选中 1 行商品。")
            return
        c = self._listing_rows[self.t_listing.tree.index(sel[0])]
        self._publish_subset([c], f"单条上架 · {c.item_id}")

    def _publish_multi(self):
        sel = self.t_listing.tree.selection()
        if not sel:
            messagebox.showinfo("多条上架", "请先按住 Ctrl/Shift 选中多行商品。")
            return
        items = [self._listing_rows[self.t_listing.tree.index(i)] for i in sel]
        self._publish_subset(items, f"多条上架 · {len(items)} 条")

    def _publish_all(self):
        self._publish_subset(self._listing_rows, f"全部上架 · {len(self._listing_rows)} 条")

    def _publish_by_tier(self):
        if not self._listing_rows:
            messagebox.showinfo("按档次上架", "请先生成上架清单。")
            return
        choice = self.listing_tier_combo.get()
        if choice == "仅推荐上架":
            items = [c for c in self._listing_rows if c.recommend]
        elif choice == "仅不鼓励上架":
            items = [c for c in self._listing_rows if not c.recommend]
        elif choice == "全部":
            items = list(self._listing_rows)
        else:
            items = [c for c in self._listing_rows if c.grade == choice]
        self._publish_subset(items, f"按档次上架 · {choice}（{len(items)} 条）")

    def _export_listing(self):
        if not self._listings:
            self._gen_listing()
        if not self._listings:
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if path:
            listing.export_csv(self._listings, path)
            self.listing_path = path
            messagebox.showinfo("导出完成", f"已导出:\n{path}")

    def _upgrade_stale_collected(self):
        """用当前采集器重新抓取旧版数据, 补齐 SKU 组合 / 详情图(全量搬迁)。

        旧版 collected_1688.json 只有主图 + 规格名, 上架时 SKU/详情图为空。
        这里只重采「缺字段」的记录, 已完整的条目不动。
        """
        p = (ROOT / "data" / "collected_1688.json").as_posix()
        try:
            raw = json.load(open(p, encoding="utf-8"))
        except Exception:
            raw = []
        stale = [d for d in raw if isinstance(d, dict)
                 and (not d.get("sku_combos") or not d.get("detail_images"))]
        if not stale:
            messagebox.showinfo("无需升级", "已采集商品均含完整 SKU 组合与详情图，无需重采。")
            return
        links = [str(d.get("item_url") or d.get("item_id") or "") for d in stale]
        links = [x for x in links if x]
        if not messagebox.askyesno(
                "重新采集旧数据",
                f"检测到 {len(stale)} 条商品数据缺少 SKU 组合 / 详情图(数据不全, 非程序旧版)。\n\n"
                "将用当前采集器重新在线采集这些链接并覆盖，补齐全部 SKU 与图片。\n"
                "需要 1688 登录态有效；若登录已失效，请先到『登录1688』重新登录。\n"
                "期间请勿关闭弹出的浏览器。\n\n是否继续？"):
            return

        def job():
            import collector
            res = collector.collect(
                links, headless=True, save_dir=(ROOT / "data").as_posix(),
                progress=lambda k, m: self._emit("info", f"[重采] {m}"))
            self.products = loader.load_from_json_file(p)
            self._emit("loaded", f"重采完成 {len(res)}/{len(links)} 条，已刷新商品库")
            self._emit("listing", f"已按最新数据重新生成上架清单（重采 {len(res)} 条）")

        self._run_bg(job, "升级旧采集数据")

    # ===== 上架导出: 发布配置 + 资料核对 =====
    def _open_publish_config_dialog(self):
        """编辑 publish_config.json: 运费模板/库存/图片上限等发布参数。"""
        import pdd_publish
        cfg = pdd_publish._load_cfg()
        dlg = ctk.CTkToplevel(self)
        dlg.configure(fg_color=UI_BG)
        dlg.title("发布配置")
        # 本机 DPI 1.25 倍: 逻辑高 600 → 实际约 750px, 保证底部按钮落在屏幕内
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        h = min(600, max(480, int((sh - 60) / 1.25)))
        dlg.geometry(f"700x{h}+{max(0, (sw - 700) // 2)}+16")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(True, True)
        ctk.CTkLabel(dlg, text="发布参数 · 图片 / 价格 / 属性 / 运费",
                     font=F(14, True)).pack(pady=(10, 2))
        ctk.CTkLabel(dlg, text="写入 publish_config.json，重启工作台后仍生效；图片按平台上限合规上传。",
                     text_color="#888", font=F(11)).pack(pady=(0, 6))

        fields = [
            ("类目搜索词", "category_keyword", "留空=按1688类目/标题推断"),
            ("类目全路径", "category_path", "逗号分隔, 如 女装,连衣裙"),
            ("运费模板", "freight_template", "留空=用后台已选默认模板"),
            ("库存上限", "stock_cap", "1688库存不照搬, 代发建议5000封顶"),
            ("默认库存", "default_stock", "无库存数据时使用, 默认1000"),
            ("轮播主图上限", "max_carousel", "平台最多10张"),
            ("详情图上限", "max_detail", "平台最多50张"),
            ("SKU发布上限", "max_sku", "0=全量搬迁(默认); 卡顿可填30"),
            ("拼单价优惠(元)", "group_discount", "1~3元, 默认2, 不低于保本价"),
            ("最低净利率%", "min_net_margin", "拼单价保本线, 默认8"),
            ("参考价加价(元)", "advice_price_pad", "必填, 默认+10, 须大于最大单买价"),
            ("自动填属性", "auto_fill_attributes", "on/off, 按1688属性填"),
            ("自动填品牌", "auto_fill_brand", "off=品牌需授权, 默认留空"),
            ("定价方式", "price_source", "sku/single"),
            ("发货时间", "shipping_time", "可选, 如 48小时"),
        ]
        entries = {}
        for label, key, hint in fields:
            row = ctk.CTkFrame(dlg)
            row.pack(fill="x", padx=14, pady=2)
            ctk.CTkLabel(row, text=label, width=100, anchor="w").pack(side="left")
            e = ctk.CTkEntry(row, width=160)
            v = cfg.get(key, "")
            if isinstance(v, list):
                v = ",".join(str(x) for x in v)
            elif key == "min_net_margin":
                try:
                    v = f"{float(v or 0) * 100:g}"
                except (TypeError, ValueError):
                    v = "8"
            elif isinstance(v, bool):
                v = "on" if v else "off"
            e.insert(0, str(v))
            e.pack(side="left", padx=6)
            ctk.CTkLabel(row, text=hint, text_color="#888",
                         font=F(11), anchor="w").pack(side="left", padx=4)
            entries[key] = e

        def save():
            new = {}
            for key, e in entries.items():
                v = e.get().strip()
                if key == "category_path":
                    new[key] = [x.strip() for x in re.split(r"[,，/]", v) if x.strip()]
                elif key in ("stock_cap", "default_stock", "max_carousel", "max_detail", "max_sku"):
                    try:
                        new[key] = int(v)
                    except (TypeError, ValueError):
                        new[key] = cfg.get(key)
                elif key == "group_discount":
                    try:
                        new[key] = min(3.0, max(1.0, float(v)))
                    except (TypeError, ValueError):
                        new[key] = cfg.get(key)
                elif key == "min_net_margin":
                    try:
                        new[key] = min(0.60, max(0.0, float(v) / 100.0))
                    except (TypeError, ValueError):
                        new[key] = cfg.get(key)
                elif key == "advice_price_pad":
                    try:
                        new[key] = min(200.0, max(1.0, float(v)))
                    except (TypeError, ValueError):
                        new[key] = cfg.get(key)
                elif key in ("auto_fill_attributes", "auto_fill_brand"):
                    new[key] = v.strip().lower() in ("on", "1", "true", "yes", "是", "开", "y")
                else:
                    new[key] = v
            pdd_publish._save_cfg(new)
            self._set_status("✅ 发布配置已保存到 publish_config.json")
            messagebox.showinfo("已保存", "发布配置已写入 publish_config.json，重启工作台后仍生效。")
            dlg.destroy()

        btnf = ctk.CTkFrame(dlg)
        btnf.pack(fill="x", padx=14, pady=(10, 12))
        ctk.CTkButton(btnf, text="保存配置", width=120, command=save,
                      fg_color="#2f80ed", hover_color="#1f6fd0").pack(side="right", padx=6)
        ctk.CTkButton(btnf, text="关闭", width=100, command=dlg.destroy,
                      fg_color="#e7eef9", hover_color="#d6e3f6", text_color=UI_TEXT).pack(side="right", padx=6)


    def _show_listing_detail(self):
        """双击上架清单某行: 展示该商品已采集到的资料(类目/主图/详情图/SKU/属性)。"""
        sel = self.t_listing.tree.selection()
        if not sel:
            return
        try:
            idx = self.t_listing.tree.index(sel[0])
        except Exception:
            return
        if not (0 <= idx < len(self._listing_rows)):
            return
        c = self._listing_rows[idx]
        dlg = ctk.CTkToplevel(self)
        dlg.configure(fg_color=UI_BG)
        dlg.title(f"商品资料 · {c.item_id}")
        dlg.geometry("760x620")
        dlg.transient(self)
        dlg.resizable(True, True)
        ctk.CTkLabel(dlg, text=f"商品 {c.item_id} · 资料核对",
                     font=F(14, True)).pack(pady=(10, 4))
        txt = ctk.CTkTextbox(dlg)
        txt.pack(fill="both", expand=True, padx=12, pady=(2, 10))
        L = []
        L.append(f"优化标题 : {c.title}")
        L.append(f"1688类目 : {c.category_name or '(未识别, 发布时按标题推断)'}")
        L.append(f"建议售价 : ¥{c.suggest_price:.2f}   净利 ¥{c.net_profit:.2f}   净利率 {c.net_margin*100:.1f}%")
        L.append(f"货源链接 : {c.item_url}")
        L.append("")
        L.append(f"▶ 轮播主图 ({len(c.images or [])} 张)")
        for u in (c.images or [])[:5]:
            L.append("   " + u)
        if len(c.images or []) > 5:
            L.append(f"   … 其余 {len(c.images)-5} 张")
        L.append("")
        L.append(f"▶ 详情图 ({len(c.detail_images or [])} 张)")
        for u in (c.detail_images or [])[:5]:
            L.append("   " + u)
        if len(c.detail_images or []) > 5:
            L.append(f"   … 其余 {len(c.detail_images)-5} 张")
        L.append("")
        L.append(f"▶ SKU 规格维度 ({len(c.sku_dims or [])} 个)")
        for d in (c.sku_dims or []):
            L.append(f"   {d.get('name')}: " + " / ".join(
                v.get("name", "") for v in d.get("values", [])[:20]))
        L.append("")
        L.append(f"▶ SKU 组合 ({len(c.sku_combos or [])} 款) — 每款单独反算售价")
        for x in (c.sku_combos or [])[:20]:
            L.append(f"   {x.get('spec','')[:28]:<30} 售价¥{x.get('suggest_price',0):.2f} "
                     f"库存{x.get('stock',0)} (1688进价¥{x.get('price',0):.2f})")
        if len(c.sku_combos or []) > 20:
            L.append(f"   … 其余 {len(c.sku_combos)-20} 款")
        L.append("")
        try:
            import pdd_publish as _pp
            _lim = int(_pp._load_cfg().get("max_sku", 0))
        except Exception:
            _lim = 0
        L.append("▶ 发布说明（全量搬迁的边界）")
        L.append(f"   源站共 {len(c.sku_combos or [])} 款 SKU；发布上限 max_sku={_lim}"
                 + ("（0=全量搬迁）" if _lim == 0 else "，在『发布配置』里可改"))
        L.append("   规格维度 / 规格值需在拼多多后台创建或选择；脚本负责把每款的")
        L.append("   价格、库存、单买价、拼单价填入已有规格行，并上传全部合规图片。")
        L.append("   若后台规格行数少于源款数，发布日志会提示『需先在后台添加规格类型』。")
        L.append("")
        L.append(f"▶ 商品属性 ({len(c.attributes or {})} 项)")
        for k, v in list((c.attributes or {}).items())[:25]:
            vv = " / ".join(v) if isinstance(v, list) else str(v)
            L.append(f"   {k}: {vv}")
        txt.insert("0.0", "\n".join(L))
        txt.configure(state="disabled")
        ctk.CTkButton(dlg, text="关闭", width=110, command=dlg.destroy,
                      fg_color="#e7eef9", hover_color="#d6e3f6", text_color=UI_TEXT).pack(pady=(0, 10))

    # ===== Tab 6 下架(安全, 需登录) =====


    def _tab_delist(self):
        f = self.tabs.tab("下架")
        g1 = self._section(f, "① 扫描店铺在售商品", "登录拼多多后台后逐页抓取全部商品", "blue")
        self._btn(g1, "扫描在售商品", self._open_scan_dialog, "blue", 130)
        self._btn(g1, "生成零销量清单", self._do_report_zero, "ghost", 136)
        g2 = self._section(f, "② 下架试运行", "仅生成清单，不改动账号；表格支持 Ctrl/Shift 多选", "orange")
        self._btn(g2, "下架选中(试运行)", self._do_delist_selected, "orange", 142)
        self._btn(g2, "批量试运行", lambda: self._do_delist(items=None, dry=True), "ghost", 108)
        self._hint(f, "⚠ 下架是破坏性操作。本页只做「试运行」（打印清单，不碰账号）；"
                      "真实下架请用命令行 python -m pdd_store delist --confirm。", "danger")
        self._section_label(f, "③ 在售 / 零销量商品", "可上下滚动查看全部", "red")
        self.t_delist = Table(f, ["商品ID", "标题", "销量"], widths=[120, 380, 96], height=13)
        self.t_delist.tree.configure(selectmode="extended")
        self.t_delist.frame.pack(fill="both", expand=False, padx=14, pady=(2, 12))


    def _do_scan(self):
        try:
            import pdd_store
            def prog(msg):
                self._emit("info", f"扫描在售: {msg}")
            items = pdd_store.scan(headless=False, progress=prog)
            self._emit("scan", items)
        except Exception as e:
            self._emit("err", f"扫描失败: {e}")


    def _do_report_zero(self):
        try:
            import pdd_store
            zero = pdd_store.report_zero()
            self.t_delist.clear()
            for it in zero:
                self.t_delist.add([it.get("goods_id", ""), it.get("title", "")[:40], it.get("sales_text", "")])
            self._set_status(f"零销量 {len(zero)} 个")
        except Exception as e:
            self._set_status(f"生成清单失败: {e}")


    def _do_delist_selected(self):
        """把用户在表格中多选的行作为下架子集, 走 dry_run 试运行(安全, 不碰账号)"""
        sel = self.t_delist.tree.selection()
        if not sel:
            self._set_status("请先在表格中勾选(多选)要下架的商品")
            return
        items = []
        for s in sel:
            v = self.t_delist.tree.item(s)["values"]
            items.append({"goods_id": v[0], "title": v[1]})
        self._run_bg(lambda: self._do_delist(items=items, dry=True),
                     f"下架选中({len(items)}个)试运行")


    def _do_delist(self, items=None, dry=True):
        try:
            import pdd_store
            pdd_store.delist(items=items, confirm=not dry, dry_run=dry)
            self._set_status("下架试运行清单已生成(见运行控制台 / zero_sales.csv)" if dry
                             else "下架已执行(若 selector 已校准)")
        except Exception as e:
            self._set_status(f"下架失败: {e}")


    def _tab_ship(self):
        f = self.tabs.tab("发货")
        top = self._section(f, "① 发货计划", "导入订单 → 关联 1688 货源 → 生成发货清单", "blue")
        self._btn(top, "导入订单CSV", self._load_orders_ship, "blue", 130)
        self._btn(top, "生成发货计划", self._gen_ship, "purple", 130)
        self._btn(top, "导出发货CSV", self._export_ship, "green", 122)
        self._hint(f, "按订单关联 1688 货源与收货地区，自动标记偏远件；生成后可在下方核对每行。", "info")
        self._section_label(f, "② 发货明细", "表格可上下/左右滚动", "green")
        self.t_ship = Table(f, ["订单号", "1688货源", "买家", "地址", "件数", "偏远", "关联"],
                            widths=[140, 118, 96, 280, 58, 82, 92], height=12)
        self.t_ship.frame.pack(fill="both", expand=False, padx=14, pady=(2, 6))
        self._ship_rows = []
        self._ship_info = self._info_card(f, "👆 点『生成发货计划』后，这里显示订单数 / 关联数 / 偏远件汇总。")


    def _load_orders_ship(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if p:
            self.orders = orders_mod.parse_orders(p)
            self._set_status(f"订单导入 {len(self.orders)} 条(发货页)")

    def _gen_ship(self):
        if not self.orders:
            self._set_status("请先导入订单")
            return
        cost_map = orders_mod.load_cost_map(self.cost_map_path) if self.cost_map_path else None
        self._ship_rows = shipping_mod.build_ship_plan(self.orders, self.products, cost_map)
        self.t_ship.clear()
        for i, r in enumerate(self._ship_rows):
            self.t_ship.add([r["order_sn"], r["1688_item"] or "—", r["buyer"],
                             (r["address"] or "")[:30], r["qty"], r["remote"], r["linked"]],
                            tag=("alt" if i % 2 else ""))
        sm = shipping_mod.summary(self._ship_rows)
        self._set_status(f"发货计划: {sm['orders']}单 / 关联{sm['linked']} / 偏远{sm['remote']}")
        try:
            self._ship_info.configure(
                text="📦 发货计划汇总" + chr(10) + chr(10) +
                     "订单数：" + str(sm['orders']) + " 单    已关联 1688 货源：" + str(sm['linked']) + " 单    " +
                     "偏远件：" + str(sm['remote']) + " 单" + chr(10) + chr(10) +
                     "上方表格共 " + str(len(self._ship_rows)) + " 行，可滚动核对；确认无误后点『导出发货CSV』。")
        except Exception:
            pass

    def _export_ship(self):
        if not self._ship_rows:
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if path:
            shipping_mod.export_csv(self._ship_rows, path)
            messagebox.showinfo("导出完成", path)


    def _tab_invoice(self):
        f = self.tabs.tab("开票")
        top = self._section(f, "① 开票匹配", "订单 × 1688 进货成本 → 销项/进项明细", "blue")
        self._btn(top, "导入订单CSV", self._load_orders_inv, "blue", 130)
        self._btn(top, "开票匹配", self._gen_invoice, "purple", 106)
        self._btn(top, "导出明细CSV", lambda: self._export_invoice("detail"), "green", 122)
        self._btn(top, "导出进项视图", lambda: self._export_invoice("purchase"), "ghost", 122)
        self._hint(f, "按订单匹配 1688 供应商与进货额，计算毛利；可分别导出销项明细与进项视图。", "info")
        self._section_label(f, "② 开票明细", "表格可上下/左右滚动", "green")
        self.t_inv = Table(f, ["订单号", "商品", "件数", "销售额", "进货额", "毛利", "供应商", "关联"],
                           widths=[128, 210, 58, 92, 92, 80, 104, 82], height=12)
        self.t_inv.frame.pack(fill="both", expand=False, padx=14, pady=(2, 6))
        self._inv_rows = []
        self._inv_info = self._info_card(f, "👆 点『开票匹配』后，这里显示匹配单数与汇总说明。")


    def _load_orders_inv(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if p:
            self.orders = orders_mod.parse_orders(p)
            self._set_status(f"订单导入 {len(self.orders)} 条(开票页)")

    def _gen_invoice(self):
        if not self.orders:
            self._set_status("请先导入订单")
            return
        cost_map = orders_mod.load_cost_map(self.cost_map_path) if self.cost_map_path else None
        self._inv_rows = invoice_mod.build_invoice_records(self.orders, self.products, cost_map)
        self.t_inv.clear()
        for i, r in enumerate(self._inv_rows):
            self.t_inv.add([r["order_sn"], r["goods_name"][:24], r["qty"], r["sale_amount"],
                            r["cost_amount"], r["gross"], r["supplier_item"] or "—", r["linked"]],
                           tag=("alt" if i % 2 else ""))
        self._set_status(f"开票匹配 {len(self._inv_rows)} 单")
        try:
            linked = sum(1 for r in self._inv_rows if str(r.get("linked", "")).strip() not in ("", "—", "否", "0"))
            gross = sum(float(r.get("gross") or 0) for r in self._inv_rows)
            self._inv_info.configure(
                text="🧾 开票匹配汇总" + chr(10) + chr(10) +
                     "明细行数：" + str(len(self._inv_rows)) + "    已关联供应商：" + str(linked) + " 行    " +
                     "毛利合计：¥" + format(gross, ",.2f") + chr(10) + chr(10) +
                     "可分别导出『明细CSV』(销项) 与『进项视图』。")
        except Exception:
            pass

    def _export_invoice(self, view):
        if not self._inv_rows:
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if path:
            invoice_mod.export_csv(self._inv_rows, path, view)
            messagebox.showinfo("导出完成", path)


    def _fetch_suggest(self):
        if not self.products:
            self._set_status("请先导入 1688 货源")
            return
        if self.busy:
            self._set_status(f"『{self._busy_label or '抓取推流词'}』仍在后台运行, 请稍候(不要重复点击)")
            return
        self._open_fetch_dialog()


    def _open_fetch_dialog(self):
        dlg = ctk.CTkToplevel(self)
        dlg.configure(fg_color=UI_BG)
        dlg.title("抓取推流词")
        dlg.geometry("560x500")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(True, True)

        ctk.CTkLabel(dlg, text="正在为商品抓取拼多多下拉推流词",
                     font=F(14, True)).pack(pady=(10, 2))
        status = ctk.CTkLabel(dlg, text="准备中…", text_color="#888")
        status.pack(pady=2)
        bar = ctk.CTkProgressBar(dlg, width=480)
        bar.pack(padx=20, pady=4)
        bar.set(0)

        ctk.CTkLabel(dlg, text="已抓取词(实时):", anchor="w").pack(anchor="w", padx=20, pady=(6, 0))
        txt = ctk.CTkTextbox(dlg, height=270)
        txt.pack(fill="both", expand=True, padx=20, pady=(2, 8))
        txt.insert("0.0", "（等待开始…）\n")

        btn_frame = ctk.CTkFrame(dlg)
        btn_frame.pack(fill="x", padx=20, pady=(0, 12))
        btn_ok = ctk.CTkButton(btn_frame, text="确定", state="disabled", width=120)
        btn_ok.pack(side="right", padx=8)
        btn_close = ctk.CTkButton(btn_frame, text="关闭", width=120, fg_color="#e7eef9", hover_color="#d6e3f6", text_color=UI_TEXT)
        btn_close.pack(side="right", padx=8)

        # 共享状态: alive=弹窗是否还开着; done=是否完整抓完
        state = {"alive": True, "done": False, "raw": {}, "profiles": {}, "total": 0, "i": 0}

        def set_status(s):
            try:
                status.configure(text=s)
            except Exception:
                pass

        def add_word(i, total, word, n):
            try:
                txt.insert("end", f"  [{i}/{total}] {word} → {n} 个联想词\n")
                txt.see("end")
            except Exception:
                pass

        def on_done(kept_n, drop_n):
            state["done"] = True
            try:
                bar.set(1)
                set_status(f"✅ 抓取完成: 保留 {kept_n} / 剔除 {drop_n} 个推流词（点『确定』应用并关闭）")
                btn_ok.configure(state="normal")  # 抓完 → 高亮可用
            except Exception:
                pass

        def on_err(msg):
            state["done"] = True
            try:
                set_status(f"⚠ 出错: {msg}（可点『关闭』保留已抓到的词）")
                btn_ok.configure(state="disabled")
            except Exception:
                pass

        def _finish():
            state["alive"] = False
            self.busy = False
            self._busy_label = ""
            try:
                dlg.destroy()
            except Exception:
                pass

        def do_ok():
            if not state["done"]:
                return
            self._refresh_title_after_fetch()
            self._set_status(f"推流词完成 保留{sum(len(v) for v in self.terms_map.values())} "
                             f"剔除{sum(len(v) for v in self.drop_map.values())} ｜ 可到『标题优化』回捞剔除词")
            _finish()

        def do_close():
            # 提前关闭: 应用关闭时已抓到的词语(保留它们, 不丢失)
            if not state["done"]:
                self._apply_terms_from_raw(state["raw"], state["profiles"])
                self._refresh_title_after_fetch()
                self._set_status(f"已提前关闭, 保留关闭时抓到的推流词(保留 "
                                 f"{sum(len(v) for v in self.terms_map.values())} 个)")
            _finish()

        btn_ok.configure(command=do_ok)
        btn_close.configure(command=do_close)
        dlg.protocol("WM_DELETE_WINDOW", do_close)  # 点右上角 X 同『关闭』

        self.busy = True
        self._busy_label = "抓取推流词"
        threading.Thread(target=self._run_fetch_thread,
                         args=(state, set_status, bar, add_word, on_done, on_err),
                         daemon=True).start()


    def _safe_ui(self, fn, *args):
        """把 UI 更新安全调度到主线程(tkinter 不允许后台线程直接改控件)"""
        try:
            self.after(0, lambda: fn(*args))
        except Exception:
            pass


    def _run_fetch_thread(self, state, set_status, bar, add_word, on_done, on_err):
        try:
            from suggest import SuggestClient, build_enriched_terms
            import title_opt
            cache_path = (ROOT / "suggest_cache.json").as_posix()
            raw = state["raw"]
            if os.path.exists(cache_path):
                try:
                    with open(cache_path, encoding="utf-8") as fh:
                        raw.update(json.load(fh))
                except Exception:
                    pass
            # 标题画像
            self._safe_ui(set_status, "正在为商品做标题画像…")
            profiles = {}
            for p in self.products:
                ex = title_opt.optimize(p)["extracted"]
                profiles[p.item_id] = ex["core"] + ex["attr"]
            state["profiles"] = profiles
            need = []
            for pid, words in profiles.items():
                for w in words:
                    if w and w not in raw and w not in need:
                        need.append(w)
            # 词数过多时封顶, 避免一次跑太久(无头浏览器每个词约 3-8 秒)
            if len(need) > 50:
                self._safe_ui(set_status, f"待抓词较多({len(need)}), 本次仅抓前 50, 其余复用缓存")
                need = need[:50]
            total = len(need)
            state["total"] = total
            if need:
                self._safe_ui(set_status, f"即将打开浏览器抓 {total} 个词(每个约 3-8 秒, 请耐心等待)…")
                try:
                    client = SuggestClient(headless=True)
                except Exception as e:
                    self._safe_ui(on_err, f"浏览器启动失败(确认 Playwright Chromium 已安装): {e}")
                    return
                t0 = time.time()
                try:
                    for i, w in enumerate(need, 1):
                        if not state["alive"]:
                            break  # 用户提前关闭: 停止继续抓, 保留已抓部分
                        sugg = client.suggest(w) or []
                        raw[w] = sugg
                        # 增量落盘, 即使提前关闭也不丢已抓数据
                        try:
                            with open(cache_path, "w", encoding="utf-8") as fh:
                                json.dump(raw, fh, ensure_ascii=False, indent=2)
                        except Exception:
                            pass
                        if state["alive"]:
                            self._safe_ui(
                                lambda i=i, w=w, n=len(sugg), t0=t0, total=total: (
                                    bar.set(i / total),
                                    add_word(i, total, w, n),
                                    set_status(f"抓取 {i}/{total} 『{w}』(已用 {int(time.time() - t0)}s)"),
                                )
                            )
                finally:
                    try:
                        client.close()
                    except Exception:
                        pass
            else:
                self._safe_ui(set_status, "全部词已有缓存, 直接过滤")
            # 过滤(用当前 raw, 部分或完整均可)
            kept_total = drop_total = 0
            for p in self.products:
                merged = []
                for w in profiles.get(p.item_id, []):
                    merged.extend(raw.get(w, []) or [])
                kept, dropped = build_enriched_terms(merged, profiles[p.item_id], profiles[p.item_id],
                                                    support_text=p.title, min_score=0.55, return_dropped=True)
                self.terms_map[p.item_id] = kept
                self.drop_map[p.item_id] = dropped
                kept_total += len(kept)
                drop_total += len(dropped)
            if state["alive"]:
                self._safe_ui(lambda: on_done(kept_total, drop_total))
        except Exception as e:
            if state["alive"]:
                self._safe_ui(on_err, f"抓取失败: {e}")


    def _apply_terms_from_raw(self, raw, profiles):
        """用当前 raw(可能不完整)为各商品计算保留/剔除词, 写入 terms_map/drop_map"""
        try:
            from suggest import build_enriched_terms
        except Exception:
            return
        if not profiles:
            return
        for p in self.products:
            merged = []
            for w in profiles.get(p.item_id, []):
                merged.extend(raw.get(w, []) or [])
            try:
                kept, dropped = build_enriched_terms(merged, profiles[p.item_id], profiles[p.item_id],
                                                    support_text=p.title, min_score=0.55, return_dropped=True)
            except Exception:
                kept, dropped = [], []
            self.terms_map[p.item_id] = kept
            self.drop_map[p.item_id] = dropped

    # ===== 扫描在售商品: 独立进度弹窗 =====


    def _open_scan_dialog(self):
        dlg = ctk.CTkToplevel(self)
        dlg.configure(fg_color=UI_BG)
        dlg.title("扫描在售商品")
        dlg.geometry("560x520")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(True, True)

        ctk.CTkLabel(dlg, text="正在扫描拼多多商家后台在售商品",
                     font=F(14, True)).pack(pady=(10, 2))
        status = ctk.CTkLabel(dlg, text="准备中…（请在弹出的浏览器里先完成登录）", text_color="#888")
        status.pack(pady=2)
        bar = ctk.CTkProgressBar(dlg, width=480)
        bar.pack(padx=20, pady=4)
        bar.set(0)

        ctk.CTkLabel(dlg, text="扫描日志(实时):", anchor="w").pack(anchor="w", padx=20, pady=(6, 0))
        txt = ctk.CTkTextbox(dlg, height=300)
        txt.pack(fill="both", expand=True, padx=20, pady=(2, 8))
        txt.insert("0.0", "（等待开始…）\n")

        btn_frame = ctk.CTkFrame(dlg)
        btn_frame.pack(fill="x", padx=20, pady=(0, 12))
        btn_ok = ctk.CTkButton(btn_frame, text="确定", state="disabled", width=120)
        btn_ok.pack(side="right", padx=8)
        btn_close = ctk.CTkButton(btn_frame, text="关闭", width=120, fg_color="#e7eef9", hover_color="#d6e3f6", text_color=UI_TEXT)
        btn_close.pack(side="right", padx=8)

        state = {"alive": True, "done": False, "items": [], "total_pages": 0}

        def set_status(s):
            try:
                status.configure(text=s)
            except Exception:
                pass

        def log(s):
            try:
                txt.insert("end", s + "\n")
                txt.see("end")
            except Exception:
                pass

        def on_done(items, n):
            state["done"] = True
            try:
                bar.set(1)
                set_status(f"✅ 扫描完成: 共 {n} 个在售商品（点『确定』载入下方表格）")
                btn_ok.configure(state="normal")
            except Exception:
                pass

        def on_err(msg):
            state["done"] = True
            try:
                set_status(f"⚠ 出错: {msg}（可点『关闭』载入已扫描到的部分）")
                btn_ok.configure(state="disabled")
            except Exception:
                pass

        def _finish():
            state["alive"] = False
            self.busy = False
            self._busy_label = ""
            try:
                dlg.destroy()
            except Exception:
                pass

        def do_ok():
            if not state["done"]:
                return
            self._emit("scan", state["items"])
            _finish()

        def do_close():
            # 提前关闭: 若已扫到部分, 也一并载入(不丢失)
            if state["items"]:
                self._emit("scan", state["items"])
                self._set_status(f"已提前关闭, 载入扫描到的 {len(state['items'])} 个商品")
            _finish()

        btn_ok.configure(command=do_ok)
        btn_close.configure(command=do_close)
        dlg.protocol("WM_DELETE_WINDOW", do_close)  # 点右上角 X 同『关闭』

        self.busy = True
        self._busy_label = "扫描在售商品"
        threading.Thread(target=self._run_scan_thread,
                         args=(state, set_status, bar, log, on_done, on_err),
                         daemon=True).start()


    def _run_scan_thread(self, state, set_status, bar, log, on_done, on_err):
        try:
            import pdd_store
            def prog(msg):
                if not state["alive"]:
                    return
                self._safe_ui(lambda m=msg: self._scan_progress_ui(m, state, set_status, bar, log))
            items = pdd_store.scan(headless=False, progress=prog)
            if state["alive"]:
                state["items"] = items
                self._safe_ui(lambda: on_done(items, len(items)))
        except Exception as e:
            if state["alive"]:
                self._safe_ui(lambda: on_err(str(e)))


    def _scan_progress_ui(self, msg, state, set_status, bar, log):
        try:
            log(msg)
        except Exception:
            pass
        # 进度条: 优先用『共 N 页』『第 X 页』; 否则保持滚动态
        if "共" in msg and "页" in msg:
            m = re.search(r"共\s*(\d+)\s*页", msg)
            if m:
                state["total_pages"] = int(m.group(1))
        if "第" in msg and "页" in msg:
            m = re.search(r"第\s*(\d+)\s*页", msg)
            if m:
                p = int(m.group(1))
                frac = (p / max(1, state["total_pages"])) if state["total_pages"] else min(0.95, 0.08 + 0.08 * p)
                bar.set(min(0.99, frac))
        set_status(msg)


    def _refresh_title_after_fetch(self):
        try:
            self._rebuild_title_picker()
            self._render_select()
            self._render_price()
            if self.selected_item:
                self._render_title_preview()
        except Exception:
            pass

    # ===== 一键发布到拼多多: 独立进度弹窗 =====


    def _open_publish_dialog(self, candidates=None, label=""):
        items = list(candidates if candidates is not None else self._listings)
        if not items:
            self._set_status("请先在『上架导出』点『生成上架清单』，再发布")
            messagebox.showinfo("提示", "上架清单为空。请先点『生成上架清单』生成候选，再发布到拼多多。")
            return
        dlg = ctk.CTkToplevel(self)
        dlg.configure(fg_color=UI_BG)
        dlg.title(f"一键发布到拼多多 · {label}" if label else "一键发布到拼多多")
        # 弹窗曾被内容撑到 950px 而屏幕只有 864px, 底部按钮区被挤出可视范围,
        # 用户点不到「开始发布」→ 一直停在「等待开始」也不会弹浏览器。
        # 这里按屏幕高度限高并靠上居中, 同时把按钮区固定到窗口底部。
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(820, max(700, sw - 120))
        x = max(0, (sw - w) // 2)
        h = 620
        dlg.geometry(f"{w}x{h}+{x}+16")
        dlg.minsize(700, 460)
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(True, True)

        # ⑥ 按钮: 必须最先 pack 到 side=bottom 并固定高度。
        # 否则后面 expand=True 的日志框会把它压成 1px / 挤到窗口外。
        btn_frame = ctk.CTkFrame(dlg, fg_color="transparent", height=52)
        btn_frame.pack(side="bottom", fill="x", padx=18, pady=(6, 12))
        btn_frame.pack_propagate(False)
        btn_ok = ctk.CTkButton(btn_frame, text="确定", state="disabled", width=110,
                               height=36, font=F(13, True), corner_radius=8,
                               fg_color=UI_BLUE, hover_color=UI_BLUE_D)
        btn_ok.pack(side="right", padx=6)
        btn_close = ctk.CTkButton(btn_frame, text="关闭（随时可关）", width=150,
                                  height=36, font=F(12), corner_radius=8,
                                  fg_color="#e7eef9", hover_color="#d6e3f6",
                                  text_color=UI_TEXT)
        btn_close.pack(side="right", padx=6)
        btn_start = ctk.CTkButton(btn_frame, text="开始发布", width=130,
                                  height=36, font=F(13, True), corner_radius=8,
                                  fg_color=UI_BLUE, hover_color=UI_BLUE_D)
        btn_start.pack(side="right", padx=6)

        # ① 标题条
        head = ctk.CTkFrame(dlg, fg_color=UI_BLUE, corner_radius=0, height=60)
        head.pack(fill="x")
        head.pack_propagate(False)
        ctk.CTkLabel(head, text="一键发布到拼多多", font=F(18, True),
                     text_color="#ffffff").pack(side="left", padx=22)

        # ② 流程说明
        flow = ctk.CTkFrame(dlg, fg_color=UI_SOFT, corner_radius=10)
        flow.pack(fill="x", padx=18, pady=(14, 6))
        ctk.CTkLabel(flow, text="填写流程", font=F(12, True),
                     text_color=UI_BLUE_D).pack(anchor="w", padx=15, pady=(11, 3))
        ctk.CTkLabel(flow, text="① 主图 + 标题   →   ② 详情图 / 规格价与库存 / 运费模板   →   提交",
                     font=F(12), text_color=UI_TEXT, wraplength=730,
                     justify="left").pack(anchor="w", padx=15, pady=(0, 5))
        ctk.CTkLabel(flow, text="预览只填写不提交；浏览器会保持打开，请在页面里核对后再关闭本窗口。",
                     font=F(11), text_color=UI_MUTED).pack(anchor="w", padx=15, pady=(0, 11))

        # ③ 安全选项
        opt = ctk.CTkFrame(dlg, fg_color=UI_CARD, corner_radius=10,
                           border_width=1, border_color=UI_BORDER)
        opt.pack(fill="x", padx=18, pady=6)
        ctk.CTkLabel(opt, text="安全选项", font=F(12, True),
                     text_color=UI_TEXT).pack(anchor="w", padx=15, pady=(11, 3))
        var_real = ctk.StringVar(value="off")
        chk_real = ctk.CTkCheckBox(opt, text="真实发布（不勾选＝仅预览填写，绝不提交）",
                                   font=F(12), text_color=UI_RED,
                                   variable=var_real, onvalue="on", offvalue="off")
        chk_real.pack(anchor="w", padx=20, pady=3)
        var_test = ctk.StringVar(value="on")
        chk_test = ctk.CTkCheckBox(opt, text="仅试发前 1 条（先核对，再发布其余商品）",
                                   font=F(12), text_color=UI_TEXT,
                                   variable=var_test, onvalue="on", offvalue="off")
        chk_test.pack(anchor="w", padx=20, pady=(3, 12))

        # ④ 状态 + 进度
        st_card = ctk.CTkFrame(dlg, fg_color=UI_CARD, corner_radius=10,
                               border_width=1, border_color=UI_BORDER)
        st_card.pack(fill="x", padx=18, pady=6)
        status = ctk.CTkLabel(st_card, text="请先核对下方选项，再点『开始发布』；登录在弹出的浏览器里完成",
                              font=F(12), text_color=UI_BLUE, anchor="w", wraplength=720)
        status.pack(fill="x", padx=15, pady=(11, 5))
        bar = ctk.CTkProgressBar(st_card, height=12, corner_radius=6,
                                 fg_color="#e7eef9", progress_color=UI_BLUE)
        bar.pack(fill="x", padx=15, pady=(0, 13))
        bar.set(0)

        # ⑤ 日志
        ctk.CTkLabel(dlg, text="发布日志（实时）", font=F(12, True),
                     text_color=UI_TEXT, anchor="w").pack(anchor="w", padx=20, pady=(9, 3))
        txt = ctk.CTkTextbox(dlg, height=110, font=("Consolas", 11),
                             fg_color="#ffffff", corner_radius=10,
                             border_width=1, border_color=UI_BORDER)
        txt.pack(fill="both", expand=True, padx=18, pady=(0, 6))
        txt.insert("0.0", "（等待开始…）" + chr(10))

        total = len(items)
        state = {"alive": True, "done": False, "result": None, "total": total,
                 "started": False}

        def set_status(s):
            try:
                status.configure(text=s)
            except Exception:
                pass

        if label:
            set_status(f"{label} · 共 {total} 条。默认只预览不提交，核对后再勾选真实发布。")

        def log(s):
            try:
                txt.insert("end", s + "\n")
                txt.see("end")
            except Exception:
                pass

        def on_done(res):
            if state["done"]:
                return
            state["done"] = True
            # 浏览器仍开着供核对, 保留 busy 锁避免其它任务抢同一个登录目录;
            # 标签改写清楚, 不再误报"仍在后台运行"
            self.busy = True
            self._busy_label = "浏览器核对中（关闭本窗口即结束）"
            try:
                bar.set(1)
                written = res.get("written", 0)
                miss = sum(len(x.get("missing") or []) for x in (res.get("results") or []))
                total_r = res.get("total", 0)
                if res.get("error"):
                    set_status(f"⚠ 发布中断: {res['error']}（详见下方日志，可重新发布）")
                    btn_ok.configure(state="normal")
                    btn_start.configure(state="normal", text="重新发布", command=do_restart)
                    return
                if res.get("dry_run", True):
                    label = (f"预览完成（未提交）· 共 {total_r} 条，实际写入表单 {written} 项，"
                             f"未完成 {miss} 项。浏览器保持打开，请核对；"
                             f"确认无误后勾选『真实发布』，点『重新发布』即可上架。")
                else:
                    label = (f"完成 · 共 {total_r} 条，实际写入表单 {written} 项，"
                             f"已点击提交 {res.get('submitted', 0)} 条（结果请在商家后台确认）。")
                set_status(label)
                btn_ok.configure(state="normal")
                btn_start.configure(state="normal", text="重新发布", command=do_restart)
            except Exception:
                pass

        def on_err(msg):
            state["done"] = True
            self.busy = False
            self._busy_label = ""
            try:
                set_status(f"⚠ 出错: {msg}")
                btn_ok.configure(state="normal")
                btn_start.configure(state="normal", text="重新发布", command=do_restart)
            except Exception:
                pass
            try:
                import pdd_publish
                pdd_publish.close_preview()
            except Exception:
                pass

        def _finish():
            state["alive"] = False
            self.busy = False
            self._busy_label = ""
            # 通知发布线程结束预览并关闭浏览器(仅置标志, 线程安全)
            try:
                import pdd_publish
                pdd_publish.close_preview()
            except Exception:
                pass
            try:
                dlg.destroy()
            except Exception:
                pass

        def do_restart():
            """结束后重开一轮: 先让上一轮浏览器彻底关闭, 再延迟启动, 避免登录目录冲突。"""
            try:
                import pdd_publish
                pdd_publish.close_preview()
            except Exception:
                pass
            state["alive"] = True
            state["done"] = False
            state["started"] = False
            state["result"] = None
            try:
                chk_real.configure(state="normal")
                chk_test.configure(state="normal")
                btn_ok.configure(state="disabled")
                btn_start.configure(state="disabled", text="准备中…", command=do_start)
                txt.delete("0.0", "end")
                bar.set(0)
                set_status("正在结束上一轮浏览器，请稍候…")
            except Exception:
                pass
            self.after(2000, do_start)

        def do_start():
            if state["started"] or not state["alive"]:
                return
            state["started"] = True
            state["done"] = False
            dry_run = (var_real.get() != "on")
            limit = 1 if (var_test.get() == "on") else None
            # 立刻给可见反馈: 旧版这一步没有任何输出, 用户分不清
            # 「按钮没点到」和「点到了但浏览器启动卡住」。
            mode = "真实发布" if not dry_run else "仅预览(不提交)"
            scope = "前 1 条" if limit else f"全部 {total} 条"
            log(f"▶ 已点『开始发布』· {mode} · 范围: {scope}")
            log("  正在唤起浏览器(首次约 10~30 秒), 请勿关闭本窗口…")
            set_status("正在启动浏览器并登录，请稍候…（下方日志会实时显示进度）")
            try:
                chk_real.configure(state="disabled")
                chk_test.configure(state="disabled")
                btn_start.configure(state="disabled", text="发布中…")
                btn_ok.configure(state="disabled")
            except Exception:
                pass
            try:
                import pdd_publish
                pdd_publish.begin_preview()
            except Exception as e:
                log(f"  ⚠ 预览状态初始化失败(不影响发布): {e}")
            self.busy = True
            self._busy_label = "一键发布"
            threading.Thread(target=self._run_publish_thread,
                             args=(state, set_status, bar, log, on_done, on_err,
                                   dry_run, limit, items),
                             daemon=True).start()

        def do_ok():
            _finish()

        def do_close():
            _finish()

        btn_start.configure(command=do_start)
        btn_ok.configure(command=do_ok)
        btn_close.configure(command=do_close)
        dlg.protocol("WM_DELETE_WINDOW", do_close)

        # 内容全部布局完成后再校正一次窗口高度: customtkinter 的 DPI 缩放会把
        # geometry 的 700 放大成 875px, 加上内容高度, 窗口底部会掉出屏幕。
        # 用实测比例反算逻辑高度, 确保底部按钮区完整可见。
        try:
            dlg.update()
            real = dlg.winfo_height() or h
            if real + 16 > sh - 24:
                scale = max(1.0, real / float(h))
                new_h = max(430, int((sh - 56) / scale))
                dlg.geometry(f"{w}x{new_h}+{x}+16")
                dlg.update_idletasks()
        except Exception:
            pass


    def _run_publish_thread(self, state, set_status, bar, log, on_done, on_err,
                            dry_run, limit, items=None):
        try:
            import pdd_publish

            def prog(msg):
                if not state["alive"]:
                    return
                self._safe_ui(lambda m=msg: log(m))
                m = re.search(r"【(\d+)/(\d+)】", msg)
                if m:
                    p, t = int(m.group(1)), int(m.group(2))
                    self._safe_ui(lambda v=min(0.99, p / max(1, t)): bar.set(v))

            def on_result(res):
                res["dry_run"] = dry_run
                if state["alive"]:
                    state["result"] = res
                    self._safe_ui(lambda: on_done(res))

            # publish() 在浏览器关闭前通过 on_result 交付结果(仅一次)。
            # 这里不再重复调用 on_done: 否则「重新发布」后, 上一轮线程迟到返回时
            # 会把新一轮「发布中…」的界面覆盖成「完成」。异常兜底仍由 on_err 处理。
            pdd_publish.publish(headless=False, candidates=items or self._listings,
                                progress=prog, dry_run=dry_run, limit=limit,
                                on_result=on_result)
        except Exception as e:
            if state["alive"]:
                self._safe_ui(lambda: on_err(str(e)))

    def _publish_progress_ui(self, msg, state, set_status, bar, log):
        try:
            log(msg)
        except Exception:
            pass
        m = re.search(r"【(\d+)/(\d+)】", msg)
        if m:
            p, t = int(m.group(1)), int(m.group(2))
            bar.set(min(0.99, p / max(1, t)))
        set_status(msg)


    # ---------- 线程/队列 ----------
    def _run_bg(self, job, label):
        if self.busy:
            self._set_status(f"『{self._busy_label}』仍在后台运行, 请稍候(不要重复点击)")
            return
        self.busy = True
        self._busy_label = label
        self._set_status(f"{label} 中…")
        threading.Thread(target=self._wrap, args=(job, label), daemon=True).start()

    def _wrap(self, job, label):
        try:
            job()
        except Exception as e:
            self._emit("err", f"{label}异常: {e}")
        finally:
            self.busy = False

    def _emit(self, kind, payload):
        self._q.put((kind, payload))

    def _pump(self):
        try:
            while True:
                kind, payload = self._q.get_nowait()
                self._handle(kind, payload)
        except queue.Empty:
            pass
        self.after(120, self._pump)

    def _handle(self, kind, payload):
        if kind == "loaded":
            self._rebuild_title_picker()
            self._render_select()
            self._render_price()
            self._set_status(payload)
        elif kind == "listing":
            # 后台采集完成 → 主线程重新生成上架清单, 实现「粘链接 → 直接可发布」
            self._gen_listing()
            self._set_status(payload)
        elif kind == "orders":
            self._set_status(payload)
        elif kind == "info":
            self._set_status(payload)
            if isinstance(payload, str) and payload.startswith("推流词:"):
                self._update_title_progress(payload)
        elif kind == "suggest_done":
            self._rebuild_title_picker()
            self._render_select()
            self._render_price()
            self._update_title_progress("done")
            self._set_status(payload + " ｜ 可到『标题优化』回捞剔除词")
        elif kind == "scan":
            items = payload or []
            self.t_delist.clear()
            for it in items:
                self.t_delist.add([it.get("goods_id", ""), it.get("title", "")[:40], it.get("sales_text", "")])
            if items:
                self._set_status(f"✅ 扫描到 {len(items)} 个在售商品(已载入下方表格, 可多选后『下架选中(试运行)』)")
            else:
                self._set_status("⚠ 扫描到 0 个商品: 可能后台改版或仍停留在登录/验证页。"
                                 " 请查看 data/debug_store.html 并反馈给我校准选择器")
        elif kind == "ai_reply":
            # AI 助手回复(后台线程算完 → 主线程渲染; 采集预填需在主线程开窗)
            result = payload or {}
            self._ai_append("🤖 助手:", result.get("reply") or "(无回复)")
            self._ai_running = False
            try:
                self._ai_send_btn.configure(state="normal", text="发送 ▶")
            except Exception:
                pass
            urls = result.get("collect_urls")
            if urls:
                self._open_collector(prefill="\n".join(urls))
        elif kind == "monitor_alert":
            rep = payload or {}
            alerts = rep.get("alerts") or []
            lines = [f"⚠ 监控发现 {len(alerts)} 个异常 ({rep.get('time','')}):"]
            for a in alerts[:6]:
                lines.append(f"  • [{a.get('type','')}] {a.get('title','')[:24]} — {a.get('detail','')}")
            if len(alerts) > 6:
                lines.append(f"  ... 另有 {len(alerts)-6} 个")
            lines.append("详见 data/monitor_report.html")
            self._ai_append("⏰ 监控:", "\n".join(lines))
            self._set_status(f"⚠ 监控告警 {len(alerts)} 个, 详见 AI 助手页")
        elif kind == "monitor_info":
            self._ai_append("⏰ 监控:", str(payload))
            self._set_status(str(payload))
        elif kind == "competitor_alert":
            rep = payload or {}
            alerts = rep.get("alerts") or []
            lines = [f"🎯 竞品监控发现 {len(alerts)} 个异常 ({rep.get('time','')}):"]
            for a in alerts[:6]:
                lines.append(f"  • [{a.get('type','')}] {a.get('title','')[:24]} — {a.get('detail','')}")
            if len(alerts) > 6:
                lines.append(f"  ... 另有 {len(alerts)-6} 个")
            lines.append("详见 data/competitor_report.html")
            self._ai_append("🎯 竞品:", "\n".join(lines))
            self._set_status(f"🎯 竞品告警 {len(alerts)} 个, 详见 AI 助手页")
            try:
                self._render_competitor()
            except Exception:
                pass
        elif kind == "competitor_info":
            self._ai_append("🎯 竞品:", str(payload))
            self._set_status(str(payload))
        elif kind == "competitor_refresh":
            try:
                self._render_competitor()
            except Exception:
                pass
        elif kind == "cs_script_result":
            res = payload or {}
            reply = res.get("reply") or res.get("summary") or "(无话术)"
            try:
                self.cs_reply_text.delete("1.0", "end")
                self.cs_reply_text.insert("1.0", reply)
                color = UI_GREEN if res.get("passed", True) else UI_RED
                self.cs_reply_status.configure(text=res.get("summary", ""), text_color=color)
            except Exception:
                pass
            self._set_status("✅ 建议话术已生成, 请人工确认后复制")
        elif kind == "cs_qa_result":
            try:
                self.cs_qa_text.delete("1.0", "end")
                self.cs_qa_text.insert("1.0", str(payload))
            except Exception:
                pass
            self._set_status("✅ 客服质检完成")
        elif kind == "brief_result":
            try:
                self.brief_text.delete("1.0", "end")
                self.brief_text.insert("1.0", str(payload))
            except Exception:
                pass
            self._set_status("✅ 全店早报已生成")
        elif kind == "de_log":
            try:
                self.de_log_text.insert("end", str(payload) + "\n")
                self.de_log_text.see("end")
            except Exception:
                pass
        elif kind == "de_done":
            try:
                self.de_summary.configure(text=str(payload))
            except Exception:
                pass
            try:
                self._refresh_de_tasks()
            except Exception:
                pass
            self._set_status("✅ 数字员工流水线已跑完")
        elif kind == "vc_log":
            try:
                self.vc_log.insert("end", str(payload) + "\n")
                self.vc_log.see("end")
            except Exception:
                pass
        elif kind == "vc_done":
            try:
                res = payload
                if res is not None:
                    self.vc_summary.configure(text=str(getattr(res, "summary", "")))
                    self._vc_render_decisions(getattr(res, "decisions", []))
                    wait = " · 等待批准进下一轮" if getattr(res, "awaiting_approval", False) else ""
                    self.vc_summary.configure(text=str(getattr(res, "summary", "")) + wait)
            except Exception:
                pass
            try:
                self._refresh_vc()
            except Exception:
                pass
            self._set_status("✅ 一人公司本轮已跑完")
        elif kind == "dh_log":
            try:
                self.dh_status.configure(text=str(payload)[:60])
            except Exception:
                pass
        elif kind == "dh_done":
            try:
                msgs = payload or []
                if msgs:
                    # 逐条播放本轮对话(带"正在输入"), 而不是整屏一下刷出
                    self._dh_play_messages(msgs)
                    self.dh_status.configure(text=f"🎙 播报中 · 本轮 {len(msgs)} 条")
                    # 跑完后同步刷新其余看板(业绩/动态/待拍板可能有新数据)
                    for refresh in (self._dh_render_board, self._dh_render_feed, self._dh_render_gates):
                        try:
                            refresh()
                        except Exception:
                            pass
                else:
                    self.dh_status.configure(text="⚠ 本轮无对话")
            except Exception:
                pass
        elif kind == "dh_err":
            self.dh_status.configure(text=f"⚠ {payload}")
            self._set_status(f"⚠ 数字人公司: {payload}")
        elif kind == "ck_chain":
            self._handle_ck_chain(payload)
        elif kind == "err":
            if isinstance(payload, str) and payload.startswith("推流词"):
                self._update_title_progress("err:" + payload)
            self._set_status(f"⚠ {payload}")
            messagebox.showerror("错误", payload)
        else:
            self._set_status(str(payload))

    def _update_title_progress(self, text):
        """把『抓推流词』进度就近显示到标题优化页的进度条(不再只去顶部状态栏盲等)。"""
        if not hasattr(self, "title_prog"):
            return
        if text == "done":
            self.title_prog.set(1.0)
            self.title_prog_label.configure(
                text="✅ 推流词抓取完成，可在此页双击调整保留/剔除词", text_color="#1f9d55")
            # 若正停在标题页, 立刻用新词重算结果
            if self.selected_item:
                self._render_title_preview()
            return
        if isinstance(text, str) and text.startswith("err:"):
            self.title_prog.set(0)
            self.title_prog_label.configure(text=text[4:].strip(), text_color="#eb5757")
            return
        # 解析 抓取 i/N
        m = re.search(r"抓取\s+(\d+)\s*/\s*(\d+)", text or "")
        if m:
            i, n = int(m.group(1)), int(m.group(2))
            self.title_prog.set((i / n) if n else 0)
            self.title_prog_label.configure(text=text, text_color="#2f80ed")
        elif "过滤" in (text or ""):
            self.title_prog.set(0.92)
            self.title_prog_label.configure(text=text, text_color="#2f80ed")
        elif "即将打开" in (text or ""):
            self.title_prog.set(0.12)
            self.title_prog_label.configure(text=text, text_color="#2f80ed")
        else:
            # 画像 / 启动 等不确定阶段, 给个起步值 + 文字
            self.title_prog.set(0.06)
            self.title_prog_label.configure(text=text, text_color="#2f80ed")

    def _open_settings(self):
        """运费/佣金校准对话框: 把你的真实承运商报价与平台费率填进来, 定价立刻生效。"""
        sh = self.config.shipping
        s = ctk.CTkToplevel(self)
        s.title("运费 / 佣金 校准")
        s.geometry("480x560")
        s.transient(self)
        try:
            s.grab_set()
        except Exception:
            pass
        rows = []

        def mk(label, val, key, is_float=True, is_choice=None):
            fr = ctk.CTkFrame(s)
            fr.pack(fill="x", padx=12, pady=3)
            ctk.CTkLabel(fr, text=label, width=210, anchor="w").pack(side="left")
            if is_choice:
                e = ctk.CTkComboBox(fr, width=130, values=is_choice)
                e.set(str(val))
            else:
                e = ctk.CTkEntry(fr, width=130)
                e.insert(0, str(val))
            e.pack(side="right", padx=6)
            rows.append((key, e, is_float))
            return e

        ctk.CTkLabel(s, text="① 运费模板(按你的快递报价填)",
                     font=F(13, True), text_color="#2f80ed").pack(anchor="w", padx=12, pady=(10, 2))
        mk("运费模式", sh.mode, "mode", is_float=False, is_choice=["weight", "fixed"])
        mk("固定运费¥(fixed 模式用)", sh.fixed_fee, "fixed_fee")
        mk("固定模式·偏远附加¥", sh.remote_surcharge, "remote_surcharge")
        mk("内地首重(kg)", sh.first_weight, "first_weight")
        mk("内地首重费¥", sh.first_fee, "first_fee")
        mk("续重单位(kg)", sh.add_weight, "add_weight")
        mk("内地续重¥/单位", sh.add_fee, "add_fee")
        mk("偏远首重费¥", sh.remote_first_fee, "remote_first_fee")
        mk("偏远续重¥/单位", sh.remote_add_fee, "remote_add_fee")

        ctk.CTkLabel(s, text="② 平台费率 / 目标(类目佣金可在定价页按商品看)",
                     font=F(13, True), text_color="#2f80ed").pack(anchor="w", padx=12, pady=(10, 2))
        mk("默认佣金率%", round(self.config.commission_rate * 100, 2), "commission_rate")
        mk("支付费率%", round(self.config.payment_fee_rate * 100, 2), "payment_fee_rate")
        mk("目标净利率%", int(self.config.target_net_margin * 100), "target_net_margin")
        mk("点击成本上限¥", self.config.max_cpc, "max_cpc")
        mk("默认其他费(包装)¥", self.config.default_other_fee, "default_other_fee")

        prev = ctk.CTkLabel(s, text="", text_color="#1f9d55", justify="left")
        prev.pack(anchor="w", padx=14, pady=6)

        def refresh_preview(*a):
            try:
                d = {}
                for key, e, fl in rows:
                    d[key] = (float(e.get()) if fl else e.get())
                tmp = pricing.ShippingTemplate(
                    mode=d.get("mode", "weight"),
                    fixed_fee=d.get("fixed_fee", 3.0),
                    remote_surcharge=d.get("remote_surcharge", 5.0),
                    first_weight=d.get("first_weight", 1.0),
                    first_fee=d.get("first_fee", 3.5),
                    add_weight=d.get("add_weight", 1.0),
                    add_fee=d.get("add_fee", 1.5),
                    remote_first_fee=d.get("remote_first_fee", 10.0),
                    remote_add_fee=d.get("remote_add_fee", 6.0),
                )
                n = tmp.estimate(1.0, "")
                r = tmp.estimate(1.0, "新疆")
                prev.configure(text=f"示例(1kg):  内地运费 ¥{n}    |    偏远(新疆) ¥{r}")
            except Exception as ex:
                prev.configure(text=f"预览错误: {ex}")

        for _, e, _ in rows:
            e.bind("<KeyRelease>", refresh_preview)
            if isinstance(e, ctk.CTkComboBox):
                e.configure(command=lambda v: refresh_preview())
        refresh_preview()

        btns = ctk.CTkFrame(s)
        btns.pack(fill="x", padx=12, pady=(4, 12))

        def do_save():
            try:
                d = {}
                for key, e, fl in rows:
                    d[key] = (float(e.get()) if fl else e.get())
                sh.mode = d["mode"] if d["mode"] in ("fixed", "weight") else "weight"
                sh.fixed_fee = d["fixed_fee"]
                sh.remote_surcharge = d["remote_surcharge"]
                sh.first_weight = d["first_weight"]
                sh.first_fee = d["first_fee"]
                sh.add_weight = d["add_weight"]
                sh.add_fee = d["add_fee"]
                sh.remote_first_fee = d["remote_first_fee"]
                sh.remote_add_fee = d["remote_add_fee"]
                self.config.commission_rate = d["commission_rate"] / 100
                self.config.payment_fee_rate = d["payment_fee_rate"] / 100
                self.config.target_net_margin = d["target_net_margin"] / 100
                self.config.max_cpc = d["max_cpc"]
                self.config.default_other_fee = d["default_other_fee"]
                self._save_config()
                if self.products:
                    self._render_select()
                    self._render_price()
                self._set_status("运费/佣金已校准并保存")
                s.destroy()
            except ValueError:
                self._set_status("参数格式错误, 未保存")

        ctk.CTkButton(btns, text="保存并应用", width=130, command=do_save).pack(side="left", padx=12)
        ctk.CTkButton(btns, text="取消", width=90, command=s.destroy).pack(side="left", padx=10)

    def _set_status(self, text):
        self.status.configure(text=text)

    def set_license_status(self, status):
        """由启动器传入授权状态; 侧栏底部常驻显示体验倒计时。"""
        self.license_status = status
        if hasattr(self, "tabs") and hasattr(self.tabs, "set_license"):
            self.tabs.set_license(status.short(), status.state)

    def _open_license_panel(self):
        """侧栏「授权状态」入口: 查看剩余天数 / 输入授权码。"""
        try:
            import licensing_ui
            licensing_ui.open_panel(self, self.set_license_status)
        except Exception as e:
            self._set_status(f"授权面板打开失败: {e}")

    def _on_close(self):
        self._save_config()
        try:
            if hasattr(self, "monitor"):
                self.monitor.stop()
        except Exception:
            pass
        try:
            if hasattr(self, "competitor"):
                self.competitor.stop()
        except Exception:
            pass
        self.destroy()

    # ===== 1688 链接采集器对话框 =====
    def _open_collector(self, auto_listing=False, prefill=""):
        """采集 1688 商品链接(自采数据, 可直接用于上架)。

        在线抓取用 Playwright(需 playwright install chromium); 也支持解析本地保存的 HTML。

        auto_listing=True: 采完自动重新生成上架清单(上架导出页的直达入口)。
        """
        try:
            import collector
        except Exception as e:
            messagebox.showerror("模块缺失", f"collector 导入失败: {e}")
            return
        d = ctk.CTkToplevel(self)
        d.title("采集 1688 商品链接")
        d.geometry("720x680")
        d.minsize(640, 560)
        d.resizable(True, True)
        d.transient(self)
        try:
            d.grab_set()
        except Exception:
            pass

        # 说明文字: 重要警示用红, 常规信息用中性色, 分点更清爽
        info_text = ("用法: 在下方『商品链接清单』里粘贴/输入 1688 商品链接(每行一个, 形如 "
                     "detail.1688.com/offer/xxxx.html), 也可直接填纯数字商品ID。\n"
                     "• 登录态(cookie+本地会话)仅保存在本地 data/1688_state.json, 不上传; 采集时自动复用同一浏览器引擎注入。\n"
                     "• 进货运费抓不到会标注『需补』; 也可点『批量导入』导入已保存的 1688 详情页(HTML)或含链接的 txt/csv/xlsx/json。")
        ctk.CTkLabel(d, text=info_text, justify="left", font=F(11),
                     text_color=("white" if ctk.get_appearance_mode() == "Dark" else "#333333")
                     ).pack(anchor="w", padx=12, pady=(8, 2))
        warn_text = ("★ 重要: 1688 风控极严,『扫码登录』常手机端一直『正在加载』(发出的二维码是无效握手码)。"
                     "强烈建议把上方『登录方式』切到【账号密码登录】, 验证全在电脑浏览器内完成, 不卡手机。\n"
                     "★ 登录成功后自动访问详情页捕获 x5sec 风控凭证(日志显示『已捕获 x5sec』即成功); "
                     "若弹滑块, 浏览器停留最多 2 分钟等你手动滑过, 别急着关窗口。")
        ctk.CTkLabel(d, text=warn_text, justify="left", font=F(11),
                     text_color="#eb5757").pack(anchor="w", padx=12, pady=(2, 4))

        # 登录方式切换: 扫码(默认) / 账号密码(更稳, 绕过手机端 loading)
        mode_frame = ctk.CTkFrame(d)
        mode_frame.pack(anchor="w", padx=12, pady=(2, 2))
        ctk.CTkLabel(mode_frame, text="登录方式:", font=F(12)).pack(side="left", padx=(2, 6))
        login_mode = ctk.StringVar(value="扫码登录")
        mode_seg = ctk.CTkSegmentedButton(mode_frame, values=["扫码登录", "账号密码登录"],
                                         variable=login_mode, width=200)
        mode_seg.pack(side="left", padx=2)

        # ---------- 主操作按钮栏(固定在上方, 始终可见, 避免被下方清单/日志挤出窗口) ----------
        action_bar = ctk.CTkFrame(d)
        action_bar.pack(fill="x", padx=12, pady=(4, 4))
        # 第 1 行: 核心动作
        row1 = ctk.CTkFrame(action_bar)
        row1.pack(fill="x", pady=(2, 2))
        ctk.CTkButton(row1, text="开始采集(在线)", width=140, height=32, command=lambda: do_collect()).pack(side="left", padx=6)
        ctk.CTkButton(row1, text="批量导入", width=120, height=32, command=lambda: do_import(),
                      fg_color="#9b51e0", hover_color="#7b3fc4").pack(side="left", padx=6)
        ctk.CTkButton(row1, text="登录1688(一次性)", width=160, height=32, command=lambda: do_login(),
                      fg_color="#2f80ed", hover_color="#1f5fbf").pack(side="left", padx=6)
        ctk.CTkButton(row1, text="关闭", width=90, height=32, command=d.destroy).pack(side="right", padx=6)
        # 第 2 行: 登录过程中的辅助动作(点『登录1688』后才用到)
        row2 = ctk.CTkFrame(action_bar)
        row2.pack(fill="x", pady=(2, 2))
        ctk.CTkButton(row2, text="我已登录", width=140, height=30,
                      command=lambda: stop_ev.set(),
                      fg_color="#1f9d55", hover_color="#157a40").pack(side="left", padx=6)
        ctk.CTkButton(row2, text="刷新二维码", width=140, height=30,
                      command=lambda: refresh_ev.set()).pack(side="left", padx=6)
        ctk.CTkLabel(row2, text="(登录时在弹出的浏览器里操作, 这两按钮用于在界面侧辅助)",
                     font=F(11), text_color="#888").pack(side="left", padx=6)

        # ---------- 实时状态条(顶部, 与日志同步刷新; 验证码等待时会显示倒计时, 不再像"卡死") ----------
        status_lbl = ctk.CTkLabel(d, text="就绪。点『登录1688(一次性)』或『开始采集(在线)』。",
                                  font=F(12, True), text_color="#2f80ed")
        status_lbl.pack(anchor="w", padx=12, pady=(2, 4))

        # ---------- 链接管理区(可滚动清单 + 批量粘贴 + 逐行删除 + 全部删除) ----------
        link_box = ctk.CTkFrame(d)
        link_box.pack(fill="x", padx=12, pady=(2, 4))

        # ① 标题行: 清单标题 + 全部删除
        head = ctk.CTkFrame(link_box)
        head.pack(fill="x", padx=4, pady=(2, 2))
        ctk.CTkLabel(head, text="① 商品链接清单", font=F(13, True)).pack(side="left", padx=2)
        ctk.CTkLabel(head, text="", textvariable=None).pack(side="left", fill="x", expand=True)
        cnt_lbl = ctk.CTkLabel(head, text="共 0 个", font=F(11), text_color="#2f80ed")
        cnt_lbl.pack(side="left", padx=6)
        ctk.CTkButton(head, text="全部删除", width=90, fg_color="#eb5757", hover_color="#c0392b",
                      font=F(11), command=lambda: clear_all()).pack(side="right", padx=4)

        # ② 批量粘贴区(支持一次粘贴多行) + 加入列表
        paste_tb = ctk.CTkTextbox(link_box, height=52, font=F(11))
        paste_tb.pack(fill="x", padx=4, pady=(0, 2))
        paste_tb.insert("0.0", "在此粘贴 1688 商品链接(每行一个, 可一次粘贴多个), 然后点『加入列表』\n"
                              "也支持纯商品ID, 例如 643237120099")
        paste_tb.configure(text_color="gray")
        paste_tb.bind("<FocusIn>", lambda e: _clear_paste_placeholder())

        addrow = ctk.CTkFrame(link_box)
        addrow.pack(fill="x", padx=4, pady=(0, 2))
        single_entry = ctk.CTkEntry(addrow, placeholder_text="或在此输入单个链接/ID, 回车或点『添加』")
        single_entry.pack(side="left", fill="x", expand=True, padx=(0, 4))
        ctk.CTkButton(addrow, text="添加", width=70, command=lambda: add_single()).pack(side="left", padx=2)
        ctk.CTkButton(addrow, text="加入列表 ▶", width=110, command=lambda: add_from_paste()).pack(side="left", padx=2)
        single_entry.bind("<Return>", lambda e: add_single())

        # ③ 可滚动链接清单
        list_scroll = ctk.CTkScrollableFrame(link_box, height=150, label_text="已添加链接(可双击编辑, 行尾✕删除本行)")
        list_scroll.pack(fill="x", padx=4, pady=(2, 4))

        # 内部状态
        link_rows = []   # [(frame, entry)]
        link_entries = []  # [entry] —— do_collect 直接读这些

        def _clear_paste_placeholder():
            if paste_tb.get("0.0", "end").startswith("在此粘贴"):
                paste_tb.delete("0.0", "end")
                paste_tb.configure(text_color=("white" if ctk.get_appearance_mode() == "Dark" else "black"))

        def _render():
            for fr, _ in link_rows:
                fr.destroy()
            link_rows.clear()
            link_entries.clear()
            if not urls:
                empty = ctk.CTkLabel(list_scroll, text="（暂无链接，请在上方粘贴/输入后加入）",
                                     text_color="gray", font=F(11))
                empty.pack(anchor="w", padx=6, pady=8)
                link_rows.append((empty, None))
            else:
                for idx, u in enumerate(urls, 1):
                    row = ctk.CTkFrame(list_scroll)
                    row.pack(fill="x", padx=2, pady=2)
                    ctk.CTkLabel(row, text=f"{idx:>3}.", width=30, font=F(11),
                                 text_color="#888").pack(side="left", padx=(2, 4))
                    ent = ctk.CTkEntry(row, font=F(11))
                    ent.insert(0, u)
                    ent.pack(side="left", fill="x", expand=True, padx=2)
                    link_entries.append(ent)
                    ctk.CTkButton(row, text="✕", width=30, fg_color="#eb5757", hover_color="#c0392b",
                                  font=F(11),
                                  command=lambda i=idx - 1: remove_one(i)).pack(side="right", padx=(2, 4))
                    link_rows.append((row, ent))
            cnt_lbl.configure(text=f"共 {len(urls)} 个")

        def _normalize(raw: str):
            raw = raw.strip().rstrip("/")
            if not raw:
                return None
            # 只接受 1688 商品链接 或 纯数字商品ID, 其余(cookie串/无关链接)忽略
            if raw.isdigit():
                return f"https://detail.1688.com/offer/{raw}.html"
            if raw.startswith("http") and "1688.com" in raw and "offer" in raw:
                # 去掉 ?查询参数/#锚点, 让同一商品(带/不带追踪参数)只算一行, 避免重复
                base = raw.split("?")[0].split("#")[0]
                return base
            return None  # 非 1688 链接忽略, 避免误加 cookie 串

        # 从任意文本中找出 1688 商品链接/ID(兼容杂乱格式: 带无关字符、逗号/空格混排、多行)
        _OFFER_RE = re.compile(r"detail\.1688\.com/offer/(\d+)", re.I)
        _ID_RE = re.compile(r"(?<!\d)(\d{8,})(?!\d)")  # 8 位及以上独立数字(1688 商品ID)

        def _find_links(text: str):
            """只认两类输入, 杜绝『凭空多出行』:
            ① 完整 1688 商品链接 —— 用 _OFFER_RE 仅取 /offer/<数字>, 忽略 ?查询参数;
            ② 独立数字 token —— 先把整段文本里的完整 URL 抹掉再扫数字,
               避免把 ?ptid/pid/订单号 等长数字误判成商品ID(这是『5变11』的主因)。"""
            out, seen = [], set()
            # 1) 优先从完整 1688 商品链接抽取 offer ID(只取 /offer/<数字>, 忽略 ?查询参数)
            for m in _OFFER_RE.finditer(text or ""):
                u = f"https://detail.1688.com/offer/{m.group(1)}.html"
                if u not in seen:
                    seen.add(u); out.append(u)
            # 2) 仅对『独立数字 token』(用户手敲/单列的商品ID) 接受;
            #    先把完整 URL 行去掉, 避免把 ?查询参数里的长数字(ptid/pid/订单号)误判成商品ID
            cleaned = re.sub(r"https?://\S+", " ", text or "")
            for m in _ID_RE.finditer(cleaned):
                u = f"https://detail.1688.com/offer/{m.group(1)}.html"
                if u not in seen:
                    seen.add(u); out.append(u)
            return out

        def add_from_paste():
            _clear_paste_placeholder()
            text = paste_tb.get("0.0", "end")
            added = 0
            for u in _find_links(text):
                if u not in urls:
                    urls.append(u)
                    added += 1
            paste_tb.delete("0.0", "end")
            _render()
            if added:
                dq.put(f"已加入 {added} 个链接（共 {len(urls)} 个）")
            else:
                dq.put("未检测到有效 1688 链接(支持 detail.1688.com 链接或纯数字商品ID)")

        def add_single():
            v = single_entry.get().strip().rstrip("/")
            single_entry.delete(0, "end")
            if not v:
                return
            for part in v.replace(",", " ").split():
                n = _normalize(part)
                if n and n not in urls:
                    urls.append(n)
            _render()

        def remove_one(i):
            if 0 <= i < len(urls):
                removed = urls.pop(i)
                _render()
                dq.put(f"已删除: {removed}")

        def clear_all():
            if urls:
                urls.clear()
                _render()
                dq.put("已清空全部链接")

        urls = []  # 不预置任何示例链接: 你粘贴/输入几个就显示几个, 避免『凭空多出行』
        _render()

        # 有头/无头开关: 1688 对无头浏览器更敏感, 无头全拦截时可勾选有头重试
        headful_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(d, text="有头采集(遇验证码需手动通过时务必勾选, 会弹出真实浏览器窗口)", variable=headful_var,
                       font=F(11)).pack(anchor="w", padx=12, pady=(2, 2))

        log = ctk.CTkTextbox(d, height=210)
        log.pack(fill="both", expand=True, padx=12, pady=4)

        dq = queue.Queue()  # 对话框专属日志队列: 后台线程 -> 主线程
        stop_ev = threading.Event()  # 用户点『我已登录』时置位, 让登录线程立即保存并退出
        refresh_ev = threading.Event()  # 用户点『刷新二维码』时置位, 重新打开登录页

        def log_msg(s):
            log.configure(state="normal")
            log.insert("end", s + "\n")
            log.configure(state="disabled")
            log.see("end")
            # 同步刷新顶部状态条, 让用户随时看到当前进度(尤其验证码等待倒计时), 不再以为卡死
            try:
                status_lbl.configure(text=(s[:90] + "…") if len(s) > 90 else s)
            except Exception:
                pass

        def pump_log():
            try:
                while True:
                    log_msg(dq.get_nowait())
            except queue.Empty:
                pass
            d.after(150, pump_log)
        pump_log()

        save_dir = (ROOT / "data").as_posix()

        def _finish(res):
            if not res:
                dq.put("未解析出任何商品")
                return
            out_path = os.path.join(save_dir, "collected_1688.json")
            existing = []
            if os.path.exists(out_path):
                try:
                    existing = json.load(open(out_path, encoding="utf-8"))
                except Exception:
                    existing = []
            merged = {r["item_id"]: r for r in existing}
            for r in res:
                merged[r["item_id"]] = r
            json.dump(list(merged.values()), open(out_path, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
            dq.put(f"完成: 成功 {len(res)} 个, 已存 data/collected_1688.json")
            # 并入主选品并刷新(走与『导入1688缓存』相同路径)
            self.products = loader.load_from_json_file(out_path)
            self._emit("loaded", f"采集导入 {len(self.products)} 个")
            if auto_listing:
                self._emit("listing", f"新链接采集完成，已自动生成 {len(res)} 条上架候选")

        def worker_online(links):
            dq.put("开始在线抓取(需 chromium 浏览器)…")
            try:
                res = collector.collect(links, headless=not headful_var.get(), save_dir=save_dir,
                                        progress=lambda k, m: dq.put(f"[{k}] {m}"))
            except Exception as e:
                dq.put(f"采集失败: {e}")
                dq.put("提示: 若报『Executable doesn't exist』, 请先在命令行执行:  playwright install chromium")
                return
            _finish(res)

        def worker_local(paths):
            dq.put(f"解析本地 HTML: {len(paths)} 个文件…")
            try:
                res = collector.collect_from_html_files(list(paths))
            except Exception as e:
                dq.put(f"解析失败: {e}")
                return
            _finish(res)

        def worker_login():
            prefer = "password" if login_mode.get() == "账号密码登录" else "qr"
            dq.put(f"打开真实浏览器登录1688({login_mode.get()})…")
            try:
                ok = collector.interactive_login(
                    progress=lambda k, m: dq.put(f"[{k}] {m}"),
                    stop_event=stop_ev, refresh_event=refresh_ev, prefer=prefer)
            except Exception as e:
                dq.put(f"登录失败: {e}")
                return
            dq.put("登录完成, 现在可以返回『开始采集(在线)』了" if ok else "登录未成功, 请重试")

        def do_collect():
            links = [e.get().strip().rstrip("/") for e in link_entries if e.get().strip()]
            if not links:
                dq.put("请先添加 1688 链接（在上方清单加入）")
                return
            threading.Thread(target=worker_online, args=(links,), daemon=True).start()

        def do_import():
            """批量导入: 支持 txt/csv/xlsx/json/html 多种格式, 自动抽取 1688 链接/商品ID。
            - txt/csv/xlsx/json: 抽取链接/ID 加入上方清单(供在线采集)
            - html/htm: 直接解析已保存的详情页并并入主选品(等价于原『选择本地HTML』)
            """
            paths = filedialog.askopenfilenames(
                title="批量导入 1688 链接(支持 txt/csv/xlsx/json/html)",
                filetypes=[("全部支持", "*.txt;*.csv;*.xlsx;*.xls;*.json;*.html;*.htm"),
                           ("文本/CSV", "*.txt;*.csv"),
                           ("Excel", "*.xlsx;*.xls"),
                           ("JSON", "*.json"),
                           ("本地HTML", "*.html;*.htm"),
                           ("All", "*.*")])
            if not paths:
                return
            html_paths, added = [], 0
            for p in paths:
                ext = p.lower().rsplit(".", 1)[-1]
                if ext in ("html", "htm"):
                    html_paths.append(p)
                    continue
                text = ""
                try:
                    if ext == "txt":
                        text = open(p, encoding="utf-8", errors="ignore").read()
                    elif ext == "csv":
                        import csv as _csv
                        with open(p, encoding="utf-8", errors="ignore", newline="") as f:
                            text = "\n".join(",".join("" if c is None else str(c) for c in row)
                                            for row in _csv.reader(f))
                    elif ext in ("xlsx", "xls"):
                        try:
                            import openpyxl
                            wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
                            rows = []
                            for ws in wb.worksheets:
                                for r in ws.iter_rows(values_only=True):
                                    rows.append(" ".join("" if c is None else str(c) for c in r))
                            text = "\n".join(rows)
                        except Exception as e:
                            dq.put(f"读取Excel失败 {p}: {e}")
                            continue
                    elif ext == "json":
                        import json as _json
                        try:
                            data = _json.load(open(p, encoding="utf-8"))
                        except Exception as e:
                            dq.put(f"读取JSON失败 {p}: {e}")
                            continue
                        # 兼容多种 JSON 结构: 字符串列表 / 对象列表(取 url/link/item_id/offer)
                        # 或 {products/data/items/list:[...]}, 全部转为文本再统一抽取
                        def _walk(o):
                            if isinstance(o, str):
                                yield o
                            elif isinstance(o, list):
                                for x in o:
                                    yield from _walk(x)
                            elif isinstance(o, dict):
                                for k in ("url", "link", "offer_url", "item_url", "item_id", "offer", "id"):
                                    if o.get(k) is not None:
                                        yield str(o[k])
                                for v in o.values():
                                    yield from _walk(v)
                        text = "\n".join(_walk(data))
                    else:
                        text = open(p, encoding="utf-8", errors="ignore").read()
                    for u in _find_links(text):
                        if u not in urls:
                            urls.append(u)
                            added += 1
                except Exception as e:
                    dq.put(f"导入失败 {p}: {e}")
            if html_paths:
                threading.Thread(target=worker_local, args=(list(html_paths),), daemon=True).start()
            if added:
                _render()
                dq.put(f"批量导入: 已加入 {added} 个链接（共 {len(urls)} 个）")
            elif not html_paths:
                dq.put("批量导入: 未从文件中检测到有效 1688 链接/ID")

        def do_login():
            threading.Thread(target=worker_login, daemon=True).start()

        # AI 助手预填: 外部(如 AI 助手)识别出的链接清单直接进列表, 仍需人工点『开始采集』
        if prefill:
            added = 0
            for u in _find_links(prefill):
                if u not in urls:
                    urls.append(u)
                    added += 1
            if added:
                _render()
                dq.put(f"AI 助手已预填 {added} 个链接, 确认后点『开始采集(在线)』")


if __name__ == "__main__":
    try:
        Workbench().mainloop()
    except Exception:
        # pythonw 无控制台, 把启动错误落盘并弹窗, 避免静默失败
        import traceback as _tb
        import os as _os
        _log = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "data", "launch_error.log")
        try:
            _os.makedirs(_os.path.dirname(_log), exist_ok=True)
            with open(_log, "w", encoding="utf-8") as _fh:
                _fh.write("拼多多工作台启动失败:\n" + _tb.format_exc())
        except Exception:
            pass
        try:
            import tkinter as _tk
            from tkinter import messagebox as _mb
            _r = _tk.Tk()
            _r.withdraw()
            _mb.showerror("启动失败", f"拼多多工作台启动出错, 详情见:\n{_log}\n\n{_tb.format_exc()[:900]}")
        except Exception:
            pass
