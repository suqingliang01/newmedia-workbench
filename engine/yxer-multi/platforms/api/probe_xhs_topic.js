'use strict';
// 浏览器算签名 + Node 发请求：测话题查询
const { SessionManager } = require('../../core/session');
const { store } = require('../../core/store');
const { sleep } = require('../../core/human');
const { UA } = require('./xhs');

function cookieString(id) {
  const sec = store.secrets(id);
  if (!sec || !sec.cookies) return '';
  return sec.cookies.filter((c) => (c.domain || '').includes('xiaohongshu.com')).map((c) => `${c.name}=${c.value}`).join('; ');
}

(async () => {
  const accId = 'xiaohongshu-664c1e88000000000303371a';
  const cookie = cookieString(accId);

  const sm = new SessionManager();
  const s = await sm.open(accId, { headless: true });
  await s.page.goto('https://creator.xiaohongshu.com/publish/publish', { timeout: 60000 });
  await sleep(5000);

  const path = '/web_api/sns/v1/search/topic';
  const body = { keyword: '科研', suggest_topic_request: { title: '', desc: '#科研' }, page: { page_size: 10, page: 1 } };
  const data = JSON.stringify(body);

  // 签名在页面里算
  const signRaw = await s.page.eval(`JSON.stringify(window._webmsxyw(${JSON.stringify(path)}, ${JSON.stringify(data)}))`);
  const sign = JSON.parse(signRaw);
  console.log('签名:', Object.keys(sign).join(','), '| X-s 长度', (sign['X-s'] || '').length);

  // 请求在 Node 发
  const res = await fetch('https://edith.xiaohongshu.com' + path, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json;charset=UTF-8',
      cookie,
      referer: 'https://creator.xiaohongshu.com/',
      Origin: 'https://creator.xiaohongshu.com',
      Authorization: '',
      'user-agent': UA,
      'X-s': sign['X-s'],
      'X-t': String(sign['X-t']),
    },
    body: data,
  });
  const txt = await res.text();
  console.log('HTTP:', res.status);
  console.log('返回:', txt.slice(0, 500));

  await sm.closeAll();
  process.exit(0);
})().catch((e) => { console.error('失败:', e.message); process.exit(1); });
