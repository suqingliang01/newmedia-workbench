# 数据看板：数据从哪来、放哪里、什么格式

看板上每个数字都来自**你自己提供的每日快照**。项目不会去偷数据，也不连任何第三方统计服务。

只要你按本文的格式放文件，看板立刻有数。

---

## 一、一句话说清

```
把每日数据写成 JSON，放到 dashboard/data/daily/日期.json
然后执行 python dashboard/scripts/build_data.py
```

数据流向：

```
dashboard/data/daily/2026-12-02.json      ← 你提供（每天一个文件）
        ↓  build_data.py 汇总
dashboard/data/index.json                  ← 脚本生成，前端只读这个
        ↓  服务端 /api/dashboard 与 /data/index.json
数据看板页面（KPI / 趋势 / 平台占比 / 榜单）
```

`daily/*.json` 是唯一的事实来源。删掉 `index.json` 重跑脚本就能重建，不用重新采集。

---

## 二、最快的验证方式：先生成示例

想先看看效果，不用自己造数据：

```bash
python dashboard/scripts/make_sample_data.py        # 生成近 7 天示例
python dashboard/scripts/build_data.py              # 汇总
python server.py                                     # 启动
```

打开 `http://127.0.0.1:8765/` → 数据看板，就能看到 8 个演示账号、7 天趋势。

看完换成自己的：

```bash
python dashboard/scripts/make_sample_data.py --clean   # 清空示例
```

---

## 三、文件放在哪

| 项目 | 值 |
|---|---|
| 目录 | `dashboard/data/daily/` |
| 文件名 | `YYYY-MM-DD.json`，例如 `2026-12-02.json` |
| 编码 | UTF-8 |
| 一天一个文件 | 同一天多个账号写在同一个文件的 `accounts` 数组里 |

日期取**数据所属的那一天**（通常是 T-1，因为平台结算有延迟）。

---

## 四、完整字段说明

一个文件的结构：

```json
{
  "date": "2026-12-02",
  "accounts": [ ...账号数组... ],
  "meta": { ...可选，采集状态... },
  "privateDomainTotal": 93,
  "privateDomainByPlatform": { "wechat_mp": 62, "xiaohongshu": 14 }
}
```

### 4.1 顶层字段

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `date` | ✅ | string | 日期，`YYYY-MM-DD`。**写错格式这天就会被丢掉** |
| `accounts` | ✅ | array | 账号数组，见下 |
| `meta` | 可选 | object | 采集状态，写 `sources` / `warnings` / `isFinal` |
| `privateDomainTotal` | 可选 | number | 当天私域新增总量 |
| `privateDomainByPlatform` | 可选 | object | 按平台拆分的私域量 |

### 4.2 账号对象

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `accountId` | ✅ | string | 唯一 ID，**同一个账号每天必须用它保持一致** |
| `platform` | ✅ | string | 平台枚举，见下表 |
| `accountName` | ✅ | string | 展示名 |
| `fansTotal` | ✅ | number | 当天粉丝总数（累计值，不是增量） |
| `fansNet` | 可选 | number | 当天净增。不填就由前后两天差值算 |
| `fansEstimated` | 可选 | bool | 是否是估算值。`true` 时页面会标注 |
| `postCount` | 可选 | number | 当天发布条数 |
| `privateDomain` | 可选 | number | 当天私域新增 |
| `contents` | 可选 | array | 作品明细，见下 |

**`platform` 只能取这五个值**（写别的会归到「其他」）：

| 值 | 对应平台 |
|---|---|
| `wechat_mp` | 公众号 |
| `channels` | 视频号 |
| `xiaohongshu` | 小红书 |
| `douyin` | 抖音 |
| `zhihu` | 知乎 |

### 4.3 作品对象（contents 里的一项）

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | ✅ | 作品 ID（字符串，避免长数字丢精度） |
| `title` | ✅ | 标题 |
| `publishTime` | ✅ | `YYYY-MM-DD HH:MM` |
| `type` | 可选 | `article` 文章 / `note` 笔记 / `answer` 回答 |
| `views` | ✅ | 阅读 / 播放量 |
| `likes` | 可选 | 点赞 |
| `comments` | 可选 | 评论 |
| `collects` | 可选 | 收藏 |
| `shares` | 可选 | 分享 |
| `follows` | 可选 | 这篇带来的涨粉（有就填，涨粉榜靠它） |
| `url` | 可选 | 原文链接 |

`contents` 可以不填，看板的粉丝/趋势照样有；但「内容明细」「内容榜单」「互动率最高」「涨粉最多」需要它。

---

## 五、可直接复制的完整示例

`dashboard/data/daily/2026-12-02.json`：

