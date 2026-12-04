# 每天的数据怎么进来

看板上的粉丝、阅读、涨粉，都来自你自己灌进去的数据。这篇讲三件事：**数据从哪来、怎么变成看板要的格式、怎么让它每天自动跑**。

---

## 先说清楚一个前提

**这个仓库里没有采集器。**

不是漏了，是刻意的。原因三条：

- 小红书要 `x-s` 签名、抖音要 `a_bogus`，算法随版本变，写死的爬虫两周就烂
- 数据都在登录后的后台里，接口要资质
- 后台改个版，选择器全废

所以采集这一步，要么你用智能体开浏览器读，要么从平台导出，要么手工抄。这篇把三条路都写清楚，你挑一条。

---

## 三条路，先看选哪条

| 路线 | 每天耗时 | 需要什么 | 适合 |
|---|---|---|---|
| **手工整理** | 5–10 分钟 | 什么都不要 | 1–3 个账号，刚开始 |
| **平台导出 → 转换** | 2–3 分钟 | Excel，一条命令 | 3–8 个账号，不想折腾 |
| **智能体自动** | 0（全自动） | WorkBuddy 之类能开浏览器的 | 账号多、要每天跑 |

三条路最后都汇到同一个地方：`dashboard/data/daily/日期.json`。

---

## 路线 1：手工整理（最快开始）

### 第 1 步：每天抄这几个数

打开各平台后台，记下：

| 记什么 | 从哪看 |
|---|---|
| 粉丝总数 | 公众号首页 / 小红书创作中心 / 抖音创作者中心 |
| 当天涨了多少 | 同上，一般有「昨日新增」 |
| 每篇的阅读、点赞、评论、收藏 | 内容分析页 |

### 第 2 步：写成 JSON

在 `dashboard/data/daily/` 下新建 `2026-12-03.json`（日期换成你要记的那天）：

```json
{
  "date": "2026-12-03",
  "accounts": [
    {
      "accountId": "mp_main",
      "platform": "wechat_mp",
      "accountName": "我的公众号",
      "fansTotal": 86420,
      "fansNet": 135,
      "postCount": 1,
      "contents": [
        {
          "id": "20261203-1",
          "title": "今天的文章标题",
          "publishTime": "2026-12-03 09:15",
          "type": "article",
          "views": 1820,
          "likes": 42,
          "comments": 7,
          "collects": 33,
          "shares": 18,
          "follows": 9
        }
      ]
    }
  ]
}
```

三个容易填错的地方：

- `fansTotal` 是**累计总数**，不是当天新增
- `accountId` 每天必须**一模一样**（用 `mp_main` 就一直用它），改了就变成两个账号
- `platform` 只能是 `wechat_mp` / `channels` / `xiaohongshu` / `douyin` / `zhihu`

### 第 3 步：汇总

```
python dashboard/scripts/build_data.py
```

然后刷新页面。

---

## 路线 2：平台导出 → 一条命令转换（推荐大多数人）

各平台后台都能导出 Excel/CSV，比手抄快，也不用碰浏览器自动化。

### 第 1 步：从平台导出

| 平台 | 导出位置 |
|---|---|
| 公众号 | 内容分析 → 图文分析 → 导出 |
| 小红书 | 创作中心 → 数据中心 → 导出 |
| 抖音 | 创作者中心 → 数据概览 → 导出 |
| 视频号 | 助手 → 数据中心 |
| 知乎 | 创作中心 → 内容分析 |

导出的一般是 `.xlsx`。**在 Excel 里「另存为 → CSV UTF-8」**，因为脚本读 CSV。

### 第 2 步：把表头改成这些名字

脚本认这些列名（中英文都行，缺的列可以没有）：

```
title / 标题          ← 必须有
views / 阅读数
likes / 点赞数
comments / 评论数
collects / 收藏数
shares / 分享数
follows / 新增粉丝
publishTime / 发布时间
url / 原文链接
```

不用改顺序，只要表头名字对得上。常见别名（`阅读` `播放量` `赞` `转发数` `涨粉数`）脚本也认。

### 第 3 步：跑一条命令

```
python scripts/import_csv.py --csv 导出.csv --date 2026-12-03 --account-id mp_main --platform wechat_mp --account-name 我的公众号 --fans 86420 --fans-net 135
```

参数说明：

| 参数 | 填什么 |
|---|---|
| `--csv` | 导出的 CSV 路径 |
| `--date` | 数据是哪天的，`YYYY-MM-DD` |
| `--account-id` | 账号唯一标识，固定不变，如 `mp_main` |
| `--platform` | `wechat_mp` / `channels` / `xiaohongshu` / `douyin` / `zhihu` |
| `--account-name` | 显示名 |
| `--fans` | 当天粉丝**总数** |
| `--fans-net` | 当天净增（不填就留空） |
| `--dry-run` | 只预览不写文件，第一次建议加上 |

想先看会生成什么：

