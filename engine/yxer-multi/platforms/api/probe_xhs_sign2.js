'use strict';
// 测页面签名函数的返回结构，并试一次话题查询
const { SessionManager } = require('../../core/session');
const { sleep } = require('../../core/human');

(async () => {
  const sm = new SessionManager();
  const s = await sm.open('xiaohongshu-664c1e88000000000303371a', { headless: true });
  await s.page.goto('https://creator.xiaohongshu.com/publish/publish', { timeout: 60000 });
  await sleep(6000);

  const r = await s.page.eval(`(() => {
    try {
      const out = window._webmsxyw('/web_api/sns/v2/note', JSON.stringify({ common: { type: 'video' } }));
      return JSON.stringify({ type: typeof out, keys: out ? Object.keys(out) : null, preview: JSON.stringify(out).slice(0, 300) });
    } catch (e) {
      return 'ERR: ' + e.message;
    }
  })()`);
  console.log('签名返回:', r);

  // 试一次带签名的话题查询
  const topic = await s.page.eval(`(async () => {
    try {
      const path = '/web_api/sns/v1/search/topic';
      const body = { keyword: '科研', suggest_topic_request: { title: '', desc: '#科研' }, page: { page_size: 10, page: 1 } };
      const data = JSON.stringify(body);
      const sign = window._webmsxyw(path, data);
      const headers = { 'Content-Type': 'application/json;charset=UTF-8', Authorization: '' };
      if (sign && sign['X-s']) { headers['X-s'] = sign['X-s']; headers['X-t'] = String(sign['X-t']); }
      if (sign && sign['X-S-Common']) headers['X-S-Common'] = sign['X-S-Common'];
      const res = await fetch(path, { method: 'POST', headers, credentials: 'include', body: data });
      const t = await res.text();
      return res.status + ' :: ' + t.slice(0, 400);
    } catch (e) {
      return 'ERR: ' + e.message;
    }
  })()`);
  console.log('话题查询:', topic);

  await sm.closeAll();
  process.exit(0);
})().catch((e) => { console.error('失败:', e.message); process.exit(1); });
