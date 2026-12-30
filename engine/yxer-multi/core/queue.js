'use strict';
/**
 * 发布队列：全局串行 + 拟人间隔
 * 平台风控看的是"发布频率与节奏"，所以这里不是并发刷——
 * 每个账号之间随机停顿（默认 3~10 分钟），偶尔一次长歇，和人手发完全一致。
 */
const { store, DATA } = require('./store');
const { ADAPTERS } = require('../platforms');
const { prepare } = require('./media');
const { SessionManager, waitLogin } = require('./session');
const { sleep, rand, randInt } = require('./human');

class Publisher {
  constructor() {
    this.sessions = new SessionManager();
    this.queue = [];
    this.running = false;
    this.current = null;
    this.logs = [];
    setInterval(() => this.sessions.reap(), 60 * 1000);
  }

  log(msg, taskId) {
    const line = { at: Date.now(), msg, taskId };
    this.logs.push(line);
    if (this.logs.length > 500) this.logs.shift();
    console.log(`[${new Date(line.at).toLocaleTimeString('zh-CN')}] ${msg}`);
  }

  enqueue({ accountIds, content, options = {} }) {
    // 去重：同一批账号 + 同一内容已在队列/运行中，就不再重复入队（连点会堆一堆一样的任务）
    try {
      const sig = JSON.stringify({ a: [...accountIds].sort(), c: content || {} });
      const active = [this.current, ...this.queue].filter(Boolean);
      for (const id of active) {
        const t = (store.tasks || []).find((x) => x.id === id);
        if (!t) continue;
        const sig2 = JSON.stringify({ a: [...(t.accountIds || [])].sort(), c: t.content || {} });
        if (sig2 === sig) return { duplicate: true, id: t.id };
      }
    } catch (e) {}

    const task = store.addTask({
      accountIds,
      content,
      options: {
        minGapSec: options.minGapSec ?? 8,
        maxGapSec: options.maxGapSec ?? 15,
        headless: options.headless ?? false,
        dryRun: options.dryRun ?? false,
        stopBeforePublish: options.stopBeforePublish ?? false,
      },
      results: accountIds.map((id) => {
        const a = store.get(id);
        return { accountId: id, platform: a?.platform || '', nickname: a?.nickname || '', status: 'pending' };
      }),
    });
    this.queue.push(task.id);
    this.pump();
    return task;
  }

  cancel(id) {
    const q = this.queue.indexOf(id);
    if (q >= 0) { this.queue.splice(q, 1); store.updateTask(id, { status: 'cancelled' }); return true; }
    return false;
  }

  async pump() {
    if (this.running) return;
    this.running = true;
    while (this.queue.length) {
      const id = this.queue.shift();
      const task = store.tasks.find((t) => t.id === id);
      if (!task || task.status === 'cancelled') continue;
      this.current = id;
      try { await this.runTask(task); } catch (e) {
        this.log('任务异常: ' + e.message, id);
        store.updateTask(id, { status: 'failed', error: e.message });
      }
      this.current = null;
    }
    this.running = false;
    // 队列空了不立刻关浏览器：关一次就要重新启动（1-2 分钟），连续发会慢死。
    // 交给 reap()：闲置 10 分钟自动关闭，关闭时 cookie 正常落盘。
    // 进程退出时由 server 的退出钩子统一 closeAll。
  }

