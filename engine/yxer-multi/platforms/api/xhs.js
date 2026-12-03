'use strict';
/**
 * 小红书接口版：上传走 COS 分片，发布走 web_api（签名借页面函数）
 * 参数和协议全部来自蚁小二 4.14.25 的实现
 */
const fs = require('fs');
const crypto = require('crypto');

const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36';
const REFERER = 'https://creator.xiaohongshu.com/publish/publish';

/** 申请上传凭证 */
async function permit(cookie, scene = 'video') {
  const url = `https://creator.xiaohongshu.com/api/media/v1/upload/web/permit?biz_name=spectrum&scene=${scene}&file_count=1&version=1&source=web`;
  const r = await fetch(url, { headers: { cookie, referer: REFERER, Authorization: '', 'user-agent': UA } });
  const j = await r.json().catch(() => null);
  const p = j && j.data && j.data.uploadTempPermits && j.data.uploadTempPermits[0];
  if (!p) throw new Error('拿不到上传凭证：' + JSON.stringify(j).slice(0, 220));
  return p;
}

function cosHeaders(token, extra) {
  return Object.assign({
    'x-cos-security-token': token,
    referer: 'https://creator.xiaohongshu.com/',
    Origin: 'https://creator.xiaohongshu.com',
    Authorization: '',
    'user-agent': UA,
  }, extra || {});
}

/** 上传文件（自动单片/分片） */
async function uploadVideo(cookie, filePath, { partSize = 5 * 1024 * 1024, log = () => {} } = {}) {
  const p = await permit(cookie);
  const uploadAddr = p.uploadAddr;
  const fileId = p.fileIds[0];
  const token = p.token;
  const buf = fs.readFileSync(filePath);
  const total = buf.length;
  const parts = Math.ceil(total / partSize);
  log(`凭证就绪：${uploadAddr}｜${(total / 1048576).toFixed(1)}MB｜${parts} 片`);

  if (parts <= 1) {
    const r = await fetch(`https://${uploadAddr}/${fileId}`, { method: 'PUT', headers: cosHeaders(token), body: buf });
    if (!r.ok) throw new Error('上传失败 ' + r.status + ' ' + (await r.text()).slice(0, 120));
    log('单片上传完成');
    return { fileId, token, size: total };
  }

  const init = await fetch(`https://${uploadAddr}/${fileId}?uploads`, {
    method: 'POST', headers: cosHeaders(token, { 'Content-Type': 'video/mp4' }),
  });
  const initText = await init.text();
  const uploadId = (initText.match(/<UploadId>([^<]+)<\/UploadId>/) || [])[1];
  if (!uploadId) throw new Error('拿不到 UploadId：' + initText.slice(0, 200));
  log('UploadId ' + uploadId.slice(0, 16) + '…');

  const etags = [];
  for (let i = 1; i <= parts; i++) {
    const chunk = buf.subarray((i - 1) * partSize, Math.min(i * partSize, total));
    const r = await fetch(`https://${uploadAddr}/${fileId}?partNumber=${i}&uploadId=${encodeURIComponent(uploadId)}`, {
      method: 'PUT', headers: cosHeaders(token), body: chunk,
    });
    const etag = r.headers.get('etag');
    if (!etag) {
      const t = await r.text().catch(() => '');
      throw new Error(`第 ${i} 片失败 ${r.status} ${t.slice(0, 120)}`);
    }
    etags.push(etag);
    log(`  分片 ${i}/${parts} 完成`);
  }

  const body = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><CompleteMultipartUpload>'
    + etags.map((e, i) => `<Part><PartNumber>${i + 1}</PartNumber><ETag>${e}</ETag></Part>`).join('')
    + '</CompleteMultipartUpload>';
  const md5 = crypto.createHash('md5').update(body).digest('base64');
  const done = await fetch(`https://${uploadAddr}/${fileId}?uploadId=${encodeURIComponent(uploadId)}`, {
    method: 'POST',
    headers: cosHeaders(token, { 'Content-Type': 'application/xml', 'Content-MD5': md5 }),
    body,
  });
  const dt = await done.text();
  if (!done.ok) throw new Error('合并失败 ' + done.status + ' ' + dt.slice(0, 200));
  log('分片合并完成');
  return { fileId, token, size: total };
}

module.exports = { permit, uploadVideo, UA };
