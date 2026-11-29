#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""真实登录环境验证 _ensure_sku_dims()。

安全边界:
  · 只进入发布表单并尝试创建规格维度, 绝不点最终提交。
  · 使用项目内 pdd_profile 持久化登录态; 未登录会弹出浏览器等用户扫码。
  · 全过程写 data/sku_dims_live_test.json 与 data/debug_sku_dims_*.html。
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import paths as _paths  # noqa: E402
_paths.setup_env()

import pdd_session as sess  # noqa: E402
import pdd_publish as pub  # noqa: E402
import pdd_images as pimg  # noqa: E402

ITEM_ID = "1086659337510"
OUT = ROOT / "data" / "sku_dims_live_test.json"
LOG = []


def P(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    LOG.append(line)
    print(line, flush=True)


def load_item():
    raw = json.loads((ROOT / "data" / "collected_1688.json").read_text(encoding="utf-8"))
    items = list(raw.values()) if isinstance(raw, dict) else raw
    for c in items:
        if str(c.get("item_id")) == ITEM_ID:
            c = dict(c)
            c["title"] = c.get("title") or c.get("name") or "美妆工具套装"
            return c
    raise RuntimeError(f"未找到采集样本 {ITEM_ID}")


def dom_probe(page, tag):
    """抓取规格区 DOM 线索, 便于按真实后台校准选择器。"""
    js = r"""() => {
      const kw = ['添加规格类型','规格类型','颜色','尺码','规格值','自定义'];
      const out = {};
      for (const k of kw) {
        const all = Array.from(document.querySelectorAll('button,span,div,li,[role=option],input'))
          .filter(e => (e.innerText || e.value || '').includes(k) && (e.offsetParent !== null || e.offsetWidth > 0));
        out[k] = all.slice(0, 6).map(e => ({
          tag: e.tagName,
          text: (e.innerText || e.value || '').trim().slice(0, 40),
          cls: (e.className || '').toString().slice(0, 100),
          testid: e.getAttribute('data-testid') || '',
          track: e.getAttribute('data-tracking-click-viewid') || '',
          html: e.outerHTML.slice(0, 260)
        }));
      }
      out._counts = {
        addBtn: Array.from(document.querySelectorAll('button,span,div'))
          .filter(e => (e.innerText || '').trim() === '添加规格类型').length,
        options: document.querySelectorAll('[role=option],li').length,
        specInputs: document.querySelectorAll("input[placeholder*='规格值'], input[placeholder*='规格'], input[placeholder*='值']").length,
        skuRows: document.querySelectorAll('[data-testid="beast-core-table-body-tr"]').length,
        freight: document.querySelectorAll('[id="service.is_default_template_id"]').length
      };
      return out;
    }"""
    try:
        return page.evaluate(js)
    except Exception as e:
        return {"error": str(e)[:200]}


def main():
    c = load_item()
    cfg = pub._load_cfg()
    cfg["auto_create_sku_dims"] = True
    result = {"item_id": ITEM_ID, "title": c.get("title"), "steps": [], "ok": False}

    pw, ctx = sess.launch_context(headless=False)
    try:
        page = sess.ensure_login(ctx, timeout=300, progress=P)
        P(f"登录态就绪: {page.url}")

        # 复用发布向导入口(修掉列表页被误判为 step2 的问题)
        opened, msg, stage = pub._open_create_form(page, c, cfg, P)
        P(f"发布向导: opened={opened}, stage={stage}, msg={msg}")
        if stage == "step1":
            title = pub._clip_title(c["title"])
            ok, _ = pub._set_by(page, pub.S_TITLE, title)
            P(f"第1步标题写入: {ok}")
            urls = (c.get("images") or [])[:2]
            paths = []
            for i, u in enumerate(urls, 1):
                try:
                    paths.append(str(pimg._download(u, ROOT / "data" / "_live" / f"main{i:02d}")))
                except Exception as e:
                    P(f"主图下载失败 {i}: {str(e)[:80]}")
            if paths:
                uok, _ = pub._upload_by(page, pub.S_CAROUSEL, paths, P)
                P(f"第1步主图上传: {uok}, {len(paths)} 张")
                pub._wait_uploaded(page, timeout=15)
            st2, msg = pub._goto_step2(page, P)
            P(f"进入第2步: {st2} - {msg}")
            stage = st2
        result["stage"] = stage

        if stage != "step2":
            result["note"] = "未能进入完整表单, 未执行规格维度创建"
            P(result["note"])
            pub._dump(page, ROOT / "data" / "debug_sku_dims_stage.html")
            return

        pub._wait_form_ready(page, timeout=20)
        before = dom_probe(page, "before")
        result["before"] = before
        P("规格区 DOM(before): " + json.dumps(before.get("_counts", {}), ensure_ascii=False))
        pub._dump(page, ROOT / "data" / "debug_sku_dims_before.html")
        try:
            page.screenshot(path=str(ROOT / "data" / "sku_dims_before.png"), full_page=False)
        except Exception:
            pass

        ok, note = pub._ensure_sku_dims(page, c, cfg, P)
        time.sleep(1.2)
        after = dom_probe(page, "after")
        result["after"] = after
        result["ok"] = bool(ok)
        result["note"] = note
        P(f"_ensure_sku_dims -> ok={ok} note={note}")
        P("规格区 DOM(after): " + json.dumps(after.get("_counts", {}), ensure_ascii=False))
        pub._dump(page, ROOT / "data" / "debug_sku_dims_after.html")
        try:
            page.screenshot(path=str(ROOT / "data" / "sku_dims_after.png"), full_page=False)
        except Exception:
            pass
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        P(result["error"])
    finally:
        result["log"] = LOG
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        P(f"结果已写: {OUT}")
        # 保留浏览器 30 秒供人工目视核对, 之后关闭(不提交任何商品)
        P("保留浏览器 30 秒供核对, 不会提交商品…")
        time.sleep(30)
        try:
            ctx.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
