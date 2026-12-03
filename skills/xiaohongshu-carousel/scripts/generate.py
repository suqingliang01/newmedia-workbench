#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小红书套图生成器 (图文笔记风, 纯 Pillow 绘制)
=============================================
读取结构化内容 (JSON / Markdown)，用 Pillow 直接绘制一组风格统一的小红书
竖版配图：第 1 张为封面 (cover.png)，其余为内容页 (page_01.png ...)。

设计参考：浅绿背景 + App 顶部导航栏 + 文件夹标签 + 大标题 + 日期/字数 +
正文连续流动分页。内置多套配色主题，一次生成中所有图片严格使用同一主题。

相比生图模型，文字零乱码、排版 100% 可控、全套风格完全一致，且完全离线。

用法：
  python generate.py --input content.json --out ./out --theme mint
  python generate.py --input content.md   --out ./out --theme sakura
"""

import argparse
import datetime
import json
import os
import re
import sys

from PIL import Image, ImageDraw, ImageFont

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# 主题配色系统
# ---------------------------------------------------------------------------
THEMES = {
    "mint": {
        "name": "薄荷绿",
        "bg": (232, 247, 238),
        "tag_bg": (211, 237, 222),
        "tag_text": (48, 90, 70),
        "ink": (30, 35, 38),
        "muted": (120, 130, 125),
        "accent": (74, 168, 125),
        "nav_icon": (50, 55, 52),
        "divider": (200, 222, 210),
        "highlight": (255, 241, 118),
    },
    "notes": {
        "name": "备忘录黄",
        "bg": (255, 253, 240),
        "tag_bg": (255, 244, 204),
        "tag_text": (100, 85, 40),
        "ink": (28, 28, 30),
        "muted": (150, 145, 130),
        "accent": (255, 196, 0),
        "nav_icon": (40, 40, 42),
        "divider": (228, 222, 207),
        "highlight": (255, 241, 184),
    },
    "sakura": {
        "name": "樱粉",
        "bg": (255, 240, 245),
        "tag_bg": (255, 222, 233),
        "tag_text": (110, 65, 80),
        "ink": (40, 30, 35),
        "muted": (150, 130, 135),
        "accent": (255, 133, 162),
        "nav_icon": (50, 40, 45),
        "divider": (235, 210, 220),
        "highlight": (255, 214, 230),
    },
    "lavender": {
        "name": "薰衣草紫",
        "bg": (245, 240, 255),
        "tag_bg": (232, 222, 255),
        "tag_text": (75, 55, 120),
        "ink": (35, 30, 45),
        "muted": (135, 125, 145),
        "accent": (153, 119, 255),
        "nav_icon": (45, 40, 55),
        "divider": (220, 212, 235),
        "highlight": (224, 214, 255),
    },
    "sky": {
        "name": "天空蓝",
        "bg": (235, 248, 255),
        "tag_bg": (212, 239, 255),
        "tag_text": (35, 80, 115),
        "ink": (25, 35, 45),
        "muted": (110, 130, 145),
        "accent": (56, 152, 236),
        "nav_icon": (35, 45, 55),
        "divider": (195, 225, 240),
        "highlight": (190, 230, 255),
    },
    "cream": {
        "name": "奶油橘",
        "bg": (255, 250, 245),
        "tag_bg": (255, 236, 222),
        "tag_text": (120, 75, 45),
        "ink": (38, 32, 28),
        "muted": (145, 135, 125),
        "accent": (255, 158, 102),
        "nav_icon": (45, 40, 36),
        "divider": (235, 220, 205),
        "highlight": (255, 226, 200),
    },
    "white": {
        "name": "白底黑字",
        "bg": (255, 255, 255),
        "tag_bg": (238, 238, 240),
        "tag_text": (40, 40, 44),
        "ink": (26, 26, 28),
        "muted": (120, 120, 124),
        "accent": (26, 26, 28),
        "nav_icon": (42, 42, 46),
        "divider": (222, 222, 226),
        "highlight": (224, 224, 228),
    },
}

# ---------------------------------------------------------------------------
# 设计常量
# ---------------------------------------------------------------------------
W = 1080
MIN_H = 1440
SIDE = 70
TOP = 70
BOTTOM = 60

S = 2  # 高清倍率，最终输出按 W 宽等比缩放

# 字体候选（常规 / 粗体），按顺序取第一个存在的
REG_CANDIDATES = [
    ("C:/Windows/Fonts/STKAITI.TTF", 0),
    ("C:/Windows/Fonts/simkai.ttf", 0),
    ("C:/Windows/Fonts/NotoSansSC-VF.ttf", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
]
BOLD_CANDIDATES = [
    ("C:/Windows/Fonts/STKAITI.TTF", 0),
    ("C:/Windows/Fonts/simkai.ttf", 0),
    ("C:/Windows/Fonts/NotoSansSC-VF.ttf", 0),
    ("C:/Windows/Fonts/simhei.ttf", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
]
# 专门用于 emoji 回退（keycap / ⚠️ 等 Unicode emoji 字符）
EMOJI_CANDIDATES = [
    "C:/Windows/Fonts/seguiemj.ttf",
    "/System/Library/Fonts/Apple Color Emoji.ttc",
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
]

# 全局变量（由 main 设置）
THEME = THEMES["mint"]
# 笔记页 chrome 开关：True=小红书笔记页样式（顶部导航栏 + 标签胶囊 + 日期/字数行）；
# False=纯排版图（三样全去掉），用于抖音 / 视频号 / 小绿书 —— 这几个位的内容是和
# 小红书同源重生成的，带上笔记页 UI 会被判「跨平台搬运」而限流（血泪教训见
# 07_数据复盘/抖音/2026-09-15-名校开源科研神器-数据复盘）。
CHROME = True
FONT_REG = None
FONT_BOLD = None
X0 = 0
CW = 0
Y0 = 0
FOOTER_ZONE = 0
# 分页时允许轻微超填的上限（渲染像素）。预留下边距 FOOTER_ZONE 内可借用一部分，
# 避免「差一两行就多出一张几乎空白的尾页」；剩余部分仍作为真实下边距，
# 因此绝不会把文字画到画面外（历史 bug：原来固定按 limit*1.10 超填，最大可超 6%，
# 超过 FOOTER_ZONE 就把最后一行裁掉了）。取值见 main：FOOTER_ZONE * 0.6。
PAGE_OVERFILL = 0
_FONT_CACHE = {}

# 内容完整性自检：收集所有真正绘制到图上的文字，生成后逐字核对原文
_RENDERED = []
# 标签胶囊文字：每页重复绘制（属于装饰性 chrome，不参与正文连续串比对，
# 否则被断行正文夹在中间会误报"原文缺失"）。单独收集、单独核对。
_RENDERED_TAG = []
_CUE_MARKERS = ["（略）", "（省略", "以下略", "此处省略", "余略", "略…", "（未完）", "（待续）"]


def _emit(text):
    """记录一个真正绘制到图上的正文片段（用于内容完整性自检）。"""
    if text:
        _RENDERED.append(text)


def _emit_tag(text):
    """记录标签胶囊文字（每页重复，单独收集，避免污染正文连续串）。"""
    if text:
        _RENDERED_TAG.append(text)


def _strip_marks(s):
    return (s or "").replace("**", "").replace("\n", "").strip()


# ---------------------------------------------------------------------------
# 主题 & 字体
# ---------------------------------------------------------------------------

def set_theme(name):
    global THEME
    if name not in THEMES:
        sys.exit(f"[error] 未知主题: {name}。可用: {', '.join(THEMES)}")
    THEME = THEMES[name]


def _first_existing(cands, override):
    if override:
        if not os.path.exists(override):
            sys.exit(f"[error] 字体文件不存在: {override}")
        return override, 0
    for path, idx in cands:
        if os.path.exists(path):
            return path, idx
    sys.exit("[error] 找不到中文字体，请用 --font / --font-bold 指定 .ttf/.ttc 路径。")


def load_font(sz, bold):
    path, idx = _first_existing(BOLD_CANDIDATES if bold else REG_CANDIDATES,
                                FONT_BOLD if bold else FONT_REG)
    key = (path, idx, sz, bold, S)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    font = ImageFont.truetype(path, max(1, int(sz * S)), index=idx)
    # 可变字体通过 Weight 轴控制粗细
    if "VF" in path.upper():
        try:
            font.set_variation_by_axes([700 if bold else 400])
        except Exception:
            pass
    _FONT_CACHE[key] = font
    return font


_EMOJI_FONT_CACHE = {}
_EMOJI_PATH = None


def _find_emoji_path(override):
    if override and os.path.exists(override):
        return override
    for p in EMOJI_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def load_emoji_font(sz):
    """emoji 回退字体；若系统无 emoji 字体则返回 None。"""
    global _EMOJI_PATH
    if _EMOJI_PATH is None:
        _EMOJI_PATH = _find_emoji_path(None)
    if _EMOJI_PATH is None:
        return None
    key = (_EMOJI_PATH, sz, S)
    if key in _EMOJI_FONT_CACHE:
        return _EMOJI_FONT_CACHE[key]
    try:
        font = ImageFont.truetype(_EMOJI_PATH, max(1, int(sz * S)))
    except Exception:
        return None
    _EMOJI_FONT_CACHE[key] = font
    return font


def is_emoji_codepoint(cp):
    """判断 Unicode 码点是否属于常见 emoji 范围（含 keycap / 变体选择符）。

    注意：U+2460–U+24FF（Enclosed Alphanumerics，含 ①-⑳、⒜-⒵、㈠-㈩ 等）
    **不**算作 emoji —— 这些字符在常规中文字体（华文楷体/楷体/宋体）中均有
    正常字形，若路由到 Segoe UI Emoji 等彩色字体常缺字、变成方块。它们应
    走普通文本字体渲染。需要 emoji 风格时使用 U+1F100+ 段（🄴 等），
    仍被下方 0x1F000-0x1FAFF 覆盖。
    """
    if cp in (0x20E3, 0xFE0F, 0x200D):
        return True
    return (0x2300 <= cp <= 0x23FF
            or 0x25A0 <= cp <= 0x25FF
            or 0x2600 <= cp <= 0x27BF
            or 0x2900 <= cp <= 0x297F
            or 0x2B00 <= cp <= 0x2BFF
            or 0x1F000 <= cp <= 0x1FAFF)


def unit_contains_emoji(unit):
    return any(is_emoji_codepoint(ord(c)) for c in unit)


# ---------------------------------------------------------------------------
# keycap emoji 自定义绘制（Pillow/FreeType 无法正确渲染 Windows 彩色 emoji 的 keycap 序列）
# ---------------------------------------------------------------------------
KEYCAP_BG = (46, 144, 250)        # iOS/Android 风格亮蓝 keycap 背景
KEYCAP_LIP = (255, 255, 255)      # 底部 keycap 白边/高光
KEYCAP_FG = (255, 255, 255)       # 白字


def is_keycap_unit(unit):
    """识别 keycap 序列：数字/#/* + U+FE0F + U+20E3。"""
    return bool(unit) and unit[0] in "0123456789#*" and "\ufe0f\u20e3" in unit


