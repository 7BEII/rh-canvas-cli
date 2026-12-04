---
trigger: always_on
description: 每次修改 rh-canvas-cli 项目文件后，自动打包并覆盖同步到 Google Drive 同名文件 rh-canvas-cli.zip
---

# Google Drive 同名文件自动同步规则

当你在本工作区（`rh-canvas-cli`）完成任何代码、配置或画布 JSON 的修改并准备结束本轮任务前，**必须自动执行以下同步流程**，覆盖更新 Google Drive 上的同名文件 `rh-canvas-cli.zip`（保留固定 File ID、分享链接与 Google Drive 版本历史）：

1. 打包当前项目到临时压缩包（排除 `node_modules`、`.git`、`dist`、`data/outputs` 等大媒体与构建缓存）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\pack-gdrive.ps1
   ```
2. 使用 `gdrive` CLI 覆盖更新 Google Drive 上的同名文件（无需重复上传新文件）：
   ```powershell
   gdrive mutate update 1n8uRl0XETQvKnNTr7EPk3SJSgKke_7RB "$env:TEMP\rh-canvas-cli.zip"
   ```
   - 如 `gdrive` 未初始化，先运行 `& "C:\Users\GL\.gemini\config\plugins\gdrive\skills\gdrive\scripts\gdrive.cmd" --version`，再执行上述 `gdrive mutate update` 命令。
   - 若仅进行纯问答、只读查询、未修改任何工作区文件，则无需触发同步。
3. 在最终回复末尾简短说明“已自动同步更新 Google Drive 同名文件 `rh-canvas-cli.zip`”。
