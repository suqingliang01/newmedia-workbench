'use strict';
/**
 * 拟人化操作层
 * 真实鼠标轨迹（贝塞尔 + 抖动）、分句输入、随机停留、自然滚动。
 * 所有事件通过 CDP Input 域下发，页面收到的是 isTrusted=true 的真实事件。
 */
const { sleep } = require('./cdp');

const rand = (a, b) => a + Math.random() * (b - a);
const randInt = (a, b) => Math.floor(rand(a, b + 1));
const pick = (arr) => arr[randInt(0, arr.length - 1)];

/** 三次贝塞尔曲线采样 */
function bezier(p0, p1, p2, p3, t) {
  const u = 1 - t;
  return {
    x: u * u * u * p0.x + 3 * u * u * t * p1.x + 3 * u * t * t * p2.x + t * t * t * p3.x,
    y: u * u * u * p0.y + 3 * u * u * t * p1.y + 3 * u * t * t * p2.y + t * t * t * p3.y,
  };
}

/** 人一样地停顿：多数短，偶尔长 */
async function thinkPause(base = 600, spread = 900) {
  if (Math.random() < 0.12) return sleep(rand(1800, 4200)); // 偶尔"走神"
  return sleep(rand(base, base + spread));
}

class Human {
  constructor(page) {
    this.page = page;
    this.mouse = { x: randInt(600, 900), y: randInt(300, 500) };
  }

  async moveTo(x, y, { steps = null } = {}) {
    const from = { ...this.mouse };
    const dist = Math.hypot(x - from.x, y - from.y);
    const n = steps || Math.max(8, Math.min(38, Math.round(dist / rand(22, 40))));
    // 控制点偏移，模拟手腕弧线
    const c1 = { x: from.x + (x - from.x) * rand(0.15, 0.4) + rand(-70, 70), y: from.y + (y - from.y) * rand(0.05, 0.3) + rand(-70, 70) };
    const c2 = { x: from.x + (x - from.x) * rand(0.6, 0.85) + rand(-50, 50), y: from.y + (y - from.y) * rand(0.6, 0.9) + rand(-50, 50) };
    for (let i = 1; i <= n; i++) {
      const t = i / n;
      const pt = bezier(from, c1, c2, { x, y }, t);
      // 手抖
      const jx = pt.x + (i === n ? 0 : rand(-1.6, 1.6));
      const jy = pt.y + (i === n ? 0 : rand(-1.6, 1.6));
      await this.page.send('Input.dispatchMouseEvent', {
        type: 'mouseMoved', x: Math.round(jx), y: Math.round(jy), buttons: 0,
      }).catch(() => {});
      await sleep(rand(6, 22));
    }
    this.mouse = { x, y };
  }

