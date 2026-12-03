'use strict';
/**
 * 三平台发布适配器（抖音 / 小红书 / 视频号）
 * 思路：全部走真实页面操作 —— 页面自己上传、自己签名、自己发请求。
 * 不伪造 API 调用，因此请求头、TLS 指纹、签名、发布节奏都与真人一致。
 */
const fs = require('fs');
const path = require('path');
const { sleep, rand, thinkPause } = require('../core/human');
const { uploadFile, waitUploadDone } = require('../core/upload');

/** 页面上所有可见文字，包含 shadow DOM 里的（视频号整个界面在 wujie 的 shadowRoot 里） */
const SHADOW_TEXT = `(() => {
  const parts = [(document.body && document.body.innerText) || ''];
  for (const el of document.querySelectorAll('*')) {
    if (el.shadowRoot) parts.push((el.shadowRoot.textContent || ''));
  }
  return parts.join(' ');
})()`;

/* ---------------- 公共小工具 ---------------- */

async function tryEval(page, expr, def = null) {
  try { return await page.eval(expr); } catch { return def; }
}

/** 依次尝试多个方案，返回第一个 true */
async function firstHit(page, human, attempts, log, label) {
  for (const a of attempts) {
    try {
      if (a.type === 'text') {
        const ok = await human.clickText(a.value, { exact: a.exact !== false, within: a.within });
        if (ok) { log(`命中[${label}] 文本「${a.value}」`); return true; }
      } else if (a.type === 'selector') {
        const ok = await human.clickSelector(a.value);
        if (ok) { log(`命中[${label}] 选择器 ${a.value}`); return true; }
      } else if (a.type === 'js') {
        const ok = await page.eval(a.value).catch(() => false);
        if (ok) { log(`命中[${label}] JS`); return true; }
      }
    } catch (e) { /* 继续下一个 */ }
    await sleep(rand(300, 700));
  }
  return false;
}

async function exists(page, expr) {
  return !!(await tryEval(page, `(()=>{try{return !!(${expr})}catch(e){return false}})()`, false));
}

async function waitAny(page, exprs, timeout = 30000, interval = 400) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    for (const e of exprs) if (await exists(page, e)) return e;
    await sleep(interval);
  }
  return null;
}

/* ---------------- 抖音 ---------------- */

/** 照搬蚁小二：构造 File + DataTransfer，直接赋给 input.files 并派发 change
 *  单纯用 CDP 设置文件路径，小红书这类 React 页面不会真的走上传流程 */
async function injectFiles(page, selector, files) {
  const payload = [];
  for (const f of files) {
    const name = path.basename(f);
    const mime = /\.png$/i.test(name) ? 'image/png'
      : /\.jpe?g$/i.test(name) ? 'image/jpeg'
      : /\.webp$/i.test(name) ? 'image/webp'
      : /\.mp4$/i.test(name) ? 'video/mp4' : 'application/octet-stream';
    payload.push({ b64: fs.readFileSync(f).toString('base64'), name, mime });
  }
  const res = await page.eval(`(() => {
    const input = document.querySelector(${JSON.stringify(selector)});
    if (!input) return 'NO_INPUT';
    const payload = ${JSON.stringify(payload)};
    const dt = new DataTransfer();
    for (const p of payload) {
      const bin = atob(p.b64);
      const arr = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
      dt.items.add(new File([arr], p.name, { type: p.mime }));
    }
    input.files = dt.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
    return 'OK';
  })()`).catch((e) => 'ERR ' + e.message);
  return res;
}

/** 穿透 shadow DOM 找 file input 并注入文件（视频号整页在 wujie 的 shadowRoot 里） */
async function injectFilesDeep(page, acceptRe, files) {
  const payload = [];
  for (const f of files) {
    const name = path.basename(f);
    const mime = /\.png$/i.test(name) ? 'image/png'
      : /\.jpe?g$/i.test(name) ? 'image/jpeg'
      : /\.webp$/i.test(name) ? 'image/webp'
      : /\.mp4$/i.test(name) ? 'video/mp4' : 'application/octet-stream';
    payload.push({ b64: fs.readFileSync(f).toString('base64'), name, mime });
  }
  return page.eval(`(() => {
    const all = [];
    const walk = (root) => {
      try { root.querySelectorAll('*').forEach((el) => all.push(el)); } catch (e) {}
      try { root.querySelectorAll('*').forEach((el) => { if (el.shadowRoot) walk(el.shadowRoot); }); } catch (e) {}
    };
    walk(document);
    const re = new RegExp(${JSON.stringify(acceptRe)}, 'i');
    const input = all.find((e) => e.tagName === 'INPUT' && e.type === 'file' && re.test(e.accept || ''));
    if (!input) return 'NO_INPUT';
    const payload = ${JSON.stringify(payload)};
    const dt = new DataTransfer();
    for (const p of payload) {
      const bin = atob(p.b64);
      const arr = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
      dt.items.add(new File([arr], p.name, { type: p.mime }));
    }
    input.files = dt.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
    return 'OK';
  })()`).catch((e) => 'ERR ' + e.message);
}

/** 按精确文案点标签（标签常是 div，不能只按文字匹配按钮） */
async function clickTabByText(page, human, text) {
  const raw = await page.eval(`(() => {
    const t = ${JSON.stringify(text)};
    const els = [...document.querySelectorAll('*')].filter((e) => {
      const r = e.getBoundingClientRect();
      return (e.innerText || '').trim() === t && r.width > 0 && r.height > 0 && r.top < innerHeight;
    });
    if (!els.length) return '';
    els.sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length);
    const r = els[0].getBoundingClientRect();
    return JSON.stringify({ x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) });
  })()`).catch(() => '');
  if (!raw) return false;
  const p = JSON.parse(raw);
  await human.click(p.x, p.y);
  return true;
}

/** 按 accept 精确挑上传框（蚁小二同款）：图片别投到视频框，否则不会进图文编辑页 */
async function pickUploadInput(page, kind, waitMs = 20000) {
  const re = kind === 'image'
    ? 'image|jpe?g|png|webp|bmp|gif|heic'
    : 'video|mp4|mov|mkv|avi';
  const probe = `(() => {
    const ins = [...document.querySelectorAll('input[type=file]')];
    const pick = ins.find((i) => new RegExp(${JSON.stringify(re)}, 'i').test(i.accept || ''));
    if (!pick) return '';
    pick.setAttribute('data-up-pick', '1');
    return pick.accept || 'pick';
  })()`;
  const t0 = Date.now();
  let ok = '';
  while (Date.now() - t0 < waitMs) {
    ok = await page.eval(probe).catch(() => '');
    if (ok) break;
    await sleep(700);
  }
  if (!ok) {
    throw new Error('没找到' + (kind === 'image' ? '图片' : '视频') + '上传框（等了 ' + Math.round(waitMs / 1000) + ' 秒）');
  }
  return 'input[data-up-pick="1"]';
}