def keycap_digit(unit):
    return unit[0]


def keycap_width(sz):
    """keycap 徽章宽度 ≈ 当前字号行高，保证方块比例协调。"""
    f = load_font(sz, True)
    return int(line_height(f) * 0.92)


def emoji_cell_width(sz):
    """emoji 单元的占位宽度。

    彩色 emoji 字体的 advance 宽度明显大于同字号汉字（seguiemj ⭐@34 ≈ 93px，
    而楷体汉字仅 68px），但真正落墨的字形**居中**落在该 advance 内。若按
    advance 全宽测算换行，会出现「⭐⭐ 之间莫名空一格」的观感；这里按
    汉字全角宽（≈ 0.96 × 行高）给位置，使星级连排紧凑、间距自然。
    """
    f = load_font(sz, False)
    return int(line_height(f) * 0.96)


def _draw_emoji_mono(d, txt, x, y, font, sz):
    """绘制彩色 emoji 单元。

    Pillow 渲染 Windows 彩色 emoji 字体（seguiemj.ttf）时必须显式传
    `embedded_color=True`，否则字形虽被解析但不落墨——表现为「文字存在但画面上
    看不到」，且不会报错（历史 bug：⭐ 星级符号整行消失）。
    彩色字体自带内嵌位图颜色，Pillow 会忽略 fill；改用普通绘制（fill=黑色）
    时得到单色字形，故这里始终走 embedded_color 分支恢复原始彩色。
    """
    try:
        d.text((x, y), txt, font=font, fill=(0, 0, 0), embedded_color=True)
    except TypeError:
        # 老版本 Pillow / 非彩色字体不支持 embedded_color，退回普通单色绘制
        d.text((x, y), txt, font=font, fill=(0, 0, 0))
    _emit(txt)