  async runTask(task) {
    store.updateTask(task.id, { status: 'running', startedAt: Date.now() });
    this.log(`任务 ${task.id} 开始：${task.results.length} 个账号`, task.id);

    let content;
    try {
      content = await prepare(task.content);
    } catch (e) {
      store.updateTask(task.id, { status: 'failed', error: '素材错误: ' + e.message });
      this.log('素材错误: ' + e.message, task.id);
      return;
    }

    for (let i = 0; i < task.results.length; i++) {
      const r = task.results[i];
      if (task.status === 'cancelled') break;
      const acc = store.get(r.accountId);
      if (!acc) { r.status = 'skipped'; r.error = '账号已删除'; store.saveTasks(); continue; }

      const adapter = ADAPTERS[acc.platform];
      r.status = 'running';
      r.startedAt = Date.now();
      store.saveTasks();
      this.log(`→ ${adapter.name} / ${acc.nickname} 开始发布`, task.id);

      let loginDead = false;
      try {
        if (!task.options.dryRun) {
          const s = await this.sessions.open(acc.id, {
            headless: task.options.headless,
            onLog: (m) => this.log(`  [${acc.nickname}] ${m}`, task.id),
          });
          // 先把页面开到后台首页，再只用只读方式检测（检测本身不改页面）
          // 平台若支持自愈（公众号 cookie 有效但缺 token），交给 ensureLogin 处理，避免白让用户重扫
          // 复用会话时先清掉上一单残留的页面状态，再进首页
          await s.page.goto('about:blank').catch(() => {});
          // 公众号必须从根域进：带 cookie 访问根域会自动跳进带 token 的后台，
          // 直接开 /cgi-bin/home（无 token）会被判「登录超时」，登录有效也会失败
          const startUrl = acc.platform === 'wechat_mp'
            ? (adapter.loginUrl || adapter.homeUrl) : adapter.homeUrl;
          await s.page.goto(startUrl, { timeout: 60000 }).catch(() => {});
          // 轮询等登录态就绪，避免页面慢时误报「登录态失效」
          let alive = await waitLogin(adapter, s.page,
            (m) => this.log(`  [${acc.nickname}] ${m}`, task.id), 25000);
          if (!alive.ok) {
            // 复用会话可能残留在上个页面，重开一次浏览器再判（cookie 在 profile 里，不会掉）
            this.log(`  [${acc.nickname}] 登录检测没通过，重开浏览器再判一次`, task.id);
            try { await this.sessions.close(acc.id); } catch (e) {}
            const s2 = await this.sessions.open(acc.id, { headless: false, onLog: (m) => this.log(`  [${acc.nickname}] ${m}`, task.id) });
            await s2.page.goto(startUrl, { timeout: 60000 }).catch(() => {});
            alive = await waitLogin(adapter, s2.page,
              (m) => this.log(`  [${acc.nickname}] ${m}`, task.id), 30000);
            if (!alive.ok) throw new Error('登录态失效，请重新扫码登录该账号');
          }
          // 登录态可用时顺手同步昵称/头像（扫码时可能没读到）
          if (alive.nickname && alive.nickname !== acc.nickname) {
            store.touch(acc.id, { nickname: alive.nickname, avatar: alive.avatar || acc.avatar });
            this.log(`  昵称同步：${alive.nickname}`, task.id);
          }
          // 类型按平台归一：公众号的「图文」就是贴图(mp_image)，其他平台一律 image
          const pubContent = { ...content, tags: content.tags || content.topics || [] };
          if (acc.platform === 'wechat_mp' && pubContent.type === 'image') pubContent.type = 'mp_image';
          if (acc.platform !== 'wechat_mp' && pubContent.type === 'mp_image') pubContent.type = 'image';

          const res = await adapter.publish(s.page, s.human, pubContent, (m) => this.log(`  [${acc.nickname}] ${m}`, task.id), {
            ...task.options,
            publishNow: !!content.publishNow,
          });
          if (res && res.stopped) {
            r.status = 'preview';
            const f = require('path').join(DATA, `preview_${acc.id}_${Date.now()}.png`);
            await s.page.screenshot(f).catch(() => {});
            r.screenshot = f;
            this.log(`  [${acc.nickname}] 预检完成，截图已存：${f}`, task.id);
          } else {
            r.out = res || {};
            await this.sessions.snapshot(acc.id);
            store.touch(acc.id, { publishCount: (acc.publishCount || 0) + 1, lastPublishAt: Date.now(), status: 'ok' });
            r.status = 'success';
          }
        } else {
          this.log(`  [${acc.nickname}] 演练模式：跳过实际操作`, task.id);
          r.status = 'success';
        }
        r.finishedAt = Date.now();
        store.saveTasks();
        // 预检（填好不发）必须把浏览器留着：页面已经填好、就等人点发布或补正文，
        // 一关就等于这次预检白做了。同时打 manual 标记，躲过 10 分钟闲置回收。
        if (r.status === 'preview') {
          const live = this.sessions.sessions.get(r.accountId);
          if (live) {
            live.manual = true;
            live.lastUsed = Date.now();
            try { if (live.browser && live.browser.showWindow) await live.browser.showWindow(live.page); } catch (e) {}
          }
          this.log(`  [${acc.nickname}] 预检完成，浏览器已保留（切到该窗口即可继续操作）`, task.id);
        } else {
          // 正常发布完就释放浏览器，避免后续脚本（如正文富文本替换）打不开同一个 profile
          try { await this.sessions.close(r.accountId); } catch (e) {}
        }
      } catch (e) {
        r.status = 'failed';
        r.error = e.message;
        r.finishedAt = Date.now();
        this.log(`  [${acc.nickname}] 失败：${e.message}`, task.id);
        if (/登录态失效/.test(e.message)) { store.touch(acc.id, { status: 'expired' }); loginDead = true; }
        // 失败时留现场：截图 + 可点击文本快照，方便定位失效的选择器
        try {
          const s = this.sessions.sessions.get(acc.id);
          if (s) {
            const stamp = Date.now();
            const f = require('path').join(DATA, `fail_${acc.id}_${stamp}.png`);
            await s.page.screenshot(f);
            r.screenshot = f;
            const dump = await s.page.eval(`(() => {
              const btns = [...document.querySelectorAll('button,[role=button],a,li')]
                .map(e => (e.innerText || '').trim()).filter(t => t && t.length < 18);
              return JSON.stringify({
                url: location.href,
                buttons: [...new Set(btns)].slice(0, 80),
                text: (document.body.innerText || '').replace(/\\n{2,}/g, '\\n').slice(0, 1200),
              });
            })()`).catch(() => null);
            if (dump) {
              const df = require('path').join(DATA, `fail_${acc.id}_${stamp}.json`);
              require('fs').writeFileSync(df, dump);
              r.dump = df;
            }
          }
        } catch {}
      }
      store.saveTasks();

      // 间隔只在「同一平台的下一个账号」时才需要；换平台直接走，风控是按平台算的
      const isLast = i === task.results.length - 1;
      const nextAcc = isLast ? null : store.get(task.results[i + 1].accountId);
      const samePlatform = nextAcc && nextAcc.platform === acc.platform;

      if (loginDead) {
        this.log('  该账号未登录，跳过间隔直接处理下一个', task.id);
      } else if (!isLast && samePlatform) {
        // 同平台连发只留几秒缓冲，不再等几分钟（跨平台账号之间本就没有风控关联）
        const total = randInt(task.options.minGapSec, task.options.maxGapSec);
        this.log(`同平台下一个号，歇 ${total} 秒`, task.id);
        const t0 = Date.now();
        while (Date.now() - t0 < total * 1000) {
          if (task.status === 'cancelled') break;
          await sleep(5000);
        }
      } else if (!isLast) {
        const short = randInt(1, 3);
        this.log(`换平台，${short} 秒后开下一个`, task.id);
        await sleep(short * 1000);
      }
    }

    const ok = task.results.filter((x) => x.status === 'success' || x.status === 'preview').length;
    const fail = task.results.filter((x) => x.status === 'failed').length;
    store.updateTask(task.id, {
      status: task.status === 'cancelled' ? 'cancelled' : (fail && !ok ? 'failed' : 'done'),
      finishedAt: Date.now(),
      summary: { ok, fail },
    });
    this.log(`任务 ${task.id} 结束：成功 ${ok} / 失败 ${fail}`, task.id);
  }

  state() {
    return {
      running: this.running,
      current: this.current,
      queueLength: this.queue.length,
      logs: this.logs.slice(-120),
    };
  }
}

module.exports = { Publisher };