  async click(x, y, { button = 'left', clickCount = 1 } = {}) {
    await this.moveTo(x, y);
    await sleep(rand(60, 180));
    await this.page.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button, clickCount, buttons: 1 });
    await sleep(rand(45, 130));
    await this.page.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button, clickCount, buttons: 0 });
    await sleep(rand(80, 260));
  }

  /** 找到元素中心坐标（滚动到可见），返回 {x,y,found}
   *  会穿透 shadow DOM —— 视频号用无界微前端，整个界面在 wujie-app 的 shadowRoot 里 */
  async locate(selectorSpec) {
    const js = `
      (() => {
        const spec = ${JSON.stringify(selectorSpec)};
        const roots = [];
        const collect = (root, d) => {
          if (!root || d > 5) return;
          roots.push(root);
          let els = [];
          try { els = root.querySelectorAll('*'); } catch (e) { return; }
          for (const el of els) { if (el.shadowRoot) collect(el.shadowRoot, d + 1); }
        };
        collect(document, 0);

        const vis = (el) => {
          const r = el.getBoundingClientRect();
          const s = getComputedStyle(el);
          return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0.05;
        };
        const texts = (el) => [(el.innerText || ''), (el.textContent || ''), el.getAttribute('aria-label') || '', el.getAttribute('placeholder') || '', el.getAttribute('title') || ''];

        let cands = [];
        if (spec.selector) {
          for (const r of roots) { try { cands.push(...r.querySelectorAll(spec.selector)); } catch (e) {} }
        } else if (spec.text) {
          const scopeSel = spec.scope || 'button,a,div,span,li,label,p,svg';
          for (const r of roots) {
            let all = [];
            try { all = r.querySelectorAll(scopeSel); } catch (e) { continue; }
            for (const el of all) {
              const exact = spec.exact !== false;
              const hit = texts(el).some((t) => {
                t = (t || '').trim();
                if (!t) return false;
                return exact ? t === spec.text : t.includes(spec.text);
              });
              if (hit) cands.push(el);
            }
          }
        }

        cands = cands.filter((el) => {
          if (!vis(el)) return false;
          if (spec.within) {
            const host = document.querySelector(spec.within);
            if (!host || !host.contains(el)) return false;
          }
          return true;
        });
        cands.sort((a, b) => {
          const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
          return ra.width * ra.height - rb.width * rb.height;
        });
        const el = cands[0];
        if (!el) return { found: false };
        el.scrollIntoView({ block: 'center', behavior: 'instant' });
        const r = el.getBoundingClientRect();
        return { found: true, x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), w: Math.round(r.width), h: Math.round(r.height),
                 tag: el.tagName, cls: (el.className || '').toString().slice(0, 60) };
      })()
    `;
    return this.page.eval(js);
  }

  /** 按可见文本点击 */
  async clickText(text, opts = {}) {
    const loc = await this.locate({ text, exact: opts.exact !== false, ...opts });
    if (!loc.found) return false;
    await this.click(loc.x, loc.y);
    return true;
  }

  async clickSelector(selector, opts = {}) {
    const loc = await this.locate({ selector });
    if (!loc.found) return false;
    await this.click(loc.x, loc.y);
    return true;
  }

  /** 逐段输入：模拟人"想一句写一句" */
  async typeInto(selectorSpec, text, { clear = true, humanize = true } = {}) {
    const loc = await this.locate(typeof selectorSpec === 'string' ? { selector: selectorSpec } : selectorSpec);
    if (!loc.found) throw new Error('输入框未找到: ' + JSON.stringify(selectorSpec).slice(0, 80));
    await this.click(loc.x, loc.y);
    await sleep(rand(250, 600));
    if (clear) {
      // Ctrl+A + Delete，比直接清空更像人
      await this.page.send('Input.dispatchKeyEvent', { type: 'keyDown', modifiers: 2, key: 'a', code: 'KeyA', windowsVirtualKeyCode: 65 });
      await this.page.send('Input.dispatchKeyEvent', { type: 'keyUp', modifiers: 2, key: 'a', code: 'KeyA', windowsVirtualKeyCode: 65 });
      await sleep(rand(60, 140));
      await this.page.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Delete', code: 'Delete', windowsVirtualKeyCode: 46 });
      await this.page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Delete', code: 'Delete', windowsVirtualKeyCode: 46 });
      await sleep(rand(120, 300));
    }
    if (!humanize) {
      await this.page.send('Input.insertText', { text });
      return;
    }
    // 按标点/换行切段
    const chunks = String(text).split(/(?<=[。！？；\n，,])/).filter(Boolean);
    for (const chunk of chunks) {
      await this.page.send('Input.insertText', { text: chunk });
      await sleep(rand(180, 520));
    }
  }

  /** 滚轮滚动，模拟真实惯性 */
  async scroll({ deltaY = null, times = 1 } = {}) {
    for (let i = 0; i < times; i++) {
      const total = deltaY || rand(280, 760);
      let sent = 0;
      while (Math.abs(sent) < Math.abs(total)) {
        const step = Math.sign(total) * Math.min(Math.abs(total) - Math.abs(sent), rand(60, 180));
        await this.page.send('Input.dispatchMouseEvent', {
          type: 'mouseWheel', x: this.mouse.x, y: this.mouse.y, deltaX: 0, deltaY: step,
        });
        sent += step;
        await sleep(rand(18, 55));
      }
      await sleep(rand(300, 900));
    }
  }

  /** 把文件塞进 input[type=file]（不弹对话框） */
  async setFiles(selector, files) {
    const abs = Array.isArray(files) ? files : [files];
    const doc = await this.page.send('DOM.getDocument', { depth: -1, pierce: true });
    const q = await this.page.send('DOM.querySelector', { nodeId: doc.root.nodeId, selector });
    if (!q.nodeId) throw new Error('file input 未找到: ' + selector);
    await this.page.send('DOM.setFileInputFiles', { nodeId: q.nodeId, files: abs });
    await sleep(rand(600, 1200));
  }
}

module.exports = { Human, sleep, rand, randInt, pick, thinkPause };
