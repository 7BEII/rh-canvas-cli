# RH Canvas Studio (`rh-canvas-cli`) 使用文档

本文档面向首次部署与日常使用 **RH Canvas Studio** 的运营、设计及开发人员，涵盖环境搭建、渠道配置、画布编排、RHTV MCP 双向同步、整图运行、保存映射及常见排障。

---

## 1. 环境准备

在运行本项目前，请确保本机已安装：

| 依赖 | 最低版本 | 说明 |
| :--- | :--- | :--- |
| **Python** | 3.10+ | 运行独立 Flask 后端与节点执行引擎 |
| **Node.js + pnpm** | Node 18+ | 构建 Vue 3 + TypeScript 前端 |
| **FFmpeg**（推荐） | 任意主流版本 | 用于音视频时长检测、自动裁切/补齐（2–15s）及剪辑合成节点 |
| **RHTV MCP Bridge**（按需） | 本地服务 | 默认监听 `http://127.0.0.1:3789`，使用 MCP 模式时需先启动 |

---

## 2. 安装与启动

### 方式一：Windows 一键启动（推荐）

直接双击根目录下的 `start.bat`。脚本会自动：
1. 检查并安装 Python 依赖（`pip install -r requirements.txt`）；
2. 如未构建 `dist/`，自动执行 `pnpm install` 与 `pnpm build`；
3. 启动本地后端服务并自动打开浏览器访问 `http://127.0.0.1:5188`。

### 方式二：命令行手动启动（生产模式）

```bash
pip install -r requirements.txt
pnpm install
pnpm build
python -m server.app
```

启动后访问 `http://127.0.0.1:5188`。

### 方式三：前后端热更新开发模式

需要修改前端界面时使用，分别在两个终端运行：

```bash
# 终端 1：启动后端（默认端口 5188）
python -m server.app

# 终端 2：启动前端开发服务器（默认端口 5178，自动代理 /api -> 5188）
pnpm dev
```

启动后访问 `http://127.0.0.1:5178`。

---

## 3. 首次配置与渠道接入

首次拉取仓库后，`data/settings.json` 不存在（已加入 `.gitignore`，不会泄露密钥）。点击页面右上角 **「设置」** 弹窗完成配置：

### 3.1 运行模式选择

- **RHTV MCP 模式（默认，`canvas_run_mode: "mcp"`）**：
  - 勾选启用 `rhtv_mcp_enabled`，填写 **RHTV MCP Bridge 地址**（默认 `http://127.0.0.1:3789`）。
  - 点击 **测试连接** 确认连通后保存。
  - 特点：直接联动 RunningHub 线上画布执行，按 **RH Canvas 积分** 统计与展示消耗。
- **OpenAPI 模式（`canvas_run_mode: "api"`）**：
  - 按需配置以下一个或多个渠道，并选择默认视频渠道（`video_provider`）：
    - **RunningHub**：填写 `runninghub_api_key`（默认地址 `https://www.runninghub.cn`）
    - **Tensor / 吐司 Canvas OpenAPI**：填写 `tensor_api_key`，按网络环境选择海外（`https://openapi.tensorart.me/canvas-openapi`）或国内（`https://openapi.tusiart.cn/canvas-openapi`）
    - **火山方舟（Ark）**：填写 `ark_api_key`（及可选 `volc_ak` / `volc_sk` 媒资凭证）
  - 特点：直接调用对应平台 OpenAPI，按 **现金费用** 展示计费。

### 3.2 一键迁移与备份

在「设置」弹窗中支持跨机器迁移：
- **导出全量迁移包（ZIP）**：一键打包全部画布、本地素材与 API 配置（`rh-canvas-migration.zip`）。
- **导出配置 JSON**：仅导出渠道与 API 配置（自动去除本机绝对路径 `output_dir`）。
- **导入迁移包 / 配置 JSON**：在新机器上一键还原全部画布、素材与配置。

---

## 4. 首页与画布项目管理

进入首页「全部画布」后，可管理所有工作流项目：

- **双分区管理**：
  - **上线版本**（`data/projects/online/`）：已验证可交付的模板画布，纳入 Git 版本管理。
  - **测试版本**（`data/projects/test/`）：本地调试与草稿画布，被 `.gitignore` 忽略，不污染仓库。
- **常用卡片操作**：
  - 点击卡片进入无限画布编辑器；双击名称可内联重命名。
  - 支持**上架 / 下架**（切换 `online` / `test`）、**复制**、**删除**、**更换/重置封面预览图**。
  - 支持单画布 **导出 ZIP**（含关联本地素材）、**导入 JSON** 或 **导入 ZIP**。
- **从 RunningHub 线上全量拉取**：
  - 配置好 RHTV MCP 后，可通过同步入口执行 `pull-all`，将线上画布批量同步至本地。

