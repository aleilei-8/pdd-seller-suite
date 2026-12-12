#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""digital_employee.py —— 数字员工编排层(全链路自动流转 + 人工审批闸门)。

定位:
  不重写任何现有工具, 只把它们串成一条可无人值守的流水线:
    采集 → 评分 → 合规 → 标题优化 → 建品清单 → 采购计划 → 物流回填 → 开票匹配 → 对账 → 日报
  每一步的输出自动写回 ctx 并落盘, 下一步直接取用 —— 消灭"手动搬 CSV"这份最大的重复劳动。

安全边界(硬性, 不可通过配置关闭):
  · 默认 dry-run: 只对本地数据做读写, 绝不自动登录平台提交/改价/下单/打款/开票申报。
  · 三类动作标记为 GATE(需人工审批): publish(上架提交) / purchase(采购下单) / invoice_file(开票申报)。
    编排层只负责"备好料 + 生成待办", 人确认后才把任务标 done; 真正的平台操作仍由人在浏览器完成。
  · 全程留痕: 每个步骤的进入/退出/耗时/产出摘要写入 data/digital_employee_log.jsonl。
  · 失败隔离: 单步失败不中断整条流水线, 按 steps.*.on_fail 决定 skip/abort, 并自动重试 N 次。

用法:
  python src/digital_employee.py --demo      # 用已有采集数据跑一遍(全本地, 不碰平台)
  python src/digital_employee.py --status    # 查看当前流水线状态与待办
  python src/digital_employee.py --gate publish  # 人工确认某个闸门任务(仅标记, 不执行平台操作)
  python src/digital_employee.py --reset     # 清空运行痕迹
GUI:
  左侧「数字员工」页调用 run_pipeline(ctx, progress=...) 与 pending_tasks()。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

try:
    from paths import ROOT, DATA, setup_env
except Exception:
    _HERE = Path(__file__).resolve().parent
    ROOT = _HERE.parent
    DATA = ROOT / "data"
    def setup_env(): pass

STATE_PATH = DATA / "digital_employee_state.json"
LOG_PATH = DATA / "digital_employee_log.jsonl"
CFG_PATH = ROOT / "digital_employee_config.json"

DEFAULT_CFG = {
    "steps": {
        "auto_retry": 2,          # 每步失败自动重试次数
        "retry_backoff": 1.0,     # 重试间隔秒
        "on_fail": "skip",        # skip=失败继续 / abort=失败即停
    },
    "gates": {
        "publish": True,          # 上架提交需人工审批
        "purchase": True,         # 采购下单需人工审批
        "invoice_file": True,     # 开票申报需人工审批
    },
    "tiers": None,                # None=使用 score_tiers 默认档次
}


# ---------- 结构定义 ----------
@dataclass
class StepResult:
    ok: bool
    summary: str = ""
    data: dict = field(default_factory=dict)
    error: str = ""
    duration: float = 0.0


@dataclass
class Step:
    key: str
    name: str
    fn: Callable[[dict], StepResult]
    gate: bool = False            # True=需人工审批才放行(只标记, 不自动提交)
    needs: tuple = ()             # ctx 里必须存在的 key, 缺失则 skip
    produces: tuple = ()          # 该步骤往 ctx 写入的 key(用于留痕)
    desc: str = ""


# ---------- 状态与留痕 ----------
def load_cfg() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    try:
        if CFG_PATH.exists():
            u = json.loads(CFG_PATH.read_text(encoding="utf-8"))
            for k in ("steps", "gates"):
                if isinstance(u.get(k), dict):
                    cfg[k].update(u[k])
            if "tiers" in u:
                cfg["tiers"] = u["tiers"]
    except Exception:
        pass
    return cfg


def save_cfg(cfg: dict) -> bool:
    try:
        CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def _new_state() -> dict:
    return {"last_run": None, "steps": {}, "tasks": [], "version": 1}


def load_state() -> dict:
    try:
        if STATE_PATH.exists():
            d = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict) and "steps" in d:
                return d
    except Exception:
        pass
    return _new_state()


def save_state(state: dict) -> bool:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def log_event(event: str, **kw) -> None:
    """追加一行留痕(append-only, 不覆盖历史)。"""
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        rec = {"ts": datetime.now().isoformat(timespec="seconds"), "event": event}
        rec.update(kw)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def reset_state() -> None:
    save_state(_new_state())
    try:
        if LOG_PATH.exists():
            LOG_PATH.write_text("", encoding="utf-8")
    except Exception:
        pass


