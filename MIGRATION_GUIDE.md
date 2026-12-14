# MediaCrawler 双机同步与新 MacBook Pro 迁移重建指南

本文档用于规范两台 Mac 之间的代码同步与环境迁移：
- **代码与工程配置**：统一通过 **Git** 同步。
- **运行态数据、登录态与本地环境变量**：**不进 Git**，按需手动迁移或在新机直接重建，避免密钥泄露、平台路径冲突与数据库损坏。

---

## 一、同步边界划分

| 类别 | 包含内容 | 处理方式 |
| :--- | :--- | :--- |
| **Git 同步** | 源码、`pyproject.toml`、`uv.lock`、`.python-version`、`package.json`、`package-lock.json`、`database/schema.sql`、`start.sh`、`start_cdp.sh` | 通过 `git push` / `git pull` 双机同步 |
| **新机重建** | `.venv/`、`node_modules/`、Playwright 浏览器内核 | **不要拷贝**，在新机通过 `uv sync` 等命令重建 |
| **本地环境变量** | `.env`（模板见 `.env.example`） | 不同步到 Git，新机按需从 `.env.example` 复制创建 |
| **运行态数据（可选迁移）** | `browser_data/`（CDP 登录态）、`database/sqlite_tables.db*`（本地库）、`data/`、`api/webui/exports/` | 如需保留历史数据或免扫码，通过 AirDrop / `rsync` 一次性迁移 |
| **无需迁移** | `logs/`、`__pycache__/`、`.pytest_cache/` | 忽略即可 |

> ⚠️ **注意**：切勿将包含 `.venv/`、`node_modules/`、`.git/` 的项目目录放进 iCloud Drive 或网盘进行实时同步，容易因文件锁和大量小文件导致 Git 损坏或虚拟环境异常。

---

## 二、旧 Mac 迁移前准备

### 1. 推送最新代码到远程仓库
在旧 Mac 项目根目录确认工作区状态并推送当前分支：
```bash
git status
git add .
git commit -m "chore: sync local changes before migration"
git push origin dev-xiangqi
```

### 2. （可选）打包需要保留的本地数据
如果希望新电脑保留现有的平台登录态或历史采集数据，**请先停止 WebUI 和 CDP Chrome 进程**，再打包以下目录：
```bash
# 确保服务已停止，避免 SQLite WAL 数据未落盘
tar -czvf mediacrawler_local_data.tar.gz \
  browser_data \
  database/sqlite_tables.db* \
  data
```
*(如果本地创建了 `.env`，也可以一并打包进去。注意 `database/sqlite_tables.db-wal` 和 `database/sqlite_tables.db-shm` 必须与 `.db` 一起打包，否则会丢失未合并的写入。)*

通过 **AirDrop** 或局域网 `scp`/`rsync` 将压缩包传到新 MacBook Pro。

---

## 三、新 MacBook Pro 重建步骤

按以下顺序从零重建开发环境：

### 步骤 1：安装基础系统依赖
确保新 Mac 已安装以下工具：
1. **Homebrew**（如未安装）：
   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   ```
2. **Git、uv、Node.js（>= 16.0）**：
   ```bash
   brew install git uv node
   ```
3. **Google Chrome 浏览器**：安装官方桌面版 Google Chrome（用于 CDP 调试模式）。

验证基础工具：
```bash
git --version && uv --version && node -v
```

### 步骤 2：克隆代码仓库
```bash
git clone -b dev-xiangqi https://github.com/xiangqiwang/gf-products.git MediaCrawler
cd MediaCrawler
```

### 步骤 3：重建 Python 虚拟环境与依赖
项目使用 `uv` 与 `uv.lock` 锁定依赖，直接执行同步即可自动匹配 `.python-version` 并创建 `.venv`：
```bash
uv sync
```
*(如遇网络问题，可使用国内镜像：`uv sync --index-url https://pypi.tuna.tsinghua.edu.cn/simple`)*

### 步骤 4：按需重建前端 / Playwright 依赖
如果使用到 JS 签名或 Playwright 无头/浏览器驱动，补装对应依赖：
```bash
npm install
uv run playwright install chromium
```

### 步骤 5：配置本地环境变量与数据（二选一）
- **方式 A：全新环境（不迁旧数据）**
  1. 如需用到 `.env` 中的数据库或代理配置，从模板创建：
     ```bash
     cp .env.example .env
     ```
     按需填写实际值（`.env` 已被 `.gitignore` 忽略，不会误提交）。
  2. 首次启动时，系统会自动根据 `database/schema.sql` 初始化 `database/sqlite_tables.db`。

- **方式 B：恢复旧机本地数据**
  将旧机传过来的 `mediacrawler_local_data.tar.gz` 放到 `MediaCrawler` 根目录并解压：
  ```bash
  tar -xzvf mediacrawler_local_data.tar.gz
  rm mediacrawler_local_data.tar.gz
  ```

### 步骤 6：赋予脚本权限并验证启动
1. 添加脚本可执行权限：
   ```bash
   chmod +x start.sh start_cdp.sh
   ```
2. 启动 CDP 调试模式浏览器（端口 `9223`，隔离目录 `browser_data/chrome_cdp_profile`）：
   ```bash
   ./start_cdp.sh
   ```
   *(若采用全新环境，首次采集前请在弹出的 Chrome 窗口中手动扫码登录目标平台，登录态会自动沉淀到 `browser_data/`。)*
3. 新开终端窗口，启动 WebUI 服务：
   ```bash
   ./start.sh
   ```
4. 浏览器访问 `http://localhost:8080` 验证界面与采集功能正常。

---

## 四、后续双机日常同步流程

1. **离开当前电脑前**：提交并推送代码更改
   ```bash
   git add .
   git commit -m "feat/fix: ..."
   git push origin dev-xiangqi
   ```
2. **切换到另一台电脑时**：拉取最新代码
   ```bash
   git pull --rebase origin dev-xiangqi
   ```
3. **依赖有更新时**：如果某次 `git pull` 更新了 `uv.lock` 或 `package-lock.json`，同步执行一次重建命令：
   ```bash
   uv sync
   npm install
   ```