---

## 5. 无限画布编辑与节点说明

### 5.1 端口颜色规范

连线端口按数据类型以颜色区分，仅兼容类型可相连：

| 端口类型 | 颜色 | 说明 |
| :--- | :--- | :--- |
| **图片 (`image`)** | 蓝色 `#62b5ff` | 参考图、三视图、首尾帧、生成图 |
| **视频 (`video`)** | 紫色 `#bd8cff` | 动作参考视频、生成视频片段、成片 |
| **音频 (`audio`)** | 橙色 `#f59a56` | 参考配乐、音色、TTS 配音 |
| **文本 (`text`)** | 黄色 `#ffd166` | 提示词、分镜脚本、台词文本 |

### 5.2 支持的节点类型

| 分类 | 节点名称 | 核心用途 |
| :--- | :--- | :--- |
| **输入** | `素材输入 (source)` | 上传本地参考图、参考视频或音频 |
| **输入** | `提示词 / 文本 (prompt)` | 编写创意描述或串联上游文本 |
| **生成** | `分镜规划 (storyboard)` | 调用 LLM 生成 2–8 镜头分镜与运镜提示词 |
| **处理** | `分镜提取 (shotExtract)` | 从分镜脚本中拆分单镜头提示词 |
| **生成** | `AI 生图 (image)` | 文生图 / 多图参考生图（支持 RH Seedream / GPT Image / Nano Banana、Tensor Midjourney / Wan 等） |
| **生成** | `视频生成 (video)` | 全能参考 / 文生视频 / 首帧 / 首尾帧（支持 Seedance 2.5/2.0、MAGI-2、Wan 3.0/2.7、Kling v3、Hailuo H3 等） |
| **生成** | `首尾帧转场 (transition)` | 连接两张关键帧生成过渡视频 |
| **生成** | `AI 音频 / 配乐 (audio)` | 根据文本生成背景音乐或音效 |
| **生成** | `TTS 配音 (ttsIndex)` | 结合参考音色合成台词配音 |
| **处理** | `视频剪辑合成 (videoEdit)` | 多视频片段拼接与音频混音（基于 FFmpeg） |
| **输出** | `产物画廊 (gallery)` | 汇总并对比展示多路图片/视频/音频产物 |
| **输出** | `导出归档 (save)` | 将指定产物归档至本地输出目录 |

### 5.3 画布交互与快捷键

- **平移画布**：按住鼠标左键拖动画布空白处，或按住 `Space` / 鼠标中键拖动。
- **缩放画布**：鼠标滚轮缩放，或使用右下角缩放控件与小地图快速定位。
- **框选多节点**：按住 `Ctrl`（macOS 为 `Cmd`）+ 鼠标左键拖动框选。
- **节点操作**：拖动节点标题栏移动；双击节点标题栏内联重命名；支持编组整理复杂工作流。
- **常用快捷键**：
  - `Ctrl + S`：打开「保存并确认输入/输出映射」弹窗
  - `Ctrl + Z` / `Ctrl + Y`：撤销 / 重做
  - `Ctrl + C` / `Ctrl + V`：复制 / 粘贴选中节点
  - 弹窗内 `Ctrl + Enter`：快捷确认保存；`Esc`：关闭弹窗

---

## 6. 运行工作流与 RHTV 双向同步

### 6.1 单节点运行 vs 整图 DAG 运行

- **单节点运行**：点击任意生成节点上的运行按钮，仅执行该节点（后端自动解析其上游引用）。
- **整图运行**：点击顶部工具栏运行按钮，后端按节点依赖（DAG 拓扑顺序）依次执行整条链路；运行期间顶栏实时显示已耗时，支持随时点击 **停止** 取消任务。
- **MCP 自动前置推送**：在 RHTV MCP 模式下运行前，后端会自动检测本地已修改的源素材节点（图片/视频/音频），自动推送更新至线上画布后再触发生成，无需手动重复上传。
- **手动同步线上画布**：对已绑定 RHTV 线上画布的项目，可在顶栏点击拉取按钮（`pull`）将线上最新节点与连线同步回本地。

### 6.2 任务日志与报错排查

点击顶栏右侧 **「运行日志」** 图标打开右侧抽屉：
- 查看每个任务的执行状态、发起时间、耗时（`duration_ms`）、计费信息及生成产物历史。
- **报错一键复制**：节点报错浮层与任务日志抽屉均提供 **`Copy`** 按钮，点击即可一键复制完整原始报错 JSON/堆栈文本，方便排查或反馈。

### 6.3 顶部「重启服务」按钮

当修改了底层依赖或后端出现异常卡顿时，可直接点击顶栏的重启服务按钮，前端会自动保存当前画布快照、重启本地 Python 后端并在服务恢复后自动刷新页面。

