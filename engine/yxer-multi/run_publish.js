'use strict';
// 真发：拿最近一次预检的内容，只发抖音那个号
const { Publisher } = require('./core/queue');
const { store } = require('./core/store');

(async () => {
  const last = store.tasks.find((t) => t.content && t.content.video && t.content.tags && t.content.tags.length);
  if (!last) throw new Error('没找到可复用的内容');
  const content = JSON.parse(JSON.stringify(last.content));
  console.log('复用内容:', JSON.stringify(content, null, 1));

  const p = new Publisher();
  const task = p.enqueue({
    accountIds: ['douyin-YOUR_ACCOUNT_IDYOUR_PHONE'],
    content,
    options: { minGapSec: 30, maxGapSec: 60, headless: false },
  });
  console.log('任务已入队:', task.id);

  const done = await new Promise((resolve) => {
    const iv = setInterval(() => {
      const cur = store.tasks.find((x) => x.id === task.id);
      if (cur && ['done', 'failed', 'cancelled'].includes(cur.status)) {
        clearInterval(iv);
        resolve(cur);
      }
    }, 2000);
    setTimeout(() => { clearInterval(iv); resolve(store.tasks.find((x) => x.id === task.id)); }, 15 * 60 * 1000);
  });

  console.log('\n=== 结果 ===');
  console.log('状态:', done && done.status, '| 汇总:', JSON.stringify(done && done.summary));
  (done.results || []).forEach((r) => console.log(' -', r.nickname, '=>', r.status, r.error || ''));

  // 关键：退出前优雅关闭浏览器，否则 cookie 不落盘，下次打开又是未登录
  try { await p.sessions.closeAll(); } catch {}
  await new Promise((r) => setTimeout(r, 800));
  process.exit(0);
})().catch((e) => { console.error('失败:', e.message); process.exit(1); });