def _draw_token(d, token, x, y, sz, color):
    """统一绘制单个排版单元：常规/粗体/emoji/keycap。"""
    txt, bold, kind, x_off = token
    if kind == "keycap":
        badge_w = keycap_width(sz)
        f_bold = load_font(sz, True)
        lh = line_height(f_bold)
        pad_y = (lh - badge_w) // 2
        bx = x + x_off
        by = y + pad_y
        r = max(3, int(badge_w * 0.18))
        # 主体蓝块
        rr(d, [bx, by, bx + badge_w, by + badge_w], r, fill=KEYCAP_BG)
        # 底部 keycap 白色高光边线
        lip_h = max(2, int(badge_w * 0.10))
        lip_margin = max(3, int(badge_w * 0.14))
        lip_y = by + badge_w - int(badge_w * 0.18)
        rr(d, [bx + lip_margin, lip_y,
               bx + badge_w - lip_margin, lip_y + lip_h],
           lip_h // 2, fill=KEYCAP_LIP)
        digit = keycap_digit(txt)
        digit_sz = max(8, int(sz * 0.55))
        d_font = load_font(digit_sz, True)
        dw = d_font.getlength(digit)
        d_asc, d_desc = d_font.getmetrics()
        dh = d_asc + d_desc
        dx = bx + (badge_w - dw) / 2
        dy = by + (badge_w - dh) / 2 - int(d_asc * 0.05)
        d.text((dx, dy), digit, font=d_font, fill=KEYCAP_FG)
        _emit(digit)
        return
    if kind == "emoji":
        # 彩色 emoji 字体只在传入 embedded_color=True 时才画出字形；缺此参数
        # 会静默画成空白（历史 bug：⭐ 等符号渲染后不可见）。
        emo = load_emoji_font(sz)
        if emo is not None:
            _draw_emoji_mono(d, txt, x + x_off, y, emo, sz)
            return
        # 没有彩色 emoji 字体时，用中性灰圆角占位符替代黑方块，避免乱码
        f_bold = load_font(sz, True)
        lh = line_height(f_bold)
        ph = keycap_width(sz)
        pad_y = (lh - ph) // 2
        px = x + x_off
        py = y + pad_y
        rr(d, [px, py, px + ph, py + ph], max(3, int(ph * 0.18)),
           fill=(222, 226, 232))
        _emit(txt)
        return
    else:
        font = load_font(sz, True if bold else False)
    d.text((x + x_off, y), txt, font=font, fill=color)
    _emit(txt)


def line_height(font):
    asc, desc = font.getmetrics()
    return asc + desc


def rr(draw, box, r, **kw):
    draw.rounded_rectangle(box, radius=r, **kw)


# ---------------------------------------------------------------------------
# 内容解析
# ---------------------------------------------------------------------------

def parse_json(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    for key in ("title", "tag", "summary", "word_count"):
        data.setdefault(key, "")
    data.setdefault("highlight", [])
    data.setdefault("pages", [])
    return data


def _lines_to_blocks(lines):
    blocks, para, bullets, numbered = [], [], [], []

    def flush_para():
        if para:
            blocks.append({"type": "p", "text": "\n".join(para).strip()})
            para.clear()

    def flush_bullets():
        if bullets:
            blocks.append({"type": "bullets", "items": list(bullets)})
            bullets.clear()

    def flush_num():
        if numbered:
            blocks.append({"type": "numbered", "items": list(numbered)})
            numbered.clear()

    for line in lines:
        s = line.strip()
        if s == "":
            flush_para(); continue
        if s in ("---", "***", "___"):
            flush_para(); flush_bullets(); flush_num()
            blocks.append({"type": "divider"}); continue
        if s.startswith("> "):
            flush_para(); flush_bullets(); flush_num()
            blocks.append({"type": "quote", "text": s[2:].strip()}); continue
        if s.startswith("- ") or s.startswith("* "):
            flush_para(); flush_num(); bullets.append(s[2:].strip()); continue
        if re.match(r"^\d+\.\s", s):
            flush_para(); flush_bullets(); numbered.append(re.sub(r"^\d+\.\s", "", s)); continue
        if s.startswith("### "):
            flush_bullets(); flush_num(); blocks.append({"type": "h", "text": s[4:].strip()}); continue
        flush_bullets(); flush_num(); para.append(s)
    flush_para(); flush_bullets(); flush_num()
    return blocks


def _count_words(data):
    """按中文字符 + 英文单词/数字串统计字数。"""
    text = data.get("title", "") + " " + data.get("summary", "")
    for page in data.get("pages", []):
        text += " " + page.get("title", "")
        for b in page.get("blocks", []):
            bt = b.get("type", "p")
            if bt in ("bullets", "numbered"):
                text += " " + " ".join(b.get("items", []))
            elif bt == "table":
                _hd = [h for h in b.get("headers", []) if str(h).strip()]
                for row in _hd + b.get("rows", []):
                    text += " " + " ".join(str(c) for c in row)
            elif bt in ("p", "h", "quote"):
                text += " " + b.get("text", "")
    n = len(re.findall(r'[\u4e00-\u9fff]', text)) + len(re.findall(r'[A-Za-z0-9]+', text))
    return str(n)


def parse_md(path):
    with open(path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()
    data = {"title": "", "tag": "",
            "summary": "", "word_count": "", "highlight": [], "pages": []}
    idx = next((i for i, l in enumerate(lines) if l.strip().startswith("## ")), None)
    meta = lines[:idx] if idx is not None else []
    body = lines[idx:] if idx is not None else []
    for l in meta:
        s = l.strip()
        if s.startswith("# "): data["title"] = s[2:].strip()
        elif s.lower().startswith("tag: "): data["tag"] = s[5:].strip()
        elif s.lower().startswith("summary: "): data["summary"] = s[9:].strip()
        elif s.lower().startswith("words: "): data["word_count"] = s[7:].strip()
        elif s.lower().startswith("highlight: "):
            data["highlight"] = [x.strip() for x in s[11:].split(",") if x.strip()]
    cur = None
    for l in body:
        s = l.strip()
        if s.startswith("## "):
            if cur:
                cur["blocks"] = _lines_to_blocks(cur.pop("_lines", []))
                data["pages"].append(cur)
            cur = {"title": s[3:].strip(), "_lines": []}; continue
        if cur is None:
            continue
        cur["_lines"].append(l)
    if cur:
        cur["blocks"] = _lines_to_blocks(cur.pop("_lines", []))
        data["pages"].append(cur)
    return data


# ---------------------------------------------------------------------------
# 富文本工具（支持 **加粗**）
# ---------------------------------------------------------------------------

def tokenize_rich(text):
    """把 **bold** 标记拆成 token 列表 [(text, bold), ...]。"""
    parts = []
    i = 0
    while i < len(text):
        if text.startswith("**", i):
            j = text.find("**", i + 2)
            if j != -1:
                parts.append((text[i + 2:j], True))
                i = j + 2
                continue
        j = text.find("**", i)
        if j == -1:
            parts.append((text[i:], False))
            break
        parts.append((text[i:j], False))
        i = j
    return parts


def _text_units(text):
    """把文本拆成不可再分的排版单元：中文字符、英文单词、数字串、单个其他字符。
    emoji 序列（keycap / 变体选择符 / ZWJ 组合）合并为同一 unit。"""
    units = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        cp = ord(ch)
        # 1) keycap 序列：数字/#/* + (可选 U+FE0F) + U+20E3
        #    形如 "1️⃣" = U+0031 U+FE0F U+20E3
        if ch in "0123456789#*":
            j = i + 1
            if j < n and ord(text[j]) == 0xFE0F:
                j += 1
            if j < n and ord(text[j]) == 0x20E3:
                units.append(text[i:j + 1])
                i = j + 1
                continue
            # 2) 其他 emoji 字符（含 FE0F / ZWJ 后缀）
        if is_emoji_codepoint(cp):
            j = i + 1
            while j < n:
                cj = ord(text[j])
                if cj == 0xFE0F:
                    j += 1
                    continue
                if cj == 0x200D and j + 1 < n and is_emoji_codepoint(ord(text[j + 1])):
                    j += 1
                    continue
                break
            units.append(text[i:j])
            i = j
            continue
        # 3) 常规字符
        if '\u4e00' <= ch <= '\u9fff':
            units.append(ch); i += 1; continue
        if re.match(r'[A-Za-z]', ch):
            j = i
            while j < len(text) and re.match(r'[A-Za-z]', text[j]):
                j += 1
            units.append(text[i:j]); i = j; continue
        if re.match(r'[0-9]', ch):
            j = i
            while j < len(text) and re.match(r'[0-9]', text[j]):
                j += 1
            units.append(text[i:j]); i = j; continue
        units.append(ch); i += 1
    return units


def wrap_rich(text, font_sz, bold_default, max_w):
    """返回 (lines, f_reg, f_bold, f_emoji, lh)。
    lines 是 [[(text, bold, kind, x_off)], ...]，kind ∈ {'reg','bold','emoji'}。"""
    f_reg = load_font(font_sz, False)
    f_bold = load_font(font_sz, True)
    f_emoji = load_emoji_font(font_sz)
    tokens = tokenize_rich(text)
    lines = []
    cur = []
    x = 0.0
    for txt, bold in tokens:
        base_kind = "bold" if bold else "reg"
        for unit in _text_units(txt):
            # 换行符 = 强制换行（不允许并入 token，否则 PIL 会按多行绘制导致重叠）
            if unit == "\n":
                if cur:
                    lines.append(cur); cur = []; x = 0.0
                continue
            if is_keycap_unit(unit):
                kind = "keycap"
                cw = keycap_width(font_sz)
                font = f_bold
            elif unit_contains_emoji(unit):
                kind = "emoji"
                font = f_emoji if f_emoji is not None else f_reg
                cw = emoji_cell_width(font_sz)
            else:
                kind = base_kind
                font = f_bold if bold else f_reg
                cw = font.getlength(unit)
            # 单个单元超长（比一行还宽）时强制换行，避免死循环
            if cw > max_w:
                if cur:
                    lines.append(cur); cur = []; x = 0.0
                for ch in unit:
                    ccw = font.getlength(ch)
                    if x + ccw > max_w and cur:
                        lines.append(cur); cur = []; x = 0.0
                    cur.append((ch, bold, kind, x)); x += ccw
                continue
            if x + cw > max_w and cur:
                if unit in NOSTART:
                    pass          # 收尾标点不落行首：挤进上一行
                elif len(cur) > 1 and cur[-1][0] and cur[-1][0][-1] in NOEND:
                    tail = cur.pop()
                    lines.append(cur)
                    cur = [(tail[0], tail[1], tail[2], 0.0)]
                    x = f_reg.getlength(tail[0])
                else:
                    lines.append(cur)
                    cur = []
                    x = 0.0
            if cur and cur[-1][1] == bold and cur[-1][2] == kind:
                cur[-1] = (cur[-1][0] + unit, bold, kind, cur[-1][3])
            else:
                cur.append((unit, bold, kind, x))
            x += cw
    if cur:
        lines.append(cur)
    lh = line_height(f_reg) + int(8 * S)
    return lines, f_reg, f_bold, f_emoji, lh


# ---------------------------------------------------------------------------
# 元素构建
# ---------------------------------------------------------------------------

def el_rich_paragraph(text, sz, bold_default=False, color=None):
    color = color or THEME["ink"]
    lines, f_reg, f_bold, f_emoji, lh = wrap_rich(text, sz, bold_default, CW)
    h = lh * len(lines)

    def draw(d, y):
        for i, tokens in enumerate(lines):
            yy = y + i * lh
            for token in tokens:
                _draw_token(d, token, X0, yy, sz, color)
    return {"h": h, "draw": draw, "gap_before": 0}


def el_line(tokens, sz, color):
    """单行富文本元素，用于段落跨屏分页。"""
    f_reg = load_font(sz, False)
    f_bold = load_font(sz, True)
    f_emoji = load_emoji_font(sz)
    lh = line_height(f_reg) + int(8 * S)
    def draw(d, y):
        for token in tokens:
            _draw_token(d, token, X0, y, sz, color)
    return {"h": lh, "draw": draw, "gap_before": 0}


def split_paragraph(text, sz, bold_default=False, color=None):
    """把一段富文本拆成单行元素列表，允许跨页。"""
    color = color or THEME["ink"]
    lines, _, _, _, _ = wrap_rich(text, sz, bold_default, CW)
    return [el_line(tokens, sz, color) for tokens in lines]


def el_heading(text, sz):
    els = split_paragraph(text, sz, bold_default=True, color=THEME["ink"])
    # 打标记：末页均衡时标题行整组移动，避免标题被拆到两图
    for e in els:
        e["heading"] = True
    return els


def _line_h(sz=40):
    """一个正文行（含自然行高）的逻辑像素高度，用作「段前 / 段后空一行」的统一距离。"""
    return line_height(load_font(sz, False))


def _block_gap():
    """段落与段落之间空出一行（统一的一行距离，段前段后一致）。"""
    return {"h": _line_h(), "draw": None, "gap_before": 0}


def _heading_gap():
    """标题（page title / h 小标题）与下方正文之间空出一行（与段落间距一致）。"""
    return {"h": _line_h(), "draw": None, "gap_before": 0}


def _pop_heading_group(seq):
    """从 seq 尾部取出「标题组」= 标题行 + 其前后紧邻的空白元素（留白元素 draw 为 None）。

    build_flow 在标题后总会补一个 _heading_gap()，因此「屏末标题」的真实尾元素是
    空白而不是标题行；只看 seq[-1].get("heading") 会漏判，导致标题孤悬在上一屏页尾
    （下一屏才画它的正文）。本函数连空白一并取走，保证标题与其正文同屏。
    取不到标题时原样还原 seq，返回 ([], False)。"""
    tmp = []
    while seq and seq[-1].get("draw") is None and not seq[-1].get("heading"):
        tmp.append(seq.pop())
    if seq and seq[-1].get("heading"):
        while seq and seq[-1].get("heading"):
            tmp.append(seq.pop())
        # 标题前面紧邻的空白也并入，让挪到新屏的标题上方仍空一行
        while seq and seq[-1].get("draw") is None and not seq[-1].get("heading"):
            tmp.append(seq.pop())
        return list(reversed(tmp)), True
    seq.extend(reversed(tmp))
    return [], False


def el_bullet_item(text, sz, gap_after=0):
    """单个 bullet 项，支持跨页拆分（已拆成单行元素列表）。"""
    f_reg = load_font(sz, False)
    f_bold = load_font(sz, True)
    f_emoji = load_emoji_font(sz)
    lh = line_height(f_reg) + int(8 * S)
    # 用实心圆点代替字符 bullet，避免字体兼容问题
    dot_r = max(2, int(sz * 0.09 * S))
    bw = dot_r * 2 + int(12 * S)
    lines = wrap_rich(text, sz, False, CW - bw)[0]
    line_els = []
    for idx, tokens in enumerate(lines):
        h = lh + (gap_after if idx == len(lines) - 1 else 0)

        def draw(d, y, tokens=tokens, idx=idx):
            if idx == 0:
                asc = f_bold.getmetrics()[0]
                cy = y + int(asc * 0.45)
                d.ellipse(
                    [X0 + dot_r - dot_r, cy - dot_r,
                     X0 + dot_r + dot_r, cy + dot_r],
                    fill=THEME["accent"]
                )
            for token in tokens:
                _draw_token(d, token, X0 + bw, y, sz, THEME["ink"])
        line_els.append({"h": h, "draw": draw, "gap_before": 0})
    return line_els


def el_bullets(items, sz):
    """把 bullet 列表拆成单行元素序列，允许自然跨页。"""
    els = []
    for i, it in enumerate(items):
        els.extend(el_bullet_item(it, sz, gap_after=int(18 * S) if i < len(items) - 1 else 0))
    return els


def el_numbered_item(text, sz, n, gap_after=0):
    """单个 numbered 项，拆成单行元素列表。"""
    f_reg = load_font(sz, False)
    f_bold = load_font(sz, True)
    f_emoji = load_emoji_font(sz)
    lh = line_height(f_reg) + int(8 * S)
    prefix = f"{n}. "
    pw = f_bold.getlength(prefix)
    lines = wrap_rich(text, sz, False, CW - pw)[0]
    line_els = []
    for idx, tokens in enumerate(lines):
        h = lh + (gap_after if idx == len(lines) - 1 else 0)

        def draw(d, y, tokens=tokens, idx=idx):
            if idx == 0:
                d.text((X0, y), prefix, font=f_bold, fill=THEME["ink"])
                _emit(prefix)
            for token in tokens:
                _draw_token(d, token, X0 + pw, y, sz, THEME["ink"])
        line_els.append({"h": h, "draw": draw, "gap_before": 0})
    return line_els


def el_numbered(items, sz):
    """把 numbered 列表拆成单行元素序列，允许自然跨页。"""
    els = []
    for i, it in enumerate(items, 1):
        els.extend(el_numbered_item(it, sz, i, gap_after=int(20 * S) if i < len(items) else 0))
    return els


def el_quote(text, sz):
    """引用拆成单行序列，跨页不断裂（无左侧强调线）。"""
    f_reg = load_font(sz, False)
    f_bold = load_font(sz, True)
    f_emoji = load_emoji_font(sz)
    lines, _, _, _, lh = wrap_rich(text, sz, False, CW)
    line_els = []
    for idx, tokens in enumerate(lines):
        h = lh + int(8 * S)

        def draw(d, y, tokens=tokens):
            for token in tokens:
                _draw_token(d, token, X0, y, sz, THEME["ink"])
        line_els.append({"h": h, "draw": draw, "gap_before": 0})
    return line_els


def _blend(c1, c2, t):
    """颜色线性混合：t=0 返回 c1，t=1 返回 c2。"""
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def el_table(headers, rows, sz=28, col_ratios=None):
    """表格拆成逐行 flow 元素（表头 + 数据行），允许自然跨页。
    样式：细网格线 + 表头底纹（accent 派生），无斑马纹、无装饰元素。
    单元格支持 \\n 强制换行（wrap_rich 原生处理）。"""
    f_reg = load_font(sz, False)
    lh = line_height(f_reg) + int(8 * S)
    pad_x = int(12 * S)
    pad_y = int(9 * S)
    if not col_ratios:
        col_ratios = [0.24, 0.30, 0.14, 0.32]
    col_ws = [int(CW * r) for r in col_ratios]
    col_ws[-1] = CW - sum(col_ws[:-1])  # 修正取整误差
    head_bg = _blend(THEME["bg"], THEME["accent"], 0.28)
    line_c = THEME["divider"]
    lw = max(1, int(1.2 * S))

    def wrap_cell(text, w):
        lines = wrap_rich(str(text), sz, False, w - 2 * pad_x)[0]
        return lines if lines else [[]]  # 空单元格占一行空行

    els = []
    has_header = any(str(h).strip() for h in headers)
    all_rows = ([list(headers)] if has_header else []) + [list(r) for r in rows]
    for ri, row in enumerate(all_rows):
        is_header = ri == 0 and has_header
        cell_lines = [wrap_cell(c, col_ws[ci]) for ci, c in enumerate(row)]
        n_lines = max(len(cl) for cl in cell_lines)
        h = n_lines * lh + 2 * pad_y

        def draw(d, y, cell_lines=cell_lines, is_header=is_header, h=h):
            if is_header:
                d.rectangle([X0, y, X0 + CW, y + h], fill=head_bg)
            d.rectangle([X0, y, X0 + CW, y + h], outline=line_c, width=lw)
            x = X0
            for ci, tokens in enumerate(cell_lines):
                if ci > 0:
                    d.line([(x, y), (x, y + h)], fill=line_c, width=lw)
                total = len(tokens) * lh
                ty = y + (h - total) // 2
                for tl in tokens:
                    for token in tl:
                        _draw_token(d, token, x + pad_x, ty, sz, THEME["ink"])
                    ty += lh
                x += col_ws[ci]
        els.append({"h": h, "draw": draw, "gap_before": 0})
    return els


def el_divider():
    h = int(30 * S)

    def draw(d, y):
        d.line([X0, y + h // 2, X0 + CW, y + h // 2],
               fill=THEME["divider"], width=max(1, S))
    return {"h": h, "draw": draw, "gap_before": 0}


def el_tag(text, sz=28):
    f = load_font(sz, False)
    pad_x = int(24 * S)
    pad_y = int(14 * S)
    icon_s = int(28 * S)
    gap = int(12 * S)
    tw = f.getlength(text)
    w = pad_x * 2 + icon_s + gap + int(tw)
    h = pad_y * 2 + max(icon_s, line_height(f))

    def draw(d, y):
        rr(d, [X0, y, X0 + w, y + h], h // 2, fill=THEME["tag_bg"])
        # 文件夹图标
        fx = X0 + pad_x
        fy = y + h // 2
        fw = icon_s
        fh = int(icon_s * 0.7)
        d.rounded_rectangle([fx, fy - fh // 2, fx + fw, fy + fh // 2],
                            radius=int(4 * S), outline=THEME["accent"], width=max(2, S))
        d.polygon([(fx + int(2 * S), fy - fh // 2),
                   (fx + int(10 * S), fy - fh // 2 - int(5 * S)),
                   (fx + int(22 * S), fy - fh // 2)], fill=THEME["accent"])
        d.text((fx + icon_s + gap, y + (h - line_height(f)) // 2),
               text, font=f, fill=THEME["tag_text"])
        _emit_tag(text)
    return {"h": h, "draw": draw, "gap_before": 0}


def _mark_highlight(text, words):
    flags = [False] * len(text)
    for w in words:
        if not w:
            continue
        start = 0
        while True:
            idx = text.find(w, start)
            if idx == -1:
                break
            for i in range(idx, idx + len(w)):
                if i < len(text):
                    flags[i] = True
            start = idx + 1
    return flags


NOSTART = u'\uff0c\u3002\u3001\uff1b\uff1a\uff1f\uff01\uff09\u3011\u300b\u300d\u300f\u201d\u2019\uff05\u2026\u2014'
NOEND = u'\uff08\u3010\u300a\u300c\u300e\u201c\u2018'


def el_notes_title(text, sz, highlight_words=None):
    """封面大标题，支持连续关键词荧光高亮。"""
    f = load_font(sz, True)
    lh = line_height(f) + int(18 * S)
    flags = _mark_highlight(text, highlight_words or [])
    lines_chars = []
    x = 0.0
    line = []
    for i, ch in enumerate(text):
        cw = f.getlength(ch)
        if ch == "\n":
            lines_chars.append(line); line = []; x = 0.0; continue
        if x + cw > CW and line:
            # 避头尾：收尾标点挤进本行，左括号/左引号推到下一行，避免「（」孤零零挂在行末
            if ch in NOSTART:
                pass
            elif len(line) > 1 and line[-1][0] in NOEND:
                moved = line.pop()
                lines_chars.append(line); line = []; x = 0.0
                line.append((moved[0], 0.0, moved[2], moved[3])); x = moved[3]
            else:
                lines_chars.append(line); line = []; x = 0.0
        line.append((ch, x, flags[i], cw)); x += cw
    if line:
        lines_chars.append(line)
    h = lh * len(lines_chars)

    def draw(d, y):
        for li, chars in enumerate(lines_chars):
            y_line = y + li * lh
            i = 0
            while i < len(chars):
                if not chars[i][2]:
                    i += 1; continue
                j = i
                while j < len(chars) and chars[j][2]:
                    j += 1
                x1 = X0 + chars[i][1]
                x2 = X0 + chars[j - 1][1] + chars[j - 1][3]
                d.rounded_rectangle(
                    [x1 - int(4 * S), y_line + int(6 * S),
                     x2 + int(4 * S), y_line + lh - int(2 * S)],
                    radius=int(10 * S), fill=THEME["highlight"]
                )
                i = j
            for ch, x_off, _, _ in chars:
                d.text((X0 + x_off, y_line), ch, font=f, fill=THEME["ink"])
                _emit(ch)
    return {"h": h, "draw": draw, "gap_before": 0}


# ---------------------------------------------------------------------------
# 页面排版
# ---------------------------------------------------------------------------

def build_cover_elements(data, date):
    els = []
    els.append(el_notes_title(data.get("title", ""), 90, data.get("highlight", [])))

    if CHROME:
        wc = data.get("word_count", "")
        meta = date
        if wc:
            meta = f"{meta} | {wc}"
        els.append({"h": int(18 * S), "draw": None, "gap_before": 0})
        els.append(el_rich_paragraph(meta, 28, False, THEME["muted"]))

    summary = data.get("summary", "")
    if summary:
        els.append({"h": int(36 * S), "draw": None, "gap_before": 0})
        # 无 chrome 模式封面是独立首图（不接正文），摘要用更大字号承担「大字利益点」职责
        els.append(el_rich_paragraph(summary, 40 if CHROME else 52, False, THEME["ink"]))

    # ⛔ 抖音/视频号/小绿书等无 chrome 模式：JSON 里写 "cover_hook" 可在封面上渲染
    # 一段大字号钩子，并让封面**不再自动吸收首页正文**。
    # 为什么需要：封面默认会接 screens[0] 填满首图，若首页是清单，封面就变成"目录"
    # （2026-09-16「12 个 Skills」实测：封面铺完 6 个 skill → 翻完率仅 52%、末页评论
    #  钩子无人看到、评论 3 条）。有了 cover_hook，封面只讲钩子，清单沉到第 2 张起。
    hook = data.get("cover_hook", "")
    if hook and not CHROME:
        els.append({"h": int(44 * S), "draw": None, "gap_before": 0})
        els.append(el_rich_paragraph(hook, 58, False, THEME["ink"]))
    return els


def build_flow(data):
    """把全部正文合并成「流动笔记」元素列表（段落/标题/列表/引用均按行拆分，允许跨页）。

    page 上写 "break_after": true 可强制在该页结束处分页（实现「一图一板块」，
    让每张图只承载一个信息点，避免信息全挤在两张图里）。"""
    items = []
    for pi, page in enumerate(data.get("pages", [])):
        t = page.get("title", "")
        if t:
            # 标题前面也空出一行：覆盖「封面日期行 → 首个标题」和
            # 「上一页末段 → 下一页标题」两种场景，标题前后距离一致
            items.append(_heading_gap())
            items.extend(el_heading(t, 60))
            # 页面大标题下方空出一行，避免标题紧贴首段
            items.append(_heading_gap())
        blocks = page.get("blocks", [])
        # 无标题的「续页」（例：指令大全后段、同一大板块跨 page 续写）：
        # 与上一 page 之间补一个段间距。否则跨 page 接缝处「上一块无后间距 +
        # 本页无标题前间距」，会让接缝处的标题/段落紧贴（标题前缺空行）。
        if not t and items:
            items.append(_block_gap())
        for bi, b in enumerate(blocks):
            bt = b.get("type", "p")
            if bt == "numbered":
                items.extend(el_numbered(b.get("items", []), 40))
            elif bt == "bullets":
                items.extend(el_bullets(b.get("items", []), 40))
            elif bt == "quote":
                items.extend(el_quote(b.get("text", ""), b.get("sz", 40)))
            elif bt == "h":
                # h 块字号可通过 "sz" 指定（默认 40）。用于同页需要多个「同级」标题时
                # 保持字号一致（例如一页放多个并列分类，避免 52/40 混排）。
                items.extend(el_heading(b.get("text", ""), b.get("sz", 48)))
            elif bt == "divider":
                items.append(el_divider())
            elif bt == "space":
                # 纯竖向留白（不画任何元素）。用于同页多板块之间拉开间距，
                # 避免「下一板块标题」紧贴上一板块末行而被误读成列表项。
                # "h" 为逻辑像素高度（会乘高清倍率 S），默认 40。
                items.append({"h": int(b.get("h", 40) * S), "draw": None, "gap_before": 0})
            elif bt == "table":
                items.extend(el_table(b.get("headers", []), b.get("rows", []),
                                      b.get("sz", 28), b.get("col_ratios")))
            else:
                # p 块正文支持 "sz" 覆盖字号（默认 34）。用于单页内容偏少时放大占满整图。
                items.extend(split_paragraph(b.get("text", ""), b.get("sz", 40), False, THEME["ink"]))
            # 块之间（除最后一个块）加小间距，让结构更清晰。
            # 若当前块是标题（h），其下方正文需空出一行（标题与段落分隔）。
            if bi < len(blocks) - 1:
                if bt == "h":
                    items.append(_heading_gap())
                else:
                    items.append(_block_gap())
        if page.get("break_after"):
            items.append({"h": 0, "draw": None, "gap_before": 0, "force_break": True})
    return items


def paginate_flow(items, avail0, avail):
    """把正文元素按高度分页。首屏可用高度 avail0（封面头部已占），
    后续每屏可用高度 avail。采用紧排（不额外加段落间距），与渲染一致。
    元素带 force_break=True 时立即结束当前屏（该元素本身不参与绘制）。
    标题不落单：若某屏以标题行结尾（标题下方再装不下任何内容），
    把标题组整组挪到下一屏，避免标题孤悬页尾或跨图断裂。"""
    screens, cur, used = [], [], 0
    limit = avail0
    after_break = False
    for e in items:
        if e.get("force_break"):
            if cur:
                screens.append(cur)
            cur, used, limit = [], 0, avail
            after_break = True
            continue
        if after_break:
            # 标记「break_after 段首」：balance_all 不得把上一屏内容跨此边界搬到本段，
            # 否则 break_after 的「一类一图」会被均分逻辑合并掉。
            e = dict(e)
            e["seg_start"] = True
            after_break = False
        if cur and used + e["h"] > limit + PAGE_OVERFILL:
            moved, _ = _pop_heading_group(cur)
            if cur:
                screens.append(cur)
                cur = moved
                used = sum(x["h"] for x in moved)
                limit = avail
            else:
                # 整屏只有标题组（极端情况）：整屏照常切出
                screens.append(moved)
                cur, used, limit = [], 0, avail
        cur.append(e); used += e["h"]
    if cur:
        screens.append(cur)
    return screens


def balance_all(screens, avail, protect_first=False):
    """顺序安全的均匀铺满：在各屏都不超过 avail（不溢出底边）的前提下，把内容在
    内容屏之间尽量均分，消除尾页大留白。

    算法：**只在相邻两屏之间**把「较满屏的尾部原子单元」顺流到下屏头部——相邻屏的
    「尾→头」搬运严格保持全局阅读顺序；反复扫描直到各相邻屏高度差 ≤ avail 的 2%。
    贪心分页后各屏由满到空单调递减，故只需向前顺流即可铺匀。总高度守恒、每屏 ≤ avail，
    因此既不空、也不溢出。
    protect_first=True 时不动首屏（普通模式的封面接续屏，保留既有惯例）。"""
    start = 1 if protect_first else 0
    if len(screens) - start < 2:
        return screens

    def used(i):
        return sum(e["h"] for e in screens[i])

    for _ in range(400):
        changed = False
        for k in range(start, len(screens) - 1):
            # 不跨 break_after 边界搬运：保证「一类一图」严格独立成屏，
            # 不被末页均分逻辑合并（否则长表会被压进相邻短表，分类结构被破坏）。
            if screens[k + 1] and screens[k + 1][0].get("seg_start"):
                continue
            if used(k) - used(k + 1) <= avail * 0.02:
                continue
            # 取 k 尾部一个原子单元：末尾是标题则把连续标题行整组搬走（保持顺序）
            unit = [screens[k].pop()]
            if unit[0].get("heading"):
                while screens[k] and screens[k][-1].get("heading"):
                    unit.insert(0, screens[k].pop())
            # 搬空了来源屏 → 放回并停止（避免产生空白屏）
            if not screens[k]:
                screens[k].extend(unit)
                break
            uh = sum(e["h"] for e in unit)
            # 放不下下屏（会超出安全区）→ 放回：宁可有少量不均，绝不溢出
            if used(k + 1) + uh > avail:
                screens[k].extend(unit)
                continue
            # 搬过头保护：unit 已从本屏摘下，若此时本屏已不比下屏满，则再往下搬
            # 只会把「上满下空」变成「上空下满」——不均没消除，只是换了个方向
            # （旧的锯齿分布：中间屏很空 + 末屏过满）。放回不动，等更小的原子单元。
            if used(k) <= used(k + 1):
                screens[k].extend(unit)
                continue
            # 顺流到下屏头部（k 的尾部紧邻 k+1 的头部，全局顺序不变）
            screens[k + 1][0:0] = unit
            changed = True
        if not changed:
            break
    return screens


# ---------------------------------------------------------------------------
# 页面绘制
# ---------------------------------------------------------------------------

def _make_bg(H_px):
    return Image.new("RGB", (W * S, H_px), THEME["bg"])


def draw_navbar(d):
    """顶部 App 风格导航栏：返回箭头 + 分享 + 皮肤 + 更多。
    图标采用与参考图一致的细线轮廓风格。
    CHROME=False 时整条导航栏不绘制（跨平台直发用）。"""
    if not CHROME:
        return
    c = THEME["nav_icon"]
    y = TOP * S + int(30 * S)
    s = int(32 * S)          # 图标基准尺寸
    stroke = max(2, int(2.5 * S))

    # ---- 返回箭头（左）: 单线 < 形状 ----
    ax = X0
    d.line([(ax + s, y - s // 3), (ax + s // 2, y), (ax + s, y + s // 3)],
           fill=c, width=stroke, joint="curve")

    # ---- 右侧图标区 ----
    right_x = X0 + CW
    gap = int(46 * S)

    # 1) 分享：方框 + 从右上角曲出的箭头
    sx = right_x - s * 3 - gap * 2
    box = s
    rr(d, [sx, y - box // 2, sx + box, y + box // 2], int(6 * S),
       outline=c, width=stroke)
    # 曲线箭头：从方框中心偏右下方出发，向右上弯曲，箭头指向右上
    d.line([(sx + int(box * 0.45), y + int(box * 0.20)),
            (sx + int(box * 0.72), y - int(box * 0.08))],
           fill=c, width=stroke)
    # 箭头头部
    tip_x, tip_y = sx + int(box * 0.78), y - int(box * 0.14)
    d.polygon([(tip_x, tip_y),
               (tip_x - int(6 * S), tip_y + int(4 * S)),
               (tip_x - int(2 * S), tip_y + int(7 * S))], fill=c)

    # 2) 皮肤/T恤：带领口小横线的 T 恤轮廓
    tx = right_x - s * 2 - gap
    tw = int(s * 0.95)
    th = int(s * 1.0)
    sx0 = tx
    sy0 = y - th // 2
    # T 恤主体多边形
    neck_w = int(tw * 0.35)
    shoulder = int(tw * 0.18)
    sleeve_h = int(th * 0.30)
    body_w = int(tw * 0.62)
    pts = [
        (sx0 + tw // 2 - neck_w // 2, sy0),              # 左领
        (sx0 + shoulder, sy0),                            # 左肩外
        (sx0, sy0 + sleeve_h),                            # 左袖尖
        (sx0 + int(tw * 0.16), sy0 + sleeve_h),           # 左腋下
        (sx0 + (tw - body_w) // 2, sy0 + th),             # 左下摆
        (sx0 + (tw + body_w) // 2, sy0 + th),             # 右下摆
        (sx0 + tw - int(tw * 0.16), sy0 + sleeve_h),      # 右腋下
        (sx0 + tw, sy0 + sleeve_h),                       # 右袖尖
        (sx0 + tw - shoulder, sy0),                       # 右肩外
        (sx0 + tw // 2 + neck_w // 2, sy0),               # 右领
    ]
    d.polygon(pts, outline=c)
    # 领口下方小横线（参考图里的小细节）
    d.line([(sx0 + tw // 2 - int(4 * S), sy0 + int(8 * S)),
            (sx0 + tw // 2 + int(4 * S), sy0 + int(8 * S))],
           fill=c, width=stroke)

    # 3) 更多：竖排三点
    mx = right_x - s
    r = int(4 * S)
    d.ellipse([mx - r, y - int(12 * S) - r, mx + r, y - int(12 * S) + r], fill=c)
    d.ellipse([mx - r, y - r, mx + r, y + r], fill=c)
    d.ellipse([mx - r, y + int(12 * S) - r, mx + r, y + int(12 * S) + r], fill=c)


def render_page(els, tag=""):
    H_px = MIN_H * S
    img = _make_bg(H_px)
    d = ImageDraw.Draw(img)
    draw_navbar(d)
    y = TOP * S + int(100 * S)
    if tag:
        tag_el = el_tag(tag, 28)
        tag_el["draw"](d, y)
        y += tag_el["h"] + int(24 * S)
    for e in els:
        if e.get("draw") is not None:
            e["draw"](d, y)
        y += e["h"]
    final = img.resize((W, H_px // S), Image.LANCZOS)
    return final


def render_cover(cover_els, body_items, tag="", vcenter=False):
    """封面：导航栏 + 标签 + 大标题/日期/摘要 + 紧接正文，填满整屏。

    vcenter=True（cover_hook 模式）时内容**垂直居中**——钩子封面不接正文，
    内容偏少，顶部对齐会在下半屏留大片空白；居中后是海报式布局，观感成立。"""
    H_px = MIN_H * S
    img = _make_bg(H_px)
    d = ImageDraw.Draw(img)
    draw_navbar(d)
    top = TOP * S + (int(100 * S) if CHROME else int(24 * S))
    y = top
    if tag:
        tag_el = el_tag(tag, 28)
        tag_el["draw"](d, y)
        y += tag_el["h"] + int(24 * S)
    if vcenter:
        content_h = sum(e["h"] for e in cover_els) + sum(e["h"] for e in body_items)
        avail_h = H_px - FOOTER_ZONE - top
        if content_h < avail_h:
            y = top + (avail_h - content_h) // 2
    # 封面头部（标题 / 日期字数 / 摘要）
    for e in cover_els:
        if e.get("draw") is not None:
            e["draw"](d, y)
        y += e["h"]
    # 紧接正文（首页正文接续，抹掉首个元素首间距让衔接更自然）
    if body_items:
        first = dict(body_items[0])
        first["gap_before"] = 0
        body_items = [first] + list(body_items[1:])
    for e in body_items:
        if e.get("draw") is not None:
            e["draw"](d, y)
        y += e["h"]
    final = img.resize((W, H_px // S), Image.LANCZOS)
    return final


# ---------------------------------------------------------------------------
# 内容完整性自检（杜绝大模型擅自删改/概括用户原文）
# ---------------------------------------------------------------------------

def _collect_source(data):
    """收集用户原文内容片段（不含自动生成的 metadata）。"""
    frags = []
    frags.append(data.get("title", ""))
    frags.append(data.get("tag", ""))
    frags.append(data.get("summary", ""))
    for w in data.get("highlight", []):
        frags.append(w)
    for page in data.get("pages", []):
        frags.append(page.get("title", ""))
        for b in page.get("blocks", []):
            bt = b.get("type", "p")
            if bt in ("bullets", "numbered"):
                frags.extend(b.get("items", []))
            elif bt == "table":
                _hd = [h for h in b.get("headers", []) if str(h).strip()]
                for row in _hd + b.get("rows", []):
                    for cell in row:
                        # \n 不参与绘制 emit，按行拆开核对
                        frags.extend(str(cell).split("\n"))
            elif bt in ("p", "h", "quote"):
                frags.append(b.get("text", ""))
    return [f for f in frags if f]


def verify_integrity(data):
    """生成后逐字核对用户原文是否完整上图；缺失即报警，并对'概括/省略'痕迹主动提醒。"""
    joined = "".join(_RENDERED)            # 正文连续串（不含每页重复的标签胶囊）
    tag_joined = "".join(_RENDERED_TAG)   # 标签胶囊文字（单独收集）
    expected = _collect_source(data)
    missing = []
    for s in expected:
        s2 = _strip_marks(s)
        if not s2:
            continue
        if s2 in joined:
            continue
        # 标签胶囊是每页重复绘制的装饰性文字，单独核对一次即可
        if s2 in tag_joined:
            continue
        missing.append(s2)

    if missing:
        print("\n[内容完整性自检] ⚠️ 警告：以下原文片段未出现在成图中"
              "（可能丢失或被改动）：")
        for m in missing[:20]:
            print(f"   - {m[:60]}")
        print("   → 请检查输入文件是否在被写入前被意外删减/改写，"
              "或版面是否漏排。本 skill 严禁修改用户原文。")
    else:
        print("[内容完整性自检] ✅ 通过：用户原文已完整绘制，无删减/改写。")

    cue = [m for m in _CUE_MARKERS if m in joined]
    if cue:
        print("\n[内容完整性自检] ⚠️ 注意：成图中检测到疑似「概括/省略」人工痕迹："
              + "、".join(cue))
        print("   → 这些标记通常是模型自行精简或截断原文的残留，"
              "请确认是否应恢复完整原文。")
    return not missing


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main():
    global S, X0, CW, Y0, FOOTER_ZONE, PAGE_OVERFILL, FONT_REG, FONT_BOLD, THEME, CHROME
    ap = argparse.ArgumentParser(description="小红书套图生成器 (图文笔记风)")
    ap.add_argument("--no-verify", action="store_true",
                    help="跳过内容完整性自检（默认开启，逐字核对原文是否完整上图）")
    ap.add_argument("--input", "-i", required=True)
    ap.add_argument("--out", "-o", default="./xhs_output")
    ap.add_argument("--scale", type=int, default=2, help="高清倍率 (默认 2)")
    ap.add_argument("--theme", "-t", default="mint",
                    choices=list(THEMES.keys()), help="配色主题")
    ap.add_argument("--date", default=None)
    ap.add_argument("--font", default=None, help="常规中文字体路径 .ttf/.ttc")
    ap.add_argument("--font-bold", default=None, help="粗体中文字体路径 .ttf/.ttc")
    ap.add_argument("--no-chrome", dest="chrome", action="store_false",
                    help="去掉笔记页 chrome（顶部导航栏 / 标签胶囊 / 日期字数行），"
                         "产出纯排版图。**发抖音 / 视频号 / 小绿书时必须加**——这三个位与小红书同源，"
                         "带小红书笔记页 UI 会被判跨平台搬运而限流")
    args = ap.parse_args()

    _RENDERED.clear()
    _RENDERED_TAG.clear()

    set_theme(args.theme)
    S = args.scale
    X0 = SIDE * S
    CW = W * S - 2 * X0
    CHROME = args.chrome
    # 导航栏预留高度只在有 chrome 时需要
    Y0 = TOP * S + (int(100 * S) if CHROME else int(24 * S))
    FOOTER_ZONE = BOTTOM * S
    # 允许借用预留下边距的 60% 作为超填额度，余下 40% 仍保证是画面底部留白
    PAGE_OVERFILL = int(0.15 * FOOTER_ZONE)
    FONT_REG = args.font
    FONT_BOLD = args.font_bold

    ext = os.path.splitext(args.input)[1].lower()
    if ext == ".json":
        data = parse_json(args.input)
    elif ext in (".md", ".markdown"):
        data = parse_md(args.input)
    else:
        sys.exit(f"[error] 不支持的格式: {ext}（用 .json 或 .md）")

    pages = data.get("pages", [])
    if not pages:
        sys.exit("[error] 至少需要 1 张内容页（pages 不能为空）")

    now = datetime.datetime.now()
    date = args.date or f"{now.year}年{now.month}月{now.day}日 {now:%H:%M}"
    if not data.get("word_count"):
        data["word_count"] = _count_words(data)
    os.makedirs(args.out, exist_ok=True)

    cover_els = build_cover_elements(data, date)
    flow = build_flow(data)

    # 无 chrome 模式不绘制标签胶囊（标签条同属笔记页特征）
    tag = data.get("tag", "") if CHROME else ""
    tag_h = 0
    if tag:
        tag_h = el_tag(tag, 28)["h"] + int(24 * S)
    # 封面头部已占高度（导航栏预留 + 标签 + 标题/日期/摘要）
    cover_header_h = Y0 + tag_h + sum(e["h"] for e in cover_els)
    avail0 = MIN_H * S - FOOTER_ZONE - cover_header_h
    if avail0 < 0:
        avail0 = 0
    avail = MIN_H * S - FOOTER_ZONE - Y0 - tag_h

    # cover_hook 模式：封面只讲钩子，不吸收首页正文（正文从第 2 张图完整开始）
    hook_mode = bool(data.get("cover_hook")) and not CHROME
    if hook_mode:
        screens = paginate_flow(flow, avail, avail)
        # 默认不做相邻屏均衡（贪心逐行填充：一页填满就翻页，末页装不满留白即可）。
        # 仅当输入 JSON 显式写 "balance": true 时才启用旧的平均铺满逻辑。
        if data.get("balance", False):
            screens = balance_all(screens, avail)
        total = 1 + len(screens)
    else:
        screens = paginate_flow(flow, avail0, avail)
        if data.get("balance", False):
            screens = balance_all(screens, avail, protect_first=True)
        total = 1 + max(0, len(screens) - 1)

    # 封面：海报头部 + 首页正文（首页正文用来填满首图；靠 JSON 的 break_after
    # 控制首页只装一个板块，避免封面被混入半截内容）
    body0 = [] if hook_mode else (screens[0] if screens else [])
    img = render_cover(cover_els, body0, tag, vcenter=hook_mode)
    cp = os.path.join(args.out, "cover.png")
    img.save(cp)
    print(f"[ok] 封面 -> {cp}")

    # 内容页：hook 模式从第 1 屏起（封面不占正文），否则从第二屏续接
    start_i = 0 if hook_mode else 1
    n_page = 0
    for i in range(start_i, len(screens)):
        n_page += 1
        img = render_page(screens[i], tag)
        pp = os.path.join(args.out, f"page_{n_page:02d}.png")
        img.save(pp)
        print(f"[ok] 第{i}张 -> {pp}")

    print(f"\n完成！共 {total} 张（1 封面 + {total - 1} 内容页），主题: {THEME['name']}，输出: {os.path.abspath(args.out)}")

    if not args.no_verify:
        verify_integrity(data)


if __name__ == "__main__":
    main()
