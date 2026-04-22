# Zhihu LikeVault

把知乎个人主页动态流里点赞过的回答抓取到本地，清洗去重后导出为适合 Obsidian 阅读的 Markdown 知识库。

这份 README 就是项目的使用帮助文档，面向不熟悉 Python 和命令行的使用者。先照着“最常用流程”跑，遇到问题再看后面的参数说明和排查方法。

## 这个项目做什么

这个项目会打开你的知乎个人主页动态流，抓取你点赞过的回答，保存成本地数据，最后导出成 Markdown 文件。

主要输出位置：

- 原始抓取数据：`data/raw/probes/`
- 清洗后的 JSON：`data/processed/liked_answers.json`
- Markdown 总索引：`output/markdown/liked_answers.md`
- 每篇回答的 Markdown：`output/markdown/answers/`

## 推荐环境

- Python 3.11+
- Playwright Chromium
- Windows PowerShell

## 安装

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install -r requirements.txt
python -m pip install -e .
python -m playwright install chromium
```

也可以用 `uv`：

```powershell
uv venv
.\.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt
uv pip install -e .
python -m playwright install chromium
```

## 推荐运行方式

在 PowerShell 里进入项目根目录：

```powershell
cd "C:\path\to\Zhihu Feed Capture to MarkDown"
```

如果你没有把项目安装进虚拟环境，推荐每次先设置：

```powershell
$env:PYTHONPATH = "src"
```

后面所有命令都用这个 Python：

```powershell
.\.venv\Scripts\python.exe
```

## 最常用流程

第一次使用，先初始化目录：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli init
```

登录知乎并保存登录状态：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli login --timeout 180
```

浏览器打开后，在浏览器里登录知乎。确认登录成功后，回到 PowerShell 按 Enter。

抓取个人动态流：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli probe --headed --until-end --scrolls 500 --wait-ms 2200 --timeout 120
```

清洗和去重：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli process --all-probes
```

导出 Markdown：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli export --clean
```

最后检查：

```text
output\markdown\liked_answers.md
output\markdown\answers\
```

## 每个命令是什么意思

### doctor

检查当前配置和目录是否存在，不访问知乎。

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli doctor
```

适合在出错时先跑一遍，看 `auth_state_path`、`raw_data_dir`、`processed_data_dir`、`markdown_dir` 是否存在。

### init

创建项目需要的本地目录。

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli init
```

### login

打开浏览器，让你手动登录知乎，并把登录状态保存到：

```text
auth\zhihu_state.json
```

常用参数：

- `--timeout 180`：浏览器打开和加载页面的超时时间，单位是秒。
- `--url URL`：指定登录时打开哪个网址，一般不用填。

示例：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli login --timeout 180
```

### probe

抓取知乎个人主页的动态流。这个命令最重要。

推荐命令：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli probe --headed --until-end --scrolls 500 --wait-ms 2200 --timeout 120
```

参数说明：

- `--headed`：显示浏览器窗口。建议保留，方便观察页面有没有卡住、有没有被知乎要求验证。
- `--until-end`：启用自动判断停止逻辑。推荐保留。
- `--scrolls 500`：最多滚动 500 次。这是硬上限。如果你写成 `--scrolls 120`，就只会最多滚 120 次。
- `--wait-ms 2200`：每滚动一次后等待 2200 毫秒，也就是 2.2 秒，让知乎加载新内容。
- `--timeout 120`：页面导航超时时间，单位是秒。
- `--url URL`：临时指定要抓取的个人主页。不填时使用配置里的 `ZHIHU_PROFILE_URL`。

抓取完成后，会生成：

```text
data\raw\probes\profile-probe-时间.json
data\raw\probes\profile-probe-时间.html
data\raw\probes\profile-probe-时间.png
```

其中 JSON 里有几个重要字段：