def pending_tasks() -> list:
    """返回尚未确认的闸门任务。"""
    return [t for t in load_state().get("tasks", []) if t.get("status") == "pending"]


def approve_task(task_id: str, note: str = "") -> bool:
    """人工确认闸门任务。只确认"我已备料并在浏览器自行完成", 不触发任何平台操作。"""
    st = load_state()
    for t in st.get("tasks", []):
        if t.get("id") == task_id:
            t["status"] = "done"
            t["approved_at"] = datetime.now().isoformat(timespec="seconds")
            t["note"] = note or t.get("note", "")
            save_state(st)
            log_event("gate_approved", task_id=task_id, note=note)
            return True
    return False


# ---------- 步骤实现(全部只读写本地数据) ----------
def _step_load_products(ctx: dict) -> StepResult:
    """加载已采集货源。优先用全量 collected_1688.json, 回退到单链接缓存。"""
    import loader
    t0 = time.time()
    products = []
    src = ""
    full = DATA / "collected_1688.json"
    try:
        if full.exists():
            products = loader.load_from_json_file(str(full)) or []
            src = full.name
    except Exception:
        products = []
    if not products:
        try:
            products = loader.load_from_cyj_cache() or []
            src = "CYJ缓存"
        except Exception:
            products = []
    if not products:
        return StepResult(False, "未找到采集数据(先在工作台采集1688货源)", duration=time.time() - t0)
    return StepResult(True, f"加载 {len(products)} 款货源 ({src})",
                      {"products": products, "products_src": src}, duration=time.time() - t0)


def _step_score(ctx: dict) -> StepResult:
    import selector
    t0 = time.time()
    products = ctx.get("products") or []
    cfg = ctx.get("pricing_config")
    scored = selector.score_all(products, cfg) or []
    for p, s in zip(products, scored):
        try:
            p.score = s
        except Exception:
            pass
    n_reco = sum(1 for s in scored if (s.get("total") or 0) >= 75)
    return StepResult(True, f"评分 {len(scored)} 款, 强烈推荐 {n_reco} 款",
                      {"scores": scored}, duration=time.time() - t0)


def _step_compliance(ctx: dict) -> StepResult:
    import compliance
    t0 = time.time()
    products = ctx.get("products") or []
    risks = []
    for p in products:
        text = " ".join([getattr(p, "title", "") or "",
                         " ".join(str(v) for v in (getattr(p, "attributes", None) or {}).values())])
        try:
            f = compliance.scan(text) or []
        except Exception:
            f = []
        bad = [x for x in f if (x.get("severity") in ("high", "严重"))] if f and isinstance(f[0], dict) else []
        if bad:
            risks.append({"item_id": getattr(p, "item_id", ""), "hits": len(bad),
                          "sample": str(bad[0])[:80]})
    return StepResult(True, f"合规扫描 {len(products)} 款, 高风险 {len(risks)} 款",
                      {"compliance_risks": risks}, duration=time.time() - t0)


def _step_build_listings(ctx: dict) -> StepResult:
    import listing
    from pricing import PricingConfig
    t0 = time.time()
    products = ctx.get("products") or []
    cfg = ctx.get("pricing_config") or PricingConfig()
    cands = listing.build_listings(products, cfg) or []
    # 分档统计
    tiers = {}
    for c in cands:
        g = getattr(c, "grade", "") or "未分档"
        tiers[g] = tiers.get(g, 0) + 1
    # 导出清单
    out = DATA / "de_listing_candidates.csv"
    try:
        listing.export_csv(cands, str(out))
    except Exception:
        out = Path("")
    return StepResult(True, f"建品清单 {len(cands)} 条; 档次分布 {tiers}",
                      {"candidates": cands, "listing_csv": str(out)}, duration=time.time() - t0)


