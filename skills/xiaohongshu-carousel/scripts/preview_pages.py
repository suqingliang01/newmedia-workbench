#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""    分页预览探针：**不生成图片**，先算出这套 JSON 会切成几张、每张装了什么、填充率多少。

用法：
    python preview_pages.py --input note.json [--theme sky] [--scale 2] [--min-fill 65]

为什么要它：
    generate.py 的分页是「按高度自动排 + **贪心逐行填充**：一页填满就翻页，
    末页装不满则留白（不再做相邻屏均衡）」。这样既不会每张底下都留空白，
    也不会把内容硬匀到末屏。只看成品图很难判断「这页为什么偏空」
    「这一行金句为什么孤零零跑到下一页顶部」——而改一次 JSON 就出一轮图成本很高。
    本脚本复用 generate.py 的排版函数，提前把分页结果量出来：

    * 每屏填充率（低于 --min-fill 标 ⚠️ 偏空；高于 104% 标 ⚠️ 太挤）
    * 每屏装了哪些段落/标题/金句（首元素 + 清单）
    * 内容屏之间是否被「均衡」逻辑挪动过元素
    * 封面屏可用高度比内页矮（摘要/标题占了头部，≈内页的 80%）——
      ⚠️ 注意：这**不代表封面可以少写**。封面同属「前序页」，内容量要按比例补足
      （封面页内容不够 → 直接表现为封面底部大片留白，违反铁律）。

填充分页判据（抖音/小红书图文实测）：
    ⛔ 铁律（2026-09-29 用户明令）：**末页可以留白，末页之前的每一页都不许留白**。
    * 前序页（封面 + 全部中间页）：填充率须 **78%~100%**；>100% 属正常超填
      （允许借用底边预留的 60%，剩余 40% 保证真实下边距，结构上不会裁字）；
      封面可用高度 ≈ 内页的 80%，**< 70% 就会被看成"没内容"**。前序页 < 78% 必须修 JSON。
    * 末页：装不满时留白属**预期**，本脚本不再视为异常（打印「（末页留白·允许）」）。
    若仍想要旧版「相邻屏均分」效果，在输入 JSON 写 "balance": true 即可开启。