- `scroll_attempts`：实际滚动了多少次。
- `stop_reason`：为什么停止。
- `oldest_liked_at_loaded`：本次抓到的最早点赞时间。
- `oldest_answer_created_at_loaded`：本次抓到的最早回答创建时间。
- `activity_pages`：知乎动态接口返回的数据页。

如果你发现抓取没有到底，优先检查 `oldest_liked_at_loaded` 和 `stop_reason`。

### process

把 probe 抓到的原始数据清洗成结构化 JSON，并按回答 ID 去重。

推荐命令：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli process --all-probes
```

参数说明：

- `--all-probes`：处理所有个人主页 probe。程序会排除首页 `home-probe`，避免把你没点赞的首页推荐回答混进来。
- `--input 路径`：只处理某一个指定 probe JSON。
- `--markdown`：处理完后顺手导出 Markdown。现在更推荐单独跑 `export --clean`。

输出：

```text
data\processed\liked_answers.json
```

### export

把清洗后的 JSON 导出成 Markdown。

推荐命令：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli export --clean
```

参数说明：

- `--clean`：导出前清理旧的回答 Markdown 文件。强烈建议保留，否则旧文件可能残留，容易误判。
- `--input 路径`：指定要导出的 processed JSON。
- `--output 路径`：指定 Markdown 输出目录。

输出：

```text
output\markdown\liked_answers.md
output\markdown\answers\*.md
```

### enrich

逐个打开回答详情页，尝试补齐正文和评论。

这个命令现在不作为主流程推荐，因为知乎容易返回风控错误，例如“当前请求存在异常”。主流程优先依赖 `probe` 抓个人动态接口。