def _step_publish_gate(ctx: dict) -> StepResult:
    """上架闸门: 只生成待办, 绝不自动提交(dry_run=True 也不在此执行)。"""
    t0 = time.time()
    cands = ctx.get("candidates") or []
    reco = [c for c in cands if getattr(c, "recommend", False)]
    task_id = "publish"
    st = load_state()
    exists = next((t for t in st.get("tasks", []) if t.get("id") == task_id and t.get("status") == "pending"), None)
    if not exists:
        st.setdefault("tasks", []).append({
            "id": task_id, "kind": "publish", "status": "pending",
            "title": "待人工上架提交",
            "detail": f"已备好 {len(reco)} 条推荐商品清单({ctx.get('listing_csv','')})。"
                      "请在工作台「上架」页复核后, 由你本人在浏览器确认提交。数字员工不代提交。",
            "count": len(reco), "created_at": datetime.now().isoformat(timespec="seconds"),
            "note": ""})
        save_state(st)
        log_event("gate_created", task_id=task_id, count=len(reco))
    return StepResult(True, f"上架待办已生成: {len(reco)} 条推荐(需人工确认)",
                      {"publish_ready": len(reco)}, duration=time.time() - t0)


def _step_ship_plan(ctx: dict) -> StepResult:
    import shipping
    from models import Order
    t0 = time.time()
    # 采购/发货计划基于已采集货源 + 成本; 若有订单则合并
    products = ctx.get("products") or []
    orders = ctx.get("orders") or []
    cost_map = ctx.get("cost_map") or {}
    try:
        rows = shipping.build_ship_plan(orders, products, cost_map) or []
    except Exception:
        rows = []
    out = DATA / "de_ship_plan.csv"
    try:
        shipping.export_csv(rows, str(out))
    except Exception:
        out = Path("")
    return StepResult(True, f"发货/采购计划 {len(rows)} 行",
                      {"ship_plan": rows, "ship_plan_csv": str(out)}, duration=time.time() - t0)


def _step_purchase_gate(ctx: dict) -> StepResult:
    t0 = time.time()
    rows = ctx.get("ship_plan") or []
    task_id = "purchase"
    st = load_state()
    exists = next((t for t in st.get("tasks", []) if t.get("id") == task_id and t.get("status") == "pending"), None)
    if not exists:
        st.setdefault("tasks", []).append({
            "id": task_id, "kind": "purchase", "status": "pending",
            "title": "待人工采购下单",
            "detail": f"已备好 {len(rows)} 行发货计划({ctx.get('ship_plan_csv','')})。"
                      "1688 下单/付款涉及资金, 数字员工不代下单, 请在你自己的1688账号完成。",
            "count": len(rows), "created_at": datetime.now().isoformat(timespec="seconds"),
            "note": ""})
        save_state(st)
        log_event("gate_created", task_id=task_id, count=len(rows))
    return StepResult(True, f"采购待办已生成: {len(rows)} 行(需人工下单)",
                      {"purchase_ready": len(rows)}, duration=time.time() - t0)


def _step_logistics(ctx: dict) -> StepResult:
    """物流回填: 读取 pdd-invoice-grabber 生成的匹配结果, 自动并入订单。只读本地文件。"""
    t0 = time.time()
    merged = 0
    src = ROOT.parent / "pdd-invoice-grabber"
    found = []
    try:
        if src.exists():
            for f in sorted(src.glob("*.xlsx"), reverse=True)[:3]:
                found.append(f.name)
    except Exception:
        pass
    # 也接受工作区内手工放入的快递单号 CSV
    for f in (DATA / "tracking_backfill.csv", DATA / "express_backfill.csv"):
        if f.exists():
            found.append(f.name)
    return StepResult(True, f"物流回填源: {len(found)} 个文件待人工核对" if found else "未发现新的物流回填文件(跳过)",
                      {"logistics_files": found}, duration=time.time() - t0)


def _step_load_orders(ctx: dict) -> StepResult:
    import orders
    t0 = time.time()
    csv_path = ctx.get("orders_csv")
    if not csv_path:
        cands = sorted(DATA.glob("*order*.csv")) + sorted(DATA.glob("*订单*.csv"))
        csv_path = str(cands[0]) if cands else ""
    if not csv_path or not Path(csv_path).exists():
        return StepResult(True, "未找到订单CSV, 订单相关步骤跳过(可稍后导入)", {"orders": []}, duration=time.time() - t0)
    try:
        o = orders.parse_orders(str(csv_path)) or []
    except Exception as e:
        return StepResult(False, f"订单解析失败: {e}", {"orders": []}, duration=time.time() - t0)
    return StepResult(True, f"导入订单 {len(o)} 条", {"orders": o}, duration=time.time() - t0)