```
python scripts/import_csv.py --csv 导出.csv --date 2026-12-03 --account-id mp_main --platform wechat_mp --account-name 我的号 --fans 86420 --dry-run
```

**你会看到**：

```
用 utf-8-sig 读取，共 2 行数据
识别到的列：collects, comments, likes, publishTime, shares, title, url, views
账号：我的公众号（公众号）
粉丝：86420  |  作品：2 条  |  阅读合计：2760
已写入：...\dashboard\data\daily\2026-12-03.json
下一步：python dashboard/scripts/build_data.py
```

同一天跑多次没关系：同 `--account-id` 的旧记录会被替换，其他账号保留。

### 第 4 步：汇总 + 刷新

```
python dashboard/scripts/build_data.py
```

刷新页面。

### 每天嫌麻烦？做成双击运行的 bat

在项目根目录新建 `导入数据.bat`，内容：

```bat
@echo off
chcp 65001 >nul
cd /d %~dp0
echo 把导出的 CSV 放到这个文件夹，文件名改成 data.csv
echo 日期请改成你要导入的那天（下面这行的 2026-12-03）
pause

python scripts/import_csv.py --csv data.csv --date 2026-12-03 --account-id mp_main --platform wechat_mp --account-name 我的公众号 --fans 86420
python dashboard/scripts/build_data.py

echo.
echo 完成，去界面刷新首页
pause
```

以后每天：导出 → 改名 `data.csv` → 双击 bat → 改一下日期和粉丝数 → 刷新页面。

---

## 路线 3：智能体自动采集（全自动）

如果你用 WorkBuddy、Claude Code 这类能操作浏览器的智能体，可以让它每天自动跑完整套。

### 它需要做什么

```
1. 打开已登录的浏览器（Chrome/Edge 都行，你自己先登录好各平台）
2. 逐个后台读数字：粉丝总数、当日净增、每篇的阅读/赞/藏/评
3. 写成 dashboard/data/daily/YYYY-MM-DD.json（格式同路线 1）
4. 跑 python dashboard/scripts/build_data.py
5. 汇报：今天采了几个账号、有没有失败
```

### 怎么配（以 WorkBuddy 为例）

在 WorkBuddy 里新建一个**定时任务**，时间设成每天 08:40，提示词写清楚这几件事：

```
每天早上帮我采集新媒体数据，步骤如下：

1. 用已登录的浏览器打开这三个后台：
   - 公众号 mp.weixin.qq.com（账号：我的公众号）
   - 小红书 creator.xiaohongshu.com（账号：我的小红书）
   - 抖音 creator.douyin.com（账号：我的抖音）
2. 读出每个账号的：粉丝总数、昨日新增粉丝、昨日发布内容的标题/阅读/点赞/评论/收藏
3. 写成 JSON 放到 D:\newmedia-workbench\dashboard\data\daily\当天日期.json
   格式参考 D:\newmedia-workbench\docs\data-collection.md 里的样例
   accountId 固定用：mp_main / xhs_main / dy_main
4. 执行 python dashboard/scripts/build_data.py
5. 告诉我：采到几个账号、各多少条内容、有没有失败的

注意：
- 采不到的数字写 null，不要写 0
- 不要关我的浏览器窗口
- 如果哪个后台需要重新登录，停下来告诉我
```

### 三个要点

1. **登录态是前提**：智能体不会替你登录，你得先在各平台后台登录好
2. **让它写文件**：不要让它在聊天里报数字，要它写进 `daily/`，否则第二天又得重来
3. **`accountId` 固定**：第一次就定好，之后每天用同一个，否则账号会被拆成多个

---

## 路线 4：自己写采集脚本

会写代码的话，最可控。用 Playwright 打开已登录的浏览器，读页面数字。

骨架（关键点都标了）：

```python
from playwright.sync_api import sync_playwright
import json, datetime, os

PROFILE = r'C:\Users\你\edge-profile'   # 持久化 profile，保住登录态
OUT = r'D:\newmedia-workbench\dashboard\data\daily'

with sync_playwright() as pw:
    # 关键：用 launch_persistent_context，不要每次注入 cookie
    ctx = pw.chromium.launch_persistent_context(
        PROFILE, channel='msedge', headless=False,
        args=['--window-position=-3200,-3200'])   # 离屏，不打扰自己

    pg = ctx.pages[0] if ctx.pages else ctx.new_page()
    pg.goto('https://mp.weixin.qq.com/', wait_until='domcontentloaded')
    pg.wait_for_timeout(3000)

    # 读数字：选择器要按当前页面调，这里是示意
    fans = pg.inner_text('选择器指向粉丝总数')
    net = pg.inner_text('选择器指向昨日新增')

    # 采不到就写 None，别写 0
    today = datetime.date.today().isoformat()
    data = {
        'date': today,
        'accounts': [{
            'accountId': 'mp_main', 'platform': 'wechat_mp',
            'accountName': '我的公众号',
            'fansTotal': int(fans.replace(',', '')) if fans else None,
            'fansNet': int(net) if net else None,
            'postCount': 0, 'contents': []
        }],
        'meta': {'sources': {'wechat_mp': 'script'}, 'warnings': [], 'isFinal': True}
    }
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, today + '.json'), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    ctx.close()
```