如果你确实要试：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli enrich --limit 1 --headed --refresh --timeout 120
```

参数说明：

- `--limit 1`：只尝试 1 条，避免一次打开太多页面。
- `--headed`：显示浏览器。
- `--refresh`：即使以前抓过，也重新抓。
- `--comments 0`：默认不抓评论。评论会增加页面操作和风控概率。

## 怎么配置个人主页

项目默认读取 `.env`。如果没有 `.env`，可以复制一份：

```powershell
Copy-Item .env.example .env
```

然后编辑 `.env`：

```text
ZHIHU_PROFILE_URL=https://www.zhihu.com/people/your-profile-token
ZHIHU_AUTH_STATE_PATH=auth/zhihu_state.json
ZHIHU_RAW_DATA_DIR=data/raw
ZHIHU_PROCESSED_DATA_DIR=data/processed
ZHIHU_MARKDOWN_DIR=output/markdown
ZHIHU_LOGS_DIR=logs
```

最常改的是：

- `ZHIHU_PROFILE_URL`：你的知乎个人主页地址。
- `ZHIHU_MARKDOWN_DIR`：Markdown 输出位置。

## 怎么手动配置滚动下限时间

滚动下限写在：

```text
src\zhihu_feed_capture\browser.py
```

打开文件顶部，找到：

```python
LIKED_AT_LOWER_BOUND = datetime(2011, 1, 26, 0, 0)
```

含义是：一直往下滚，直到抓到的最早点赞时间早于或等于你设置的下限时间，再按稳定规则收尾。

如果你的最早点赞时间变成了 `2012-08-01 09:30`，就改成：

```python
LIKED_AT_LOWER_BOUND = datetime(2012, 8, 1, 9, 30)
```

注意格式：

```python
datetime(年, 月, 日, 小时, 分钟)
```

不要写成字符串，不要加前导零。例如 `08` 不要写，写 `8`。

## 滚动停止规则

当前规则是：

- 默认最多滚动 `500` 次。
- 每次滚动后默认等待 `2200ms`。
- 当最早点赞时间早于 `2015-05-12` 后，进入慢速历史区：
  - 每次等待 `5000ms`
  - 连续稳定次数从 `3` 增加到 `5`
- 没到 `LIKED_AT_LOWER_BOUND` 之前，不会因为“页面看起来到底了”而停止。
- 到达 `LIKED_AT_LOWER_BOUND` 后，才允许停止。

相关常量也在 `src\zhihu_feed_capture\browser.py` 顶部：

```python
SLOW_SCROLL_BEFORE = datetime(2015, 5, 12)
LIKED_AT_LOWER_BOUND = datetime(2011, 1, 26, 0, 0)
NORMAL_STABLE_ROUNDS = 3
SLOW_STABLE_ROUNDS = 5
SLOW_SCROLL_WAIT_MS = 5000
```

如果知乎加载很慢，可以把 `SLOW_SCROLL_WAIT_MS` 改大，例如：

```python
SLOW_SCROLL_WAIT_MS = 8000
```

## 怎么判断有没有抓全

抓完 `probe` 后，打开最新的：

```text
data\raw\probes\profile-probe-时间.json
```

重点看：

```json
"stop_reason": "...",
"scroll_attempts": 123,
"oldest_liked_at_loaded": "2011-01-26 00:00:00"
```

常见情况：

- `stop_reason` 是 `liked_at_lower_bound`：说明已经达到你设置的下限。
- `stop_reason` 是 `max_scrolls`：说明滚满了还没到下限，需要增加 `--scrolls`，例如 `--scrolls 800`。
- `oldest_liked_at_loaded` 晚于你的目标日期：说明还没抓到底。
- `scroll_attempts` 远小于 `--scrolls`：说明程序提前判断可以停止，检查 `stop_reason`。

## 常见问题

### 报错：No module named zhihu_feed_capture

先设置：

```powershell
$env:PYTHONPATH = "src"
```

然后重新运行命令。

### PowerShell 里 python 命令找不到

直接用虚拟环境里的 Python：

```powershell
.\.venv\Scripts\python.exe
```

### 抓到的数量太少

先检查你有没有显式写小了滚动次数：

```powershell
--scrolls 120
```

如果写了，它会覆盖默认的 500。建议用：

```powershell
--scrolls 500
```

或者更大：

```powershell
--scrolls 800
```

### 抓到了你没点赞过的回答

通常是把首页 probe 混进来了。现在 `process --all-probes` 默认只处理个人主页 probe，但如果你手动指定了 `--input data/raw/probes/home-probe-xxx.json`，仍然会处理首页数据。

推荐只用：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli process --all-probes
```

### Markdown 目录里有旧文件

导出时加 `--clean`：

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli export --clean
```

### 浏览器提示客户端异常或请求异常

这通常是知乎风控，不一定是代码错。建议：

- 先等一会儿再试。
- 用 `login` 重新保存登录状态。
- 优先跑 `probe`，少用 `enrich`。
- 不要短时间内反复大量运行 `enrich`。

### 图片在 Obsidian 里重复

代码已经对同一次 Markdown 转换里的相同图片 URL 做了去重。如果仍然重复，检查原始知乎页面是否本身有两张不同尺寸或不同 URL 的同图。

## 推荐的完整命令模板

日常重新抓取：

```powershell
cd "C:\path\to\Zhihu Feed Capture to MarkDown"
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli probe --headed --until-end --scrolls 500 --wait-ms 2200 --timeout 120
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli process --all-probes
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli export --clean
```

只重新导出 Markdown：

```powershell
cd "C:\path\to\Zhihu Feed Capture to MarkDown"
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli export --clean
```

只检查配置：

```powershell
cd "C:\path\to\Zhihu Feed Capture to MarkDown"
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m zhihu_feed_capture.cli doctor
```

## 隐私提醒

`auth\zhihu_state.json` 保存了你的知乎登录状态。不要把它发给别人，也不要上传到公开仓库。

这些目录可能包含你的浏览记录、截图、网页 HTML 和回答内容：

```text
auth\
data\
output\
logs\
```

项目已经通过 `.gitignore` 默认排除这些运行结果，只保留空目录占位文件。