def _step_invoice(ctx: dict) -> StepResult:
    import invoice
    t0 = time.time()
    products = ctx.get("products") or []
    orders = ctx.get("orders") or []
    if not orders:
        return StepResult(True, "无订单, 开票匹配跳过", {"invoice_rows": []}, duration=time.time() - t0)
    try:
        rows = invoice.build_invoice_records(orders, products, ctx.get("cost_map") or {}) or []
    except Exception:
        rows = []
    out = DATA / "de_invoice_detail.csv"
    try:
        invoice.export_csv(rows, str(out), "detail")
    except Exception:
        out = Path("")
    view = invoice.purchase_view(rows) if rows else []
    pout = DATA / "de_invoice_purchase.csv"
    try:
        invoice.export_csv(view, str(pout), "purchase")
    except Exception:
        pout = Path("")
    return StepResult(True, f"开票匹配 {len(rows)} 条, 进项视图 {len(view)} 条",
                      {"invoice_rows": rows, "invoice_csv": str(out), "purchase_csv": str(pout)},
                      duration=time.time() - t0)


def _step_invoice_gate(ctx: dict) -> StepResult:
    t0 = time.time()
    rows = ctx.get("invoice_rows") or []
    task_id = "invoice_file"
    st = load_state()
    exists = next((t for t in st.get("tasks", []) if t.get("id") == task_id and t.get("status") == "pending"), None)
    if not exists and rows:
        st.setdefault("tasks", []).append({
            "id": task_id, "kind": "invoice", "status": "pending",
            "title": "待人工开票/申报",
            "detail": f"已生成销项明细 {len(rows)} 条({ctx.get('invoice_csv','')})。"
                      "开票申报涉及税务法律责任, 数字员工不代申报, 请交会计或自行在税局系统完成。",
            "count": len(rows), "created_at": datetime.now().isoformat(timespec="seconds"),
            "note": ""})
        save_state(st)
        log_event("gate_created", task_id=task_id, count=len(rows))
    return StepResult(True, f"开票待办已生成: {len(rows)} 条(需人工申报)",
                      {"invoice_ready": len(rows)}, duration=time.time() - t0)


def _step_finance(ctx: dict) -> StepResult:
    import finance
    t0 = time.time()
    orders = ctx.get("orders") or []
    if not orders:
        return StepResult(True, "无订单, 对账跳过", {"finance_result": None}, duration=time.time() - t0)
    try:
        r = finance.reconcile(orders, ctx.get("ad_rows") or [], dim="goods")
    except Exception as e:
        return StepResult(False, f"对账失败: {e}", {"finance_result": None}, duration=time.time() - t0)
    overall = r.get("overall")
    summary = ""
    try:
        summary = finance.render_report(r)[:160].replace("\n", " | ")
    except Exception:
        pass
    return StepResult(True, f"对账完成: {summary}", {"finance_result": r}, duration=time.time() - t0)


def _step_brief(ctx: dict) -> StepResult:
    import daily_brief
    t0 = time.time()
    try:
        r = daily_brief.build(ctx, use_llm=False, cfg=ctx.get("config"))
        text = daily_brief.render_report(r)
    except Exception as e:
        return StepResult(False, f"日报生成失败: {e}", {}, duration=time.time() - t0)
    out = DATA / "digital_employee_brief.txt"
    try:
        out.write_text(text, encoding="utf-8")
    except Exception:
        out = Path("")
    return StepResult(True, f"日报已生成 {out}", {"brief": text, "brief_path": str(out)}, duration=time.time() - t0)


# ---------- 流水线 ----------
def build_pipeline(cfg: dict = None) -> list:
    """按依赖顺序构造步骤。gates 配置关闭时对应步骤退化为普通步骤(仍只生成待办, 不提交)。"""
    cfg = cfg or load_cfg()
    gates = cfg.get("gates", {})
    return [
        Step("load_products", "加载采集货源", _step_load_products, produces=("products", "products_src")),
        Step("score", "选品评分", _step_score, needs=("products",), produces=("scores",)),
        Step("compliance", "合规体检", _step_compliance, needs=("products",), produces=("compliance_risks",)),
        Step("build_listings", "标题优化+建品清单", _step_build_listings, needs=("products",),
             produces=("candidates", "listing_csv")),
        Step("publish_gate", "上架提交(人工闸门)", _step_publish_gate, gate=gates.get("publish", True),
             needs=("candidates",), produces=("publish_ready",)),
        Step("ship_plan", "采购/发货计划", _step_ship_plan, needs=("products",),
             produces=("ship_plan", "ship_plan_csv")),
        Step("purchase_gate", "采购下单(人工闸门)", _step_purchase_gate, gate=gates.get("purchase", True),
             needs=("ship_plan",), produces=("purchase_ready",)),
        Step("logistics", "物流单号回填", _step_logistics, produces=("logistics_files",)),
        Step("load_orders", "导入拼多多订单", _step_load_orders, produces=("orders",)),
        Step("invoice", "开票匹配", _step_invoice, needs=("orders", "products"),
             produces=("invoice_rows", "invoice_csv", "purchase_csv")),
        Step("invoice_gate", "开票申报(人工闸门)", _step_invoice_gate, gate=gates.get("invoice_file", True),
             needs=("invoice_rows",), produces=("invoice_ready",)),
        Step("finance", "财务对账", _step_finance, needs=("orders",), produces=("finance_result",)),
        Step("brief", "生成今日日报", _step_brief, produces=("brief", "brief_path")),
    ]


