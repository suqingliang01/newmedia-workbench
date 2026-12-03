#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Generate 2.35:1 WeChat covers for the two long-form accounts.

Style brief (user, 2026-11-27/28): academic / authoritative / campus-teaching.
No photo assets, no network, no AI credits -- everything is drawn with Pillow:

  A  journal   warm paper, navy rules, serif title        (学术 · 期刊感)
  B  official  deep navy, gold hairlines, white title     (权威 · 通稿感)
  C  board     chalkboard green, chalk grain, wood strip  (校园 · 课堂感)
  D  teaching  lecture board + podium + books             (教学场景)
  E  research  data chart + beaker + evidence nodes       (研究场景)
  F  study     desk lamp + notebook + books               (学习场景)
  G  educator  teacher badge + lectern + class            (教师场景)
  H  ai_tool   terminal + neural nodes + chip             (智研圆桌 · AI科研工具)
  I  paper     manuscript card + revision marks           (智研圆桌 · 论文写作)
  J  roundtable  round table + discussion bubbles         (智研圆桌 · 学术圆桌)

Usage:
  python make_cover.py --title "..." [--sub "..."] [--template A|B|C|D|E|F|G|H|I|J] [--out DIR]
"""

import argparse
import io
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1280, 545

SERIF = [r'C:\Windows\Fonts\STZHONGS.TTF', r'C:\Windows\Fonts\simsun.ttc',
         r'C:\Windows\Fonts\msyhbd.ttc']
SANS_BOLD = [r'C:\Windows\Fonts\msyhbd.ttc', r'C:\Windows\Fonts\simhei.ttf']
SANS = [r'C:\Windows\Fonts\msyh.ttc', r'C:\Windows\Fonts\simhei.ttf']


def _font(paths, size):
    for p in paths:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def serif(size):
    return _font(SERIF, size)


def sans(size, bold=True):
    return _font(SANS_BOLD if bold else SANS, size)


def vgrad(size, top, bottom):
    w, h = size
    col = Image.new('RGB', (1, h))
    px = col.load()
    for y in range(h):
        t = y / float(max(1, h - 1))
        px[0, y] = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    return col.resize((w, h))


def grain(size, amount=12, seed=7):
    """Very light monochrome noise -- paper / chalk texture."""
    w, h = size
    img = Image.effect_noise((w, h), amount).convert('L')
    return img.filter(ImageFilter.GaussianBlur(0.4))


def overlay_noise(base, amount=10, alpha=26):
    noise = grain(base.size, amount).convert('RGB')
    return Image.blend(base.convert('RGB'), noise, alpha / 255.0)


NO_LINE_START = u'，。：；、！？）」』】…·'


def wrap(draw, text, f, max_w):
    lines, cur = [], ''
    for ch in text:
        if ch == '\n':
            lines.append(cur)
            cur = ''
            continue
        if draw.textlength(cur + ch, font=f) > max_w and cur:
            if ch in NO_LINE_START and len(cur) > 1:
                carry = cur[-1]
                lines.append(cur[:-1])
                cur = carry + ch
            else:
                lines.append(cur)
                cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines or [text]


def fit(draw, text, max_w, start, lo=34, bold=True, serif_face=False, max_lines=2):
    size = start
    while size > lo:
        f = serif(size) if serif_face else sans(size, bold)
        lines = wrap(draw, text, f, max_w)
        if len(lines) <= max_lines and all(draw.textlength(l, font=f) <= max_w for l in lines):
            return f, lines
        size -= 3
    f = serif(lo) if serif_face else sans(lo, bold)
    return f, wrap(draw, text, f, max_w)[:max_lines]


# ---------------------------------------------------------------- helpers
def shadow(img, box, blur=18, alpha=54, dy=8):
    """Soft drop shadow behind a rounded card."""
    x0, y0, x1, y1 = [int(v) for v in box]
    mask = Image.new('L', img.size, 0)
    m = ImageDraw.Draw(mask)
    m.rounded_rectangle([x0, y0 + dy, x1, y1 + dy], radius=18, fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(blur))
    shade = Image.new('RGBA', img.size, (18, 32, 50, 0))
    shade.putalpha(mask.point(lambda v: int(v * alpha / 255)))
    img.alpha_composite(shade)


def glow(img, painter):
    """Draw translucent shapes on a separate layer so alpha really blends."""
    layer = Image.new('RGBA', img.size, (0, 0, 0, 0))
    painter(ImageDraw.Draw(layer, 'RGBA'))
    img.alpha_composite(layer)


def kicker(d, text, x, y, color, size=17):
    """Small upper-case eyebrow line above the headline."""
    f = sans(size, True)
    d.text((x, y), text, font=f, fill=color)
    d.line([(x, y + size + 9), (x + 42, y + size + 9)], fill=color, width=3)


def pill(d, text, x, y, fg, bg, size=19, pad=14):
    f = sans(size, False)
    tw = int(d.textlength(text, font=f))
    d.rounded_rectangle([x, y, x + tw + pad * 2, y + size + pad], radius=(size + pad) // 2,
                        fill=bg)
    d.text((x + pad, y + pad // 2), text, font=f, fill=fg)
    return x + tw + pad * 2


def scene_base(top, bottom, noise=9):
    img = vgrad((W, H), top, bottom)
    return overlay_noise(img, amount=noise, alpha=14).convert('RGBA')


def scene_text(img, title, sub, eyebrow, accent, dark=(26, 43, 62)):
    """Shared left-column typesetting for scenario templates."""
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 9, H], fill=accent)
    kicker(d, eyebrow, 78, 74, accent)
    max_w, start = 610, 68
    f, lines = fit(d, title, max_w, start, lo=34, bold=True, max_lines=2)
    lh = int(f.size * 1.34)
    y = (H - lh * len(lines)) // 2 + 6
    for line in lines:
        d.text((76, y), line, font=f, fill=dark)
        y += lh
    d.line([(78, H - 94), (78 + 180, H - 94)], fill=accent, width=2)
    if sub:
        fs = sans(19, False)
        ss = sub if len(sub) <= 26 else sub[:25] + u'…'
        d.text((78, H - 78), ss, font=fs, fill=(103, 119, 135))
    return d


def scene_text_dark(img, title, sub, eyebrow, accent):
    """Left-column typesetting for dark AI-academic templates."""
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 9, H], fill=(179, 32, 42))
    kicker(d, eyebrow, 78, 74, accent)
    max_w, start = 610, 68
    f, lines = fit(d, title, max_w, start, lo=34, bold=True, max_lines=2)
    lh = int(f.size * 1.34)
    y = (H - lh * len(lines)) // 2 + 6
    for line in lines:
        d.text((76, y), line, font=f, fill=(255, 255, 255))
        y += lh
    d.line([(78, H - 94), (78 + 180, H - 94)], fill=accent, width=2)
    if sub:
        fs = sans(19, False)
        ss = sub if len(sub) <= 26 else sub[:25] + u'…'
        d.text((78, H - 78), ss, font=fs, fill=(178, 194, 214))
    return d


# ---------------------------------------------------------------- templates
def tpl_journal(title, sub):
    """Warm paper, navy hairline frame, serif headline."""
    img = vgrad((W, H), (247, 243, 234), (238, 232, 219))
    img = overlay_noise(img, amount=8, alpha=18).convert('RGBA')
    d = ImageDraw.Draw(img)
    navy = (27, 42, 64)
    gold = (176, 141, 71)
    d.rectangle([0, 0, 10, H], fill=navy)
    d.rectangle([38, 34, W - 38, H - 34], outline=(201, 191, 168), width=1)
    d.rectangle([50, 46, W - 50, H - 46], outline=navy, width=2)
    fz = sans(20, False)
    label = sub or u'教研前线 · OFFICIAL'
    tw = d.textlength(label, font=fz)
    d.text((W - 82 - tw, 66), label, font=fz, fill=(120, 108, 86))
    d.line([(W - 82 - tw - 16, 70), (W - 82 - tw - 16, 90)], fill=gold, width=2)
    return img


def tpl_official(title, sub):
    """Deep navy, gold hairlines, centred white headline -- press-release gravity."""
    img = vgrad((W, H), (13, 26, 46), (23, 42, 72)).convert('RGBA')
    img = overlay_noise(img, amount=7, alpha=16).convert('RGBA')
    d = ImageDraw.Draw(img)
    gold = (201, 162, 39)
    d.rectangle([0, 0, W, 4], fill=gold)
    d.rectangle([0, H - 2, W, H], fill=gold)
    for cx in (54, W - 54):
        d.line([(cx - 14, 40), (cx + 14, 40)], fill=gold, width=2)
        d.line([(cx, 26), (cx, 54)], fill=gold, width=2)
    d.line([(54, H - 84), (150, H - 84)], fill=gold, width=1)
    d.line([(W - 150, H - 84), (W - 54, H - 84)], fill=gold, width=1)
    return img


def tpl_board(title, sub):
    """Chalkboard green with grain, chalk-white headline, wooden sill."""
    img = vgrad((W, H), (44, 72, 61), (32, 55, 48)).convert('RGBA')
    img = overlay_noise(img, amount=22, alpha=34).convert('RGBA')
    vig = Image.new('L', (W, H), 0)
    dv = ImageDraw.Draw(vig)
    dv.ellipse([-W * 0.35, -H * 0.6, W * 1.35, H * 1.6], fill=90)
    vig = vig.filter(ImageFilter.GaussianBlur(120))
    dark = Image.new('RGBA', (W, H), (10, 22, 18, 255))
    img = Image.composite(img, dark, vig.point(lambda v: 110 + v))
    d = ImageDraw.Draw(img)
    d.rectangle([0, H - 26, W, H], fill=(139, 107, 74))
    d.rectangle([0, H - 26, W, H - 24], fill=(168, 132, 92))
    return img


def tpl_teaching(title, sub):
    """Lecture board, pointer and stacked books -- teaching scene."""
    img = scene_base((248, 250, 253), (230, 238, 246), noise=7)
    d = ImageDraw.Draw(img, 'RGBA')
    # 右侧投影幕 / 黑板
    shadow(img, (762, 58, 1232, 420))
    d.rounded_rectangle([762, 58, 1232, 420], radius=16, fill=(24, 53, 80, 255))
    d.rounded_rectangle([778, 74, 1216, 404], radius=9, fill=(33, 71, 101, 255))
    # 板书：文化线 + 公式感笔画
    d.line([(812, 122), (1182, 122)], fill=(170, 209, 232, 120), width=3)
    f = serif(48)
    d.text((818, 148), u'教学 · 相长', font=f, fill=(240, 246, 251, 235))
    d.line([(818, 226), (1140, 226)], fill=(236, 242, 248, 170), width=3)
    d.line([(818, 254), (1092, 254)], fill=(236, 242, 248, 100), width=3)
    d.line([(818, 282), (1155, 282)], fill=(236, 242, 248, 100), width=3)
    for cx, cy in [(1190, 340), (1212, 316), (1164, 318)]:
        d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=(255, 214, 138, 255))
    # 讲台
    d.polygon([(900, 436), (1114, 436), (1090, 508), (924, 508)], fill=(39, 82, 114, 255))
    d.rounded_rectangle([884, 424, 1130, 444], radius=7, fill=(58, 109, 143, 255))
    d.line([(982, 462), (1050, 462)], fill=(218, 231, 240, 150), width=3)
    d.line([(982, 476), (1025, 476)], fill=(218, 231, 240, 90), width=3)
    # 书本
    for i, col in enumerate([(201, 88, 92), (232, 181, 92), (79, 133, 178)]):
        d.rounded_rectangle([770, 470 - i * 12, 872, 494 - i * 12], radius=4, fill=col + (255,))
        d.line([(784, 480 - i * 12), (860, 480 - i * 12)], fill=(255, 255, 255, 150), width=2)
    return img


def tpl_research(title, sub):
    """Evidence chart, beaker and connected nodes -- research scene."""
    img = scene_base((243, 248, 253), (224, 235, 246), noise=6)
    d = ImageDraw.Draw(img, 'RGBA')
    shadow(img, (756, 52, 1232, 486))
    d.rounded_rectangle([756, 52, 1232, 486], radius=18, fill=(255, 255, 255, 255))
    # 坐标网格
    for gx in range(790, 1210, 52):
        d.line([(gx, 96), (gx, 440)], fill=(228, 237, 245, 255), width=1)
    for gy in range(108, 442, 52):
        d.line([(778, gy), (1208, gy)], fill=(228, 237, 245, 255), width=1)
    # 折线与散点
    pts = [(796, 398), (852, 352), (908, 372), (964, 286), (1020, 312), (1076, 214), (1132, 186), (1190, 132)]
    d.line(pts, fill=(47, 111, 181, 255), width=5, joint='curve')
    for px, py in pts:
        d.ellipse([px - 6, py - 6, px + 6, py + 6], fill=(255, 255, 255, 255),
                  outline=(47, 111, 181, 255), width=3)
    # 置信带（独立图层混合，避免转化成实心色）
    def band(layer):
        layer.polygon([(p[0], p[1] + 26) for p in pts] + [(1190, 158), (796, 424)],
                      fill=(47, 111, 181, 34))
    glow(img, band)
    d = ImageDraw.Draw(img, 'RGBA')
    # 烧杯图标
    d.rounded_rectangle([1108, 300, 1178, 428], radius=10, outline=(179, 66, 78, 255), width=4)
    d.polygon([(1114, 364), (1172, 364), (1172, 422), (1114, 422)], fill=(246, 222, 224, 255))
    d.line([(1104, 300), (1182, 300)], fill=(179, 66, 78, 220), width=5)
    # 节点网络
    for a, b in [((808, 148), (864, 116)), ((864, 116), (920, 150)), ((808, 148), (920, 150))]:
        d.line([a, b], fill=(47, 111, 181, 120), width=2)
    for nx, ny in [(808, 148), (864, 116), (920, 150)]:
        d.ellipse([nx - 7, ny - 7, nx + 7, ny + 7], fill=(47, 111, 181, 210))
    f = sans(18, True)
    d.text((796, 408), u'DATA / EVIDENCE', font=f, fill=(120, 141, 160, 255))
    return img


def tpl_study(title, sub):
    """Desk lamp, ruled notebook and book stack -- study scene."""
    img = scene_base((251, 247, 238), (238, 230, 214), noise=10)
    d = ImageDraw.Draw(img, 'RGBA')
    # 柔光锥（独立图层混合，避免转化成实心色）
    def lamp_glow(layer):
        layer.polygon([(1010, 150), (1196, 398), (806, 398)], fill=(255, 227, 168, 62))
        layer.ellipse([856, 340, 1146, 428], fill=(255, 232, 186, 52))
    glow(img, lamp_glow)
    # 台灯
    d.line([(1036, 398), (1036, 232)], fill=(72, 92, 112, 255), width=8)
    d.line([(1036, 232), (990, 158)], fill=(72, 92, 112, 255), width=8)
    d.polygon([(948, 148), (1040, 148), (1014, 196), (974, 196)], fill=(243, 187, 96, 255))
    d.rounded_rectangle([990, 400, 1082, 416], radius=8, fill=(72, 92, 112, 255))
    # 桌面
    d.rectangle([752, 414, 1232, 420], fill=(176, 141, 100, 255))
    # 笔记本
    shadow(img, (814, 390, 1090, 486), blur=12, alpha=40, dy=4)
    d.polygon([(814, 402), (950, 388), (1090, 402), (1090, 482), (950, 468), (814, 482)],
              fill=(255, 255, 255, 255), outline=(199, 190, 174, 255))
    d.line([(950, 390), (950, 470)], fill=(206, 198, 184, 255), width=2)
    for gy in (418, 438, 458):
        d.line([(834, gy + 4), (938, gy)], fill=(206, 219, 232, 255), width=2)
        d.line([(966, gy), (1070, gy + 4)], fill=(206, 219, 232, 255), width=2)
    # 铅笔
    d.line([(1094, 470), (1190, 424)], fill=(179, 66, 78, 255), width=9)
    d.polygon([(1190, 424), (1204, 418), (1197, 434)], fill=(228, 207, 169, 255))
    # 书堆
    for i, col in enumerate([(47, 111, 181), (179, 66, 78), (214, 163, 78)]):
        d.rounded_rectangle([768, 470 - i * 14, 866, 492 - i * 14], radius=3, fill=col + (255,))
        d.line([(782, 480 - i * 14), (852, 480 - i * 14)], fill=(255, 255, 255, 150), width=2)
    return img


def tpl_educator(title, sub):
    """Teacher badge, lectern and class silhouettes -- educator scene."""
    img = scene_base((246, 249, 253), (226, 234, 244), noise=7)
    d = ImageDraw.Draw(img, 'RGBA')
    # 主卡片
    shadow(img, (762, 52, 1232, 488))
    d.rounded_rectangle([762, 52, 1232, 488], radius=18, fill=(255, 255, 255, 255))
    # 教师徽章
    d.ellipse([810, 94, 970, 254], fill=(232, 241, 249, 255), outline=(47, 111, 181, 255), width=3)
    f = serif(96)
    tw = d.textlength(u'师', font=f)
    d.text((890 - tw / 2, 126), u'师', font=f, fill=(47, 111, 181, 255))
    d.rounded_rectangle([996, 126, 1208, 222], radius=10, fill=(47, 111, 181, 255))
    f2 = sans(21, True)
    d.text((1012, 146), u'教师 · 研究 · 教学', font=f2, fill=(255, 255, 255, 255))
    f3 = sans(17, False)
    d.text((1012, 184), u'EDUCATOR / FACULTY', font=f3, fill=(207, 226, 243, 255))
    # 讲台
    d.polygon([(866, 310), (1118, 310), (1092, 430), (892, 430)], fill=(36, 74, 110, 255))
    d.rounded_rectangle([846, 296, 1138, 318], radius=8, fill=(58, 110, 154, 255))
    d.line([(958, 350), (1044, 350)], fill=(220, 233, 244, 170), width=4)
    d.line([(958, 370), (1024, 370)], fill=(220, 233, 244, 90), width=4)
    # 学生剪影
    for cx in (796, 1190):
        d.ellipse([cx - 15, 408, cx + 15, 438], fill=(172, 189, 205, 255))
        d.polygon([(cx - 30, 482), (cx - 22, 444), (cx + 22, 444), (cx + 30, 482)],
                  fill=(172, 189, 205, 255))
    d.line([(760, 482), (1234, 482)], fill=(163, 181, 198, 255), width=3)
    return img


def tpl_ai_tool(title, sub):
    """Terminal, neural nodes and chip -- AI research tooling for AHP."""
    img = vgrad((W, H), (11, 22, 40), (20, 38, 62)).convert('RGBA')
    img = overlay_noise(img, amount=6, alpha=14).convert('RGBA')
    d = ImageDraw.Draw(img, 'RGBA')
    # 终端窗口
    shadow(img, (756, 64, 1232, 474), blur=16, alpha=60)
    d.rounded_rectangle([756, 64, 1232, 474], radius=14, fill=(15, 30, 52, 255),
                        outline=(66, 98, 134, 255), width=2)
    d.rounded_rectangle([756, 64, 1232, 100], radius=14, fill=(27, 48, 76, 255))
    d.rectangle([756, 88, 1232, 100], fill=(27, 48, 76, 255))
    for i, col in enumerate([(214, 92, 96), (226, 184, 92), (88, 152, 208)]):
        x = 780 + i * 24
        d.ellipse([x, 76, x + 10, 86], fill=col + (255,))
    f = sans(18, False)
    d.text((866, 74), u'AI RESEARCH · WORKSPACE', font=f, fill=(166, 190, 216, 255))
    # 提示词/代码行
    for y, w, col in [(130, 340, (120, 168, 214)), (164, 286, (174, 196, 218)),
                      (198, 372, (120, 168, 214)), (232, 244, (214, 122, 126)),
                      (266, 320, (174, 196, 218))]:
        d.rounded_rectangle([786, y, 786 + w, y + 9], radius=4, fill=col + (150,))
    d.text((786, 306), u'>> run thesis-analysis', font=sans(18, True),
           fill=(238, 244, 250, 255))
    # 神经网络节点
    nodes = [(840, 400), (900, 368), (960, 410), (1020, 370), (1080, 408), (1140, 372)]
    for a, b in zip(nodes, nodes[1:]):
        d.line([a, b], fill=(72, 132, 196, 190), width=3)
    for nx, ny in nodes:
        d.ellipse([nx - 8, ny - 8, nx + 8, ny + 8], fill=(214, 92, 96, 255),
                  outline=(255, 255, 255, 180), width=2)
    # 芯片
    d.rounded_rectangle([1090, 168, 1192, 270], radius=10, fill=(30, 60, 96, 255),
                        outline=(88, 152, 208, 255), width=3)
    d.rounded_rectangle([1114, 192, 1168, 246], radius=5, outline=(214, 92, 96, 255), width=3)
    for gx in range(1104, 1184, 16):
        d.line([(gx, 168), (gx, 156)], fill=(88, 152, 208, 255), width=2)
        d.line([(gx, 270), (gx, 282)], fill=(88, 152, 208, 255), width=2)
    return img


def tpl_paper(title, sub):
    """Manuscript card with revision highlights -- academic writing for AHP."""
    img = scene_base((251, 250, 247), (235, 239, 244), noise=7)
    d = ImageDraw.Draw(img, 'RGBA')
    shadow(img, (774, 50, 1232, 492), blur=16, alpha=48)
    d.rounded_rectangle([774, 50, 1232, 492], radius=14, fill=(255, 255, 255, 255))
    # 页眉
    d.rectangle([774, 50, 1232, 74], fill=(179, 32, 42, 255))
    f = sans(16, True)
    d.text((800, 55), u'MANUSCRIPT  /  REVIEW COPY', font=f, fill=(255, 255, 255, 255))
    # 文本行
    for y, w in [(110, 360), (142, 320), (174, 384), (238, 344), (270, 300),
                 (302, 372), (334, 330)]:
        d.rounded_rectangle([806, y, 806 + w, y + 10], radius=4, fill=(206, 214, 224, 255))
    # 高亮批注
    d.rounded_rectangle([806, 206, 1120, 224], radius=5, fill=(246, 214, 216, 255))
    d.rounded_rectangle([806, 206, 1120, 224], radius=5, outline=(179, 32, 42, 255), width=2)
    d.text((804, 230), u'review -> revise', font=sans(15, False), fill=(179, 32, 42, 255))
    # 右侧批注气泡
    d.rounded_rectangle([1120, 286, 1208, 362], radius=10, fill=(238, 242, 247, 255),
                        outline=(179, 32, 42, 255), width=2)
    d.text((1134, 300), u'批注', font=sans(17, True), fill=(179, 32, 42, 255))
    d.line([(1134, 330), (1194, 330)], fill=(150, 166, 184, 255), width=2)
    d.line([(1134, 344), (1176, 344)], fill=(150, 166, 184, 255), width=2)
    # 回形针
    d.arc([1180, 60, 1212, 112], start=180, end=360, fill=(120, 140, 160, 255), width=4)
    d.line([(1196, 86), (1196, 132)], fill=(120, 140, 160, 255), width=4)
    return img


def tpl_roundtable(title, sub):
    """Round table and discussion bubbles -- AI academic roundtable for AHP."""
    img = vgrad((W, H), (16, 24, 46), (42, 28, 44)).convert('RGBA')
    img = overlay_noise(img, amount=6, alpha=14).convert('RGBA')
    d = ImageDraw.Draw(img, 'RGBA')
    # 圆桌
    d.ellipse([800, 352, 1210, 470], fill=(56, 66, 96, 255), outline=(214, 122, 126, 255), width=3)
    d.ellipse([824, 366, 1186, 452], fill=(38, 48, 76, 255))
    # 三位讨论者
    seats = [(880, 320), (1004, 292), (1128, 320)]
    for cx, cy in seats:
        d.ellipse([cx - 24, cy - 24, cx + 24, cy + 24], fill=(214, 226, 240, 255))
        d.polygon([(cx - 46, cy + 76), (cx - 34, cy + 28), (cx + 34, cy + 28),
                   (cx + 46, cy + 76)], fill=(214, 226, 240, 255))
    # 对话气泡
    bubbles = [((820, 116), u'AI', (214, 92, 96)),
               ((952, 84), u'DATA', (88, 152, 208)),
               ((1092, 126), u'IDEA', (226, 184, 92))]
    for (bx, by), label, col in bubbles:
        d.rounded_rectangle([bx, by, bx + 100, by + 56], radius=14, fill=col + (255,))
        d.polygon([(bx + 30, by + 52), (bx + 52, by + 52), (bx + 38, by + 72)],
                  fill=col + (255,))
        tw = d.textlength(label, font=sans(20, True))
        d.text((bx + (100 - tw) / 2, by + 16), label, font=sans(20, True),
               fill=(255, 255, 255, 255))
    # 桌面连线
    for (bx, by), _, _ in bubbles:
        d.line([(bx + 50, by + 72), (bx + 50, by + 92)], fill=(214, 122, 126, 120), width=2)
    return img


TEMPLATES = {'A': tpl_journal, 'B': tpl_official, 'C': tpl_board,
             'D': tpl_teaching, 'E': tpl_research, 'F': tpl_study, 'G': tpl_educator,
             'H': tpl_ai_tool, 'I': tpl_paper, 'J': tpl_roundtable}

SCENE = {'D': (u'TEACHING SCENE · 教学场景', (47, 111, 181)),
         'E': (u'RESEARCH SCENE · 研究场景', (47, 111, 181)),
         'F': (u'STUDY SCENE · 学习场景', (179, 66, 78)),
         'G': (u'EDUCATOR SCENE · 教师场景', (47, 111, 181)),
         'H': (u'AI RESEARCH TOOL · AI科研工具', (240, 128, 134)),
         'I': (u'ACADEMIC WRITING · 论文写作', (179, 32, 42)),
         'J': (u'ACADEMIC ROUNDTABLE · 学术圆桌', (240, 160, 164))}


def render(title, sub='', tpl='A', out_dir=None):
    key = (tpl or 'A').upper()
    if key not in TEMPLATES:
        key = 'A'
    img = TEMPLATES[key](title, sub).convert('RGB')
    d = ImageDraw.Draw(img)

    if key == 'A':
        max_w, start = W - 250, 70
        f, lines = fit(d, title, max_w, start, serif_face=True, max_lines=2)
        lh = int(f.size * 1.42)
        y = (H - lh * len(lines)) // 2 + 2
        for line in lines:
            d.text((96, y), line, font=f, fill=(24, 36, 54))
            y += lh
        d.line([(96, H - 84), (96 + 260, H - 84)], fill=(176, 141, 71), width=2)
        fy = sans(18, False)
        d.text((96, H - 74), u'2026', font=fy, fill=(150, 138, 116))

    elif key == 'B':
        max_w, start = W - 260, 82
        f, lines = fit(d, title, max_w, start, bold=True, max_lines=2)
        lh = int(f.size * 1.3)
        y = (H - lh * len(lines)) // 2 - 30
        for line in lines:
            tw = d.textlength(line, font=f)
            d.text(((W - tw) / 2, y), line, font=f, fill=(255, 255, 255))
            y += lh
        if sub:
            fs = sans(24, False)
            ss = sub if len(sub) <= 36 else sub[:34] + u'…'
            sw = d.textlength(ss, font=fs)
            sy = y + 26
            d.text(((W - sw) / 2, sy), ss, font=fs, fill=(214, 182, 96))
            d.line([((W - sw) / 2 - 40, sy + 16), ((W - sw) / 2 - 14, sy + 16)], fill=(201, 162, 39), width=1)
            d.line([((W + sw) / 2 + 14, sy + 16), ((W + sw) / 2 + 40, sy + 16)], fill=(201, 162, 39), width=1)

    elif key == 'C':
        max_w, start = W - 220, 80
        f, lines = fit(d, title, max_w, start, bold=True, max_lines=2)
        lh = int(f.size * 1.32)
        y = (H - lh * len(lines)) // 2 - 10
        for line in lines:
            d.text((92, y), line, font=f, fill=(246, 246, 240))
            y += lh
        uy = y + 4
        d.line([(94, uy), (94 + min(max_w, int(d.textlength(lines[-1], font=f))), uy)],
               fill=(236, 236, 226), width=3)
        if sub:
            fs = sans(24, False)
            d.text((96, H - 92), sub if len(sub) <= 40 else sub[:38] + u'…', font=fs, fill=(206, 210, 200))

    else:
        eyebrow, accent = SCENE[key]
        if key in ('H', 'J'):
            scene_text_dark(img, title, sub, eyebrow, accent)
        else:
            scene_text(img, title, sub, eyebrow, accent)

    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        fp = os.path.join(out_dir, 'cover_%s_%d.png' % (key, abs(hash(title)) % 9999))
        img.save(fp, 'PNG')
        return fp
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    return buf.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--title', required=True)
    ap.add_argument('--sub', default='')
    ap.add_argument('--template', default='A')
    ap.add_argument('--out', default=None)
    a = ap.parse_args()
    if a.out:
        print(render(a.title, a.sub, a.template, a.out))
    else:
        sys.stdout.buffer.write(render(a.title, a.sub, a.template))


if __name__ == '__main__':
    main()
