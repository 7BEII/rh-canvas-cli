<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import {
  LayoutGrid,
  List,
  Save,
  Download,
  Settings,
  Clock,
  Square,
  Loader2,
  Sparkles,
  ChevronLeft,
  RotateCw,
  Link2,
} from 'lucide-vue-next';
import { apiClient } from '@/api/client';
import { useCanvasStore } from '@/stores/canvas';
import { useProjectsStore } from '@/stores/projects';

defineProps<{
  viewMode: 'canvas' | 'list';
}>();

const emit = defineEmits<{
  (e: 'update:viewMode', mode: 'canvas' | 'list'): void;
  (e: 'open-settings'): void;
  (e: 'toggle-tasks'): void;
  (e: 'open-save-modal'): void;
  (e: 'open-bind-modal'): void;
}>();

const canvas = useCanvasStore();
const projects = useProjectsStore();

const editingName = ref(false);
const draftName = ref('');
const elapsedSec = ref(0);
const restarting = ref(false);
const completingPrompts = ref(false);
let timer: ReturnType<typeof setInterval> | null = null;

const runningCard = computed(() => canvas.cards.find((c) => c.status === 'running') || null);
const isAnyRunning = computed(() => canvas.running || Boolean(runningCard.value));
const missingPromptCount = computed(
  () =>
    canvas.cards.filter(
      (c) => (c.type === 'image' || c.type === 'video') && !(c.prompt || '').trim(),
    ).length,
);

watch(
  isAnyRunning,
  (active) => {
    if (active) {
      elapsedSec.value = 0;
      if (timer) clearInterval(timer);
      timer = setInterval(() => {
        elapsedSec.value += 1;
      }, 1000);
    } else if (timer) {
      clearInterval(timer);
      timer = null;
    }
  },
  { immediate: true },
);

onMounted(() => {
  if (projects.activeProjectId) {
    void canvas.reattachActiveRunIfAny(projects.activeProjectId);
  }
});

watch(
  () => projects.activeProjectId,
  (pid) => {
    if (pid) void canvas.reattachActiveRunIfAny(pid);
  },
);

onBeforeUnmount(() => {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
});

async function handleStopRunning() {
  await canvas.cancelActiveCanvasRun();
}

async function handlePullRhtv() {
  if (projects.syncingRhtv || !projects.activeRhtvBinding?.canvas_id) return;
  try {
    canvas.showToast('正在从 RunningHub 线上拉取最新画布…');
    const updated = await projects.syncPullActive();
    if (updated) {
      canvas.loadSnapshot(updated.snapshot);
      canvas.showToast('已从 RH 线上同步最新节点与连线');
    }
  } catch (err: any) {
    canvas.showToast(`拉取同步失败：${err?.message || '未知错误'}`);
  }
}

async function handleAiCompletePrompts() {
  if (completingPrompts.value || !projects.activeProjectId) return;
  if (missingPromptCount.value === 0) {
    canvas.showToast('当前画布所有生图/视频节点均已有提示词');
    return;
  }
  completingPrompts.value = true;
  try {
    canvas.showToast(`正在调用 AI 视觉模型补全 ${missingPromptCount.value} 个节点的提示词…`);
    const snapshot = canvas.buildSnapshot();
    const res = await apiClient.aiCompletePrompts(projects.activeProjectId, { snapshot });
    if (res.updated_count > 0 && res.project?.snapshot) {
      for (const item of res.updated) {
        const card = canvas.cards.find((c) => c.id === item.card_id);
        if (card) {
          card.prompt = item.prompt;
        }
      }
      canvas.showToast(
        res.error_count > 0
          ? `AI 已补全 ${res.updated_count} 个节点提示词（${res.error_count} 个失败）`
          : `AI 已自动补全并保存 ${res.updated_count} 个节点提示词`,
      );
    } else if (res.error_count > 0) {
      canvas.showToast(`AI 补全失败：${res.errors?.[0]?.error || '未知错误'}`);
    } else {
      canvas.showToast('未发现需要补全的空提示词节点');
    }
  } catch (err: any) {
    canvas.showToast(`AI 补全失败：${err?.message || '未知错误'}`);
  } finally {
    completingPrompts.value = false;
  }
}

function startEditName() {
  draftName.value = projects.activeProjectName;
  editingName.value = true;
}

