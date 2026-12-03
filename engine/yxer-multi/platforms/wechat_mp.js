'use strict';
/**
 * 微信公众号（mp.weixin.qq.com）
 *
 * 公众号和另外三个平台不是一回事：
 * - 它没有 creator 后台的 JSON 接口，只有 cgi-bin 表单接口
 * - 靠 URL 里的 token 认身份，靠页面里的 ticket 过风控
 * - 所以流程是：开编辑页 → 从页面拿 token/ticket → 在页面里 fetch 提交
 *
 * 默认存草稿（不群发）。群发要传 options.publishNow = true。
 */
const { sleep, rand, thinkPause } = require('../core/human');

const HOME = 'https://mp.weixin.qq.com/cgi-bin/home?t=home/index&lang=zh_CN';
// 带着 slave_sid 访问这个地址会自动登录并跳回带 token 的后台首页
const LOGINPAGE = 'https://mp.weixin.qq.com/cgi-bin/loginpage?t=wxm2-login&lang=zh_CN';

/** 按段落切分：换行一段；连着写的“1.…2.…3.…”也按编号断开 */
function paragraphsOf(text) {
  const out = [];
  const src = String(text || '').replace(/\r\n/g, '\n');
  for (const raw of src.split(/\n+/)) {
    const line = raw.trim();
    if (!line) continue;
    const parts = line.split(/(?<=[。！？；:：])\s*(?=\d{1,2}[.、)）])/);
    for (const p of parts) {
      const s = p.trim();
      if (s) out.push(s);
    }
  }
  return out;
}

function textToHtml(text) {
  if (!text) return '';
  if (/<(p|div|section|h[1-6]|img|br)[\s>]/i.test(text)) return text; // 已经是 HTML
  return String(text)
    .replace(/\r\n/g, '\n')
    .split(/\n{2,}/)
    .map((para) => {
      const inner = para.trim().split('\n').map((l) => l.trim()).filter(Boolean).join('<br>');
      return inner ? `<p>${inner}</p>` : '';
    })
    .filter(Boolean)
    .join('\n');
}

/** 找准贴图的图片上传 input（支持 bmp 的那个是正文上传口） */
async function imageInputNodeId(page) {
  let accepts = [];
  try { accepts = JSON.parse(await page.eval(`JSON.stringify([...document.querySelectorAll('input[type=file]')].map(i=>i.accept))`)); } catch {}
  let idx = accepts.findIndex((a) => /bmp/i.test(String(a || '')));
  if (idx < 0) idx = Math.max(0, accepts.length - 1);
  const doc = await page.send('DOM.getDocument', { depth: -1, pierce: true });
  const nodes = await page.send('DOM.querySelectorAll', { nodeId: doc.root.nodeId, selector: 'input[type=file]' });
  if (!nodes.nodeIds || !nodes.nodeIds[idx]) throw new Error('没找到贴图的图片上传口');
  return nodes.nodeIds[idx];
}

/** 在正文末尾插一个话题，做成蓝色话题块（wx_topic_link） */
async function insertTopic(page, tag) {
  const before = await page.eval(`document.querySelectorAll('.wx_topic_link').length`).catch(() => 0);
  // 光标移到正文末尾
  await page.eval(`(() => { const e = document.getElementById('__mp_body'); if (!e) return false; e.focus();
    const r = document.createRange(); r.selectNodeContents(e); r.collapse(false);
    const s = getSelection(); s.removeAllRanges(); s.addRange(r); return true; })()`);
  await sleep(rand(250, 450));
  for (const ch of '#' + tag) {
    await page.send('Input.dispatchKeyEvent', { type: 'keyDown', text: ch, unmodifiedText: ch, key: ch });
    await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key: ch });
    await sleep(rand(220, 340));
  }
  await sleep(rand(1500, 2200));
  // 优先点联想项
  const picked = await page.eval(`(() => {
    const t = ${JSON.stringify(tag)};
    const item = [...document.querySelectorAll('li,[class*="item"],[class*="option"]')]
      .filter((e) => e.getBoundingClientRect().height > 8 && (e.innerText || '').indexOf(t) >= 0)[0];
    if (item) { item.click(); return true; }
    return false;
  })()`).catch(() => false);
  if (!picked) {
    await page.send('Input.dispatchKeyEvent', { type: 'keyDown', windowsVirtualKeyCode: 13, key: 'Enter', code: 'Enter' });
    await page.send('Input.dispatchKeyEvent', { type: 'keyUp', windowsVirtualKeyCode: 13, key: 'Enter', code: 'Enter' });
  }
  await sleep(rand(700, 1100));
  const after = await page.eval(`document.querySelectorAll('.wx_topic_link').length`).catch(() => before);
  return after > before;
}

