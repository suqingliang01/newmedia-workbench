# 运行报错怎么办

这份文档按「你看到的报错原文」组织。先在表格里找到你那句报错，照做即可。

---

## 第 0 步：先跑一次体检（30 秒）

```bash
python check_env.py
```

它只读不写，会告诉你：Python 版本够不够、依赖装没装、config 有没有、端口占没占、哪些功能因为缺组件不可用。

输出长这样：

```
ok  Python 3.13.14
ok  项目文件完整（server.py / index.html / config.example.json）
--  飞书多维表未配置 → 选题灵感 没有数据（借鉴按链接取图）
ok  依赖 playwright   已安装
--  端口 8765 已被占用 —— 可能已有一个实例在跑
```

**把这段输出整段复制给你的 AI**，说「帮我按这个诊断修」，它能直接给出命令。

---

## 一张表定位问题

| 你看到的报错（原文片段） | 原因 | 怎么办 |
|---|---|---|
| `FileNotFoundError: ...config.json` | 没有配置文件 | 见【场景 1】 |
| `[启动失败] 端口 8765 已被占用` | 已经有一个实例在跑 | 见【场景 2】 |
| `ModuleNotFoundError: No module named 'playwright'` | 没装依赖 | 见【场景 3】 |
| `Executable doesn't exist at ...chromium...` | 装了 playwright 但没装浏览器内核 | 见【场景 4】 |
| `'python' 不是内部或外部命令` | Python 没装或没加 PATH | 见【场景 5】 |
| `lark-cli produced no output ... 91402 NOTEXIST` | 飞书 token 还是占位符 | 见【场景 6】 |
| `没有可用模型（内置配置为空）` | 没填模型接口 | 见【场景 7】 |
| `套图渲染脚本未安装` | 缺套图组件（可选） | 见【场景 8】 |
| `发布引擎未就绪` / `HTTPError 404` | 缺发布引擎（可选） | 见【场景 9】 |
| `dashboard index.json not found` | 没生成看板数据 | 见【场景 10】 |
| `dashboard days is empty` | 看板没有采集数据 | 属正常，页面显示空状态 |
| `UnicodeDecodeError: 'gbk' codec` | Windows 控制台编码 | 见【场景 11】 |
| 页面打开一片空白 / 一直转圈 | 前端拿不到接口 | 见【场景 12】 |
| 双击 `start.bat` 窗口一闪就没了 | 启动失败但窗口关了看不到原因 | 见【场景 13】 |

---

## 场景 1：缺少 config.json

**报错**

```
FileNotFoundError: [Errno 2] No such file or directory: '...\\config.json'
```

**原因**：项目不会把含有私人配置的 `config.json` 提交到仓库，需要自己生成。

**解决**

```bash
# Windows
copy config.example.json config.json
# macOS / Linux
cp config.example.json config.json
```

新版已做兼容：**直接 `python server.py` 会自动从模板生成一份并打印提示**。上面命令只是手动方式。

生成后里面是占位符（`YOUR_FEISHU_BASE_TOKEN`），界面能正常打开，只是选题类数据为空。

---

## 场景 2：端口被占用

**报错**

```
[启动失败] 端口 8765 已被占用：[WinError 10048] ...
```

**原因**：多半是已经开了一个（浏览器标签可能还开着）。

**解决**，三选一：

1. 直接打开 http://127.0.0.1:8765/ —— 服务其实在跑
2. 关掉旧进程：先用 `netstat -ano | findstr :8765` 查到 PID，再 `taskkill /F /PID <PID>`
3. 换端口：编辑 `config.json`

   ```json
   { "port": 8766 }
   ```

   然后打开 http://127.0.0.1:8766/

---

## 场景 3：缺少依赖

**报错**

```
ModuleNotFoundError: No module named 'playwright'
```

**原因**：`requirements.txt` 里的包没装。

**解决**

```bash
python -m pip install -r requirements.txt
```

pip 慢或超时，用国内镜像：

