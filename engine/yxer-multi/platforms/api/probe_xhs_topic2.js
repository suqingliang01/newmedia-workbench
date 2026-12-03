'use strict';
// 在页面内用完整域名发请求（签名、cookie、a1 全部同一上下文）
const { SessionManager } = require('../../core/session');
const { sleep } = require('../../core/human');

(async () => {
  const sm = new SessionManager();
  const s = await sm.open('xiaohongshu-664c1e88000000000303371a', { headless: true });
  await s.page.goto('https://creator.xiaohongshu.com/publish/publish', { timeout: 60000 });
  await sleep(5000);

  const a1Before = await s.page.eval(`(document.cookie.match(/a1=([^;]+)/) || [])[1] || ''`);
  console.log('签名前 a1:', a1Before.slice(0, 20));

  const out = await s.page.eval(`(async () => {
    try {
      const path = '/web_api/sns/v1/search/topic';
      const body = { keyword: '科研', suggest_topic_request: { title: '', desc: '#科研' }, page: { page_size: 10, page: 1 } };
      const data = JSON.stringify(body);
      const sign = window._webmsxyw(path, data);
      const res = await fetch('https://edith.xiaohongshu.com' + path, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json;charset=UTF-8',
          Authorization: '',
          'X-s': sign['X-s'],
          'X-t': String(sign['X-t']),
        },
        credentials: 'include',
        body: data,
      });
      const t = await res.text();
      return res.status + ' :: ' + t.slice(0, 500);
    } catch (e) { return 'ERR: ' + e.message; }
  })()`);
  console.log('话题查询:', out);

  const a1After = await s.page.eval(`(document.cookie.match(/a1=([^;]+)/) || [])[1] || ''`);
  console.log('签名后 a1:', a1After.slice(0, 20), '| 有变化:', a1Before !== a1After);

  await sm.closeAll();
  process.exit(0);
})().catch((e) => { console.error('失败:', e.message); process.exit(1); });