const wechatMp = {
  code: 'wechat_mp',
  name: '公众号',
  loginUrl: 'https://mp.weixin.qq.com/',
  homeUrl: HOME,
  isArticle: true,
  requiredCookies: ['slave_sid', 'bizuin', 'data_ticket'],

  /**
   * 只读检测：绝不导航、绝不刷新（登录轮询用它，避免把扫码页刷掉）
   * 判定依据是「URL 带 token」且「页面确实是后台」，不能只看 URL——
   * 公众号 cookie 有效时，直接访问首页会先渲染一个"请重新登录"的壳，token 是缺的。
   */
  async checkLogin(page) {
    const u = await page.url().catch(() => '');
    if (!/^https:\/\/mp\.weixin\.qq\.com/.test(u)) return { ok: false };
    const m = u.match(/token=(\d+)/);
    if (!m) return { ok: false };
    const info = await page.eval(`(() => {
      const d = (window.wx && wx.cgiData) || window.cgiData || {};
      const pick = (k) => (d[k] != null ? String(d[k]) : '');
      const t = document.body.innerText || '';
      return JSON.stringify({
        nick: pick('nick_name') || pick('nickname') || '',
        user_name: pick('user_name') || pick('userName') || '',
        backend: t.includes('内容管理') || t.includes('数据分析') || t.includes('总用户数') || t.includes('首页'),
      });
    })()`).catch(() => null);
    let j = {};
    try { j = JSON.parse(info || '{}'); } catch {}
    if (!j.backend) return { ok: false, reason: '页面不是后台首页' };
    return {
      ok: true,
      uid: j.user_name || m[1],
      nickname: j.nick || '',
      avatar: '',
      extra: { token: m[1] },
    };
  },

  /**
   * 可自愈的登录检查：cookie 还有效、只是缺 token 时，走一次 loginpage 自动登录。
   * 实测：GET /cgi-bin/loginpage?t=wxm2-login 会带着 slave_sid 自动跳回 home?...&token=xxx，
   * 不需要用户重扫。真正失效（被踢）时它还是回登录页，这时才算失败。
   */
  async ensureLogin(page, log = () => {}) {
    const first = await this.checkLogin(page).catch(() => ({ ok: false }));
    if (first.ok) return first;

    log('公众号缺 token，自动走一次登录页恢复（不用扫码）');
    for (let attempt = 1; attempt <= 2; attempt++) {
      await page.goto(LOGINPAGE, { timeout: 60000 }).catch(() => {});
      await sleep(rand(2200, 3200));
      let now = await this.checkLogin(page).catch(() => ({ ok: false }));
      if (now.ok) {
        log(`登录态已恢复（token=${String(now.extra.token).slice(0, 6)}…）`);
        return now;
      }
      // 有些账号 loginpage 不自动跳，再敲一次后台首页触发
      await page.goto(HOME, { timeout: 60000 }).catch(() => {});
      await sleep(rand(2000, 3000));
      now = await this.checkLogin(page).catch(() => ({ ok: false }));
      if (now.ok) {
        log(`登录态已恢复（token=${String(now.extra.token).slice(0, 6)}…）`);
        return now;
      }
      log(`第 ${attempt} 次恢复没成功`);
    }
    const tip = await page.eval(`(document.body.innerText||'').replace(/\\n+/g,' ').slice(0,120)`).catch(() => '');
    return { ok: false, reason: String(tip) };
  },

  /** 打开新建图文编辑页，返回 token 与 ticket */
  async openEditor(page, log) {
    log('打开图文编辑器');
    // 先自愈：cookie 有效但缺 token 的情况（公众号最常见的"假失效"）
    const st = await this.ensureLogin(page, log);
    if (!st.ok) throw new Error('公众号登录态失效，需要重新扫码：' + (st.reason || '').slice(0, 80));
    const token = st.extra.token;
    const ts = Date.now();
    await page.goto(
      `https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit_v2&action=edit&isNew=1&type=77&createType=0&token=${token}&lang=zh_CN&timestamp=${ts}`,
      { timeout: 60000 }
    );
    await sleep(rand(1500, 2600));

    const ctx = await page.eval(`(() => {
      const d = (window.wx && wx.cgiData) || {};
      const html = document.documentElement.innerHTML;
      const grab = (re) => { const m = html.match(re); return m ? m[1] : ''; };
      return JSON.stringify({
        ticket: d.ticket || grab(/ticket["']?\\s*[:=]\\s*["']([^"']{6,})["']/),
        ticket_id: d.ticket_id || grab(/ticket_id["']?\\s*[:=]\\s*["']?(\\d+)/),
        user_name: d.user_name || grab(/user_name["']?\\s*[:=]\\s*["']([^"']+)["']/),
        nick_name: d.nick_name || '',
      });
    })()`).catch(() => '{}');
    let c = {};
    try { c = JSON.parse(ctx); } catch {}
    log(`token=${token.slice(0, 6)}… ticket=${c.ticket ? '已获取' : '缺失'}`);
    return { token, ...c };
  },

  /** 公网图片转存到微信 CDN（本地图片走 multipart，另实现） */
  async cdnByUrl(page, token, url, log) {
    const r = await page.eval(`fetch('/cgi-bin/uploadimg2cdn?lang=zh_CN&token=${token}&t=0.${Date.now()}', {
      method:'POST',
      headers:{'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8'},
      credentials:'include',
      body: new URLSearchParams({t:'ajax-editor-upload-img', imgUrl:${JSON.stringify(url)}, token:'${token}', lang:'zh_CN', f:'json', ajax:'1'}).toString()
    }).then(r=>r.text())`).catch(() => null);
    if (!r) return null;
    try {
      const j = JSON.parse(r);
      if (j && j.url) return { url: j.url, id: String(j.file_id || ''), format: j.img_format || 'jpeg' };
    } catch {}
    log('图片转存失败: ' + String(r).slice(0, 80));
    return null;
  },

  /** 本地图片直接上传到公众号素材（multipart），返回 CDN 地址。
   *  比抓外链可靠：实测微信抓外链图会返回 errcode 15001。 */
  async uploadLocalImage(page, token, fp, log) {
    try {
      const fs = require('fs');
      if (!fs.existsSync(fp)) {
        log('  本地图不存在: ' + fp);
        return '';
      }
      const b64 = fs.readFileSync(fp).toString('base64');
      const name = fp.split(/[\\/]/).pop() || 'fig.jpg';
      const url = `/cgi-bin/filetransfer?action=upload_material&f=json&ajax=1&scene=8`
                + `&writetype=doublewrite&fileid=&uploadfile=&token=${token}`;
      const txt = await page.eval(`(async () => {
        try {
          const bin = atob(${JSON.stringify(b64)});
          const arr = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
          const fd = new FormData();
          fd.append('file', new Blob([arr], {type: 'image/jpeg'}), ${JSON.stringify(name)});
          const res = await fetch(${JSON.stringify(url)}, {method: 'POST', body: fd, credentials: 'include'});
          return await res.text();
        } catch (e) { return 'ERR ' + e.message; }
      })()`).catch((e) => 'ERR ' + e.message);
      let j = {};
      try { j = JSON.parse(txt); } catch {}
      const u = j.cdn_url || j.url || '';
      if (u) {
        log('  本地图已上传 ' + String(u).slice(0, 46) + '…');
        return u;
      }
      log('  本地图上传返回异常: ' + String(txt).slice(0, 120));
      return '';
    } catch (e) {
      log('  本地图上传失败: ' + e.message);
      return '';
    }
  },

  buildFields(c, idx = 0, imgs = {}) {
    const A = this._formObj(c, imgs);
    const out = {};
    for (const k of Object.keys(A)) out[k + idx] = String(A[k]);
    return out;
  },

  _formObj(c, imgs = {}) {
    const A = {
      applyori: 0,
      ad_video_transition: '',
      can_reward: 0,
      pay_gifts_count: 0,
      reward_reply_id: '',
      related_video: '',
      is_video_recommend: -1,
      title: c.title || '',
      author: c.author || '',
      allow_fast_reprint: 0,
      writerid: 0,
      fileid: 0,
      digest: c.digest || '',
      auto_gen_digest: c.digest ? 0 : 1,
      sourceurl: c.sourceUrl || '',
      need_open_comment: c.openComment ? 1 : 0,
      only_fans_can_comment: c.openComment ? 1 : 0,
      only_fans_days_can_comment: 0,
      reply_flag: c.openComment ? 2 : 0,
      claim_source_type: 0,
      crop_list: '{}',
      music_id: '',
      video_id: '',
      voteid: '',
      voteismlt: '',
      supervoteid: '',
      cardid: '',
      cardquantity: '',
      cardlimit: '',
      vid_type: '',
      show_cover_pic: 0,
      shortvideofileid: '',
      copyright_type: c.isOriginal ? 1 : 0,
      is_cartoon_copyright: 0,
      copyright_img_list: 0,
      releasefirst: '',
      platform: '',
      reprint_permit_type: '',
      allow_reprint: '',
      allow_reprint_modify: '',
      original_article_type: '',
      ori_white_list: '',
      video_ori_status: '',
      hit_nickname: '',
      free_content: '',
      fee: 0,
      ad_id: '',
      guide_words: '',
      is_share_copyright: 0,
      share_copyright_url: '',
      source_article_type: '',
      reprint_recommend_title: '',
      reprint_recommend_content: '',
      share_page_type: 0,
      share_imageinfo: '{"list":[]}',
      share_video_id: '',
      dot: '{}',
      share_voice_id: '',
      insert_ad_mode: '',
      categories_list: '[]',
      is_pay_subscribe: 0,
      pay_fee: '',
      pay_preview_percent: '',
      pay_desc: '',
      appmsg_album_info: '{"appmsg_album_infos":[]}',
      can_insert_ad: 1,
      audio_info: '{"audio_infos":[]}',
      danmu_pub_type: 0,
      content: c.html || '',
      compose_info: '',
      cdn_url: imgs.cover ? imgs.cover.url : '',
      cdn_1_1_url: '',
      cdn_url_back: '',
    };
    return A;
  },

  buildForm(c, token, imgs, idx = 0) {
    const kv = this.buildFields(c, idx, imgs);
    const parts = [`token=${token}`, 'lang=zh_CN', 'f=json', 'ajax=1',
      `random=0.16172${Date.now()}`, 'AppMsgId=', 'count=1', 'articlenum=' + (idx + 1),
      'data_seq=' + idx, 'operate_from=Chrome', 'isnew=0', 'remind_flag=null'];
    for (const k of Object.keys(kv)) {
      parts.push(k + '=' + encodeURIComponent(kv[k]));
    }
    return parts.join('&');
  },

  async publishImagePost(page, human, c, log, opts = {}) {
    // 正文超过 1000 字会被编辑器截断/把话题标签挤掉，先拦住，别白开浏览器
    const descLen0 = String(c.desc || '').length;
    if (descLen0 > 1000) {
      throw new Error(`贴图正文 ${descLen0} 字，超过公众号 1000 字上限 ${descLen0 - 1000} 字，请删减后再发（超限会让话题标签插不进去）`);
    }
    const st = await this.ensureLogin(page, log);
    if (!st.ok) throw new Error('公众号登录态失效，需要重新扫码：' + (st.reason || '').slice(0, 80));
    const token = st.extra.token;

    const imgs = c.images || [];
    if (!imgs.length) throw new Error('贴图至少需要 1 张图片');


    log('打开贴图编辑器');
    await page.goto(`https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit_v2&action=edit&isNew=1&type=77&createType=8&token=${token}&lang=zh_CN`, { timeout: 60000 });
    await sleep(rand(2500, 3600));

    let ready = false;
    for (let i = 0; i < 20; i++) {
      const n = await page.eval(`document.querySelectorAll('.ProseMirror').length`).catch(() => 0);
      if (n >= 2) { ready = true; break; }
      await sleep(800);
    }
    if (!ready) throw new Error('贴图编辑器没加载出来');

    // 逐张上传：页面一次只能吃一张，第二张要等第一张落位后再投
    for (let i = 0; i < imgs.length; i++) {
      const nodeId = await imageInputNodeId(page);
      await page.send('DOM.setFileInputFiles', { nodeId, files: [imgs[i]] });
      log(`第 ${i + 1}/${imgs.length} 张已提交`);
      await sleep(rand(6000, 8500));
    }
    // 图片没真正传完就点保存，编辑器会静默不理，最后报「保存结果未确认」
    await this.waitImagesReady(page, imgs.length, log);

    // 标题框是高度最小的那个 ProseMirror，正文是最大的
    const marked = await page.eval(`(() => {
      const eds = [...document.querySelectorAll('.ProseMirror')].filter((e) => e.getBoundingClientRect().height > 8);
      if (eds.length < 2) return '';
      eds.sort((a, b) => a.getBoundingClientRect().height - b.getBoundingClientRect().height);
      eds[0].id = '__mp_title';
      eds[eds.length - 1].id = '__mp_body';
      return eds[0].getBoundingClientRect().height + '|' + eds[eds.length - 1].getBoundingClientRect().height;
    })()`);
    if (!marked) throw new Error('找不到标题/正文输入框');

    if (c.title) {
      await human.typeInto('#__mp_title', String(c.title).slice(0, 64), { clear: true });
      log('标题已填');
      await sleep(rand(600, 1000));
    }
    if (c.desc) {
      // 贴图正文必须分段：ProseMirror 里 \n 会被吞成空格，整段会粘成一坨
      const paras = paragraphsOf(c.desc);
      if (!paras.length) {
        await human.typeInto('#__mp_body', c.desc, { clear: true });
        log('正文已填');
      } else {
        await human.typeInto('#__mp_body', paras[0], { clear: true, humanize: false });
        await sleep(rand(180, 360));
        for (let i = 1; i < paras.length; i++) {
          // 用真实 Enter 切段（keydown 插入新段落 + keyup 收尾）
          await page.send('Input.dispatchKeyEvent', {
            type: 'keyDown', key: 'Enter', code: 'Enter',
            windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13, text: '\r',
          });
          await page.send('Input.dispatchKeyEvent', {
            type: 'keyUp', key: 'Enter', code: 'Enter',
            windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
          });
          await sleep(rand(120, 260));
          await page.send('Input.insertText', { text: paras[i] });
          await sleep(rand(140, 320));
        }
        log(`正文已填（${paras.length} 段）`);
      }
      await sleep(rand(700, 1200));
    }

    // 话题：逐个转成蓝色话题块
    const tags = (c.tags || []).slice(0, 10);
    let okTopics = 0;
    for (const t of tags) {
      const done = await insertTopic(page, t).catch(() => false);
      if (done) { okTopics += 1; log(`话题「${t}」已成话题块`); }
      else log(`话题「${t}」没变成蓝色话题块，建议发布后检查`);
      await sleep(rand(500, 900));
    }

    if (opts.stopBeforePublish) {
      log(`预检：${imgs.length} 张图 + 标题 + 正文 + ${okTopics}/${tags.length} 个话题已就绪，停在保存前`);
      try {
        const path = require('path');
        await page.screenshot(path.resolve(__dirname, '..', 'data', `preview_mpimg_${Date.now()}.png`));
      } catch {}
      return { ok: true, stopped: true };
    }

    let saved = false;
    let lastText = '';
    for (let attempt = 0; attempt < 2 && !saved; attempt++) {
      const clicked = await human.clickText('保存为草稿', { exact: false }).catch(() => false);
      if (!clicked) {
        log('没点到「保存为草稿」，重试');
        await sleep(rand(1800, 2600));
        continue;
      }
      for (let i = 0; i < 30; i++) {
        await sleep(1000);
        const t = await page.eval(`document.body.innerText`).catch(() => '');
        if (t) lastText = t;
        if (/\d{1,2}:\d{2}\s*已保存/.test(t) || t.indexOf('保存成功') >= 0
            || /草稿.{0,6}已保存/.test(t)) {
          saved = true;
          break;
        }
        const hint = (t.match(/[^\n]*(不能为空|请填写|保存失败|上传中)[^\n]*/) || [])[0];
        if (hint) log('保存提示：' + hint.slice(0, 60));
      }
      if (!saved && attempt === 0) log('首次保存未确认，再点一次');
    }
    if (!saved) {
      const tail = (lastText || '').replace(/\s+/g, ' ').slice(0, 120);
      throw new Error('保存结果未确认' + (tail ? '：' + tail : ''));
    }
    log('贴图已存草稿');
    return { ok: true, draft: true };
  },

  /** 多图文：一次提交 N 篇，草稿箱里是一条多图文草稿（首篇+第二篇…） */
  async publishMulti(page, human, c, log, opts = {}) {
    const arts = (c.articles || []).filter((a) => a && (a.html || a.desc));
    if (!arts.length) throw new Error('多图文没有内容');
    if (arts.length > 8) throw new Error('一次最多 8 篇');
    const { token } = await this.openEditor(page, log);
    log('多图文模式：共 ' + arts.length + ' 篇');

    const prepared = [];
    for (let i = 0; i < arts.length; i++) {
      const a = arts[i];
      let html = a.html || textToHtml(a.desc || '');
      if (!html.trim()) throw new Error('第' + (i + 1) + '篇正文为空');

      const localTags = [...html.matchAll(/<img[^>]*data-local=["']([^"']+)["'][^>]*>/gi)];
      if (localTags.length) {
        log('  第' + (i + 1) + '篇：' + localTags.length + ' 张本地图，上传公众号');
        for (const m of localTags) {
          const tag = m[0];
          const fp = m[1].replace(/&quot;/g, '"');
          const up = await this.uploadLocalImage(page, token, fp, log);
          if (up) {
            const nt = tag
              .replace(/(<img[^>]*?)\ssrc=["'][^"']*["']/i, `$1 src="${up}"`)
              .replace(/(<img[^>]*?)\sdata-src=["'][^"']*["']/i, '$1')
              .replace(/\sdata-local=["'][^"']*["']/i, '');
            html = html.split(tag).join(nt);
          }
        }
      }
      const imgUrls = [...html.matchAll(/<img[^>]+src=["'](https?:\/\/[^"']+)["']/gi)]
        .map((m) => m[1]).filter((u) => !/mmbiz\.qpic\.cn/i.test(u));
      if (imgUrls.length) {
        log('  第' + (i + 1) + '篇：' + imgUrls.length + ' 张外链图转存');
        for (const u of imgUrls) {
          const got = await this.cdnByUrl(page, token, u, log);
          if (got && got.url) html = html.split(u).join(got.url);
          await sleep(rand(250, 700));
        }
      }
      // 微信编辑器会剥离 position/opacity/transform 这类属性，且可能连带清掉整块样式；
      // 提交前先去掉它们，保留 background/border/字号等可保留项
      html = html.replace(/<[^>]*data-wxdrop[^>]*>[\s\S]*?<\/[^>]+>/gi, '')
        .replace(/\s*(position|opacity|transform|z-index|box-shadow|filter)\s*:[^;"]*;?/gi, '')
        .replace(/style="\s*;?\s*"/gi, '');

      // 图片统一居中：公众号编辑器不认外部样式，必须写进行内 style
      html = html.replace(/<img\b([^>]*)>/gi, (m, attrs) => {
        let at = attrs || '';
        if (/style\s*=\s*"[^"]*"/i.test(at)) {
          at = at.replace(/style\s*=\s*"([^"]*)"/i, (mm, st) => {
            let keep = st
              .replace(/display\s*:[^;]*;?/gi, '')
              .replace(/margin\s*:[^;]*;?/gi, '')
              .replace(/\s*$/, '');
            if (keep && !/;$/.test(keep)) keep += ';';
            return 'style="' + keep + 'display:block;margin:14px auto;max-width:100%;"';
          });
        } else {
          at += ' style="display:block;margin:14px auto;max-width:100%;"';
        }
        return '<img' + at + '>';
      });
      prepared.push({ ...a, html });
      await thinkPause(400, 900);
    }

    // 公共参数只出现一次，每篇只带自己的字段（之前每篇都带 token/count，微信解析会乱，正文变纯文本）
    const head = [`token=${token}`, 'lang=zh_CN', 'f=json', 'ajax=1',
      `random=0.16172${Date.now()}`, 'AppMsgId=', 'count=' + prepared.length,
      'articlenum=' + prepared.length, 'data_seq=0', 'operate_from=Chrome',
      'isnew=0', 'remind_flag=null'];
    const parts = head.slice();
    prepared.forEach((a, i) => {
      const kv = this.buildFields({
        title: a.title || '', author: a.author || '', digest: a.digest || '',
        sourceUrl: a.sourceUrl || '', openComment: a.openComment || false,
        isOriginal: a.isOriginal !== false, html: a.html,
      }, i);
      for (const k of Object.keys(kv)) parts.push(k + '=' + encodeURIComponent(kv[k]));
    });
    const body = parts.join('&');

    if (opts && opts.stopBeforePublish) {
      log('预检：' + prepared.length + ' 篇表单已拼好，未提交');
      return { ok: true, stopped: true, token };
    }

    log('提交多图文草稿（' + prepared.length + ' 篇）');
    const res = await page.eval(`fetch('/cgi-bin/operate_appmsg?t=ajax-response&sub=create&type=77&token=${token}&lang=zh_CN', {
      method:'POST',
      headers:{'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8','X-Requested-With':'XMLHttpRequest'},
      credentials:'include',
      body: ${JSON.stringify(body)}
    }).then(r=>r.text())`).catch((e) => 'FETCH_ERR:' + e.message);

    let j = null;
    try { j = JSON.parse(res); } catch {}
    if (!j) throw new Error('多图文提交返回异常：' + String(res).slice(0, 160));
    log('  返回：' + String(res).slice(0, 200));
    const ret = j?.base_resp?.ret;
    if (ret !== 0) throw new Error(`多图文草稿失败 ret=${ret} ${j?.base_resp?.err_msg || ''}`);
    const appmsgid = j.appMsgId || j.appmsgid || j.app_msg_id || j.appmsg_id || '';
    log('多图文草稿已保存' + (appmsgid ? '（appmsgid=' + appmsgid + '）' : ''));
    return { ok: true, appmsgid, draft: true, count: prepared.length };
  },

  async publish(page, human, c, log, opts = {}) {
    if (c.type === 'mp_image') return this.publishImagePost(page, human, c, log, opts);
    if (c.type === 'mp_multi' || (c.articles && c.articles.length)) {
      return this.publishMulti(page, human, c, log, opts);
    }
    const { token, ticket, ticket_id } = await this.openEditor(page, log);

    // 正文：优先 HTML，其次纯文本转段落
    let html = c.html || textToHtml(c.desc || '');
    if (!html.trim()) throw new Error('正文为空');

    // 本地图片优先：带 data-local 的图直接读文件上传公众号。
    // 微信抓外链经常失败（实测 errcode 15001），本地文件上传是可靠通道。
    const localTags = [...html.matchAll(/<img[^>]*data-local=["']([^"']+)["'][^>]*>/gi)];
    if (localTags.length) {
      log(`正文含 ${localTags.length} 张本地图，直接上传公众号`);
      for (const m of localTags) {
        const tag = m[0];
        const fp = m[1].replace(/&quot;/g, '"');
        const up = await this.uploadLocalImage(page, token, fp, log);
        if (up) {
          // 只替换真正的 src，别误伤 data-src（两者都含 "src="）
          const nt = tag
            .replace(/(<img[^>]*?)\ssrc=["'][^"']*["']/i, `$1 src="${up}"`)
            .replace(/(<img[^>]*?)\sdata-src=["'][^"']*["']/i, '$1')
            .replace(/\sdata-local=["'][^"']*["']/i, '');
          html = html.split(tag).join(nt);
        } else {
          log('  · 本地图上传失败，保留原链接');
        }
      }
    }

    // 核对：正文里现在有多少张图已经是微信 CDN（本地图上传成功后会被替换成它）
    const cdnNow = (html.match(/mmbiz\.qpic\.cn/gi) || []).length;
    if (cdnNow) log(`正文图就绪：微信 CDN ${cdnNow} 张`);

    // 正文里的公网图片转存到微信 CDN（否则外链图片在公众号里显示不出来）
    // 已经是微信 CDN 的图不用再转，避免重复抓取
    const imgUrls = [...html.matchAll(/<img[^>]+src=["'](https?:\/\/[^"']+)["']/gi)]
      .map((m) => m[1])
      .filter((u) => !/mmbiz\.qpic\.cn/i.test(u));
    if (imgUrls.length) {
      log(`正文含 ${imgUrls.length} 张外链图，转存微信 CDN`);
      for (const u of imgUrls) {
        const got = await this.cdnByUrl(page, token, u, log);
        if (got && got.url) {
          html = html.split(u).join(got.url);
          log('  · 已转存');
        } else {
          log('  · 转存失败，保留原链接');
        }
        await sleep(rand(300, 900));
      }
    }
    c.html = html;

    await thinkPause(800, 1500);

    const body = this.buildForm(
      { ...c, html },
      token,
      { cover: null }
    );

    // 预检：表单已拼好但不提交，不发任何东西到账号
    if (opts && opts.stopBeforePublish) {
      log(`预检模式：正文 ${html.length} 字、表单 ${body.split('&').length} 个字段已就绪，未提交`);
      return { ok: true, stopped: true, token };
    }

    log('提交草稿');
    const res = await page.eval(`fetch('/cgi-bin/operate_appmsg?t=ajax-response&sub=create&type=77&token=${token}&lang=zh_CN', {
      method:'POST',
      headers:{'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8','X-Requested-With':'XMLHttpRequest'},
      credentials:'include',
      body: ${JSON.stringify(body)}
    }).then(r=>r.text())`).catch((e) => 'FETCH_ERR:' + e.message);

    let j = null;
    try { j = JSON.parse(res); } catch {}
    if (!j) throw new Error('草稿提交返回异常: ' + String(res).slice(0, 160));
    const ret = j?.base_resp?.ret;
    if (ret !== 0) throw new Error(`草稿保存失败 ret=${ret} ${j?.base_resp?.err_msg || ''}`);
    const appmsgid = j.appmsgid || j.app_msg_id || '';
    log(`草稿已保存${appmsgid ? '（appmsgid=' + appmsgid + '）' : ''}`);

    // 群发（可选）
    if (c.publishNow) {
      if (!appmsgid) throw new Error('草稿已存但没拿到 appmsgid，无法群发');
      log('开始群发');
      await sleep(rand(1500, 2800));
      const mres = await page.eval(`fetch('/cgi-bin/masssend?t=ajax-response&token=${token}&lang=zh_CN', {
        method:'POST',
        headers:{'Content-Type':'application/x-www-form-urlencoded','X-Requested-With':'XMLHttpRequest'},
        credentials:'include',
        body: new URLSearchParams({appmsgid:'${appmsgid}', token:'${token}', lang:'zh_CN', f:'json', ajax:'1'}).toString()
      }).then(r=>r.text())`).catch((e) => 'FETCH_ERR:' + e.message);
      let mj = null;
      try { mj = JSON.parse(mres); } catch {}
      const mret = mj?.base_resp?.ret;
      if (mret !== 0) throw new Error(`群发失败 ret=${mret} ${mj?.base_resp?.err_msg || String(mres).slice(0, 120)}`);
      log('群发已提交');
      return { ok: true, appmsgid, published: true };
    }
    return { ok: true, appmsgid, draft: true };
  },
};

module.exports = { wechatMp, textToHtml };