---

## 7. 保存映射（`SaveMappingModal`）规范

在编辑器内点击 **「保存」** 或按下 `Ctrl + S` 时，会弹出 **保存与映射确认弹窗**，用于将画布标准化为对外可调用的模板应用：

1. **输入槽位（`loadimage`）**：选择外部调用时替换的用户主体参考图节点（仅列举图片类 `source` 节点）。
2. **输出槽位（`save_video`）**：选择最终交付的视频产物节点（自动过滤深度捕捉等中间辅助节点）。
3. **自动推断与 DAG 可达性校验**：
   - 系统会自动避开命名含「场景 / 背景 / 服装 / 测试」等非人物主体节点，优先选择与最终输出节点在 DAG 中**路径可达**的人物输入节点。
   - 若手动选定的输入与输出节点之间不存在上游→下游连线通路，弹窗会实时给出不可达告警，避免上线模板运行空跑。
4. 点击确认（或 `Ctrl + Enter`）后，映射配置将随画布快照一并写入 `app_config`。

---

## 8. 音视频时长自动兜底规则

为避免触发 Seedance 等视频模型的 `must be 2–15 seconds long` 报错，系统在以下两个环节均内置了自动兜底（依赖本机 `ffmpeg`）：
- **上传入库时**（`server/asset_store.py`）与 **提交 Tensor 生成前**（`server/tensor_client.py`）：
  - 时长 **大于 `14.8s`**：自动裁切至 `14.8s`；
  - 时长 **小于 `2.0s`**：自动补齐至 `2.1s`。

---

## 9. 常用后端 HTTP API 速查

默认监听地址：`http://127.0.0.1:5188`

| 分类 | 方法与路径 | 说明 |
| :--- | :--- | :--- |
| 健康检查 | `GET /api/health` | 检查服务状态与当前渠道配置摘要 |
| 服务控制 | `POST /api/server/restart` | 优雅重启本地 Flask 后端 |
| 配置管理 | `GET /api/config`、`POST /api/config` | 读取 / 保存本地渠道与 MCP 配置 |
| 连通测试 | `POST /api/rhtv/test`、`POST /api/runninghub/test`、`POST /api/tensor/test`、`POST /api/ark/test` | 测试各渠道凭证与 Bridge 连通性 |
| RHTV 同步 | `POST /api/rhtv/sync/pull-all`、`POST /api/projects/<id>/rhtv/pull`、`push` | 全量拉取或单画布双向同步 |
| 项目管理 | `GET / POST /api/projects`、`GET / PUT / DELETE /api/projects/<id>` | 画布列表、新建、详情、保存、删除 |
| 上下架/复制 | `POST /api/projects/<id>/stage`、`POST /api/projects/<id>/duplicate` | 切换 `online`/`test`、复制画布 |
| 导入导出 | `GET /api/projects/<id>/export-zip`、`POST /api/projects/import-zip`、`GET / POST /api/workspace/export-zip` / `import-zip` | 单画布与全量工作区 ZIP 打包/还原 |
| 整图运行 | `POST /api/projects/<id>/run-canvas`、`GET /api/canvas-runs/<run_id>`、`POST /api/canvas-runs/<run_id>/cancel` | 触发整图异步执行、轮询进度与取消 |
| 单节点运行 | `POST /api/nodes/run-async`、`GET /api/nodes/runs/<run_id>`、`POST /api/nodes/cancel` | 异步执行单个节点、查进度与取消 |
| 素材与产物 | `POST /api/assets/input`、`GET /api/outputs`、`GET /api/tasks` | 上传输入素材、查询历史产物与任务日志 |

---

## 10. 常见问题排查（FAQ）

1. **启动 `start.bat` 提示缺少依赖或端口被占用**
   - 检查本机 `python --version`（需 3.10+）与 `pnpm --version` 是否可用。
   - 若 `5188` 端口被旧进程占用，关闭已有 Python 终端后重新运行 `start.bat`。
2. **RHTV MCP 模式报错无法连接 `127.0.0.1:3789`**
   - 确认本地 RHTV MCP Bridge 服务已启动且端口一致；点击「设置 → 测试连接」验证。
   - 如临时不使用 MCP，可将运行模式切换为 **OpenAPI** 并填写 RunningHub / Tensor / Ark 的 API Key。
3. **视频生成报时长不符合 `2–15s` 要求**
   - 检查本机是否安装 `ffmpeg` 并已加入系统环境变量 `PATH`（命令行执行 `ffmpeg -version` 验证），安装后重启后端即可自动兜底处理。
4. **保存时提示 `loadimage` 与 `save_video` 不可达**
   - 检查所选输入素材节点与最终视频节点之间是否完整连线，或点击弹窗内的自动推断按钮重新匹配有效链路。