四个坑：

- 必须 `launch_persistent_context`，每次新建 context 注入 cookie 会被判异常登录
- 单线程 + 加延时，并发会触发风控
- 采不到写 `None`，写 `0` 会被当成「真的没涨」
- 窗口加 `--window-position=-3200,-3200`，别弹到屏幕中间

---

## 定时任务怎么设（Windows）

不管你走哪条路线，都可以让 Windows 每天自动跑一次。

### 第 1 步：先做一个 bat

在项目根目录新建 `每日任务.bat`：

```bat
@echo off
chcp 65001 >nul
cd /d %~dp0

REM 1) 采集（有脚本就放开这一行，没有就跳过）
REM python my_collect.py

REM 2) 汇总成看板数据
python dashboard/scripts/build_data.py

REM 3) 记一笔日志，方便排查
echo %date% %time% done >> task.log
```

先**双击试一次**，确认能跑通、`task.log` 里有记录。跑不通就别设定时任务，先把这步解决。

### 第 2 步：设进任务计划程序

1. 按 `Win` 键，搜「**任务计划程序**」，打开
2. 右侧点「**创建基本任务**」
3. 名称填 `新媒体数据采集` → 下一步
4. 触发器选「**每天**」→ 下一步 → 开始时间填 `08:40` → 下一步
5. 操作选「**启动程序**」→ 下一步
6. 三个框这样填：
   - **程序或脚本**：`D:\newmedia-workbench\每日任务.bat`（换成你的实际路径）
   - **添加参数**：留空
   - **起始于**：`D:\newmedia-workbench`（**这一项必须填，否则相对路径全废**）
7. 下一步 → 完成

### 第 3 步：验证

在任务计划程序里找到这个任务 → 右键 → **运行**。然后看项目目录下的 `task.log` 有没有新增一行。

有 → 成功。没有 → 右键任务 → 查看「上次运行结果」，或者把 bat 双击跑一次看报什么错。

### 如果电脑那时是关机/睡眠

任务计划程序默认错过就不补。改一下：任务属性 → 「条件」标签 → 取消「只有在计算机使用交流电源时才启动」；「设置」标签 → 勾「如果错过计划开始时间，尽快启动任务」。

---

## 怎么替换掉示例数据

第一次跑 `make_sample_data.py` 是为了让你看到界面。换成真实数据要三步：

### 第 1 步：清掉示例

```
python dashboard/scripts/make_sample_data.py --clean
```

**你会看到**：`已清空 7 个旧快照`

### 第 2 步：放进真实数据

按上面任意一条路线，生成 `dashboard/data/daily/2026-12-03.json` 这类文件。

确认文件在：

```
dir dashboard\data\daily
```

应该看到你放的文件，不再有 `2026-11-27.json` ~ `2026-12-03.json` 那批演示数据。

### 第 3 步：汇总并确认

```
python dashboard/scripts/build_data.py
```

**你会看到**：

```
已读入 N 个 daily 快照作为底稿
days=N
```text
N 等于你放的文件数。

刷新页面。如果这时首页显示「还没数据」，检查两件事：

- 文件是不是放在 `dashboard/data/daily/`（不是 `data/daily/`）
- `date` 字段和文件名是否一致

---

## 每天的实际流程（串起来）

```
早上 08:40  定时任务自动跑
              ↓
            采集脚本 / 智能体读各平台后台
              ↓
            写入 dashboard/data/daily/今天.json
              ↓
            build_data.py 汇总
              ↓
09:00 你打开界面
      首页：昨天涨了多少、哪篇跑得好
      数据看板：趋势、榜单、平台对比
              ↓
      选题灵感挑题目 → 内容制作排版出图 → 内容发布同步草稿
```

---

## 排查

| 现象 | 原因 | 解决 |
|---|---|---|
| 页面刷新后还是没数据 | 没跑 `build_data.py` | 跑一次 |
| `days=0` | daily 目录里没有合法 JSON | `dir dashboard\data\daily` 看文件在不在 |
| 某天数据不见了 | `date` 格式不对，或超出 9 天窗口 | 改成 `YYYY-MM-DD`；只保留最近 9 天内的 |
| 账号变成两个 | `accountId` 换了 | 固定用同一个 ID，把旧的那条删掉 |
| 粉丝曲线跳变 | `fansTotal` 填成了当天新增 | 填累计总数 |
| 定时任务没跑 | 「起始于」没填 | 编辑任务，把这个字段补上 |
| 定时任务跑了但没数据 | bat 里采集那行被注释了 | 打开 bat 检查 |

跑 `python check_env.py` 能看到「看板数据：已生成 / 未生成」，也有帮助。
