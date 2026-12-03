#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""标题字数体检 —— 小红书 / 抖音 内容标题 ≤20 字（2026-09-20 用户定）。

口径（最严格）：**字符数**，标点计入，英文字母按字符计（`Skill` = 5 字），内部空格也计入。
超 20 字 = 平台列表页截断 → 冲突句之后的关键词白埋。

用法：
  # 1) 直接量几条候选标题
  python check_title_len.py "导师不会主动教你！6类科研Skill清单" "研究生第一天就该懂的6类科研Skill"

  # 2) 扫一份或多份成稿卡（自动抽「主推标题」+ 发布文案首行）
  python check_title_len.py --card "…/2026-09-20-科研Skill六大分类-抖音.md"

  # 3) 扫整个目录（递归 *.md）
  python check_title_len.py --dir "…/03_内容生产" --limit 20

退出码：0 = 全部合规；1 = 有超限项（便于脚本串联）。
"""
import argparse
import io
import os
import re
import sys
import glob

LIMIT = 20


def char_len(s):
    """字符数：去首尾空白，内部空格计入。"""
    return len(s.strip())


def no_space_len(s):
    return len(re.sub(r'\s+', '', s.strip()))


def verdict(title):
    a = char_len(title)
    b = no_space_len(title)
    if a <= LIMIT:
        return 'ok', a, b
    # 超限时给出「保留前 LIMIT 字符」的截断预览，模拟列表页效果
    return 'OVER', a, b


def extract_from_card(path):
    """从成稿卡抽标题：主推标题 + 发布文案代码块的第一个非空行。"""
    t = io.open(path, encoding='utf-8', newline='').read()
    out = []
    for m in re.finditer(r'\*\*主推标题\*\*[：:]\s*(.+)', t):
        title = m.group(1).strip()
        title = re.sub(r'\*\*', '', title)
        # 剔除交付说明里的行内注释（如「（20 字 ✓）」），只留标题本身
        title = re.sub(r'[（(][^（）()]*[）)]\s*$', '', title).strip()
        title = title.strip('　 ')
        if title:
            out.append(('主推标题', title))
    for cb in re.finditer(r'```[a-z]*\n(.+?)\n```', t, re.S):
        for line in cb.group(1).split('\n'):
            line = line.strip()
            if line and not line.startswith(('|', '#', '>', '-')):
                out.append(('发布文案首行', line))
                break
    return out


def report(rows):
    over = 0
    print('%-64s %-12s %5s %6s   %s' % ('来源', '位置', '字数', '无空格', '判定 / 标题'))
    print('-' * 150)
    for src, kind, title in rows:
        v, a, b = verdict(title)
        if v == 'OVER':
            over += 1
            print('%-64s %-12s %5d %6d   %s  %s' % (src[-64:], kind, a, b, v, title))
            print('%66s 截断后：%s' % ('', title[:LIMIT] + ' …'))
        else:
            print('%-64s %-12s %5d %6d   %s  %s' % (src[-64:], kind, a, b, v, title))
    print()
    print('共 %d 条 · 超限 %d 条（上限 %d 字）' % (len(rows), over, LIMIT))
    return over


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('titles', nargs='*', help='直接量这些标题')
    ap.add_argument('--card', action='append', default=[], help='成稿卡路径（可多次）')
    ap.add_argument('--dir', help='递归扫目录下的 *.md')
    ap.add_argument('--limit', type=int, default=0, help='仅显示前 N 条超限项')
    args = ap.parse_args()

    rows = []
    for t in args.titles:
        rows.append(('命令行', '候选标题', t))
    for c in args.card:
        for kind, title in extract_from_card(c):
            rows.append((os.path.basename(c), kind, title))
    if args.dir:
        for p in sorted(glob.glob(os.path.join(args.dir, '**', '*.md'), recursive=True)):
            if os.sep + 'output' in p:
                continue
            for kind, title in extract_from_card(p):
                rows.append((os.path.relpath(p, args.dir), kind, title))

    if not rows:
        ap.print_help()
        return 0
    over = report(rows)
    return 1 if over else 0


if __name__ == '__main__':
    sys.exit(main())
