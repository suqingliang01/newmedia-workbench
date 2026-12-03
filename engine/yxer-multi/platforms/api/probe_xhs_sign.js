'use strict';
// 探测小红书页面里的签名函数（接口方案的关键一环）
const { SessionManager } = require('../../core/session');
const { sleep } = require('../../core/human');

(async () => {
  const sm = new SessionManager();
  const s = await sm.open('xiaohongshu-664c1e88000000000303371a', { headless: true });
  await s.page.goto('https://creator.xiaohongshu.com/publish/publish', { timeout: 60000 });
  await sleep(6000);

  console.log('URL:', await s.page.url());

  const probe = await s.page.eval(`(() => {
    const names = ['_webmsxyw', 'webmsxyw', 'window._webmsxyw', '__xhs_sign'];
    const found = {};
    for (const n of names) {
      try { found[n] = typeof window[n]; } catch (e) { found[n] = 'err'; }
    }
    // 扫一遍 window 上名字带 sign 的属性
    const keys = [];
    try {
      for (const k of Object.keys(window)) {
        if (/msxyw|sign|xs_|xhs_/i.test(k)) keys.push(k + ':' + typeof window[k]);
      }
    } catch (e) {}
    return JSON.stringify({ found, keys: keys.slice(0, 20) }, null, 1);
  })()`);
  console.log(probe);

  await sm.closeAll();
  process.exit(0);
})().catch((e) => { console.error('失败:', e.message); process.exit(1); });
