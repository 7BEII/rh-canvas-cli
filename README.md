# RH Canvas Studio (`rh-canvas-cli`)

独立运行的无限画布 AI 生图 / 生视频工作台与模板执行服务，采用 **Vue 3 + TypeScript + Vite + Pinia** 自研无限画布前端，搭配独立的 **Python / Flask** 后端服务。

> 完整操作指南与排障说明见：[使用文档 (`docs/USAGE.md`)](./docs/USAGE.md)

## 目录结构

- `src/`：Vue 3 前端（全部画布首页、响应式画布网格、紫色主题自研无限画布、节点卡片、保存映射弹窗 `SaveMappingModal`、编组、小地图、任务日志抽屉、设置弹窗）
- `server/`：独立 Python 后端（项目管理 `project_store.py`、RHTV MCP 客户端 `rhtv_mcp_client.py`、RunningHub / Tensor / 火山方舟 Ark 渠道客户端、DAG 节点与整图运行引擎 `workflow_runner.py`、素材上传与静态服务、生产模式托管 `dist/`）
- `data/`：本地运行时持久化目录（已在 `.gitignore` 中整体忽略，GitHub 仅保留源代码；画布与素材通过 **ZIP 导入/导出** 或 **RHTV MCP 同步拉取** 流转，首次启动会自动创建）
  - `data/projects/online/`：上线版本画布
  - `data/projects/test/`：测试版本画布
  - `data/assets/`、`data/outputs/`：输入素材与生成产物
  - `data/settings.json`：本地渠道配置与密钥
- `scripts/`：辅助脚本（如 `pack-gdrive.ps1` 用于打包同步工作区）

## 环境准备

- **Python** 3.10+
- **Node.js** 18+ 与 **pnpm**
- **ffmpeg**（可选，推荐安装并加入 `PATH`，用于音视频时长自动检测与 `2.0s–14.8s` 兜底裁切/补齐）

## 快速启动

### 方式一：一键生产启动（Windows 推荐）

直接双击根目录下的 `start.bat`（自动检测并安装 Python / 前端依赖、构建 `dist/` 并启动服务），或手动执行：

```bash
pip install -r requirements.txt
pnpm install
pnpm build
python -m server.app
```

启动后浏览器访问 `http://127.0.0.1:5188`。

### 方式二：前后端热更新开发模式

1. 安装依赖并启动 Python 后端（默认端口 `5188`）：
   ```bash
   pip install -r requirements.txt
   python -m server.app
   ```
2. 启动 Vue 3 开发服务器（默认端口 `5178`，已自动代理 `/api` 到 `5188`）：
   ```bash
   pnpm install
   pnpm dev
   ```
3. 浏览器打开 `http://127.0.0.1:5178`。

## 首次调通配置（右上角「设置」）

拉取仓库后，`data/settings.json` 默认不存在。打开页面点击右上角「设置」按需填写即可立即调通：

- **RHTV MCP 模式（默认 `canvas_run_mode: "mcp"`）**：
  - 启用 `rhtv_mcp_enabled`，配置本地 RHTV MCP Bridge 地址（默认 `http://127.0.0.1:3789`），点击测试连通即可直接拉取/推送画布、执行整图与单节点，并展示准确的 RH Canvas 积分消耗。
- **OpenAPI 渠道（可选回退或独立运行）**：
  - **RunningHub**：填写 `runninghub_api_key`（默认 `https://www.runninghub.cn`）
  - **Tensor / 吐司 Canvas OpenAPI**：填写 `tensor_api_key`（海外 `https://openapi.tensorart.me/canvas-openapi` / 国内 `https://openapi.tusiart.cn/canvas-openapi`）
  - **火山方舟（Ark）**：填写 `ark_api_key`、`ark_base_url` 及对应生图/生视频模型 ID
  - 支持在设置中开启 `mcp_fallback_to_api` 并配置 `api_fallback_order`（默认 `["runninghub", "tensor", "ark"]`）。

## 核心能力与近期更新

- **RHTV MCP 深度集成与双向同步**：
  - 支持 `pull-all` 全量拉取、单画布 `pull` / `push`；运行前自动检测有变更的源素材节点并推送至远端画布。
  - MCP 模式按 RH Canvas 积分计费展示，OpenAPI 模式按现金费用展示。
- **保存映射弹窗（`SaveMappingModal`）与 DAG 可达性校验**：
  - 点击保存或按下 `Ctrl+S` 时弹出映射确认窗口（支持 `Esc` / `Ctrl+Enter`），基于 DAG 可达性自动推断默认 `loadimage` / `save_video` 槽位并持久化 `app_config`，避免误绑测试节点或孤立节点。
- **多渠道生图 / 生视频与整图异步执行**：
  - 支持单节点运行（`/api/nodes/run-async`）与整图 DAG 运行（`/api/projects/<project_id>/run-canvas`），内置任务进度轮询与取消能力。
  - Tensor 渠道会自动将参考图/视频/音频通过 `/v1/workflow/actions` 挂载为云端画布持久节点并绑定 `workflowContext` 引用。
- **输入素材时长自动兜底（2–15s）**：
  - 上传视频/音频入库（`server/asset_store.py`）以及提交 Tensor 生成前（`server/tensor_client.py`）均自动检测时长——超过 `14.8s` 自动裁切至 `14.8s`，短于 `2.0s` 自动补齐至 `2.1s`，避免触发 Seedance `must be 2–15 seconds long` 报错。
- **画布交互与排障体验**：
  - 优化节点拖拽流畅度、双击内联重命名与统一交互指针处理；支持 JSON 导入导出、单画布/全量工作区 ZIP 打包迁移。
  - 节点报错浮层（`src/components/CanvasNode.vue`）和右侧「运行日志」抽屉（`src/components/TaskDrawer.vue`）均提供 `Copy` 按钮，支持一键复制完整原始报错文本。

## 常用后端 API 概览

| 分类 | 接口 | 说明 |
| :--- | :--- | :--- |
| 健康检查 | `GET /api/health` | 检查后端服务状态 |
| 配置管理 | `GET / POST /api/config` | 读取 / 保存渠道与 MCP 配置 |
| RHTV 同步 | `POST /api/rhtv/test`、`POST /api/rhtv/sync/pull-all` | 测试 MCP 连通 / 拉取远端画布 |
| 画布同步 | `POST /api/projects/<id>/rhtv/pull`、`push` | 单画布拉取 / 推送 |
| 整图运行 | `POST /api/projects/<id>/run-canvas`、`GET /api/canvas-runs/<run_id>` | 触发整图执行与轮询状态 |
| 单节点运行 | `POST /api/nodes/run-async`、`GET /api/nodes/runs/<run_id>` | 异步运行单个节点并查进度 |
| 项目管理 | `GET / POST /api/projects`、`PUT / DELETE /api/projects/<id>` | 画布增删改查、上下架与 ZIP 导入导出 |

## JSON 兼容性

本项目 `data/projects/*/canvas-*.json` 与原 RH 无限画布快照格式兼容，可直接通过首页「导入 JSON」导入既有画布项目，也可随时导出为 JSON 或 ZIP 备份。