/** 往输入框写值：先真实输入，读回不对就再点一次，最后用原生 setter 兜底 */
async function setInputValue(page, human, sel, want, log) {
  const read = async () => (await page.eval(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); return el ? el.value : ''; })()`).catch(() => '')) || '';
  try { await human.typeInto({ selector: sel }, want, { clear: true }); } catch (e) {}
  let got = await read();
  if (String(got).trim() === String(want).trim()) return true;

  // 再点一次（元素可能在动画里，第一次点击没落上）
  await sleep(400);
  try { await human.typeInto({ selector: sel }, want, { clear: true }); } catch (e) {}
  got = await read();
  if (String(got).trim() === String(want).trim()) return true;

  // 原生 setter + input/change（React 受控输入框也能吃下）
  const ok = await page.eval(`(() => {
    const el = document.querySelector(${JSON.stringify(sel)});
    if (!el) return '';
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const set = Object.getOwnPropertyDescriptor(proto, 'value').set;
    set.call(el, ${JSON.stringify(want)});
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    return el.value;
  })()`).catch(() => '');
  if (String(ok).trim() === String(want).trim()) {
    if (log) log('  标题用原生赋值补上了');
    return true;
  }
  return false;
}

const douyin = {
  code: 'douyin',
  name: '抖音',
  loginUrl: 'https://creator.douyin.com/',
  homeUrl: 'https://creator.douyin.com/creator-micro/home',
  publishUrl: 'https://creator.douyin.com/creator-micro/content/upload',
  requiredCookies: ['sessionid'],

  /** 只读检测：绝不导航、绝不刷新（调用方负责先把页面开到目标页） */
  async checkLogin(page) {
    const cur = await page.url().catch(() => '');
    if (!/creator\.douyin\.com/.test(cur)) return { ok: false };
    const raw = await tryEval(page, `fetch('/web/api/media/user/info',{credentials:'include'}).then(r=>r.text())`);
    if (!raw) return { ok: false };
    let j; try { j = JSON.parse(raw); } catch { return { ok: false }; }
    if (j && j.status_code === 0 && j.user) {
      return {
        ok: true,
        uid: String(j.user.uid || j.user.sec_uid || ''),
        nickname: j.user.nickname || '',
        avatar: j.user.avatar_thumb?.url_list?.[0] || j.user.avatar_uri || '',
      };
    }
    return { ok: false };
  },

  async publish(page, human, c, log, opts = {}) {
    log('打开上传页');
    await page.goto(this.publishUrl, { timeout: 60000 });
    await sleep(rand(1200, 2400));

    if (await exists(page, `location.href.includes('/passport')`)) throw new Error('登录态失效');

    const isVideo = c.type !== 'image';
    const files = isVideo ? [c.video] : c.images;

    // 抖音标签叫「发布图文」，点错会一直停在视频上传页
    if (!isVideo) {
      let hasImg = false;
      await clickTabByText(page, human, '发布图文');
      for (let i = 0; i < 8; i++) {
        hasImg = await page.eval(`(() => {
          const ins = [...document.querySelectorAll('input[type=file]')];
          return ins.some((i) => /image|jpe?g|png|webp/i.test(i.accept || '') && i.multiple);
        })()`).catch(() => false);
        if (hasImg) break;
        await sleep(700);
        if (i === 2) await clickTabByText(page, human, '发布图文');
      }
      if (!hasImg) throw new Error('抖音「发布图文」没切成功（没出现多选图片上传框）');
      log('已切到「发布图文」');
    }

    const dyUpSel = await pickUploadInput(page, isVideo ? 'video' : 'image');
    if (isVideo) {
      await uploadFile(page, {
        files,
        inputSelector: dyUpSel,
        trigger: async () => {
          await firstHit(page, human, [
            { type: 'text', value: '上传视频' },
            { type: 'text', value: '点击上传', exact: false },
            { type: 'js', value: `document.querySelector('input[type=file]')?.click(), true` },
          ], log, '上传入口');
        },
      });
    } else {
      const inj = await injectFiles(page, dyUpSel, c.images);
      if (inj !== 'OK') throw new Error('抖音图片注入失败：' + inj);
    }
    log('文件已交给页面，等待转码');

    const arrived = await waitAny(page, [
      `location.href.includes('/content/publish')`,
      `location.href.includes('/content/post')`,
      `location.href.includes('publish-media')`,
    ], 90000);
    if (!arrived) {
      const u = await page.url().catch(() => '?');
      throw new Error('未进入发布编辑页（当前地址：' + u + '）');
    }
    await sleep(rand(1500, 3000));
    log('已进入发布页：' + (await page.url().catch(() => '')));

    // 关掉挡路的气泡 / 引导
    for (const t of ['我知道了', '知道了']) {
      const dismissed = await human.clickText(t, { exact: true }).catch(() => false);
      if (dismissed) { log('关掉提示：' + t); await sleep(rand(500, 900)); }
    }

    // 等视频处理完（发布按钮可用 / 出现"作品描述"）
    await waitAny(page, [
      `document.body.innerText.includes('作品描述')`,
      `document.body.innerText.includes('作品简介')`,
      `document.querySelector('div[contenteditable="true"]')`,
    ], 120000);
    log('编辑页已就绪');

    // 标题（抖音 30 字，很多账号没有标题框，命中即填）
    if (c.title) {
      for (const sel of ['input[placeholder*="标题"]', 'input[placeholder*="作品标题"]', '.title-input input']) {
        try {
          await human.typeInto({ selector: sel }, c.title.slice(0, 30), { clear: true });
          log('标题已填');
          break;
        } catch {}
      }
    }

    // 正文：只填正文，话题不混在里面（混着塞会触发联想下拉，把后面的操作全挡住）
    const descText = (c.desc || '').trim();

    // 「视频预览功能」这类气泡会在转码完成后才弹，先关掉，否则会挡住输入区
    for (const t of ['我知道了', '知道了']) {
      const ok = await human.clickText(t, { exact: true }).catch(() => false);
      if (ok) await sleep(rand(400, 700));
    }

    // 定位作品描述框：优先 data-placeholder/class 带「简介/描述/desc」，否则取可见面积最大的可编辑区
    const bodyRaw = await page.eval(`(() => {
      const cands = [...document.querySelectorAll('[contenteditable="true"], textarea')];
      const vis = cands.filter((e) => {
        const r = e.getBoundingClientRect();
        return r.width > 200 && r.height > 40 && r.bottom > 0 && r.top < innerHeight;
      });
      const score = (e) => {
        const meta = (e.getAttribute('data-placeholder') || '') + ' ' + (e.className || '') + ' '
          + (e.parentElement ? e.parentElement.className : '');
        let v = /简介|描述|desc/i.test(meta) ? 100 : 0;
        v += Math.min(60, Math.round(e.getBoundingClientRect().height / 6));
        return v;
      };
      vis.sort((a, b) => score(b) - score(a));
      const el = vis[0];
      if (!el) return '';
      el.id = '__dy_body';
      const r = el.getBoundingClientRect();
      return JSON.stringify({ x: Math.round(r.x + r.width / 2), y: Math.round(r.y + Math.min(28, r.height / 2)) });
    })()`).catch(() => '');

    let bodyXY = null;
    try { bodyXY = bodyRaw ? JSON.parse(bodyRaw) : null; } catch { bodyXY = null; }

    let descFilled = false;
    const looksFilled = async () => {
      const v = await page.eval(`(() => {
        const el = document.getElementById('__dy_body');
        const t = el ? (el.innerText || el.value || '') : '';
        return t.indexOf(${JSON.stringify((descText || '').slice(0, 8))}) >= 0 ? '1' : '';
      })()`).catch(() => '');
      return v === '1';
    };

    if (bodyXY && bodyXY.x) {
      await human.click(bodyXY.x, bodyXY.y).catch(() => {});
      await sleep(rand(300, 500));
      await page.send('Input.insertText', { text: descText }).catch(() => {});
      await sleep(rand(400, 700));
      descFilled = await looksFilled();
      if (descFilled) log('正文已填（点击聚焦 + 输入，已核对）');
      else {
        const retry = await page.eval(`(() => {
          const el = document.getElementById('__dy_body');
          if (!el) return '';
          el.focus();
          document.execCommand('selectAll', false, null);
          document.execCommand('insertText', false, ${JSON.stringify(descText)});
          const t = el.innerText || el.value || '';
          return t.indexOf(${JSON.stringify((descText || '').slice(0, 8))}) >= 0 ? '1' : '';
        })()`).catch(() => '');
        descFilled = retry === '1';
        log(descFilled ? '正文已填（execCommand 兜底）' : '正文没写进去（输入区可能被弹窗挡住）');
      }
    } else {
      log('没找到作品描述框');
    }
    await sleep(rand(700, 1200));

    // 话题：一个一个来 —— 打 #，打话题名，等联想出来，回车吃掉，它就变成话题块了
    const tags = (c.tags || []).map((t) => String(t).replace(/^#/, '').trim()).filter(Boolean);
    if (tags.length) {
      log(`逐个输入 ${tags.length} 个话题`);
      const tTags = Date.now();
      const evalFast = (expr, ms = 5000) => Promise.race([
        page.eval(expr).catch(() => ''),
        sleep(ms).then(() => ''),
      ]);
      const chipCount = async () => {
        const v = await evalFast(`(() => {
          const el = document.getElementById('__dy_body');
          return el ? String(el.querySelectorAll('[data-mention]').length) : '0';
        })()`, 4000);
        return Number(v) || 0;
      };

      for (const tag of tags) {
        if (Date.now() - tTags > 120000) { log('  话题处理超过 2 分钟，跳过剩余'); break; }
        let done = false;
        for (let attempt = 0; attempt < 2 && !done; attempt++) {
          const before = await chipCount();
          if (bodyXY && bodyXY.x) { await human.click(bodyXY.x, bodyXY.y).catch(() => {}); await sleep(rand(200, 320)); }
          // 逐字符输入：# 先单独打，再一个字一个字打，才会触发候选
          await page.send('Input.insertText', { text: ' #' }).catch(() => {});
          await sleep(rand(250, 380));
          for (const ch of tag) {
            await page.send('Input.insertText', { text: ch }).catch(() => {});
            await sleep(rand(90, 150));
          }
          // 等候选出现（最多 ~1.6s）
          let sug = false;
          for (let i = 0; i < 8; i++) {
            sug = (await evalFast(
              `!!document.querySelector('[class*="suggest"],[class*="Suggest"],[class*="topic"],[role="listbox"],[class*="dropdown"]')`,
              1500)) === true;
            if (sug) break;
            await sleep(200);
          }
          await page.send('Input.dispatchKeyEvent', {
            type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
          }).catch(() => {});
          await page.send('Input.dispatchKeyEvent', {
            type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
          }).catch(() => {});
          await sleep(rand(350, 550));
          const after = await chipCount();
          if (after > before) { done = true; log(`  话题「${tag}」已变成话题块`); break; }
          // 没成：把刚输入的删掉再来一次
          for (let i = 0; i < tag.length + 2; i++) {
            await page.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 }).catch(() => {});
            await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 }).catch(() => {});
          }
          await sleep(250);
        }
        if (!done) {
          // 候选没出来（页面慢/风控）不该把整条内容废掉：记警告，继续发布，提示手动补
          log('  话题「' + tag + '」没变成话题块，已跳过（发布后请手动补这个话题）');
        }
      }

      // 收尾：关掉还赖着的联想框，否则它会挡住发布按钮
      await page.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 }).catch(() => {});
      await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 }).catch(() => {});
      await sleep(400);
      // 点空白处收焦点
      await human.click(420, 200).catch(() => {});
      await sleep(500);
    }
    log('正文与话题处理完成');

    // 再清一次挡路的气泡（有些提示是填完才弹的）
    for (const t of ['我知道了', '知道了']) {
      const ok = await human.clickText(t, { exact: true }).catch(() => false);
      if (ok) { log('关掉提示：' + t); await sleep(rand(400, 700)); }
    }

    // 定时发布
    if (c.scheduledAt) {
      const ok = await firstHit(page, human, [
        { type: 'text', value: '定时发布' },
        { type: 'text', value: '定时发布', exact: false },
      ], log, '定时发布');
      if (ok) {
        await sleep(800);
        const dt = formatLocal(c.scheduledAt);
        await human.typeInto('input[placeholder*="日期"], input[type="datetime-local"], input[placeholder*="时间"]', dt, { clear: true }).catch(() => {});
        log('已尝试设置定时 ' + dt);
      }
    }

    await thinkPause(900, 1600);

    if (opts && opts.stopBeforePublish) {
      log('预检模式：内容已填好，停在发布按钮前');
      return { ok: true, stopped: true };
    }

    // 发布
    const btn = await firstHit(page, human, [
      { type: 'selector', value: 'button:has-text("发布")' },
      { type: 'text', value: '发布' },
      { type: 'js', value: `(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.innerText.trim()==='发布');if(b){b.scrollIntoView();b.click();return true}return false})()` },
    ], log, '发布按钮');
    if (!btn) throw new Error('未找到发布按钮');

    // 结果判定（同样不能用常驻菜单文字，会误判）
    const res = await waitAny(page, [
      `location.href.includes('/content/manage')`,
      `location.href.includes('/content/post/success')`,
      `document.body.innerText.includes('发布成功')`,
      `document.body.innerText.includes('作品发布成功')`,
    ], 60000);
    if (!res) {
      const err = await tryEval(page, `((document.body.innerText||'')+'').replace(/[\\r\\n]+/g,' ').slice(0,200)`);
      throw new Error('没确认到发布成功：' + String(err).slice(0, 130));
    }
    log('平台已确认发布');
    return { ok: true };
  },
};

/* ---------------- 小红书 ---------------- */

const xiaohongshu = {
  code: 'xiaohongshu',
  name: '小红书',
  loginUrl: 'https://creator.xiaohongshu.com/login',
  homeUrl: 'https://creator.xiaohongshu.com/creator/home',
  publishUrl: 'https://creator.xiaohongshu.com/publish/publish?source=official',
  requiredCookies: ['web_session'],

  /** 只读检测：绝不导航、绝不刷新 */
  async checkLogin(page) {
    const cur = await page.url().catch(() => '');
    if (!/creator\.xiaohongshu\.com/.test(cur)) return { ok: false };
    const raw = await tryEval(page, `fetch('/api/galaxy/user/info',{credentials:'include'}).then(r=>r.text())`);
    if (!raw) return { ok: false };
    let j; try { j = JSON.parse(raw); } catch { return { ok: false }; }
    if (j && j.data && j.data.userId) {
      const d = j.data;
      return {
        ok: true,
        uid: String(d.userId || ''),
        nickname: d.userName || d.user_name || d.nickname || '',
        avatar: d.userAvatar || d.image || '',
      };
    }
    return { ok: false };
  },

  async publish(page, human, c, log, opts = {}) {
    log('打开发布页');
    const isVideo = c.type !== 'image';
    // 蚁小二逆向：图文用 target=image 直接进上传页，不靠点标签
    const entry = this.publishUrl + (this.publishUrl.includes('?') ? '&' : '?')
      + (isVideo ? 'target=video' : 'target=image');
    await page.goto(entry, { timeout: 60000 });
    await sleep(rand(1500, 2800));
    if (await exists(page, `location.href.includes('/login')`)) throw new Error('登录态失效');
    await firstHit(page, human, [
      { type: 'text', value: isVideo ? '上传视频' : '上传图文' },
      { type: 'text', value: isVideo ? '视频' : '图文', exact: false },
    ], log, '发布类型切换');
    await sleep(rand(600, 1200));

    if (!isVideo) {
      // 标签常是 div，按文字点按钮经常点不中：改成按坐标点，并用「图片上传框出现」验证
      let tried = await clickTabByText(page, human, '上传图文');
      let switched = false;
      for (let i = 0; i < 8; i++) {
        switched = await page.eval(`(() => {
          const ins = [...document.querySelectorAll('input[type=file]')];
          return ins.some((i) => /image|jpe?g|png|webp|bmp/i.test(i.accept || ''));
        })()`).catch(() => false);
        if (switched) break;
        await sleep(700);
        if (i === 2) await clickTabByText(page, human, '上传图文');
      }
      log(switched ? '已切到「上传图文」' : '「上传图文」没切成功（仍是上传视频）');
    }

    const xhsUpSel = await pickUploadInput(page, isVideo ? 'video' : 'image');
    let upInfo = null;
    if (isVideo) {
      upInfo = await uploadFile(page, {
        files: [c.video],
        inputSelector: xhsUpSel,
        trigger: async () => {
          await firstHit(page, human, [
            { type: 'text', value: '上传视频' },
            { type: 'text', value: '点击上传', exact: false },
            { type: 'js', value: `document.querySelector('input[type=file]')?.click(), true` },
          ], log, '上传入口');
        },
      });
    } else {
      await clickTabByText(page, human, '上传图片').catch(() => {});
      await sleep(600);
      const inj = await injectFiles(page, xhsUpSel, c.images);
      if (inj !== 'OK') throw new Error('小红书图片注入失败：' + inj);
      upInfo = { via: 'file+change' };
    }
    log('文件已提交（' + (upInfo && upInfo.via) + '），等待处理');

    // 照搬蚁小二：上传后要确认编辑页真的出来了，没出来就再投一次
    const editorReady = async (secs) => {
      const t0 = Date.now();
      while (Date.now() - t0 < secs * 1000) {
        const ok = await page.eval(`!!document.querySelector('input[placeholder="填写标题会有更多赞哦"]')
          || !!document.querySelector('input[placeholder="填写标题（0～30个字）"]')
          || !!document.querySelector('div.tiptap.ProseMirror')`).catch(() => false);
        if (ok) return true;
        await sleep(1000);
      }
      return false;
    };
    let ready = await editorReady(60);
    if (!ready) {
      log('  编辑页没出来，重新投一次图片');
      try {
        const sel2 = await pickUploadInput(page, 'image');
        await uploadFile(page, { files: c.images, inputSelector: sel2, trigger: async () => {
          await page.eval(`document.querySelector(${JSON.stringify(sel2)})?.click(), true`).catch(() => {});
        } });
      } catch (e) { log('  重投失败：' + e.message); }
      ready = await editorReady(60);
    }
    if (!ready) throw new Error('小红书图文上传后编辑页没出来（60 秒 x2），已停止');

    // 等图片/视频就绪：出现预览缩略图
    await sleep(rand(2000, 4000));

    // 编辑区真正就绪再填：光靠正文里出现「标题」两个字会误判（菜单里也有）
    let xhsReady = false;
    for (let i = 0; i < 90; i++) {
      xhsReady = await page.eval(
        `!!document.querySelector('input[placeholder*="标题"]')`
      ).catch(() => false);
      if (xhsReady) break;
      if (i && i % 15 === 0) log(`  等编辑区加载…${i}s`);
      await sleep(1000);
    }
    if (!xhsReady) {
      log('  标题框 90 秒内没出现，尝试按可见输入区兜底填写');
      const fb = await page.eval(`(() => {
        const eds = [...document.querySelectorAll('[contenteditable="true"]')]
          .filter((e) => e.getBoundingClientRect().height > 40);
        eds.sort((a, b) => b.getBoundingClientRect().height - a.getBoundingClientRect().height);
        if (eds[0]) { eds[0].id = '__xhs_body'; return '1'; }
        return '';
      })()`).catch(() => '');
      if (fb === '1' && c.desc) {
        await human.typeInto('#__xhs_body', String(c.desc).trim(), { clear: true }).catch(() => {});
        log('  正文已填（兜底）');
      }
    } else {
      log('  编辑区已就绪');
    }

    // 小红书发布器真实结构（实测）：标题 input「填写标题会有更多赞哦」、正文 div.tiptap.ProseMirror
    const pickFirst = async (list) => {
      for (const sel of list) {
        const ok = await page.eval(`!!document.querySelector(${JSON.stringify(sel)})`).catch(() => false);
        if (ok) return sel;
      }
      return '';
    };

    if (c.title) {
      const tSel = await pickFirst([
        'input[placeholder="填写标题会有更多赞哦"]',
        'input[placeholder="填写标题（0～30个字）"]',
      ]);
      if (!tSel) throw new Error('小红书标题框没找到（占位符对不上，页面可能改版）');
      const want = c.title.slice(0, 20);
      const okTitle = await setInputValue(page, human, tSel, want, log);
      if (!okTitle) {
        const got = await page.eval(`document.querySelector(${JSON.stringify(tSel)}).value`).catch(() => '');
        throw new Error('小红书标题没写进去（读回：' + String(got).slice(0, 20) + '）');
      }
      log('标题已填并校验');
    }

    const descBody = (c.desc || '').trim();
    const dSel = await pickFirst(['div.tiptap.ProseMirror', '.ProseMirror[contenteditable="true"]',
                                  '.ql-editor', 'textarea[placeholder="有什么新鲜事想分享给大家？"]']);
    if (!dSel) throw new Error('小红书正文框没找到（tiptap/ql-editor/textarea 都没有）');

    if (descBody) {
      await human.typeInto({ selector: dSel }, descBody, { clear: true });
      const gotD = await page.eval(`(() => {
        const el = document.querySelector(${JSON.stringify(dSel)});
        return el ? (el.innerText || el.value || '') : '';
      })()`).catch(() => '');
      const _n = (x) => String(x || '').replace(/\s+/g, '');
      if (_n(gotD).indexOf(_n(descBody).slice(0, 6)) < 0) {
        throw new Error('小红书正文没写进去（读回长度 ' + String(gotD || '').length + '）');
      }
      log('正文已填并校验（' + descBody.length + ' 字）');
    }
    await sleep(rand(600, 1000));

    const tags = (c.tags || []).map((t) => String(t).replace(/^#/, '').trim()).filter(Boolean);
    if (tags.length) {
      log(`逐个输入 ${tags.length} 个话题`);
      for (const tag of tags) {
        await page.send('Input.insertText', { text: ' #' }).catch(() => {});
        await sleep(rand(400, 650));
        await page.send('Input.insertText', { text: tag }).catch(() => {});
        await sleep(rand(900, 1400));
        await page.send('Input.dispatchKeyEvent', {
          type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
        }).catch(() => {});
        await page.send('Input.dispatchKeyEvent', {
          type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
        }).catch(() => {});
        await sleep(rand(400, 700));
        const okTag = await page.eval(`(() => {
          const el = document.querySelector(${JSON.stringify(dSel)});
          const t = el ? (el.innerText || el.value || '') : '';
          return t.replace(/\s+/g, '').indexOf(${JSON.stringify('#' + tag)}) >= 0 ? '1' : '';
        })()`).catch(() => '');
        if (okTag !== '1') throw new Error('小红书话题「' + tag + '」没进正文');
        log(`  话题「${tag}」已进正文`);
      }
      await page.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 }).catch(() => {});
      await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 }).catch(() => {});
      await sleep(300);
    }

    await thinkPause(1000, 1800);

    // 等视频转码完成：底部「发布」按钮出现才算就绪（3MB 视频通常几十秒）
    log('等视频处理完成');
    const tWait = Date.now();
    let locRaw = '';
    let lastTick = 0;
    while (Date.now() - tWait < 300000) {
      locRaw = await page.eval(`(() => {
        const all = [...document.querySelectorAll('*')];
        const vis = (el) => {
          const r = el.getBoundingClientRect();
          const cs = getComputedStyle(el);
          return r.width > 30 && r.height > 20 && cs.visibility !== 'hidden' && cs.display !== 'none';
        };
        let cands = all.filter((b) => ((((b.innerText || '') + '').trim()) === '发布') && vis(b));
        if (!cands.length) {
          cands = all.filter((b) => {
            if (!vis(b)) return false;
            const bg = getComputedStyle(b).backgroundColor || '';
            return /rgb\\(255,\\s*36,\\s*66\\)/.test(bg);
          });
        }
        if (!cands.length) return '';
        cands.sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top);
        const el = cands[0];
        el.scrollIntoView({ block: 'center' });
        const r = el.getBoundingClientRect();
        return JSON.stringify({ x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), t: (((el.innerText || '') + '').trim()).slice(0, 10) });
      })()`).catch(() => '');
      if (locRaw) break;
      const sec = Math.round((Date.now() - tWait) / 1000);
      if (sec - lastTick >= 15) { lastTick = sec; log(`  处理中 ${sec}s`); }
      await sleep(2000);
    }

    if (!locRaw) {
      const btns = await page.eval(`JSON.stringify([...document.querySelectorAll('button')].map((b) => ((b.innerText || '') + '').trim()).filter(Boolean).slice(0, 20))`).catch(() => '[]');
      throw new Error('视频处理完了也没出现「发布」按钮，页面按钮：' + String(btns).slice(0, 180));
    }
    const loc = JSON.parse(locRaw);

    if (opts && opts.stopBeforePublish) {
      log('预检模式：发布按钮已就绪，停在这里不点');
      return { ok: true, stopped: true };
    }

    log('点击发布按钮');
    await human.click(loc.x, loc.y);
    await sleep(2500);

    // 可能有二次确认弹窗
    await firstHit(page, human, [
      { type: 'text', value: '确认发布' },
      { type: 'text', value: '确定发布' },
    ], log, '二次确认').catch(() => {});
    await sleep(1500);

    // 严格判定：必须真的出现成功页/成功提示。之前用「含笔记管理」判定，
    // 那是左侧菜单常驻文字，一点就"成功"，实际上内容只进了草稿箱。
    const res = await waitAny(page, [
      `location.href.includes('/publish/success')`,
      `document.body.innerText.includes('发布成功')`,
      `document.body.innerText.includes('笔记发布成功')`,
      `document.body.innerText.includes('发布中')`,
    ], 45000);
    if (!res) {
      const u = await page.url().catch(() => '');
      const t = await page.eval(`((document.body.innerText || '') + '').replace(/[\\r\\n]+/g, ' ').slice(0, 160)`).catch(() => '');
      throw new Error('没确认到发布成功（地址 ' + u + '）页面提示：' + String(t).slice(0, 120));
    }
    log('平台已确认发布');
    return { ok: true };
  },
};

/* ---------------- 视频号 ---------------- */

const channels = {
  code: 'channels',
  name: '视频号',
  loginUrl: 'https://channels.weixin.qq.com/login.html',
  homeUrl: 'https://channels.weixin.qq.com/platform',
  publishUrl: 'https://channels.weixin.qq.com/platform/post/create',
  requiredCookies: ['sessionid'],

  /** 视频号登录页有「微信快捷登录」：本机微信已登录时点头像即可授权，不用扫码 */
  async assistLogin(page, human, log) {
    for (const t of ['微信快捷登录', '快捷登录', '一键登录']) {
      const ok = await human.clickText(t, { exact: false }).catch(() => false);
      if (ok) { log(`已点击「${t}」`); return true; }
    }
    // 兜底：按 class 找快捷登录区域
    const hit = await page.eval(`(() => {
      const el = [...document.querySelectorAll('[class*="quick"],[class*="fast-login"],[class*="fastlogin"],[class*="login-btn"]')]
        .find(e => { const r = e.getBoundingClientRect(); return r.width > 10 && r.height > 10; });
      if (!el) return '';
      const r = el.getBoundingClientRect();
      return JSON.stringify({ x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), t: (el.innerText || '').trim().slice(0, 20) });
    })()`).catch(() => '');
    if (hit) {
      try {
        const o = JSON.parse(hit);
        await human.click(o.x, o.y);
        log(`已点击快捷区域「${o.t}」`);
        return true;
      } catch {}
    }
    // 都没找到：把当前页面能点的文本打出来，方便定位
    const dump = await page.eval(`JSON.stringify([...document.querySelectorAll('button,div,a')]
      .map(e => (e.innerText || '').trim())
      .filter(t => t && t.length < 16).slice(0, 10))`).catch(() => '[]');
    log('页面暂无可点的快捷入口：' + dump);
    return false;
  },

  /** 只读检测：绝不导航、绝不刷新，看当前页面判断是否已进后台 */
  async checkLogin(page) {
    const u = await page.url().catch(() => '');
    if (!/^https:\/\/channels\.weixin\.qq\.com\/platform/.test(u)) return { ok: false };

    const ready = await page.eval(`(() => {
      const t = document.body.innerText || '';
      return t.includes('发表视频') || t.includes('数据中心') || t.includes('最近视频') || t.includes('昨日数据');
    })()`).catch(() => false);
    if (!ready) return { ok: false };

    const info = await page.eval(`(() => {
      let nick = '';
      const cands = [...document.querySelectorAll('[class*="nickname"],[class*="nick-name"],[class*="user-name"],[class*="username"],[class*="account-name"]')];
      for (const el of cands) {
        const t = (el.innerText || '').trim();
        if (t && t.length < 24) { nick = t; break; }
      }
      if (!nick) {
        const m = (document.body.innerText || '').match(/用户\\d{6,}/);
        if (m) nick = m[0];
      }
      let uniq = '';
      const um = (document.body.innerText || '').match(/视频号ID[:：]\\s*([A-Za-z0-9_-]{4,})/);
      if (um) uniq = um[1];
      return JSON.stringify({ nick, uniq });
    })()`).catch(() => '{}');
    let j = {};
    try { j = JSON.parse(info); } catch {}
    return {
      ok: true,
      uid: j.uniq || j.nick || 'sph',
      nickname: j.nick || j.uniq || '视频号',
      avatar: '',
    };
  },

  /** 视频号图文（发表图片）：蚁小二入口 /platform/post/finderNewLifeCreate，
   *  图片框 accept="image/*"，标题 input[placeholder^="填写标题"]，描述 .input-editor（shadow DOM） */
  async publishImageText(page, human, c, log, opts = {}) {
    log('打开图文发表页');
    await page.goto('https://channels.weixin.qq.com/platform/post/finderNewLifeCreate', { timeout: 60000 });
    await sleep(rand(2000, 3200));
    if (await exists(page, `location.href.includes('login')`)) throw new Error('登录态失效');

    let hasInput = false;
    for (let i = 0; i < 25; i++) {
      hasInput = await page.eval(`(() => {
        const all = [];
        const walk = (root) => {
          try { root.querySelectorAll('*').forEach((el) => all.push(el)); } catch (e) {}
          try { root.querySelectorAll('*').forEach((el) => { if (el.shadowRoot) walk(el.shadowRoot); }); } catch (e) {}
        };
        walk(document);
        return all.some((e) => e.tagName === 'INPUT' && e.type === 'file' && /image/i.test(e.accept || ''));
      })()`).catch(() => false);
      if (hasInput) break;
      await sleep(800);
    }
    if (!hasInput) throw new Error('视频号图文页没出现图片上传框（accept=image/*）');

    const inj = await injectFilesDeep(page, 'image', c.images || []);
    if (inj !== 'OK') throw new Error('视频号图片注入失败：' + inj);
    log(`已投 ${(c.images || []).length} 张图`);

    await waitAny(page, [
      `(() => { const t = ${SHADOW_TEXT}; return t.includes('添加描述') || t.includes('填写标题'); })()`,
    ], 40000);
    await sleep(rand(1500, 2500));

    if (c.title) {
      // 标题框也在 shadow DOM 里：先穿透找到并打 id，再用定位器点进去输入
      const found = await page.eval(`(() => {
        const all = [];
        const walk = (root) => {
          try { root.querySelectorAll('*').forEach((el) => all.push(el)); } catch (e) {}
          try { root.querySelectorAll('*').forEach((el) => { if (el.shadowRoot) walk(el.shadowRoot); }); } catch (e) {}
        };
        walk(document);
        const el = all.find((e) => e.tagName === 'INPUT' && /填写标题/.test(e.getAttribute('placeholder') || ''));
        if (!el) return '';
        el.id = '__ch_title';
        return el.getAttribute('placeholder') || 'title';
      })()`).catch(() => '');
      if (!found) throw new Error('视频号图文标题框没找到（shadow 内也没有）');
      const want = String(c.title).slice(0, 22);
      await human.typeInto({ selector: '#__ch_title' }, want, { clear: true });
      const got = await page.eval(`(() => {
        const all = [];
        const walk = (root) => {
          try { root.querySelectorAll('*').forEach((el) => all.push(el)); } catch (e) {}
          try { root.querySelectorAll('*').forEach((el) => { if (el.shadowRoot) walk(el.shadowRoot); }); } catch (e) {}
        };
        walk(document);
        const el = all.find((e) => e.id === '__ch_title');
        return el ? el.value : '';
      })()`).catch(() => '');
      if (String(got || '').trim() !== want.trim()) throw new Error('视频号标题没写进去（读回：' + String(got).slice(0, 16) + '）');
      log('标题已填并校验');
    }

    const CH_DEEP = `(() => {
      const all = [];
      const walk = (root) => {
        try { root.querySelectorAll('*').forEach((el) => all.push(el)); } catch (e) {}
        try { root.querySelectorAll('*').forEach((el) => { if (el.shadowRoot) walk(el.shadowRoot); }); } catch (e) {}
      };
      walk(document);
      const eds = all.filter((e) => (e.className || '').toString().indexOf('input-editor') >= 0);
      const cands = all.filter((e) => {
        const cc = (e.className || '').toString();
        return /suggest|dropdown|topic|mention/i.test(cc) && e.getBoundingClientRect().height > 0;
      });
      const topics = all.filter((e) => (e.className || '').toString().indexOf('topic') >= 0);
      return JSON.stringify({ text: eds[0] ? (eds[0].innerText || '') : '', cands: cands.length, topics: topics.length });
    })()`;

    const ed = await human.locate({ selector: '.input-editor' }).catch(() => ({ found: false }));
    if (!ed.found) throw new Error('视频号描述框没找到');
    await human.click(ed.x, ed.y);
    await sleep(rand(300, 500));

    const descBody = String(c.desc || '').trim();
    if (descBody) {
      await human.typeInto({ selector: '.input-editor' }, descBody, { clear: true }).catch(() => {});
      const st = await page.eval(CH_DEEP).catch(() => '');
      let txt = '';
      try { txt = JSON.parse(st).text || ''; } catch (e) {}
      if (txt.replace(/\s+/g, '').indexOf(descBody.slice(0, 6).replace(/\s+/g, '')) < 0) {
        throw new Error('视频号描述没写进去（读回长度 ' + txt.length + '）');
      }
      log('描述已填并校验（' + descBody.length + ' 字）');
    }

    const tags = (c.tags || []).map((t) => String(t).replace(/^#/, '').trim()).filter(Boolean);
    for (const tag of tags) {
      let before = 0;
      try { before = JSON.parse(await page.eval(CH_DEEP)).topics || 0; } catch (e) {}
      const ed2 = await human.locate({ selector: '.input-editor' }).catch(() => ({ found: false }));
      if (ed2.found) { await human.click(ed2.x, ed2.y); await sleep(rand(200, 320)); }
      await page.send('Input.insertText', { text: ' ' }).catch(() => {});
      await page.send('Input.insertText', { text: '#' }).catch(() => {});
      await sleep(rand(250, 380));
      for (const ch of tag) {
        await page.send('Input.insertText', { text: ch }).catch(() => {});
        await sleep(rand(90, 150));
      }
      await sleep(rand(700, 1000));
      let sug = false;
      for (let i = 0; i < 8; i++) {
        const st = await page.eval(CH_DEEP).catch(() => '');
        try { sug = JSON.parse(st).cands > 0; } catch (e) { sug = false; }
        if (sug) break;
        await sleep(200);
      }
      if (!sug) {
        for (let i = 0; i < tag.length + 2; i++) {
          await page.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 }).catch(() => {});
          await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 }).catch(() => {});
        }
        log(`  话题「${tag}」没有候选，已撤回`);
        continue;
      }
      await page.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 }).catch(() => {});
      await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 }).catch(() => {});
      await sleep(rand(350, 550));
      let after = 0;
      try { after = JSON.parse(await page.eval(CH_DEEP)).topics || 0; } catch (e) {}
      log(after > before ? `  话题「${tag}」已进描述` : `  话题「${tag}」没变成话题块`);
    }

    for (const t of ['我知道了', '知道了']) {
      if (await human.clickText(t, { exact: true }).catch(() => false)) await sleep(300);
    }

    if (opts && opts.stopBeforePublish) {
      log('预检模式：图文内容已填好，停在发表按钮前');
      return { ok: true, stopped: true };
    }

    const pub = await human.clickText('发表', { exact: true }).catch(() => false);
    if (!pub) throw new Error('没找到「发表」按钮');
    log('已点击发表');
    await sleep(rand(2500, 4000));
    return { ok: true, published: true };
  },

  async publish(page, human, c, log, opts = {}) {
    if (c.type === 'image') return this.publishImageText(page, human, c, log, opts);
    log('打开发表页');
    await page.goto(this.publishUrl, { timeout: 60000 });
    await sleep(rand(1800, 3000));
    if (await exists(page, `location.href.includes('login')`)) throw new Error('登录态失效');

    // 等上传区真的渲染出来（这页加载慢，急着找元素只会找不到）
    await waitAny(page, [
      `(() => { const t = ${SHADOW_TEXT}; return t.includes('视频描述') || t.includes('添加描述') || t.includes('支持上传'); })()`,
    ], 40000);
    log('发表页已就绪');

    await uploadFile(page, {
      files: [c.video],
      inputSelector: 'input[type=file]',
      trigger: async () => {
        // 界面在 wujie-app 的 shadowRoot 里，直接点里面的 file input（要带用户手势，否则浏览器忽略）
        const clicked = await page.eval(`(() => {
          const hosts = [document.querySelector('wujie-app')].filter(Boolean);
          for (const h of hosts) {
            const root = h.shadowRoot;
            if (!root) continue;
            const inp = root.querySelector('input[type=file]');
            if (inp) { inp.click(); return true; }
          }
          // 再兜底扫一层 shadow
          const all = document.querySelectorAll('*');
          for (const el of all) {
            if (el.shadowRoot) {
              const inp = el.shadowRoot.querySelector('input[type=file]');
              if (inp) { inp.click(); return true; }
            }
          }
          return false;
        })()`, { userGesture: true }).catch(() => false);
        if (clicked) { log('已点击上传区（shadow 内 file input）'); return; }

        await firstHit(page, human, [
          { type: 'text', value: '添加视频' },
          { type: 'text', value: '上传视频', exact: false },
        ], log, '上传入口');
      },
    });
    log('视频已提交，等待上传');

    await waitUploadDone(page, {
      doneExpr: `(() => {
        const t = ${SHADOW_TEXT};
        return t.includes('视频描述') || t.includes('添加描述') || t.includes('发表');
      })()`,
      failExpr: `(() => { const t = ${SHADOW_TEXT}; return t.includes('上传失败') || t.includes('上传出错'); })()`,
      timeout: 900000,
      onTick: (s) => { if (s % 30 === 0) log(`上传中 ${s}s`); },
    });
    await sleep(rand(2000, 3500));

    const descText = buildDesc(c);
    const okDesc = await firstHit(page, human, [
      { type: 'selector', value: '.input-editor' },
      { type: 'selector', value: 'div[contenteditable="true"]' },
      { type: 'selector', value: 'textarea' },
    ], log, '描述框');
    if (okDesc) {
      // 用命中的那个选择器输入，别硬编码（视频号是 .input-editor，不是 contenteditable）
      let filled = false;
      for (const sel of ['.input-editor', 'div[contenteditable="true"]', 'textarea']) {
        try {
          await human.typeInto({ selector: sel }, descText, { clear: true });
          filled = true;
          log('描述已填（' + sel + '）');
          break;
        } catch {}
      }
      if (!filled) log('描述框输入失败');
      await sleep(rand(1000, 1800));

      // 话题：视频号界面在 shadow DOM 里，必须穿透 shadowRoot 检测候选与读回文本
      const CH_DEEP = `(() => {
        const all = [];
        const walk = (root) => {
          try { root.querySelectorAll('*').forEach((el) => all.push(el)); } catch (e) {}
          try { root.querySelectorAll('*').forEach((el) => { if (el.shadowRoot) walk(el.shadowRoot); }); } catch (e) {}
        };
        walk(document);
        const eds = all.filter((e) => (e.className || '').toString().indexOf('input-editor') >= 0);
        const cands = all.filter((e) => {
          const c = (e.className || '').toString();
          return /suggest|dropdown|topic|mention/i.test(c) && e.getBoundingClientRect().height > 0;
        });
        window.__chEd = eds[0] || null;
        const topics = all.filter((e) => (e.className || '').toString().indexOf('topic') >= 0);
        return JSON.stringify({
          text: eds[0] ? (eds[0].innerText || '') : '',
          cands: cands.length,
          topics: topics.length,
        });
      })()`;

      const chTags = (c.tags || []).map((t) => String(t).replace(/^#/, '').trim()).filter(Boolean);
      for (const tag of chTags) {
        const ed = await human.locate({ selector: '.input-editor' }).catch(() => ({ found: false }));
        let beforeTopics = 0;
        try { beforeTopics = JSON.parse(await page.eval(CH_DEEP)).topics || 0; } catch (e) {}
        if (ed.found) { await human.click(ed.x, ed.y); await sleep(rand(200, 350)); }
        // 逐字符输入：# 触发话题输入态，平台才会在选中候选时把文本替换成话题块
        await page.send('Input.insertText', { text: ' ' }).catch(() => {});
        await page.send('Input.insertText', { text: '#' }).catch(() => {});
        await sleep(rand(250, 380));
        for (const ch of tag) {
          await page.send('Input.insertText', { text: ch }).catch(() => {});
          await sleep(rand(90, 150));
        }
        await sleep(rand(700, 1000));
        let sug = false;
        for (let i = 0; i < 8; i++) {
          const st = await page.eval(CH_DEEP).catch(() => '');
          try { sug = JSON.parse(st).cands > 0; } catch (e) { sug = false; }
          if (sug) break;
          await sleep(200);
        }
        if (sug) {
          await page.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 }).catch(() => {});
          await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 }).catch(() => {});
          await sleep(rand(300, 500));
          const st = await page.eval(CH_DEEP).catch(() => '');
          let afterTopics = 0;
          try { afterTopics = JSON.parse(st).topics || 0; } catch (e) {}
          if (afterTopics > beforeTopics) log(`  话题「${tag}」已进描述（话题块 ${afterTopics} 个）`);
          else log(`  话题「${tag}」回车后没变成话题块`);
        } else {
          for (let i = 0; i < tag.length + 2; i++) {
            await page.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 }).catch(() => {});
            await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 }).catch(() => {});
          }
          log(`  话题「${tag}」没有候选，已撤回（视频号需手动补）`);
        }
      }

      // 短标题（视频号是单独一栏，限 6~16 字，不填也能发但没有流量加权）
      if (c.title) {
        for (const sel of ['input[placeholder*="短标题"]', 'input[placeholder*="标题"]']) {
          try {
            await human.typeInto({ selector: sel }, c.title.slice(0, 16), { clear: true });
            log('短标题已填：' + c.title.slice(0, 16));
            break;
          } catch {}
        }
      }
    }

    await thinkPause(1200, 2000);

    if (opts && opts.stopBeforePublish) {
      log('预检模式：内容已填好，停在发表按钮前');
      return { ok: true, stopped: true };
    }

    const btn = await firstHit(page, human, [
      { type: 'text', value: '发表' },
      { type: 'js', value: `(()=>{const b=[...document.querySelectorAll('button')].find(x=>/发表|发布/.test(x.innerText.trim()));if(b){b.click();return true}return false})()` },
    ], log, '发表按钮');
    if (!btn) throw new Error('未找到发表按钮');

    // 视频号发布后可能弹二次确认
    await sleep(1500);
    await firstHit(page, human, [{ type: 'text', value: '确认发表' }, { type: 'text', value: '确定' }], log, '二次确认').catch(() => {});

    const res = await waitAny(page, [
      `location.href.includes('/platform/post/list')`,
      `(() => { const t = ${SHADOW_TEXT}; return t.includes('发表成功') || t.includes('已发表') || t.includes('发布成功'); })()`,
    ], 60000);
    if (!res) {
      const txt = await tryEval(page, SHADOW_TEXT);
      throw new Error('发表结果未确认：' + String(txt).replace(/\s+/g, ' ').slice(0, 130));
    }
    return { ok: true };
  },
};

/* ---------------- 公共 ---------------- */

function buildDesc(c) {
  let s = (c.desc || '').trim();
  const tags = (c.tags || []).filter(Boolean);
  if (tags.length) {
    s += (s ? '\n' : '') + tags.map((t) => (t.startsWith('#') ? t : '#' + t)).join(' ');
  }
  return s;
}

function formatLocal(v) {
  const d = new Date(v);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

const { wechatMp } = require('./wechat_mp');

const ADAPTERS = { douyin, xiaohongshu, channels, wechat_mp: wechatMp };

module.exports = { ADAPTERS, buildDesc, firstHit, exists, waitAny, tryEval };