```json
{
  "date": "2026-12-02",
  "accounts": [
    {
      "accountId": "mp_main",
      "platform": "wechat_mp",
      "accountName": "我的公众号",
      "fansTotal": 86420,
      "fansNet": 135,
      "fansEstimated": false,
      "postCount": 2,
      "privateDomain": 12,
      "contents": [
        {
          "id": "100000000000000001",
          "title": "这篇文章的标题",
          "publishTime": "2026-12-02 09:15",
          "type": "article",
          "views": 1820,
          "likes": 42,
          "comments": 7,
          "collects": 33,
          "shares": 18,
          "follows": 9,
          "url": "https://mp.weixin.qq.com/s/xxxxx"
        }
      ]
    },
    {
      "accountId": "xhs_main",
      "platform": "xiaohongshu",
      "accountName": "我的小红书",
      "fansTotal": 12860,
      "fansNet": 46,
      "postCount": 1,
      "contents": [
        {
          "id": "670000000000000002",
          "title": "小红书笔记标题",
          "publishTime": "2026-12-02 20:30",
          "type": "note",
          "views": 9400,
          "likes": 380,
          "comments": 26,
          "collects": 210,
          "shares": 45,
          "follows": 31
        }
      ]
    }
  ],
  "meta": {
    "sources": { "wechat_mp": "ok", "xiaohongshu": "ok" },
    "warnings": [],
    "isFinal": true
  },
  "privateDomainTotal": 12,
  "privateDomainByPlatform": { "wechat_mp": 12 }
}
```

复制这份，改数字，就是一个可用的日子。一天一个文件，想要 7 天趋势就放 7 个。

---

## 六、三种拿到数据的方式

### 方式 A：手工整理（最省事，适合账号少的）

1. 每天打开各平台后台，抄下粉丝数和当天作品数据
2. 按上面的模板写进 `dashboard/data/daily/YYYY-MM-DD.json`
3. 跑一次 `build_data.py`

一个账号一天约 1 分钟。账号少于 5 个时，这比写脚本划算。

### 方式 B：从平台导出再转换

各平台后台大多能导出 Excel/CSV：

- 公众号：内容分析 → 导出
- 小红书：创作中心 → 数据中心 → 导出
- 抖音：创作者中心 → 数据概览 → 导出
- 视频号：助手 → 数据中心
- 知乎：创作中心 → 内容分析

导出后写一个几行的转换脚本，把列名映射到本文的字段，输出 JSON 即可。字段对不上就留空，页面会显示 `—`。

### 方式 C：自己写采集脚本（账号多、要自动化）

用 Playwright 打开已登录的后台，读页面上的数字，拼成 JSON 写进 `daily/`。

要点：

- 用 `launch_persistent_context` 保存登录态，别每次注入 cookie
- 单线程、加延时，别把平台惹毛
- 采不到就写 `null`，**不要写 0** —— 0 和没有是两回事
- 采集完先自己 `json.load` 一遍，确认能解析再放进 daily

---

## 七、常见错误

| 现象 | 原因 | 解决 |
|---|---|---|
| 看板一直显示「暂无数据」 | 没跑 `build_data.py`，或文件不在 `dashboard/data/daily/` | 跑脚本，确认路径 |
| 某一天的数据不见了 | `date` 格式不是 `YYYY-MM-DD`，或文件名和 date 不一致 | 两者都改成标准格式 |
| 账号多出来一个重复的 | `accountId` 每天不一样（比如用了名字） | 固定用同一个 ID |
| 粉丝曲线突然跳变 | `fansTotal` 填成了「当天新增」而不是「累计总数」 | 填累计值 |
| 平台显示成英文乱码 | `platform` 值写错（比如写了 `wechat`） | 用本文表格里的五个枚举值 |
| 互动率显示 100%+ | 阅读量取错字段（把点赞当阅读） | 检查 `views` 是不是真的阅读量 |
| 涨粉榜空着 | 作品没有 `follows` 字段 | 补上每篇带来的涨粉数 |

---

## 八、口径规矩（写在代码里，不靠自觉）

这些不是建议，是已经写进程序的处理方式：

1. **默认 T-1**：`FLOOR` 只保留最近 9 天，今天的数据不参与终值统计
2. **缺失标 `—`，不写 0**：没采到和真的是 0 显示不一样
3. **比率要体检**：互动率 =（赞+评+藏+转）÷ 阅读；阅读小于 100 的作品不参与排名
4. **同一天多账号先求和**：两个公众号当天的粉丝要相加，不能当两天算，否则 7 日净增会放大几十倍

这四条是踩过坑之后写死的。

---

## 九、验证清单

放完数据，按顺序确认：

```bash
# 1. 文件在不在
ls dashboard/data/daily/

# 2. 能不能解析（打印天数与账号数）
python -c "import json,glob;[print(f, len(json.load(open(f,encoding='utf-8'))['accounts'])) for f in sorted(glob.glob('dashboard/data/daily/*.json'))]"

# 3. 汇总
python dashboard/scripts/build_data.py

# 4. 看结果
python -c "import json;d=json.load(open('dashboard/data/index.json',encoding='utf-8'));print('天数',len(d['days']))"
```

四步都过，页面就有数了。