```bash
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

核心只需要 `playwright` 和 `pillow`，其他都是可选。

---

## 场景 4：浏览器内核没装

**报错**

```
playwright._impl._errors.Error: Executable doesn't exist at
C:\Users\xxx\AppData\Local\ms-playwright\chromium-xxxx\chrome-win\chrome.exe
```

**原因**：`pip install playwright` 只装了 Python 库，浏览器二进制要单独下载。

**解决**

```bash
python -m playwright install chromium
```

下载约 130 MB。国内网络慢可以先设镜像变量再重试：

```bash
# 命令行窗口（cmd）
set PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright
python -m playwright install chromium
```

**注意**：这个只影响「自动发布」「抓取网页」。不装也能打开界面、写稿、看数据。

---

## 场景 5：找不到 python 命令

**报错**

```
'python' 不是内部或外部命令，也不是可运行的程序
```

或 macOS/Linux 上的 `command not found: python`

**原因**：Python 没装，或装的时候没勾「Add Python to PATH」。

**解决**

1. 确认装没装：`python --version`；不行试 `python3 --version`、`py --version`
2. 没装就去 https://www.python.org/downloads/ 下 3.10 以上版本，安装时**勾选 Add Python to PATH**
3. 已装但 PATH 没配：Windows 搜「环境变量」→ 用户变量 Path → 新建 → 填 Python 安装目录及其 `Scripts` 子目录
4. 临时办法：用绝对路径运行，例如 `C:\Python313\python.exe server.py`

---

## 场景 6：飞书读不到数据

**报错**（服务日志里）

```
RuntimeError: lark-cli produced no output at offset 0; stderr={
  "ok": false, "error": { "code": 91402, "message": "NOTEXIST" } }
```

**原因**：`config.json` 里飞书配置还是占位符，或表 ID 不对。

**解决**

1. 打开 `config.json`，确认这两项是你自己的：

   ```json
   "feishu": {
     "baseToken": "你的多维表格 app_token",
     "tableId": "tblxxxxxxxx"
   }
   ```

2. `baseToken` 在多维表格 URL 里：`https://xxx.feishu.cn/base/YOUR_BASE_TOKEN?table=tblXXXX` 中间那段
3. `tableId` 是 `?table=` 后面那串 `tbl...`
4. 还需要 `lark-cli` 可用，并让程序找到它：设置环境变量 `NMC_CLI_DIR` 指向 lark-cli 所在目录
5. 表里**列名必须对得上**：`标题`、`正文内容`、`笔记链接`、`视频链接/首图链接`、`点赞数`、`收藏数`、`评论数`。少一列，对应字段就是空的

**没有飞书也不影响**：选题页显示空列表并给出提示，其他功能正常。

---

## 场景 7：没有可用模型

**报错**

```
RuntimeError: 没有可用模型（内置配置为空）
```

**影响的功能**：公众号选题生成、文章排版、视频口播、爆款拆解。

**解决**

打开界面 → 左侧 **AI 设置** → 填三项：

| 字段 | 填什么 | 例子 |
|---|---|---|
| 接口地址 baseUrl | 任意 OpenAI 兼容地址，**要带 /v1** | `https://api.deepseek.com/v1` |
| 密钥 apiKey | 你的 key | `sk-...` |
| 模型 model | 模型名 | `deepseek-chat` |

点「自检」，通过后这些功能立刻可用。

**只用本地模板不用模型也行**：文章排版的模板在本地生成，不走模型；只有「把素材整理成成稿」那一步需要。

---

## 场景 8：套图渲染组件缺失

**报错**

```
RuntimeError: 套图渲染脚本未安装（skills/xiaohongshu-carousel）...
```

**原因**：3:4 套图依赖独立的出图脚本（约 200 行 Python + 字体文件），不在本仓库里。

**解决**

- 想用自动出图：把组件放到 `skills/xiaohongshu-carousel/`，确保 `scripts/generate.py` 存在
- 不想装：卡片上的「复制文案」照样能把分好页的文本复制出来，粘到任何设计工具排

**这不是 bug**，是刻意留的可选组件——出图依赖字体和排版环境，塞进主仓库会让 clone 体积和兼容性都变差。

---

## 场景 9：发布引擎不可用

**报错**

```
发布引擎未就绪（目录：...）
```

或

```
HTTPError: HTTP Error 404: Not Found（端口 3210 上有服务，但没有这个接口）
```

