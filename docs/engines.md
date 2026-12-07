# 内置引擎说明

这个仓库不是「只有界面、功能靠你自己拼」的空壳。三个关键组件都已经在里面：

| 组件 | 位置 | 作用 | 前置条件 |
|---|---|---|---|
| 套图渲染 | `skills/xiaohongshu-carousel/` | 3:4 套图分页与出图 | Python + `pillow` |
| 发布引擎 | `engine/yxer-multi/` | 公众号/小红书/抖音自动发布 | Node.js 16+ |
| 选题数据源 | 外部 `lark-cli` | 读飞书多维表 | Node.js + 飞书账号 |

前两个随仓库提供，**clone 下来就在**。第三个是飞书官方的命令行工具，属于第三方软件，需要你自己装一次（步骤在下面）。

---

## 一、套图渲染（已内置）

**位置**：`skills/xiaohongshu-carousel/`

**它做什么**：把一段文案按填充率切页，渲染成 1080×1440 的 PNG。

**需要什么**

```bash
python -m pip install pillow
```

字体用系统自带的（Windows 微软雅黑 / macOS 苹方 / Linux 思源黑体）。如果出图文字是方块，说明字体缺失，装一个中文字体即可。

**验证**

```bash
python skills/xiaohongshu-carousel/scripts/generate.py --help
```

能打印帮助就说明可用。接着在界面「内容制作 → 3:4 套图」粘贴文案，点生成。

**出图在哪**：`out/cards/`

---

## 二、发布引擎（已内置）

**位置**：`engine/yxer-multi/`

**它做什么**：起一个本地 HTTP 服务（默认 3210），用 CDP 驱动浏览器，把内容发到各平台后台。

**需要什么**

1. **Node.js 16 或更高**（只用内置模块，**不需要 npm install**）

   ```bash
   node -v
   ```

   没装就去 https://nodejs.org/ 下 LTS 版本。

2. **各平台的登录态**。引擎不会替你登录，它复用浏览器的登录状态：

   - 第一次用某个平台时，界面会弹出浏览器窗口
   - 用手机扫码登录一次
   - 登录态会存在 `engine/yxer-multi/profiles/` 下，之后不用重复登录

**两种启动方式**

主服务会**按需自动拉起**引擎，一般不用手动开。如果自动拉起失败，手动启动：

```bash
cd engine/yxer-multi
node server.js
```

看到这两行就是成功了：

```
  蚁小二复刻版 · 多平台多账号发布引擎
  管理界面: http://127.0.0.1:3211
```

**验证**

```bash
curl http://127.0.0.1:3210/api/state
```

返回 JSON 就说明引擎在跑。主服务启动时的环境自检也会显示「发布引擎在线」。

**换端口**：引擎端口在 `config.json` 里叫 `pub_port`（默认 3210）。改完要重启主服务。

---

## 三、选题数据源：lark-cli（需要自己装）

**为什么不在仓库里**：`lark-cli` 是飞书官方的命令行工具（npm 包 `@larksuite/cli`，约 58 MB）。它是第三方软件，会把整个 Node 运行时和依赖一起打包，塞进仓库既臃肿也没必要 —— 一条命令就能装。

**安装**

```bash
npm install -g @larksuite/cli
```

**登录一次**

```bash
lark-cli login
```

按提示在浏览器里授权。登录态存在你自己的用户目录，不进仓库。

**让程序找到它**

程序通过环境变量 `NMC_CLI_DIR` 找 lark-cli。设置成它所在目录：

```bash
# Windows cmd
set NMC_CLI_DIR=C:\Users\你的用户名\AppData\Roaming\npm

# Windows PowerShell
$env:NMC_CLI_DIR="$env:APPDATA\npm"

# macOS / Linux
export NMC_CLI_DIR=$(npm config get prefix)/bin
```

**验证**

```bash
lark-cli --version
```

有版本号即可。然后在 `config.json` 填飞书表信息：

```json
"feishu": {
  "baseToken": "多维表格 URL 里 /base/ 后面那段",
  "tableId": "?table= 后面那串 tbl..."
}
```

**表结构要求**

选题灵感按列名读数据，表里需要有这些列（少一列就是空）：

| 用途 | 列名 |
|---|---|
| 标题 | `标题` |
| 正文（旧版借鉴的原文来源） | `正文内容` |
| 原文链接（借鉴按它取图） | `笔记链接` |
| 封面 | `视频链接/首图链接` |
| 排序依据 | `点赞数` `收藏数` `评论数` |
| 时间 | `发布时间` |
| 博主 | `博主名称` |

**没有飞书也能跑**：选题页显示空列表并提示，其他功能不受影响。

---

## 四、检查有没有装好

一条命令：

```bash
python check_env.py
```

输出里这三行就是三个组件的状态：

```
--  lark-cli（读飞书表）：未设置环境变量 NMC_CLI_DIR
ok  套图渲染组件：已就位
ok  发布引擎（端口 3210）：在线
```

主服务启动时也会打印同样的信息：

```
  环境自检
  ok   飞书多维表已配置（选题灵感可用；借鉴按链接取图）
  ok   套图渲染组件已就位（3:4 套图可一键出图）
  ok   发布引擎在线（端口 3210，可自动同步草稿）
```

---

## 五、这些东西不该进仓库

| 目录 | 内容 | 为什么排除 |
|---|---|---|
| `engine/yxer-multi/profiles/` | 各平台登录态（cookie） | 这是你自己的账号凭据，提交等于泄露账号 |
| `engine/yxer-multi/data/secrets/` | 引擎保存的凭据 | 同上 |
| `engine/yxer-multi/data/media/` | 上传过的图片 | 体积大且是业务数据 |
| `data/covers/` | 封面缓存 | 可以自动重新下载，没必要提交 |
| `out/` | 产出物 | 是结果不是代码 |

`.gitignore` 里已经排除了。**不要用 `git add -f` 强行加进去。**

---

## 六、常见问题

**Q：不装 Node.js 能用吗？**
能。除了「自动发布」和「读飞书表」，其他功能（排版、出图、看板、历史）都只要 Python。

**Q：发布引擎要装浏览器吗？**
它通过 CDP 连你已有的浏览器，不需要额外下载 Chromium。但如果要用快捷的自动登录，建议装 Playwright 的 chromium：`python -m playwright install chromium`。

**Q：引擎启动后端口 3210 被占用？**
改 `config.json` 的 `pub_port`，或关掉占用端口的程序。启动自检里看到 `HTTPError 404` 就说明端口被别的程序占了。

**Q：扫码登录后还是发不出去？**
检查 `engine/yxer-multi/profiles/` 下有没有生成目录。没有说明登录态没保存成功，重新扫一次，并确认不是无痕窗口。

**Q：套图出图是空白/方块字？**
缺中文字体。Windows 一般自带微软雅黑；Linux 需要 `apt install fonts-noto-cjk`。
