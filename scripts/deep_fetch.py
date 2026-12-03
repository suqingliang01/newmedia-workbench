#!/usr/bin/env python3
"""Deep fetch: browser text + image OCR + speech transcription + visual frames. ASCII source."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BROWSER = os.path.join(BASE, 'scripts', 'browser_fetch.py')
OCR = os.path.join(os.path.expanduser('~'), '.workbuddy', 'skills',
                   'image-ocr', 'scripts', 'ocr_images.py')
OCR_PY = os.path.join(os.path.expanduser('~'), '.workbuddy', 'binaries',
                      'python', 'envs', 'default', 'Scripts', 'python.exe')
EVIDENCE_ROOT = os.path.join(BASE, 'data', 'evidence')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122.0 Safari/537.36'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
REFERERS = {
    'xhs': 'https://www.xiaohongshu.com/',
    'douyin': 'https://www.douyin.com/',
    'channels': 'https://channels.weixin.qq.com/',
}


def run_json(cmd, timeout):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout, creationflags=NO_WINDOW)
    out = (r.stdout or b'').decode('utf-8', 'replace').strip()
    if not out:
        raise RuntimeError((r.stderr or b'').decode('utf-8', 'replace')[:200])
    return json.loads(out.splitlines()[-1])


def valid_media(u):
    s = (u or '').lower()
    return (s.startswith('http') and not s.startswith('blob:')
            and not any(x in s for x in ('.css', '.js', '.gif',
                                         'aweme/v1/web/', 'avatar', 'imageview2')))


def download(url, dest, platform):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA, 'Referer': REFERERS.get(platform, ''),
        'Accept-Language': 'zh-CN,zh;q=0.9'})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, 'wb') as f:
        shutil.copyfileobj(r, f)
    return os.path.getsize(dest)


def do_ocr(urls, platform, evdir):
    if not urls:
        return '', [], ''
    chunks, saved, errs = [], [], []
    for i, u in enumerate([x for x in urls if valid_media(x)][:12]):
        fp = os.path.join(evdir, 'image%02d.jpg' % i)
        use = fp
        try:
            if download(u, fp, platform) < 2000:
                continue
            try:
                from PIL import Image
                im = Image.open(fp).convert('RGB')
                use = os.path.join(evdir, 'image%02d_c.jpg' % i)
                im.save(use, quality=92)
            except Exception:
                use = fp
            saved.append(use)
            if not os.path.isfile(OCR):
                continue
            r = subprocess.run(
                [OCR_PY if os.path.isfile(OCR_PY) else sys.executable,
                 OCR, use, '--format', 'txt', '--out', '-',
                 '--quiet', '--no-header'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=150, creationflags=NO_WINDOW)
            txt = (r.stdout or b'').decode('utf-8', 'replace').strip()
            if txt and len(txt) > 12 and txt not in chunks:
                chunks.append(txt)
        except Exception as e:
            errs.append(str(e)[:120])
    return '\n'.join(chunks), saved, ('; '.join(errs[:2]) if errs and not chunks else '')


def audio_array(path):
    import av
    import numpy as np
    container = av.open(path)
    stream = next((s for s in container.streams if s.type == 'audio'), None)
    if stream is None:
        raise RuntimeError('no audio stream')
    resampler = av.audio.resampler.AudioResampler(
        format='s16', layout='mono', rate=16000)
    chunks = []
    for frame in container.decode(audio=0):
        out = resampler.resample(frame)
        if not out:
            continue
        for f in out:
            arr = f.to_ndarray().reshape(-1).astype(np.float32) / 32768.0
            chunks.append(arr)
    tail = resampler.resample(None)
    if tail:
        for f in tail:
            arr = f.to_ndarray().reshape(-1).astype(np.float32) / 32768.0
            chunks.append(arr)
    if not chunks:
        raise RuntimeError('empty audio')
    return np.concatenate(chunks)


def extract_frames(video_path, evdir):
    import av
    from PIL import Image, ImageDraw
    container = av.open(video_path)
    stream = next((s for s in container.streams if s.type == 'video'), None)
    if stream is None:
        return [], ''
    try:
        duration = float(container.duration) / 1000000.0
    except Exception:
        duration = 0
    if not duration and stream.duration and stream.time_base:
        try:
            duration = float(stream.duration * stream.time_base)
        except Exception:
            duration = 0
    step = max(2.0, min(12.0, (duration or 40) / 7.0))
    next_t = 2.0
    frames = []
    for frame in container.decode(video=0):
        try:
            ts = float(frame.pts * frame.time_base) if frame.pts is not None else 0.0
        except Exception:
            ts = 0.0
        if ts < next_t:
            continue
        img = frame.to_image()
        img.thumbnail((960, 540))
        fp = os.path.join(evdir, 'frame%02d.jpg' % (len(frames) + 1))
        img.save(fp, quality=84)
        frames.append(fp)
        next_t += step
        if len(frames) >= 8:
            break
    if not frames:
        return [], ''
    cell_w, cell_h = 480, 270
    rows = (len(frames) + 1) // 2
    sheet = Image.new('RGB', (cell_w * 2, cell_h * rows), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    for i, fp in enumerate(frames):
        im = Image.open(fp).convert('RGB')
        im.thumbnail((cell_w - 8, cell_h - 22))
        x = (i % 2) * cell_w + 4
        y = (i // 2) * cell_h + 18
        sheet.paste(im, (x, y))
        draw.text((x, (i // 2) * cell_h + 3), 'F%d' % (i + 1), fill=(40, 40, 40))
    contact = os.path.join(evdir, 'contact.jpg')
    sheet.save(contact, quality=86)
    return frames, contact


def do_asr(urls, platform, evdir):
    if not urls:
        return '', [], '', ''
    errs, all_frames, all_contact = [], [], ''
    for i, u in enumerate([x for x in urls if valid_media(x)][:3]):
        fp = os.path.join(evdir, 'media%02d.mp4' % i)
        try:
            size = download(u, fp, platform)
            if size < 10000:
                raise RuntimeError('media too small')
        except Exception as e:
            errs.append(str(e)[:160])
            continue
        try:
            frames, contact = extract_frames(fp, evdir)
            if frames:
                all_frames, all_contact = frames, contact
        except Exception:
            pass
        try:
            audio = audio_array(fp)
            if audio.size < 16000 * 2:
                raise RuntimeError('audio too short')
            os.environ.setdefault('HF_HUB_OFFLINE', '1')
            from faster_whisper import WhisperModel
            model = WhisperModel('small', device='cpu', compute_type='int8')
            segments, _info = model.transcribe(
                audio, language='zh', beam_size=5, vad_filter=True)
            txt = ''.join((s.text or '') for s in segments).strip()
            if not txt:
                raise RuntimeError('empty transcript')
            return txt, all_frames, all_contact, ''
        except Exception as e:
            errs.append(str(e)[:160])
    return '', all_frames, all_contact, ('; '.join(errs[:2]) if errs else '')


def cleanup_old():
    try:
        now = time.time()
        for name in os.listdir(EVIDENCE_ROOT):
            p = os.path.join(EVIDENCE_ROOT, name)
            if os.path.isdir(p) and now - os.path.getmtime(p) > 7 * 86400:
                shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--url', required=True)
    ap.add_argument('--platform', default='web')
    ap.add_argument('--wait', type=int, default=8000)
    a = ap.parse_args()
    started = time.time()
    if not os.path.isdir(EVIDENCE_ROOT):
        os.makedirs(EVIDENCE_ROOT)
    cleanup_old()
    evdir = os.path.join(EVIDENCE_ROOT, time.strftime('%Y%m%d_%H%M%S') + '_' + str(os.getpid()))
    os.makedirs(evdir)
    try:
        base = run_json([sys.executable, BROWSER, '--url', a.url,
                         '--platform', a.platform, '--wait', str(a.wait)], 180)
        if not base.get('ok'):
            print(json.dumps(base, ensure_ascii=True))
            return 0
        text = base.get('text') or ''
        media = base.get('media') or []
        page_images = base.get('images') or []
        detail = []
        ocr, images, ocr_err = do_ocr(page_images, a.platform, evdir)
        if ocr:
            text += '\n\n[图片正文 OCR]\n' + ocr[:14000]
            detail.append('ocr:%d' % len(ocr))
        elif ocr_err:
            detail.append('ocr_fail:' + ocr_err)
        asr, frames, contact, asr_err = do_asr(media, a.platform, evdir)
        if asr:
            text += '\n\n[视频口播转写]\n' + asr[:14000]
            detail.append('asr:%d' % len(asr))
        elif asr_err:
            detail.append('asr_fail:' + asr_err)
        if frames:
            detail.append('frames:%d' % len(frames))
        out = {'ok': True, 'platform': a.platform, 'url': a.url,
               'title': base.get('title') or '', 'text': text[:120000],
               'chars': len(text), 'media': len(media),
               'deep': ','.join(detail), 'elapsed': round(time.time() - started, 1),
               'evidence': {'dir': evdir, 'images': images,
                            'frames': frames, 'contact': contact}}
        print(json.dumps(out, ensure_ascii=True))
    except Exception as e:
        print(json.dumps({'ok': False, 'platform': a.platform, 'url': a.url,
                          'error': str(e)[:300]}, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    main()
