# 🕷️ MediaCrawler 舆情与自媒体数据采集系统 - 部署与运行指南

本项目为基于 **MediaCrawler** 深度定制的多平台自媒体公开数据采集与智能清洗系统。
支持平台：**小红书 (XHS)、抖音 (DY)、微博 (WB)、快手 (KS)、B站 (Bilibili)、贴吧 (Tieba)、知乎 (Zhihu)**。

---

## 🌟 核心特性说明

1. **真实反检测 (CDP 模式)**：
   - 默认通过 Chrome DevTools Protocol 连接真实的 Chrome 浏览器，极大降低风控拦截概率。
   - 遇到人机滑块或验证码时，可在真实浏览器窗口中手动通过，自动沉淀本地登录凭证。
2. **纯规则·零 Token 防营销与真实用户发声识别**：
   - 内置五维同行特征拦截与真实用户发声保护机制，毫秒级响应，**不产生任何 AI Token 费用**。
   - 前端所有规则关键词**100% 透明可见、支持自定义编辑、实时重置**。
3. **数据管理与对齐导出**：
   - 支持 SQLite 结构化存储，支持按关键词、时间范围、数据属性（真实用户 / 同行营销 / 普通内容）多维筛选。
   - 导出的 Excel 自动生成第 21 列（U 列：数据属性）和第 22 列（V 列：系统判定依据/命中词），方便核对。
4. **双运行模式**：
   - **单次快速采集**：指定单一平台、关键词及起止日期快速拉取。
   - **主题监测 (Topic Mode)**：多平台矩阵串行调度，支持智能关键词拓展与长期舆情跟踪。

---

## 📋 1. 部署前准备

在开始部署前，请确保您的电脑安装了以下基础环境：

### 1.1 安装 Python 环境 (推荐 Python 3.10 ~ 3.12)
建议使用现代 Python 包管理工具 **`uv`**（极其快速，自动管理虚拟环境）：
- **macOS / Linux 一键安装**：
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **Windows 一键安装 (PowerShell)**：
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```
- 安装完成后验证：
  ```bash
  uv --version
  ```

### 1.2 安装 Node.js (>= 16.0)
部分平台（如抖音、知乎等）接口需要本地 JavaScript 运行环境进行签名计算：
- **官网下载**：[https://nodejs.org/](https://nodejs.org/)
- 安装完成后验证：
  ```bash
  node -v
  ```d

### 1.3 准备 Google Chrome 浏览器
确保电脑已安装官方最新版 **Google Chrome** 浏览器。

---

## 🛠️ 2. 一键安装与环境依赖配置

进入解压后的项目根目录：
```bash
cd MediaCrawler
```

使用 `uv` 一键安装所有依赖并初始化虚拟环境：
```bash
uv sync
```
*(如果网络受限，可使用国内镜像源：`uv sync --index-url https://pypi.tuna.tsinghua.edu.cn/simple`)*

首次运行或全新部署时，系统会自动根据 `database/schema.sql` 初始化 `database/sqlite_tables.db` 数据库（附带完整的表结构与视图）。

---

## 🚀 3. 启动与使用流程

### 步骤一：启动 CDP 调试模式浏览器（用于扫码与反反爬）

系统默认通过 CDP 端口 **`9223`** 与浏览器通信，隔离的用户数据保存在 `browser_data/chrome_cdp_profile` 目录下，不影响您个人的正常上网。

#### 💻 macOS 用户：
项目根目录下已提供一键脚本：
```bash
chmod +x start_cdp.sh
./start_cdp.sh
```

#### 🪟 Windows 用户：
新建一个终端或快捷方式，运行以下命令（请根据您的 Chrome 安装路径调整）：
```cmd
"C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9223 --user-data-dir="%CD%\browser_data\chrome_cdp_profile" --no-first-run --no-default-browser-check --disable-blink-features=AutomationControlled --exclude-switches=enable-automation --disable-infobars
```

> **提示**：启动后 Chrome 会弹出一个干净的浏览器窗口。后续爬虫执行时会自动在这个窗口中打开目标网页，**首次使用某个平台时，请在此窗口内扫码登录一次**，后续会自动持久化登录状态。

---

### 步骤二：启动 WebUI 控制台（推荐日常使用）

在项目根目录下，启动 Web 交互服务：

#### 💻 macOS / Linux：
```bash
chmod +x start.sh
./start.sh
```
或直接运行命令：
```bash
uv run uvicorn api.main:app --port 8080 --host 0.0.0.0 --no-access-log
```

#### 🪟 Windows：
```cmd
uv run uvicorn api.main:app --port 8080 --host 0.0.0.0 --no-access-log
```

服务启动后，在浏览器访问：
👉 **http://localhost:8080**

---

## 🖥️ 4. Web 控制台功能操作说明

### 4.1 数据采集与防营销配置
1. **模式切换**：支持“单次采集”与“主题监测”。
2. **智能防营销清洗（全透明规则）**：
   - 展开 **🛡️ 数据清洗与智能防营销配置**：
     - **🎯 真实用户保护词**：命中的帖子优先豁免保护，防止被过滤词误伤（如“广告勿扰”、“求推荐”、“纠结”等）。
     - **👤 同行/营销作者昵称排除词**：发帖人昵称含保险规划、中介、顾问等词汇直接定性为同行营销。
     - **📢 营销套路/软广标题排除词**：识别自媒体营销标题（“避坑”、“保姆级”、“一图看懂”、“送宠物险”等）。
     - **💬 营销话术排除词**：识别引流私聊、办卡转化话术。
     - **🎨 展业海报 Emoji 阈值**：检测条款罗列常用的展业图标（默认 3 个触发判定）。
   - **透明可调**：所有词汇均可在输入框内直接增删改，并支持 **「🔄 恢复默认规则词」** 和 **「🧹 清空规则词」**。

### 4.2 数据查询与批量导出
1. 点击顶部导航进入 **「数据查询」** 页面。
2. 支持按平台、关键词、时间范围筛选，并支持 **「数据属性筛选」**（全部 / 真实用户 / 同行营销 / 普通内容）。
3. 表格内直观展示“数据属性”徽章，鼠标悬停可查看具体的判定原因与命中的规则词。
4. 工具栏提供 **「🎯 一键选择真实用户」** 按钮，一键高亮勾选所有真实发声，点击 **「📊 导出 Excel」** 即可下载。
5. 导出的 Excel 第 21 列为数据属性，第 22 列为系统判定依据，直接用于汇报与复核。

---

## ⚙️ 5. 常见问题排查 (FAQ)

### Q1: 提示 `Chrome 未能在端口 9223 连接` 或页面加载失败？
- **原因**：尚未运行 `start_cdp.sh` 脚本或调试端口冲突。
- **排查**：确保步骤一中的 Chrome 窗口处于打开状态；若端口被占用，可在 `config/base_config.py` 中修改 `CDP_DEBUG_PORT`，并对应修改启动脚本端口。

### Q2: 提示需要扫码登录？
- **说明**：首次爬取小红书或微博时，平台需要验证登录态。请直接在弹出的 Chrome 调试浏览器窗口中完成扫码登录，登录后爬虫将继续自动运行，后续无需重复扫码。

### Q3: 想要使用命令行脚本运行？
如果不想开 Web 服务，也可以直接在终端调用核心脚本：
```bash
# 小红书关键词搜索采集
uv run main.py --platform xhs --lt qrcode --type search

# 查看所有支持的命令行参数
uv run main.py --help
```
