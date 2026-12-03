# -*- coding: utf-8 -*-
"""把 HTML 写入 Windows 系统剪贴板（CF_HTML），等价于在浏览器里 Ctrl+C。"""
import ctypes
import io
import sys
from ctypes import wintypes

CF_HTML = ctypes.windll.user32.RegisterClipboardFormatW('HTML Format')
GMEM_MOVEABLE = 0x0002

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32
u32.OpenClipboard.argtypes = [ctypes.c_void_p]
u32.OpenClipboard.restype = wintypes.BOOL
u32.EmptyClipboard.restype = wintypes.BOOL
u32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
u32.SetClipboardData.restype = ctypes.c_void_p
u32.CloseClipboard.restype = wintypes.BOOL
k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
k32.GlobalAlloc.restype = ctypes.c_void_p
k32.GlobalLock.argtypes = [ctypes.c_void_p]
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
k32.GlobalUnlock.restype = wintypes.BOOL


def build_cf_html(fragment):
    head_tpl = ('Version:0.9\r\n'
                'StartHTML:{:010d}\r\n'
                'EndHTML:{:010d}\r\n'
                'StartFragment:{:010d}\r\n'
                'EndFragment:{:010d}\r\n')
    pre = '<html><body>\r\n<!--StartFragment-->'
    post = '<!--EndFragment-->\r\n</body></html>'
    start_html = len(head_tpl.format(0, 0, 0, 0))
    start_frag = start_html + len(pre)
    end_frag = start_frag + len(fragment)
    end_html = end_frag + len(post)
    head = head_tpl.format(start_html, end_html, start_frag, end_frag).encode('utf-8')
    return head + pre.encode('utf-8') + fragment.encode('utf-8') + post.encode('utf-8')


def set_clipboard_html(html):
    """把 HTML 写入系统剪贴板（供其他脚本 import）"""
    data = build_cf_html(html)
    if not u32.OpenClipboard(None):
        raise RuntimeError('open clipboard failed')
    try:
        u32.EmptyClipboard()
        h = k32.GlobalAlloc(GMEM_MOVEABLE, len(data) + 1)
        if not h:
            raise RuntimeError('globalalloc failed')
        p = k32.GlobalLock(h)
        if not p:
            raise RuntimeError('globallock failed')
        ctypes.memmove(p, data + b'\x00', len(data) + 1)
        k32.GlobalUnlock(h)
        if not u32.SetClipboardData(CF_HTML, h):
            raise RuntimeError('setclipboard failed')
    finally:
        u32.CloseClipboard()


def main(path):
    with io.open(path, encoding='utf-8') as f:
        html = f.read()
    data = build_cf_html(html)
    if not u32.OpenClipboard(None):
        raise SystemExit('open clipboard failed')
    try:
        u32.EmptyClipboard()
        h = k32.GlobalAlloc(GMEM_MOVEABLE, len(data) + 1)
        if not h:
            raise SystemExit('globalalloc failed')
        p = k32.GlobalLock(h)
        if not p:
            raise SystemExit('globallock failed')
        ctypes.memmove(p, data + b'\x00', len(data) + 1)
        k32.GlobalUnlock(h)
        if not u32.SetClipboardData(CF_HTML, h):
            raise SystemExit('setclipboard failed')
    finally:
        u32.CloseClipboard()
    print('CLIP_SET', len(data))


if __name__ == '__main__':
    main(sys.argv[1])
