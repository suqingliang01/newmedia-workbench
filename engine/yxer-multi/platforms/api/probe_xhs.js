'use strict';
// 实测小红书上传凭证接口
const { store } = require('../../core/store');

function cookieString(accountId, filterDomain) {
  const sec = store.secrets(accountId);
  if (!sec || !sec.cookies) return '';
  return sec.cookies
    .filter((c) => !filterDomain || (c.domain || '').includes(filterDomain))
    .map((c) => `${c.name}=${c.value}`)
    .join('; ');
}

(async () => {
  const id = 'xiaohongshu-664c1e88000000000303371a';
  const cookie = cookieString(id, 'xiaohongshu.com');
  console.log('cookie 长度:', cookie.length, '| 片段:', cookie.slice(0, 80).replace(/=[^;]{6,}/g, '=***'));

  const url = 'https://creator.xiaohongshu.com/api/media/v1/upload/web/permit?biz_name=spectrum&scene=video&file_count=1&version=1&source=web';
  const r = await fetch(url, {
    headers: {
      cookie,
      referer: 'https://creator.xiaohongshu.com/publish/publish',
      Authorization: '',
      'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36',
    },
  });
  const text = await r.text();
  console.log('HTTP:', r.status);
  console.log('返回:', text.slice(0, 600));
})().catch((e) => console.error('失败:', e.message));