**原因**：公众号/小红书/抖音的自动发布依赖独立的本地引擎（浏览器自动化驱动已登录的账号）。它同样不在本仓库。

**解决**

- 手动发布：用「复制到公众号」按钮复制，粘进后台，排版不会丢
- 自动发布：需要该引擎 + 各平台已登录的浏览器配置

**看到 404 那句**说明 3210 端口被别的程序占了：改 `config.json` 里的 `pub_port`，或关掉占端口的程序。

---

## 场景 10：看板没有数据

**报错**

```
RuntimeError: dashboard index.json not found, tried: ...
```

**原因**：看板读的是汇总文件，需要先由脚本生成。

**解决**

```bash
python dashboard/scripts/build_data.py
```

它读 `dashboard/data/daily/*.json`（每日快照）并生成 `dashboard/data/index.json`。

**没有采集数据是正常的**：生成出来 `days: 0`，页面显示空状态而非报错。要真实数据，得先有各平台的每日快照。

---

## 场景 11：Windows 编码报错

**报错**

```
UnicodeDecodeError: 'gbk' codec can't decode byte 0x?? in position ??: illegal multibyte sequence
```

或中文全变成 `????` / 乱码

**原因**：Windows 控制台默认 GBK，读 UTF-8 内容就报错。

**解决**

```bash
chcp 65001
set PYTHONUTF8=1
python server.py
```

`start.bat` 里已内置 `chcp 65001`，双击启动一般不会有这个问题。

---

## 场景 12：页面打开是空白 / 一直转圈

**排查顺序**

1. **看终端**：服务窗口有没有报错？有没有打印「打开浏览器访问 http://127.0.0.1:8765/」
2. **换地址试**：确认端口一致。config 里是 8766 就要开 8766
3. **按 F12 看 Console**：红色报错会告诉你哪个请求失败
4. **Network 面板看 `/api/health`**：返回 200 说明后端正常，问题在前端加载
5. **强刷**：`Ctrl + Shift + R`，排除缓存
6. **换浏览器**：有些插件（广告拦截、脚本管理）会拦掉本地请求

---

## 场景 13：双击 start.bat 一闪就没了

**原因**：脚本执行出错，窗口自动关闭，看不到原因。

**解决**：不要双击，手动开窗口跑：

在项目目录的地址栏输入 `cmd` 回车，然后执行：

```bash
python server.py
```

报错会留在窗口里。把整段报错复制出来（或跑 `python check_env.py`），交给你的 AI。

---

## 最后：把你的问题交给 AI

复制下面这段，替换掉方括号里的内容，发给你常用的 AI：

```
我在 Windows 上运行一个本地 Python 项目「新媒体内容工作台」时报错，请帮我定位并给出可以直接执行的命令。

项目信息：
- 项目地址：https://gitee.com/suqingliang/newmedia-workbench （GitHub 镜像：https://github.com/suqingliang01/newmedia-workbench）
- 启动命令：python server.py
- Python 版本：[运行 python --version 的结果]
- 系统：[Windows 11 / macOS 14 / Ubuntu 22.04]

环境体检输出（运行 python check_env.py 得到）：
[把整段输出粘在这里]

完整报错：
[把终端里的报错原文整段粘在这里，不要只贴最后一行]

我已经试过：
[比如：已执行 pip install -r requirements.txt；已执行 python -m playwright install chromium]

请：
1. 指出最可能的根因
2. 给出按顺序执行的命令（Windows 用 cmd 语法）
3. 如果涉及改文件，说明改哪个文件的哪一行、改成什么
4. 如果我的信息不够判断，告诉我需要再跑哪条命令拿到什么输出
```

**贴报错的两个要点**：贴完整段落（含 Traceback 的 `File "...", line N` 那几行），别只贴最后一行；先说清你在哪个目录执行的命令。

---

## 仍然解决不了

到仓库开一个 issue，附上：

1. `python check_env.py` 的完整输出
2. 完整 Traceback
3. 你的系统和 Python 版本

https://gitee.com/suqingliang/newmedia-workbench/issues
（GitHub 也可以：https://github.com/suqingliang01/newmedia-workbench/issues ）