"""
import argparse
import importlib.util
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GEN_PY = os.path.join(HERE, "generate.py")


def load_generator():
    spec = importlib.util.spec_from_file_location("gen", GEN_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tag_sources(gen):
    """给排版元素挂上来源文本（generate.py 的元素默认不带文本，只有绘制闭包）。"""
    o_head, o_par, o_quote = gen.el_heading, gen.split_paragraph, gen.el_quote

    def head(t, sz, *a, **k):
        els = o_head(t, sz, *a, **k)
        for e in els:
            e["src"] = "【标题】" + str(t)
        return els

    def par(t, sz, *a, **k):
        els = o_par(t, sz, *a, **k)
        for e in els:
            e["src"] = str(t)[:26]
        return els

    def quo(t, sz, *a, **k):
        els = o_quote(t, sz, *a, **k)
        for e in els:
            e["src"] = "「金句」" + str(t)[:24]
        return els

    gen.el_heading, gen.split_paragraph, gen.el_quote = head, par, quo


def main():
    ap = argparse.ArgumentParser(description="分页预览探针（不产图）")
    ap.add_argument("--input", "-i", required=True, help="配图 JSON / MD")
    ap.add_argument("--theme", "-t", default="sky")
    ap.add_argument("--scale", type=int, default=2)
    ap.add_argument("--min-fill", type=float, default=78.0,
                    help="前序页低于此填充率标 ⚠️·必须修（默认 78；末页不适用，留白属预期）")
    ap.add_argument("--no-chrome", dest="chrome", action="store_false",
                    help="按「无 chrome」模式估算（发抖音/视频号/小绿书时）；默认与出图一致为有 chrome")
    ap.add_argument("--date", default="2026年1月1日", help="只影响封面头部高度估算")
    ap.add_argument("--verbose", "-v", action="store_true", help="打印每屏完整内容清单")
    args = ap.parse_args()

    gen = load_generator()
    tag_sources(gen)

    gen.set_theme(args.theme)
    gen.S = args.scale
    gen.X0 = gen.SIDE * args.scale
    gen.CW = gen.W * args.scale - 2 * gen.X0
    # 必须与 generate.py main() 完全一致，否则量出来的分页和实际出图对不上：
    # CHROME 默认开启（带笔记页 chrome），Y0 要多留一条导航栏高度；
    # PAGE_OVERFILL 允许每屏借用底边预留的 60%。
    gen.CHROME = args.chrome
    gen.Y0 = gen.TOP * args.scale + (int(100 * args.scale) if gen.CHROME else int(24 * args.scale))
    gen.FOOTER_ZONE = gen.BOTTOM * args.scale
    gen.PAGE_OVERFILL = int(0.6 * gen.FOOTER_ZONE)

    ext = os.path.splitext(args.input)[1].lower()
    if ext == ".json":
        data = json.load(io.open(args.input, encoding="utf-8"))
    elif ext in (".md", ".markdown"):
        data = gen.parse_md(args.input)
    else:
        sys.exit("[error] 仅支持 .json / .md")

    gen._RENDERED.clear()
    gen._RENDERED_TAG.clear()
    cover_els = gen.build_cover_elements(data, args.date)
    flow = gen.build_flow(data)

    tag = data.get("tag", "") if gen.CHROME else ""
    tag_h = gen.el_tag(tag, 26)["h"] + int(24 * args.scale) if tag else 0
    cover_head_h = gen.Y0 + tag_h + sum(e["h"] for e in cover_els)
    page_h = gen.MIN_H * args.scale
    avail0 = page_h - gen.FOOTER_ZONE - cover_head_h
    avail = page_h - gen.FOOTER_ZONE - gen.Y0 - tag_h
    if avail0 < 0:
        avail0 = 0

    screens = gen.paginate_flow(flow, avail0, avail)
    before = [sum(e["h"] for e in s) for s in screens]
    # 默认贪心逐行填充：不调用 balance_all。仅当输入 JSON 显式 "balance": true 时
    # 才启用旧版相邻屏均分。普通模式首屏是「封面接续屏」，即便均分也不动它
    # （protect_first=True，与 generate.py main() 一致）。
    do_balance = data.get("balance", False)
    if do_balance:
        screens = gen.balance_all(screens, avail, protect_first=True)
    after = [sum(e["h"] for e in s) for s in screens]
    moved = do_balance and (len(screens) >= 2 and before[-2:] != after[-2:])

    print("页高 %d | 封面可用 %d | 内页可用 %d | 共 %d 张（1 封面 + %d 内容页）"
          % (page_h, avail0, avail, 1 + max(0, len(screens) - 1), max(0, len(screens) - 1)))
    print("-" * 68)

    problems = []
    last_idx = len(screens) - 1
    for i, sc in enumerate(screens):
        cap = avail0 if i == 0 else avail
        used = sum(e["h"] for e in sc)
        pct = 100.0 * used / cap if cap else 0.0
        # 铁律：末页可以留白，前序页（封面 + 全部中间页）不得留白。
        # 只有 ≥2 屏时最后一屏才是真正的「末页」；只有 1 屏时它就是封面本身，不豁免。
        is_last_page = (i == last_idx and len(screens) > 1)
        flag = ""
        if pct < args.min_fill:
            if is_last_page:
                flag = "  （末页留白·允许）"
            else:
                flag = "  ⚠️ 偏空·必须修"
                problems.append("第 %d 张偏空（%.1f%%）—— 前序页底部不得留白" % (i + 1, pct))
        elif pct > 104:
            flag = "  ⚠️ 太挤"
            problems.append("第 %d 张太挤（%.1f%%）" % (i + 1, pct))
        firsts = [e.get("src") for e in sc if e.get("src")]
        print("第 %d 张  %5.1f%%  首元素: %s%s" % (i + 1, pct, firsts[0] if firsts else "?", flag))
        if args.verbose:
            seen = []
            for e in sc:
                s = e.get("src")
                if s and (not seen or seen[-1] != s):
                    seen.append(s)
            for s in seen:
                print("        -", s)

    print("-" * 68)
    if moved:
        print("⚠️ 末两屏被「均衡」逻辑挪动过 —— 上一屏尾部的元素被匀到末屏。")
        print("   若被挪的是「金句」（quote），末屏顶部会出现孤零零一行；"
              "解法：给末页补内容，使**末屏高度 ≥ 上一屏**，均衡就不会触发。")
    else:
        if do_balance:
            print("✅ 末两屏未被挪动（末屏 ≥ 上一屏，或本来就没有可挪的元素）。")
        else:
            print("✅ 贪心逐行填充：前序页已尽量填满；末页若偏空属预期（不强制均分）。")
    if problems:
        print("填充率提醒（⛔ 前序页底部不得留白，必须修）：" + "；".join(problems))
    else:
        print("✅ 前序页（封面 + 中间页）填充率均在 %.0f%%~104%% 之间（>100%% 属正常超填，最多借用底边预留的 60%%）；末页留白不计，属预期。" % args.min_fill)


if __name__ == "__main__":
    main()