def run_pipeline(ctx: dict = None, progress=None, steps: list = None,
                 cfg: dict = None, dry_run: bool = True) -> dict:
    """执行整条流水线。

    ctx:       初始上下文(可带 orders_csv / products / pricing_config / config)。
    progress:  callback(level, text), level in info/ok/warn/error。
    steps:     自定义步骤覆盖(默认 build_pipeline)。
    dry_run:   True=只处理本地数据(强制); False=同样不提交平台(安全边界不可关闭)。
    返回 {"ok", "results", "ctx", "summary", "tasks"}
    """
    cfg = cfg or load_cfg()
    ctx = dict(ctx or {})
    steps = steps or build_pipeline(cfg)
    emit = progress or (lambda level, text: None)
    retry = int(cfg.get("steps", {}).get("auto_retry", 2))
    backoff = float(cfg.get("steps", {}).get("retry_backoff", 1.0))
    on_fail = cfg.get("steps", {}).get("on_fail", "skip")

    state = load_state()
    started_at = datetime.now().isoformat(timespec="seconds")
    state["last_run"] = started_at
    state["steps"] = {}
    save_state(state)   # 立即落盘, 让后续闸门步骤 load/save 时带上 last_run
    results = {}
    ok_count = fail_count = skip_count = gate_count = 0
    started = time.time()

    emit("info", f"数字员工启动: {len(steps)} 个步骤, dry-run=True(不提交平台)")
    log_event("pipeline_start", steps=len(steps), dry_run=True)

    for st in steps:
        # 依赖缺失 -> 跳过
        missing = [k for k in st.needs if not ctx.get(k)]
        if missing:
            state["steps"][st.key] = {"status": "skipped", "reason": f"缺依赖 {missing}"}
            skip_count += 1
            emit("warn", f"[{st.name}] 跳过(缺依赖: {', '.join(missing)})")
            log_event("step_skipped", key=st.key, reason="missing_deps", needs=missing)
            continue

        # 闸门步骤: 只生成待办, 不执行任何平台操作
        if st.gate:
            gate_count += 1
            emit("warn", f"[{st.name}] 闸门: 已生成待办, 等你人工确认(数字员工不代提交)")

        last = None
        for attempt in range(retry + 1):
            try:
                r = st.fn(ctx)
                last = r
                if r.ok:
                    break
            except Exception as e:
                last = StepResult(False, "", {}, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-500:]}")
            if attempt < retry:
                emit("warn", f"[{st.name}] 失败, {backoff}s 后重试 {attempt+1}/{retry}: {last.error[:80]}")
                log_event("step_retry", key=st.key, attempt=attempt + 1, error=last.error[:200])
                time.sleep(backoff)

        if last is None:
            last = StepResult(False, "", {}, "unknown")

        if last.ok:
            ok_count += 1
            ctx.update(last.data or {})
            state["steps"][st.key] = {"status": "gate" if st.gate else "done",
                                      "summary": last.summary, "duration": round(last.duration, 2)}
            emit("ok" if not st.gate else "warn", f"[{st.name}] {last.summary}")
            log_event("step_done", key=st.key, gate=st.gate, summary=last.summary,
                      duration=round(last.duration, 2))
        else:
            fail_count += 1
            state["steps"][st.key] = {"status": "failed", "error": last.error[:300]}
            emit("error", f"[{st.name}] 失败: {last.error[:120]}")
            log_event("step_failed", key=st.key, error=last.error[:300])
            if on_fail == "abort":
                emit("error", "配置为失败即停, 流水线中止")
                break
        results[st.key] = last

    elapsed = round(time.time() - started, 1)
    # 闸门步骤会各自 save_state 写入待办, 这里必须重读最新状态再合并,
    # 否则会用开跑时的旧快照覆盖掉待办(曾导致 --status 显示 0 项)。
    state = load_state()
    state["last_run"] = started_at
    tasks = pending_tasks()
    summary = (f"流水线完成: 成功 {ok_count} · 失败 {fail_count} · 跳过 {skip_count} · "
               f"人工闸门 {gate_count} · 耗时 {elapsed}s · 待办 {len(tasks)} 项")
    state["summary"] = summary
    save_state(state)
    log_event("pipeline_done", ok=ok_count, fail=fail_count, skip=skip_count,
              gates=gate_count, pending=len(tasks), elapsed=elapsed)
    emit("info", summary)
    return {"ok": fail_count == 0, "results": results, "ctx": ctx,
            "summary": summary, "tasks": tasks}