async function commitName() {
  editingName.value = false;
  const trimmed = draftName.value.trim();
  if (!trimmed || trimmed === projects.activeProjectName || !projects.activeProjectId) return;
  try {
    await projects.renameProject(projects.activeProjectId, trimmed);
    canvas.showToast('已更新画布名称');
  } catch (err: any) {
    canvas.showToast(err?.message || '重命名失败');
  }
}

async function handleBackHome() {
  await canvas.persistNow(true);
  projects.closeEditor();
  await projects.refreshList();
}

async function handleExportZip() {
  if (!projects.activeProjectId) return;
  try {
    await canvas.persistNow(true);
    const url = apiClient.exportProjectZipUrl(projects.activeProjectId);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${projects.activeProjectName || 'canvas'}.zip`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    canvas.showToast('正在打包下载画布 ZIP（含全部本地素材）…');
  } catch (err: any) {
    canvas.showToast(`导出失败：${err?.message || '未知错误'}`);
  }
}

async function handleRestartServer() {
  if (restarting.value) return;
  const promptMsg = isAnyRunning.value
    ? '当前有节点正在运行，重启后端服务会中断本地任务，确定重启吗？'
    : '确定要重启本地后端服务吗？';
  if (!window.confirm(promptMsg)) {
    return;
  }
  restarting.value = true;
  try {
    await canvas.persistNow(true);
    canvas.showToast('正在重启本地后端服务…');
    const ok = await apiClient.restartServerAndWait();
    if (ok) {
      canvas.showToast('服务重启完成，正在刷新页面…');
      window.setTimeout(() => window.location.reload(), 300);
    } else {
      canvas.showToast('等待服务重连超时，请检查本地 Python 进程后刷新');
      restarting.value = false;
    }
  } catch (err: any) {
    canvas.showToast(`重启失败：${err?.message || '未知错误'}`);
    restarting.value = false;
  }
}
</script>

<template>
  <header class="rhtv-topbar">
    <div class="bar-left">
      <button class="logo-btn" type="button" title="返回全部画布" @click="handleBackHome">
        <ChevronLeft :size="15" />
        <span class="logo-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none">
            <rect x="2.5" y="4" width="6.5" height="6.5" rx="2" stroke="#ffffff" stroke-opacity="0.9" stroke-width="1.7" />
            <rect x="2.5" y="13.5" width="6.5" height="6.5" rx="2" stroke="#ffffff" stroke-opacity="0.5" stroke-width="1.7" />
            <rect x="14.5" y="8.2" width="7" height="7.6" rx="2" fill="#a855f7" />
            <path d="M9 7.2C11.8 7.2 11.6 12 14.5 12" stroke="#c084fc" stroke-width="1.7" stroke-linecap="round" />
            <path d="M9 16.8C11.8 16.8 11.6 12 14.5 12" stroke="#ffffff" stroke-opacity="0.45" stroke-width="1.5" stroke-linecap="round" />
          </svg>
        </span>
      </button>

      <div class="title-wrap">
        <span
          class="stage-pill"
          :class="projects.activeProjectStage === 'online' ? 'online' : 'test'"
          :title="projects.activeProjectStage === 'online' ? '当前位于上线版本目录' : '当前位于测试版本目录'"
        >
          {{ projects.activeProjectStage === 'online' ? '上线' : '测试' }}
        </span>
        <input
          v-if="editingName"
          v-model="draftName"
          class="field title-input"
          autofocus
          @blur="commitName"
          @keydown.enter="commitName"
        />
        <button v-else class="title-btn" type="button" title="点击重命名" @click="startEditName">
          {{ projects.activeProjectName }}
        </button>
      </div>

      <div class="mode-switch">
        <button
          type="button"
          class="mode-pill"
          :class="{ active: viewMode === 'canvas' }"
          @click="emit('update:viewMode', 'canvas')"
        >
          <LayoutGrid :size="13" />
          画布
        </button>
        <button
          type="button"
          class="mode-pill"
          :class="{ active: viewMode === 'list' }"
          @click="emit('update:viewMode', 'list')"
        >
          <List :size="13" />
          列表
        </button>
      </div>

      <button class="pill-icon-btn" type="button" title="打包导出画布 ZIP（含素材）" @click="handleExportZip">
        <Download :size="15" />
      </button>

      <button
        v-if="missingPromptCount > 0 || completingPrompts"
        type="button"
        class="mode-pill"
        :disabled="completingPrompts || isAnyRunning"
        :title="`使用 AI 视觉模型自动识别参考图与产物，补全当前画布 ${missingPromptCount} 个缺失提示词的节点`"
        style="height: 30px; padding: 0 10px; border-radius: 999px; border: 1px solid rgba(192, 132, 252, 0.55); background: rgba(168, 85, 247, 0.16); color: #e9d5ff"
        @click="handleAiCompletePrompts"
      >
        <Loader2 v-if="completingPrompts" :size="12" class="spin" />
        <Sparkles v-else :size="12" />
        {{ completingPrompts ? 'AI补全中…' : `AI补全提示词 (${missingPromptCount})` }}
      </button>

      <div v-if="projects.activeRhtvBinding?.canvas_id" class="mode-switch" :title="`已绑定 RH 画布 ${projects.activeRhtvBinding.canvas_id}`">
        <button
          v-if="projects.activeProjectStage !== 'online'"
          type="button"
          class="mode-pill"
          :disabled="projects.syncingRhtv || isAnyRunning"
          title="从 RunningHub 线上画布单向拉取最新节点与产物到测试版本"
          @click="handlePullRhtv"
        >
          {{ projects.syncingRhtv ? '同步中…' : '↓ RH拉取' }}
        </button>
        <button
          type="button"
          class="mode-pill"
          :disabled="projects.syncingRhtv || isAnyRunning"
          title="更换当前画布绑定的 RunningHub 线上画布 URL / ID"
          @click="emit('open-bind-modal')"
        >
          <Link2 :size="12" />
          换绑
        </button>
      </div>
      <button
        v-else
        type="button"
        class="mode-pill"
        :disabled="projects.syncingRhtv || isAnyRunning"
        title="手动绑定 RunningHub 线上画布 URL 或从列表选择（保留原名称、封面、上线状态与 app_config）"
        style="height: 30px; padding: 0 10px; border-radius: 999px; border: 1px solid rgba(34, 211, 238, 0.45); color: #67e8f9"
        @click="emit('open-bind-modal')"
      >
        <Link2 :size="13" />
        <span>绑定 RH</span>
      </button>
    </div>

    <div class="bar-right">
      <span v-if="projects.saving" class="status-text">保存中…</span>

      <button
        class="pill-icon-btn"
        type="button"
        :disabled="restarting"
        :title="restarting ? '正在重启后端服务…' : '重启本地后端服务'"
        @click="handleRestartServer"
      >
        <RotateCw :size="15" :class="{ spin: restarting }" />
      </button>

      <button class="pill-icon-btn" type="button" title="任务队列与运行日志" @click="emit('toggle-tasks')">
        <Clock :size="15" />
      </button>

      <button class="pill-icon-btn" type="button" title="API 与全局设置" @click="emit('open-settings')">
        <Settings :size="15" />
      </button>

      <button
        v-if="isAnyRunning"
        class="stop-pill"
        type="button"
        title="立即中止当前生成任务"
        @click="handleStopRunning"
      >
        <Square :size="11" fill="currentColor" />
        <span>停止</span>
      </button>

      <div class="mode-switch" title="整画布运行通道（2选一：MCP 跑 RH 线上对应画布，API 跑本地多渠道节点）">
        <button
          type="button"
          class="mode-pill"
          :class="{ active: canvas.canvasRunMode === 'mcp' }"
          :disabled="isAnyRunning"
          @click="
            canvas.canvasRunMode = 'mcp';
            canvas.persistNow(true);
          "
        >
          MCP
        </button>
        <button
          type="button"
          class="mode-pill"
          :class="{ active: canvas.canvasRunMode === 'api' }"
          :disabled="isAnyRunning"
          @click="
            canvas.canvasRunMode = 'api';
            canvas.persistNow(true);
          "
        >
          API
        </button>
      </div>

      <button
        class="mode-pill active"
        type="button"
        :disabled="projects.saving"
        title="保存当前画布并确认 loadimage / save_video 节点映射 (Ctrl+S)"
        style="height: 30px; padding: 0 11px; border-radius: 999px; border: 1px solid rgba(168, 85, 247, 0.45)"
        @click="emit('open-save-modal')"
      >
        <Save :size="13" />
        <span>{{ projects.saving ? '保存中…' : '保存画布' }}</span>
      </button>

      <button
        class="run-pill"
        type="button"
        :disabled="isAnyRunning"
        @click="canvas.runNodesInOrder()"
      >
        <Loader2 v-if="isAnyRunning" :size="13" class="spin" />
        <Sparkles v-else :size="13" class="spark" />
        <span>
          {{
            isAnyRunning
              ? `${canvas.activeRunChannel === 'rhtv-mcp' ? 'MCP' : 'API'} · ${canvas.activeRunStepLabel || runningCard?.name || '画布'} ${elapsedSec}s`
              : '运行画布'
          }}
        </span>
      </button>
    </div>
  </header>
</template>

<style scoped>
.rhtv-topbar {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  height: 58px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  z-index: 40;
  pointer-events: none;
}

.bar-left,
.bar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  pointer-events: auto;
}

.logo-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 36px;
  padding: 0 10px 0 6px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--toolbar-surface);
  color: var(--text);
  backdrop-filter: blur(20px);
  box-shadow: var(--toolbar-shadow);
}

.logo-btn:hover {
  border-color: var(--line-strong);
  background: var(--surface-selected);
}

.logo-mark {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
}

.title-wrap {
  display: flex;
  align-items: center;
  gap: 6px;
}

.stage-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--toolbar-surface);
  color: var(--muted);
  white-space: nowrap;
}

.stage-pill.online {
  border-color: var(--accent-border);
  background: var(--accent-soft);
  color: var(--accent-light);
}

.stage-pill.test {
  border-color: rgba(98, 181, 255, 0.35);
  background: rgba(98, 181, 255, 0.12);
  color: #7cc4ff;
}

.title-btn {
  border: 0;
  background: transparent;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
  padding: 6px 10px;
  border-radius: 10px;
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.title-btn:hover {
  background: rgba(255, 255, 255, 0.08);
}

.title-input {
  width: 230px;
  min-height: 32px;
  font-size: 13.5px;
  font-weight: 600;
}

.mode-switch {
  display: inline-flex;
  align-items: center;
  padding: 3px;
  border-radius: 999px;
  background: var(--toolbar-surface);
  border: 1px solid var(--line);
  backdrop-filter: blur(20px);
  box-shadow: var(--toolbar-shadow);
}

.mode-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  flex-shrink: 0;
  transition: background 0.15s ease, color 0.15s ease;
}

.mode-pill.active {
  background: var(--surface-selected);
  color: var(--text);
}

.pill-icon-btn {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: 1px solid var(--line);
  background: var(--toolbar-surface);
  color: var(--text-secondary);
  display: grid;
  place-items: center;
  backdrop-filter: blur(20px);
  box-shadow: var(--toolbar-shadow);
  transition: color 0.14s ease, border-color 0.14s ease, background 0.14s ease;
}

.pill-icon-btn:hover {
  color: var(--text);
  border-color: var(--line-strong);
  background: var(--surface-selected);
}

.status-text {
  font-size: 12px;
  color: var(--muted);
  margin-right: 4px;
}

.run-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border-radius: 999px;
  border: 1px solid var(--line-strong);
  background: var(--toolbar-surface);
  color: var(--text);
  font-size: 12.5px;
  font-weight: 600;
  white-space: nowrap;
  flex-shrink: 0;
  backdrop-filter: blur(20px);
  box-shadow: var(--toolbar-shadow);
}

.run-pill .spark {
  color: var(--accent);
}

.stop-pill {
  height: 34px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid rgba(255, 107, 107, 0.45);
  background: rgba(255, 107, 107, 0.14);
  color: #ffb4b4;
  font-size: 12.5px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
  backdrop-filter: blur(12px);
}

.stop-pill:hover {
  background: rgba(255, 107, 107, 0.25);
  color: #ffffff;
}

.spin {
  animation: topbar-spin 1s linear infinite;
}

@keyframes topbar-spin {
  to {
    transform: rotate(360deg);
  }
}

.run-pill:hover:not(:disabled) {
  border-color: var(--accent-border);
  background: var(--surface-selected);
}

.run-pill:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
