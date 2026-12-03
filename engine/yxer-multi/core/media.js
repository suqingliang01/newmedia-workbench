'use strict';
/**
 * 素材准备：本地路径或远程 URL 统一成本地绝对路径
 */
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { DATA } = require('./store');

const MEDIA = path.join(DATA, 'media');
fs.mkdirSync(MEDIA, { recursive: true });

const VIDEO_EXT = ['.mp4', '.mov', '.m4v', '.avi', '.mkv', '.flv', '.webm', '.wmv'];
const IMAGE_EXT = ['.jpg', '.jpeg', '.png', '.webp', '.heic'];

function extOf(p) {
  return path.extname(p.split('?')[0]).toLowerCase();
}

async function download(url) {
  const h = crypto.createHash('sha1').update(url).digest('hex').slice(0, 16);
  let ext = extOf(url);
  const target = path.join(MEDIA, h + (ext || '.bin'));
  if (fs.existsSync(target) && fs.statSync(target).size > 0) return target;
  const r = await fetch(url, { redirect: 'follow' });
  if (!r.ok) throw new Error(`素材下载失败 ${r.status} ${url}`);
  if (!ext) {
    const ct = r.headers.get('content-type') || '';
    ext = ct.includes('video') ? '.mp4' : ct.includes('png') ? '.png' : ct.includes('webp') ? '.webp' : '.jpg';
  }
  const buf = Buffer.from(await r.arrayBuffer());
  const out = path.join(MEDIA, h + ext);
  fs.writeFileSync(out, buf);
  return out;
}

async function resolve(src) {
  if (!src) return null;
  if (/^https?:\/\//i.test(src)) return download(src);
  const abs = path.resolve(src);
  if (!fs.existsSync(abs)) throw new Error('文件不存在: ' + abs);
  return abs;
}

async function prepare(content) {
  const out = { ...content };
  // 公众号贴图（图片消息）：只有图片，没有视频
  if (out.type === 'mp_image') {
    const list = Array.isArray(content.images) ? content.images : [];
    if (!list.length) throw new Error('公众号贴图至少需要 1 张图片');
    out.images = await Promise.all(list.map(resolve));
    for (const im of out.images) {
      if (!IMAGE_EXT.includes(extOf(im))) throw new Error('图片格式不支持: ' + path.basename(im));
    }
    return out;
  }
  // 公众号多图文：一次提交多篇，各篇只带 html，不做媒体解析
  if (out.type === 'mp_multi' || Array.isArray(out.articles)) {
    const arts = Array.isArray(content.articles) ? content.articles : [];
    if (!arts.length) throw new Error('多图文至少需要 1 篇');
    if (arts.length > 8) throw new Error('一次最多 8 篇');
    out.articles = arts.map((a) => ({ ...a }));
    return out;
  }
  if (out.type === 'article') {
    if (content.cover) out.cover = await resolve(content.cover);
    return out;
  }
  if (content.video) out.video = await resolve(content.video);
  if (Array.isArray(content.images)) out.images = await Promise.all(content.images.map(resolve));
  if (content.cover) out.cover = await resolve(content.cover);
  // 基本校验
  if (out.video && !VIDEO_EXT.includes(extOf(out.video))) {
    throw new Error('视频格式不支持: ' + path.basename(out.video));
  }
  if (out.images) {
    for (const im of out.images) {
      if (!IMAGE_EXT.includes(extOf(im))) throw new Error('图片格式不支持: ' + path.basename(im));
    }
  }
  if (out.type !== 'image' && !out.video) throw new Error('缺少视频文件');
  if (out.type === 'image' && (!out.images || !out.images.length)) throw new Error('缺少图片文件');
  return out;
}

module.exports = { prepare, resolve, MEDIA };
