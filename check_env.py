# -*- coding: utf-8 -*-
"""环境体检：一条命令看清这个项目在你机器上哪里没配好。

用法：
    python check_env.py

它只读不写，不会改你的文件。把输出整段复制给你的 AI，就能定位问题。
"""
import io
import json
import os
import socket
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
OK, BAD, WARN = 'ok  ', '!!  ', '--  '
issues = []


def line(tag, text):
    print(tag + text)


def check_python():
    v = sys.version_info
    if v < (3, 9):
        line(BAD, 'Python 版本 %d.%d.%d 太低，请装 3.10 或更高' % (v[0], v[1], v[2]))
        issues.append('python-version')
    else:
        line(OK, 'Python %d.%d.%d' % (v[0], v[1], v[2]))


def check_files():
    need = ['server.py', 'index.html', 'config.example.json']
    missing = [f for f in need if not os.path.isfile(os.path.join(BASE, f))]
    if missing:
        line(BAD, '当前目录不是项目根，缺少：%s' % ', '.join(missing))
        line('    ', '当前目录：%s' % BASE)
        issues.append('wrong-dir')
        return False
    line(OK, '项目文件完整（server.py / index.html / config.example.json）')
    return True


def check_config():
    p = os.path.join(BASE, 'config.json')
    if not os.path.isfile(p):
        line(WARN, '没有 config.json —— 直接启动会自动生成一份（占位配置）')
        issues.append('no-config')
        return
    try:
        with io.open(p, encoding='utf-8') as f:
            c = json.load(f)
    except Exception as e:
        line(BAD, 'config.json 不是合法 JSON：%s' % str(e)[:100])
        line('    ', '常见原因：手动编辑时多了/少了逗号或引号，可用在线 JSON 校验器检查')
        issues.append('bad-config')
        return
    line(OK, 'config.json 可解析')
    ft = str((c.get('feishu') or {}).get('baseToken') or '')
    if not ft or ft.startswith('YOUR_'):
        line(WARN, '飞书多维表未配置 → 选题灵感 / 一键借鉴 没有数据')
        line('    ', '改 config.json 里 feishu.baseToken 与 feishu.tableId')
        issues.append('no-feishu')
    else:
        line(OK, '飞书多维表已配置（token 前 6 位 %s...）' % ft[:6])
    port = c.get('port', 8765)
    line('    ', '服务端口：%s' % port)


def check_deps():
    mods = [('playwright', '自动发布、抓取网页'), ('PIL', '套图 / 图片处理（装的是 pillow）'),
            ('pdfplumber', '招聘公告 PDF 解析（可选）')]
    for mod, use in mods:
        try:
            __import__(mod)
            line(OK, '依赖 %-12s 已安装（%s）' % (mod, use))
        except ImportError:
            tag = WARN if mod == 'pdfplumber' else BAD
            line(tag, '依赖 %-12s 缺失 —— %s' % (mod, use))
            if mod != 'pdfplumber':
                issues.append('missing-' + mod)


def check_browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True)
            b.close()
        line(OK, 'Playwright 浏览器内核可用')
    except Exception as e:
        line(WARN, 'Playwright 浏览器内核未就绪：%s' % str(e)[:80])
        line('    ', '执行一次：python -m playwright install chromium')
        issues.append('no-browser')


def check_port():
    p = 8765
    try:
        with io.open(os.path.join(BASE, 'config.json'), encoding='utf-8') as f:
            p = int(json.load(f).get('port', 8765))
    except Exception:
        pass
    s = socket.socket()
    try:
        s.bind(('127.0.0.1', p))
        line(OK, '端口 %d 空闲，可以启动' % p)
    except OSError:
        line(WARN, '端口 %d 已被占用 —— 可能已有一个实例在跑' % p)
        line('    ', '先打开 http://127.0.0.1:%d/ 看看；要换端口改 config.json 的 port' % p)
        issues.append('port-busy')
    finally:
        s.close()


def check_optional():
    cli = os.environ.get('NMC_CLI_DIR') or ''
    line(WARN if not cli or not os.path.isdir(cli) else OK,
         'lark-cli（读飞书表）：%s' % (cli if cli else '未设置环境变量 NMC_CLI_DIR'))

    card = os.path.join(BASE, 'skills', 'xiaohongshu-carousel', 'scripts', 'generate.py')
    line(OK if os.path.isfile(card) else WARN,
         '套图渲染组件：%s' % ('已就位' if os.path.isfile(card) else '缺失（3:4 套图不可用）'))

    s = socket.socket()
    s.settimeout(0.6)
    try:
        s.connect(('127.0.0.1', 3210))
        line(OK, '发布引擎（端口 3210）：在线')
    except Exception:
        line(WARN, '发布引擎（端口 3210）：未启动（自动发布不可用，可手动复制粘贴）')
    finally:
        s.close()

    dd = os.path.join(BASE, 'dashboard', 'data', 'index.json')
    line(OK if os.path.isfile(dd) else WARN,
         '看板数据：%s' % ('已生成' if os.path.isfile(dd) else '未生成（跑 python dashboard/scripts/build_data.py）'))


def summary():
    print('')
    print('=' * 58)
    if not issues:
        print('  结论：环境没问题，直接运行 python server.py')
        print('  浏览器打开 http://127.0.0.1:8765/')
    else:
        print('  发现 %d 处需要处理：%s' % (len(issues), ', '.join(issues)))
        print('  按上面标 !! 的项逐条处理；标 -- 的属于可选功能，不影响启动。')
    print('=' * 58)
    print('  把这段输出整段发给你的 AI，并说「帮我按这个诊断修」即可。')


def main():
    print('')
    print('新媒体内容工作台 · 环境体检')
    print('-' * 58)
    check_python()
    if check_files():
        check_config()
        check_deps()
        check_browser()
        check_port()
        check_optional()
    summary()
    print('')


if __name__ == '__main__':
    main()