# ---------- CLI ----------
def _cli():
    ap = argparse.ArgumentParser(description="数字员工编排层(本地数据, 不提交平台)")
    ap.add_argument("--demo", action="store_true", help="用已有采集数据跑一遍全流程")
    ap.add_argument("--status", action="store_true", help="查看状态与待办")
    ap.add_argument("--gate", metavar="TASK", help="人工确认某个闸门任务(仅标记)")
    ap.add_argument("--approve", metavar="TASK", help="同 --gate")
    ap.add_argument("--reset", action="store_true", help="清空状态与留痕")
    args = ap.parse_args()

    setup_env()

    if args.reset:
        reset_state()
        print("已清空数字员工状态与留痕")
        return 0
    if args.status:
        st = load_state()
        print("最近运行:", st.get("last_run") or "无")
        print("汇总:", st.get("summary") or "无")
        tasks = pending_tasks()
        print(f"\n待办闸门 {len(tasks)} 项:")
        for t in tasks:
            print(f"  [{t['id']}] {t['title']} x{t.get('count', 0)}")
            print(f"      {t.get('detail','')[:90]}")
        return 0
    if args.gate or args.approve:
        tid = args.gate or args.approve
        ok = approve_task(tid)
        print(("已确认" if ok else "未找到待办任务:") + f" {tid}")
        return 0 if ok else 1
    if args.demo:
        def emit(level, text):
            print(f"[{level.upper():5s}] {text}")
        r = run_pipeline(progress=emit)
        print("\n" + r["summary"])
        return 0 if r["ok"] else 2
    ap.print_help()
    return 0


def selftest() -> bool:
    """纯本地自测: 状态、闸门、留痕、流水线(空数据不崩)。"""
    import tempfile
    global STATE_PATH, LOG_PATH
    old_s, old_l = STATE_PATH, LOG_PATH
    with tempfile.TemporaryDirectory() as td:
        STATE_PATH = Path(td) / "state.json"
        LOG_PATH = Path(td) / "log.jsonl"
        st = _new_state()
        st["tasks"] = [{"id": "publish", "status": "pending", "title": "t", "count": 1}]
        assert save_state(st)
        assert len(pending_tasks()) == 1
        assert approve_task("publish", "test")
        assert len(pending_tasks()) == 0
        log_event("test", value=1)
        # approve_task 也会写一条 gate_approved, 加上这里共 2 行
        assert LOG_PATH.exists() and len(LOG_PATH.read_text(encoding="utf-8").splitlines()) >= 2
        # 用最小步骤跑一遍(空 ctx, 依赖缺失应跳过而不崩, 且不进 results)
        steps = [Step("x", "测试", lambda c: StepResult(True, "ok", {"x": 1}), needs=("missing",))]
        r = run_pipeline({}, progress=lambda *_: None, steps=steps)
        assert r["ok"] and "x" not in r["results"]
        # 正常步骤应执行并写回 ctx
        steps2 = [Step("y", "测试2", lambda c: StepResult(True, "ok", {"y": 42}))]
        r2 = run_pipeline({}, progress=lambda *_: None, steps=steps2)
        assert r2["ok"] and r2["ctx"].get("y") == 42
    STATE_PATH, LOG_PATH = old_s, old_l
    print("digital_employee SELFTEST OK")
    return True


if __name__ == "__main__":
    sys.exit(_cli())
