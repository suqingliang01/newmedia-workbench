'use strict';
/**
 * 文件上传：拦截系统文件选择框，直接把文件喂给页面（不弹窗、不模拟路径输入）
 */
const { sleep, rand } = require('./human');

/**
 * @param page  CDP Page
 * @param opts.trigger   async () => void  触发上传界面的动作（点"上传视频"按钮等）
 * @param opts.files     string[]  绝对路径
 * @param opts.inputSelector  兜底用的 input[type=file] 选择器
 */
async function uploadFile(page, { trigger, files, inputSelector = 'input[type=file]', timeout = 15000 } = {}) {
  // 1) 优先直接塞：页面里通常有隐藏的 file input，直接赋值就不会弹任何系统对话框
  try {
    const doc = await page.send('DOM.getDocument', { depth: -1, pierce: true });
    const q = await page.send('DOM.querySelector', { nodeId: doc.root.nodeId, selector: inputSelector });
    if (q.nodeId) {
      await page.send('DOM.setFileInputFiles', { nodeId: q.nodeId, files });
      await sleep(rand(700, 1300));
      return { via: 'input-direct' };
    }
  } catch {}

  // 2) 没有现成 input 才去点，点之前必须把文件选择框拦住
  await page.send('Page.setInterceptFileChooserDialog', { enabled: true }).catch(() => {});
  let chooser = null;
  const waitChooser = new Promise((resolve) => {
    const off = page.on('Page.fileChooserOpened', (p) => { chooser = p; off(); resolve(p); });
    setTimeout(() => { off(); resolve(null); }, timeout);
  });

  if (trigger) {
    await trigger();
  }
  const ev = await waitChooser;

  if (ev && (ev.backendNodeId || ev.nodeId)) {
    const params = { files };
    if (ev.backendNodeId) params.backendNodeId = ev.backendNodeId;
    else params.nodeId = ev.nodeId;
    await page.send('DOM.setFileInputFiles', params);
    return { via: 'fileChooser' };
  }

  // 3) 最后再找一次（有些页面点击后才创建 input）
  await sleep(1500);
  const doc = await page.send('DOM.getDocument', { depth: -1, pierce: true });
  const q = await page.send('DOM.querySelector', { nodeId: doc.root.nodeId, selector: inputSelector });
  if (!q.nodeId) throw new Error('未找到上传入口（fileChooser 与 ' + inputSelector + ' 均失败）');
  await page.send('DOM.setFileInputFiles', { nodeId: q.nodeId, files });
  return { via: 'input' };
}

/** 等待文件上传/转码完成：靠页面上的进度文案或按钮状态判断 */
async function waitUploadDone(page, { doneExpr, failExpr, timeout = 600000, onTick } = {}) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    if (failExpr) {
      const bad = await page.eval(`(()=>{try{return !!(${failExpr})}catch(e){return false}})()`).catch(() => false);
      if (bad) throw new Error('上传失败（页面提示失败状态）');
    }
    const ok = await page.eval(`(()=>{try{return !!(${doneExpr})}catch(e){return false}})()`).catch(() => false);
    if (ok) return true;
    if (onTick) { try { onTick(Math.round((Date.now() - t0) / 1000)); } catch {} }
    await sleep(rand(1500, 2600));
  }
  throw new Error('上传/转码超时');
}

module.exports = { uploadFile, waitUploadDone };
