'use strict';
/**
 * 账号与会话存储
 * - data/accounts.json  账号索引（不含敏感 cookie）
 * - data/secrets/<id>.enc  cookie + localStorage 的 AES-256-GCM 密文
 * - profiles/<id>/      每个账号独立 Chrome profile（等同蚁小二的 Partitions/auth-<uid>）
 */
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const ROOT = path.resolve(__dirname, '..');
const DATA = path.join(ROOT, 'data');
const SECRETS = path.join(DATA, 'secrets');
const PROFILES = path.join(ROOT, 'profiles');
const ACCOUNTS_FILE = path.join(DATA, 'accounts.json');
const TASKS_FILE = path.join(DATA, 'tasks.json');

for (const d of [DATA, SECRETS, PROFILES]) fs.mkdirSync(d, { recursive: true });

function getKey() {
  const kf = path.join(DATA, '.key');
  if (!fs.existsSync(kf)) {
    fs.writeFileSync(kf, crypto.randomBytes(32), { mode: 0o600 });
  }
  return fs.readFileSync(kf);
}

function encrypt(obj) {
  const iv = crypto.randomBytes(12);
  const c = crypto.createCipheriv('aes-256-gcm', getKey(), iv);
  const buf = Buffer.concat([c.update(JSON.stringify(obj), 'utf8'), c.final()]);
  return Buffer.concat([iv, c.getAuthTag(), buf]);
}

function decrypt(buf) {
  const iv = buf.subarray(0, 12);
  const tag = buf.subarray(12, 28);
  const d = crypto.createDecipheriv('aes-256-gcm', getKey(), iv);
  d.setAuthTag(tag);
  return JSON.parse(Buffer.concat([d.update(buf.subarray(28)), d.final()]).toString('utf8'));
}

function readJson(file, def) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return def; }
}
function writeJson(file, obj) {
  const tmp = file + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2));
  fs.renameSync(tmp, file);
}

const PLATFORM_LABEL = {
  douyin: '抖音',
  xiaohongshu: '小红书',
  channels: '视频号',
  wechat_mp: '公众号',
  kuaishou: '快手',
  bilibili: 'B站',
};

class Store {
  constructor() {
    this.accounts = readJson(ACCOUNTS_FILE, []);
    this.tasks = readJson(TASKS_FILE, []);
  }

  saveAccounts() { writeJson(ACCOUNTS_FILE, this.accounts); }
  saveTasks() { writeJson(TASKS_FILE, this.tasks); }

  list(platform) {
    return platform ? this.accounts.filter((a) => a.platform === platform) : this.accounts;
  }

  get(id) { return this.accounts.find((a) => a.id === id); }

  profileDir(id) { return path.join(PROFILES, id); }

  add({ platform, uid, nickname, avatar, cookies, localStorage }) {
    const safeUid = String(uid || '').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 48);
    const id = `${platform}-${safeUid || crypto.randomBytes(4).toString('hex')}`;
    let acc = this.get(id);
    const now = Date.now();
    if (!acc) {
      acc = { id, platform, uid: uid || '', nickname: nickname || '', avatar: avatar || '', createdAt: now, status: 'ok', publishCount: 0 };
      this.accounts.push(acc);
    }
    acc.nickname = nickname || acc.nickname;
    acc.avatar = avatar || acc.avatar;
    acc.uid = uid || acc.uid;
    acc.updatedAt = now;
    acc.cookieCount = cookies ? cookies.length : acc.cookieCount;
    if (cookies) {
      fs.writeFileSync(path.join(SECRETS, id + '.enc'), encrypt({ cookies, localStorage: localStorage || null, savedAt: now }));
    }
    this.saveAccounts();
    return acc;
  }

  secrets(id) {
    const f = path.join(SECRETS, id + '.enc');
    if (!fs.existsSync(f)) return null;
    try { return decrypt(fs.readFileSync(f)); } catch { return null; }
  }

  remove(id) {
    this.accounts = this.accounts.filter((a) => a.id !== id);
    this.saveAccounts();
    const ss = path.join(SECRETS, id + '.enc');
    if (fs.existsSync(ss)) fs.unlinkSync(ss);
    const pd = this.profileDir(id);
    if (fs.existsSync(pd)) fs.rmSync(pd, { recursive: true, force: true });
  }

  touch(id, patch = {}) {
    const a = this.get(id);
    if (!a) return;
    Object.assign(a, patch, { updatedAt: Date.now() });
    this.saveAccounts();
  }

  addTask(t) {
    const task = {
      id: 't' + Date.now().toString(36) + crypto.randomBytes(2).toString('hex'),
      createdAt: Date.now(),
      status: 'queued',
      ...t,
    };
    this.tasks.unshift(task);
    this.tasks = this.tasks.slice(0, 300);
    this.saveTasks();
    return task;
  }

  updateTask(id, patch) {
    const t = this.tasks.find((x) => x.id === id);
    if (!t) return null;
    Object.assign(t, patch);
    this.saveTasks();
    return t;
  }
}

const instance = new Store();

module.exports = { Store, store: instance, PLATFORM_LABEL, ROOT, DATA, PROFILES };
