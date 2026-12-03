<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { X, RefreshCw, Download, Play, Film, Image as ImageIcon, Trash2, Copy, Check, RotateCcw, Loader2, Square } from 'lucide-vue-next';
import { apiClient } from '@/api/client';
import { useCanvasStore } from '@/stores/canvas';
import { useProjectsStore } from '@/stores/projects';
import type { CardResult } from '@/types/canvas';

interface LiveRunStep {
  index: number;
  card_id: string;
  card_name: string;
  card_type: string;
  node_key: string;
  status: string;
  channel: string;
  task_id: string;
  message: string;
}

interface LiveRunItem {
  run_id: string;
  project_id: string;
  project_name?: string;
  canvas_id?: string;
  mode: string;
  active_channel: string;
  status: 'running' | 'done' | 'error' | 'canceled';
  current_step_index: number;
  current_card_id: string;
  current_card_name: string;
  created_at?: string;
  finished_at?: string | null;
  steps: LiveRunStep[];
  card_updates?: Record<
    string,
    {
      results: CardResult[];
      activeResultIndex: number;
      status: string;
      provider: string;
    }
  >;
  error?: string | null;
}

interface OutputMeta {
  node_type?: string;
  name?: string;
  model?: string;
  prompt?: string;
  aspect?: string;
  resolution?: string;
  duration?: number;
  videoMode?: string;
  stylePreset?: string;
  generateAudio?: boolean;
  provider?: string;
  duration_ms?: number;
  started_at?: string;
  created_at?: string;
}

interface OutputItem {
  name: string;
  rel_path: string;
  kind: 'video' | 'image';
  url: string;
  size: number;
  mtime: number;
  created_at: string;
  meta?: OutputMeta | null;
}

const emit = defineEmits<{
  (e: 'close'): void;
}>();

const canvas = useCanvasStore();
const projects = useProjectsStore();
const tab = ref<'outputs' | 'logs'>('outputs');
const mediaFilter = ref<'video' | 'image'>('video');
const loading = ref(false);
const outputs = ref<OutputItem[]>([]);
const previewItem = ref<OutputItem | null>(null);
const ctxMenu = ref<{ x: number; y: number; item: OutputItem } | null>(null);
const copiedTaskId = ref<string | null>(null);
const dismissedErrorRunId = ref<string | null>(null);
const liveRuns = ref<LiveRunItem[]>([]);
const nowTick = ref(Date.now());
let pollTimer: ReturnType<typeof setInterval> | null = null;
let tickTimer: ReturnType<typeof setInterval> | null = null;
let lastRunningCount = 0;
let lastStepDoneCount = 0;

const runningRuns = computed(() => liveRuns.value.filter((r) => r.status === 'running'));
const latestErrorRun = computed(() => {
  if (runningRuns.value.length) return null;
  const first = liveRuns.value[0];
  if (!first || first.status !== 'error' || !first.error) return null;
  if (dismissedErrorRunId.value === first.run_id) return null;
  return first;
});

interface GeneratingGridCard {
  key: string;
  run: LiveRunItem;
  kind: 'video' | 'image';
  status: 'running' | 'pending';
  stepLabel: string;
  title: string;
  taskId: string;
}

const generatingGridCards = computed<GeneratingGridCard[]>(() => {
  const list: GeneratingGridCard[] = [];
  for (const run of runningRuns.value) {
    const steps = run.steps || [];
    const total = Math.max(1, steps.length);
    for (const st of steps) {
      if (st.status !== 'running' && st.status !== 'pending') continue;
      const kind: 'video' | 'image' = st.card_type === 'image' ? 'image' : 'video';
      if (kind !== mediaFilter.value) continue;
      list.push({
        key: `${run.run_id}-${st.index}`,
        run,
        kind,
        status: st.status === 'running' ? 'running' : 'pending',
        stepLabel: `${st.index + 1}/${total} · ${st.card_name}`,
        title: run.project_name || st.card_name || '画布任务',
        taskId: st.task_id || '',
      });
    }
  }
  return list;
});

function formatElapsedFrom(iso?: string) {
  if (!iso) return '0s';
  const sec = Math.max(0, Math.floor((nowTick.value - new Date(iso).getTime()) / 1000));
  if (sec < 60) return `${sec}s`;
  return `${Math.floor(sec / 60)}m ${sec % 60}s`;
}

function syncCardUpdatesToActiveCanvas(runs: LiveRunItem[]) {
  const activePid = projects.activeProjectId;
  if (!activePid) return;
  for (const run of runs) {
    if (run.project_id !== activePid) continue;
    if (run.status === 'running') {
      for (const st of run.steps || []) {
        const card = canvas.cards.find((c) => c.id === st.card_id);
        if (!card) continue;
        if (st.status === 'running' && card.status !== 'running') {
          card.status = 'running';
          card.error = '';
        }
      }
    } else if (run.status === 'error' || run.status === 'canceled') {
      for (const st of run.steps || []) {
        const card = canvas.cards.find((c) => c.id === st.card_id);
        if (!card) continue;
        if (card.status === 'running' && (st.status === 'error' || st.card_id === run.current_card_id)) {
          card.status = 'error';
          card.error = st.message || run.error || '执行失败';
        }
      }
    }
    const updates = run.card_updates || {};
    for (const [cid, upd] of Object.entries(updates)) {
      const card = canvas.cards.find((c) => c.id === cid);
      if (!card || !upd?.results?.length) continue;
      const existingUrls = new Set((card.results || []).map((r) => r.url));
      const hasNew = upd.results.some((r) => r.url && !existingUrls.has(r.url));
      if (hasNew || !card.results?.length) {
        card.results = upd.results;
        card.activeResultIndex = upd.activeResultIndex ?? upd.results.length - 1;
        card.status = 'done';
        card.error = '';
        card.needsUpdate = false;
      }
    }
  }
}

async function pollLiveRuns() {
  try {
    const res = await apiClient.listCanvasRuns();
    liveRuns.value = res.runs || [];
    syncCardUpdatesToActiveCanvas(liveRuns.value);
    const curRunning = liveRuns.value.filter((r) => r.status === 'running').length;
    const curDoneSteps = liveRuns.value.reduce(
      (sum, r) => sum + (r.steps || []).filter((s) => s.status === 'done').length,
      0,
    );
    if ((lastRunningCount > 0 && curRunning < lastRunningCount) || (lastStepDoneCount > 0 && curDoneSteps > lastStepDoneCount)) {
      const outRes = await apiClient.listOutputs();
      outputs.value = outRes.outputs || [];
      void canvas.refreshTasks();
    }
    lastRunningCount = curRunning;
    lastStepDoneCount = curDoneSteps;
  } catch {
    // ignore
  }
}

async function handleCancelQueueRun(run: LiveRunItem) {
  try {
    if (run.run_id.startsWith('node-')) {
      await canvas.cancelNode(run.current_card_id);
    } else {
      await apiClient.cancelCanvasRun(run.run_id);
      canvas.showToast('已发送中止任务指令');
    }
    void pollLiveRuns();
  } catch (err: any) {
    canvas.showToast(`中止失败：${err?.message || '未知错误'}`);
  }
}

async function copyText(text: string) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // fallback below
    }
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

async function copyTaskMessage(task: { id: string; message: string; status: string }) {
  const raw = String(task.message || '').trim();
  if (!raw) return;
  const ok = await copyText(raw);
  if (ok) {
    copiedTaskId.value = task.id;
    canvas.showToast(task.status === 'error' ? '已复制原始报错信息' : '已复制日志内容');
    window.setTimeout(() => {
      if (copiedTaskId.value === task.id) copiedTaskId.value = null;
    }, 1800);
  } else {
    canvas.showToast('复制失败，请手动选中复制');
  }
}

const videoOutputs = computed(() => outputs.value.filter((item) => item.kind === 'video'));
const imageOutputs = computed(() => outputs.value.filter((item) => item.kind === 'image'));
const filteredOutputs = computed(() => (mediaFilter.value === 'video' ? videoOutputs.value : imageOutputs.value));

function onOutputDragStart(event: DragEvent, item: OutputItem) {
  if (!event.dataTransfer) return;
  event.dataTransfer.setData('application/x-rh-history-output', JSON.stringify(item));
  event.dataTransfer.effectAllowed = 'copy';
}

function restoreToCanvasCenter(item: OutputItem) {
  ctxMenu.value = null;
  const cx = Math.round((window.innerWidth / 2 - canvas.viewport.x) / canvas.viewport.z - 120);
  const cy = Math.round((window.innerHeight / 2 - canvas.viewport.y) / canvas.viewport.z - 120);
  canvas.restoreFromHistoryOutput(item, cx, cy);
}

watch(
  () => canvas.tasks.length,
  () => {
    void refreshAll();
  },
);

async function refreshAll() {
  loading.value = true;
  try {
    const [outRes] = await Promise.all([apiClient.listOutputs(), canvas.refreshTasks(), pollLiveRuns()]);
    outputs.value = outRes.outputs || [];
  } catch {
    // ignore
  } finally {
    loading.value = false;
  }
}

function formatSize(bytes: number) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function formatTime(iso: string) {
  try {
    return new Date(iso).toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return '';
  }
}

function formatLogTime(iso?: string) {
  if (!iso) return '';
  try {
    return new Date(iso).toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  } catch {
    return '';
  }
}

function formatFullTime(iso?: string) {
  if (!iso) return '';
  try {
    return new Date(iso).toLocaleString('zh-CN', {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  } catch {
    return '';
  }
}

function formatDuration(ms?: number) {
  if (ms === undefined || ms === null || Number.isNaN(ms)) return '';
  if (ms < 1000) return `${Math.max(0, Math.round(ms))}ms`;
  const totalSec = ms / 1000;
  if (totalSec < 60) {
    return `${totalSec < 10 ? totalSec.toFixed(1) : Math.round(totalSec)}秒`;
  }
  const mins = Math.floor(totalSec / 60);
  const secs = Math.round(totalSec % 60);
  if (secs === 60) return `${mins + 1}分0秒`;
  return `${mins}分${secs}秒`;
}

function openContextMenu(event: MouseEvent, item: OutputItem) {
  ctxMenu.value = {
    x: Math.min(window.innerWidth - 150, event.clientX),
    y: Math.min(window.innerHeight - 130, event.clientY),
    item,
  };
}

function closeContextMenu() {
  ctxMenu.value = null;
}

async function handleDeleteOutput(item: OutputItem) {
  ctxMenu.value = null;
  try {
    await apiClient.deleteOutput(item.rel_path);
    outputs.value = outputs.value.filter((o) => o.rel_path !== item.rel_path);
    if (previewItem.value?.rel_path === item.rel_path) previewItem.value = null;
    canvas.showToast(`已删除：${item.name}`);
  } catch (err: any) {
    canvas.showToast(`删除失败：${err?.message || '未知错误'}`);
  }
}

function onKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    ctxMenu.value = null;
    if (previewItem.value) previewItem.value = null;
  }
}

onMounted(() => {
  void refreshAll();
  pollTimer = setInterval(() => {
    void pollLiveRuns();
  }, 2500);
  tickTimer = setInterval(() => {
    nowTick.value = Date.now();
  }, 1000);
  window.addEventListener('keydown', onKeyDown);
  window.addEventListener('click', closeContextMenu);
});

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer);
  if (tickTimer) clearInterval(tickTimer);
  window.removeEventListener('keydown', onKeyDown);
  window.removeEventListener('click', closeContextMenu);
});
</script>

<template>
  <aside class="drawer" @pointerdown.stop>
    <header class="drawer-head">
      <div class="tab-pills">
        <button type="button" class="tab-pill" :class="{ active: tab === 'outputs' }" @click="tab = 'outputs'">
          任务队列 ({{ outputs.length + runningRuns.length }})
          <span v-if="runningRuns.length" class="live-tab-dot">{{ runningRuns.length }} 运行中</span>
        </button>
        <button type="button" class="tab-pill" :class="{ active: tab === 'logs' }" @click="tab = 'logs'">
          运行日志
        </button>
      </div>
      <div class="head-actions">
        <button class="btn icon ghost" type="button" title="刷新" @click="refreshAll">
          <RefreshCw :size="14" :class="{ spin: loading }" />
        </button>
        <button class="btn icon ghost" type="button" @click="emit('close')">
          <X :size="15" />
        </button>
      </div>
    </header>

    <!-- Live Active Queue Banner (visible across both tabs so running jobs are never invisible!) -->
    <div v-if="runningRuns.length" class="live-queue-wrap">
      <div class="live-queue-head">
        <span class="live-pulse-dot" />
        <strong>任务队列 · {{ runningRuns.length }} 个运行中</strong>
      </div>
      <div v-for="run in runningRuns" :key="run.run_id" class="live-run-card">
        <div class="live-run-top">
          <div class="live-run-title">
            <Loader2 :size="13" class="spin lime" />
            <span class="live-ch-badge" :class="run.active_channel === 'rhtv-mcp' ? 'mcp' : 'api'">
              {{ run.active_channel === 'rhtv-mcp' ? 'RH MCP' : 'API' }}
            </span>
            <b :title="run.project_name || run.run_id">{{ run.project_name || '画布任务' }}</b>
          </div>
          <div class="live-run-right">
            <span class="live-elapsed">{{ formatElapsedFrom(run.created_at) }}</span>
            <button
              type="button"
              class="live-stop-btn"
              title="中止当前运行任务"
              @click.stop="handleCancelQueueRun(run)"
            >
              <Square :size="9" fill="currentColor" />
              中止
            </button>
          </div>
        </div>
        <div class="live-run-sub">
          <span>当前步骤：{{ Math.min(run.steps.length || 1, (run.current_step_index || 0) + 1) }}/{{ run.steps.length || 1 }} · {{ run.current_card_name || '提交中…' }}</span>
          <span v-if="run.steps[run.current_step_index]?.task_id" class="live-tid">
            Task {{ run.steps[run.current_step_index].task_id }}
          </span>
        </div>
        <div v-if="run.steps.length" class="live-steps-row">
          <span
            v-for="st in run.steps"
            :key="st.index"
            class="live-step-pill"
            :class="st.status"
          >
            {{ st.status === 'done' ? '✓' : st.status === 'running' ? '⟳' : st.status === 'error' ? '✕' : '○' }}
            {{ st.card_name }}
          </span>
        </div>
      </div>
    </div>

    <!-- Latest Failed Run Banner (visible across both tabs so failures never silently disappear!) -->
    <div v-else-if="latestErrorRun" class="live-error-wrap">
      <div class="live-error-head">
        <strong>最近一次运行失败 · {{ latestErrorRun.project_name || '画布任务' }}</strong>
        <div class="live-error-actions">
          <button
            type="button"
            class="copy-log-btn"
            :class="{ copied: copiedTaskId === latestErrorRun.run_id }"
            @click.stop="copyTaskMessage({ id: latestErrorRun.run_id, message: latestErrorRun.error || '', status: 'error' })"
          >
            <Check v-if="copiedTaskId === latestErrorRun.run_id" :size="11" />
            <Copy v-else :size="11" />
            <span>{{ copiedTaskId === latestErrorRun.run_id ? '已复制' : 'Copy' }}</span>
          </button>
          <button type="button" class="copy-log-btn" @click.stop="tab = 'logs'">日志</button>
          <button
            type="button"
            class="copy-log-btn"
            title="关闭提示"
            @click.stop="dismissedErrorRunId = latestErrorRun.run_id"
          >
            <X :size="11" />
          </button>
        </div>
      </div>
      <div class="live-error-body">{{ latestErrorRun.error }}</div>
    </div>

    <!-- Tab 1: Task Queue & Outputs Grid (Video / Image) -->
    <div v-if="tab === 'outputs'" class="drawer-body">
      <div class="filter-bar">
        <button type="button" class="filter-chip" :class="{ active: mediaFilter === 'video' }" @click="mediaFilter = 'video'">
          视频 ({{ videoOutputs.length }})
        </button>
        <button type="button" class="filter-chip" :class="{ active: mediaFilter === 'image' }" @click="mediaFilter = 'image'">
          图片 ({{ imageOutputs.length }})
        </button>
      </div>
      <div v-if="!filteredOutputs.length && !generatingGridCards.length" class="empty">
        暂无{{ mediaFilter === 'video' ? '视频' : '图片' }}任务产物
      </div>
      <div v-else class="video-grid">
        <!-- Spinning live generating / queued cards right inside the grid -->
        <article
          v-for="g in generatingGridCards"
          :key="g.key"
          class="out-card generating-card"
          :class="g.status"
        >
          <div class="out-media generating-stage">
            <div class="gen-spinner-ring">
              <Loader2 :size="26" class="spin lime" />
            </div>
            <strong class="gen-status-text">
              {{ g.status === 'running' ? (g.kind === 'video' ? '视频生成中…' : '图片生成中…') : '队列等待中…' }}
            </strong>
            <span class="gen-step-sub">{{ g.stepLabel }}</span>
            <span class="gen-elapsed-pill">{{ formatElapsedFrom(g.run.created_at) }}</span>
            <span class="gen-ch-tag" :class="g.run.active_channel === 'rhtv-mcp' ? 'mcp' : 'api'">
              {{ g.run.active_channel === 'rhtv-mcp' ? 'RH MCP' : 'API' }}
            </span>
            <button
              type="button"
              class="gen-cancel-chip"
              title="中止任务"
              @click.stop="handleCancelQueueRun(g.run)"
            >
              <Square :size="9" fill="currentColor" /> 中止
            </button>
          </div>
          <div class="out-meta">
            <div class="out-name" :title="g.title">
              <Film v-if="g.kind === 'video'" :size="11" class="lime" />
              <ImageIcon v-else :size="11" class="sky" />
              <span>{{ g.title }}</span>
            </div>
            <div class="out-sub">
              <span>{{ g.status === 'running' ? '进行中' : '排队中' }}</span>
              <span>{{ g.taskId ? `#${g.taskId.slice(-6)}` : '调度中' }}</span>
            </div>
          </div>
        </article>

        <article
          v-for="item in filteredOutputs"
          :key="item.url"
          class="out-card"
          draggable="true"
          :title="item.meta ? '按住拖到画布回溯当时生成配置 · 左键预览 · 右键菜单' : '按住拖到画布复用素材 · 左键预览 · 右键菜单'"
          @dragstart="onOutputDragStart($event, item)"
          @click="previewItem = item"
          @contextmenu.prevent="openContextMenu($event, item)"
        >
          <div class="out-media">
            <video
              v-if="item.kind === 'video'"
              :src="item.url"
              muted
              preload="metadata"
              playsinline
              class="out-video"
            />
            <img
              v-else
              :src="item.url"
              :alt="item.name"
              loading="lazy"
              draggable="false"
              class="out-video"
            />
            <span v-if="item.kind === 'video'" class="play-badge">
              <Play :size="16" fill="currentColor" />
            </span>
            <span v-if="item.meta" class="meta-badge" title="含生成配置，拖到画布可回溯">可回溯</span>
            <span
              v-if="item.meta?.duration_ms !== undefined && item.meta?.duration_ms !== null"
              class="duration-badge"
              :title="`调用耗时：${formatDuration(item.meta.duration_ms)} (${item.meta.duration_ms} ms)`"
            >
              耗时 {{ formatDuration(item.meta.duration_ms) }}
            </span>
          </div>
          <div class="out-meta">
            <div class="out-name" :title="item.name">
              <Film v-if="item.kind === 'video'" :size="11" class="lime" />
              <ImageIcon v-else :size="11" class="sky" />
              <span>{{ item.meta?.name || item.name }}</span>
            </div>
            <div class="out-sub">
              <span>{{ formatSize(item.size) }}</span>
              <span>{{ formatTime(item.created_at) }}</span>
            </div>
          </div>
        </article>
      </div>
    </div>

    <!-- Tab 2: Task Logs -->
    <div v-else class="drawer-body">
      <div v-if="!canvas.tasks.length" class="empty">暂无运行记录，点击节点上的「运行」即可查看执行日志。</div>
      <div v-for="task in canvas.tasks" :key="task.id" class="task-row" :class="task.status">
        <div class="task-top">
          <b>{{ task.node_name }}</b>
          <div class="task-top-right">
            <button
              v-if="task.message"
              type="button"
              class="copy-log-btn"
              :class="{ copied: copiedTaskId === task.id }"
              title="复制原始信息"
              @click.stop="copyTaskMessage(task)"
            >
              <Check v-if="copiedTaskId === task.id" :size="11" />
              <Copy v-else :size="11" />
              <span>{{ copiedTaskId === task.id ? '已复制' : 'Copy' }}</span>
            </button>
            <span class="state">{{ task.status === 'done' ? '完成' : task.status === 'error' ? '失败' : '运行中' }}</span>
          </div>
        </div>
        <p>{{ task.message }}</p>
        <div class="task-meta">
          <span class="task-provider" :title="task.provider || task.node_type">{{ task.provider || task.node_type }}</span>
          <div class="task-meta-sub">
            <span v-if="task.created_at" class="task-time" :title="`调用时间：${formatFullTime(task.created_at)}`">
              调用 {{ formatLogTime(task.created_at) }}
            </span>
            <span
              v-if="task.duration_ms !== undefined"
              class="task-duration"
              :title="`${task.duration_ms} ms`"
            >
              耗时 {{ formatDuration(task.duration_ms) }}
            </span>
          </div>
        </div>
      </div>
    </div>

    <!-- Right-Click Context Menu -->
    <Teleport to="body">
      <div
        v-if="ctxMenu"
        class="ctx-menu"
        :style="{ left: ctxMenu.x + 'px', top: ctxMenu.y + 'px' }"
        @click.stop
        @pointerdown.stop
      >
        <button type="button" class="ctx-item" @click="restoreToCanvasCenter(ctxMenu.item)">
          <RotateCcw :size="13" /> {{ ctxMenu.item.meta ? '回溯配置到画布' : '添加到画布' }}
        </button>
        <button
          type="button"
          class="ctx-item"
          @click="
            previewItem = ctxMenu.item;
            ctxMenu = null;
          "
        >
          <Play :size="13" /> 大图预览
        </button>
        <a
          :href="ctxMenu.item.url"
          :download="ctxMenu.item.name"
          class="ctx-item"
          @click="ctxMenu = null"
        >
          <Download :size="13" /> 下载文件
        </a>
        <button type="button" class="ctx-item danger" @click="handleDeleteOutput(ctxMenu.item)">
          <Trash2 :size="13" /> 删除文件
        </button>
      </div>
    </Teleport>

    <!-- Fullscreen Video Lightbox Preview -->
    <Teleport to="body">
      <div v-if="previewItem" class="lightbox-backdrop" @click.self="previewItem = null" @pointerdown.stop>
        <div class="lightbox-box">
          <header class="lightbox-head">
            <div class="lightbox-title">
              <Film :size="15" class="lime" />
              <strong>{{ previewItem.name }}</strong>
              <span class="lightbox-meta">
                {{ formatSize(previewItem.size) }} · {{ formatTime(previewItem.created_at) }}
                <template v-if="previewItem.meta?.duration_ms !== undefined && previewItem.meta?.duration_ms !== null">
                  · 耗时 {{ formatDuration(previewItem.meta.duration_ms) }}
                </template>
              </span>
            </div>
            <div class="lightbox-actions">
              <a :href="previewItem.url" :download="previewItem.name" class="lightbox-dl-btn">
                <Download :size="14" /> 下载成片
              </a>
              <button type="button" class="lightbox-close-btn" title="关闭预览" @click="previewItem = null">
                <X :size="16" />
              </button>
            </div>
          </header>
          <div class="lightbox-stage">
            <video
              v-if="previewItem.kind === 'video'"
              :src="previewItem.url"
              controls
              autoplay
              loop
              playsinline
              class="lightbox-video"
            />
            <img
              v-else
              :src="previewItem.url"
              :alt="previewItem.name"
              class="lightbox-video"
            />
          </div>
        </div>
      </div>
    </Teleport>
  </aside>
</template>

<style scoped>
.drawer {
  position: fixed;
  top: 64px;
  right: 16px;
  bottom: 16px;
  z-index: 65;
  width: 392px;
  max-width: calc(100vw - 32px);
  border-radius: 16px;
  border: 1px solid var(--line-strong);
  background: var(--toolbar-surface);
  backdrop-filter: blur(20px);
  box-shadow: var(--shadow);
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.drawer-head {
  padding: 10px 12px;
  border-bottom: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-shrink: 0;
}

.tab-pills {
  display: inline-flex;
  gap: 4px;
  padding: 2px;
  border-radius: 999px;
  background: var(--surface-group);
}

.tab-pill {
  border: 0;
  border-radius: 999px;
  padding: 5px 11px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}

.tab-pill.active {
  background: var(--surface-selected);
  color: #ffffff;
}

.head-actions {
  display: flex;
  gap: 4px;
}

.drawer-body {
  flex: 1;
  min-height: 0;
  min-width: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.filter-bar {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
  flex-shrink: 0;
}

.filter-chip {
  border: 1px solid var(--line);
  border-radius: 9px;
  padding: 5px 6px;
  background: var(--surface-group);
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
}

.filter-chip.active {
  background: var(--surface-selected);
  border-color: var(--accent-border);
  color: var(--accent);
  font-weight: 600;
}

.meta-badge {
  position: absolute;
  top: 6px;
  left: 6px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(16, 12, 28, 0.86);
  border: 1px solid var(--accent-border);
  color: var(--accent-light);
  font-size: 10px;
  font-weight: 600;
}

.duration-badge {
  position: absolute;
  right: 6px;
  bottom: 6px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(15, 15, 17, 0.82);
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: rgba(255, 255, 255, 0.9);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
}

.sky {
  color: #62b5ff;
  flex-shrink: 0;
}

.empty {
  padding: 32px 14px;
  text-align: center;
  color: var(--muted);
  font-size: 12px;
}

.video-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.out-card {
  flex-shrink: 0;
  border-radius: 12px;
  overflow: hidden;
  background: var(--panel);
  border: 1px solid var(--line);
  cursor: pointer;
  transition: border-color 0.14s ease, transform 0.14s ease;
}

.out-card:hover {
  border-color: var(--accent);
  transform: translateY(-1px);
}

.out-media {
  position: relative;
  width: 100%;
  aspect-ratio: 9 / 14;
  background: #0b0b0d;
  overflow: hidden;
}

.out-video {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.play-badge {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: 36px;
  height: 36px;
  border-radius: 50%;
  background: rgba(0, 0, 0, 0.62);
  border: 1px solid rgba(255, 255, 255, 0.32);
  color: #ffffff;
  display: grid;
  place-items: center;
  transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
}

.out-card:hover .play-badge {
  background: var(--accent-strong);
  border-color: var(--accent-light);
  color: var(--accent-fg);
}

.out-meta {
  padding: 7px 8px;
  display: grid;
  gap: 3px;
}

.out-name {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  font-weight: 500;
}

.out-name span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lime {
  color: var(--accent);
  flex-shrink: 0;
}

.out-sub {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 10px;
  color: var(--muted);
}

/* Right-Click Context Menu */
.ctx-menu {
  position: fixed;
  z-index: 300;
  width: 142px;
  padding: 5px;
  border-radius: 12px;
  background: rgba(25, 25, 28, 0.98);
  border: 1px solid var(--line-strong);
  box-shadow: var(--shadow);
  backdrop-filter: blur(16px);
  display: grid;
  gap: 2px;
}

.ctx-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  font-size: 12.5px;
  text-align: left;
  text-decoration: none;
  cursor: pointer;
}

.ctx-item:hover {
  background: rgba(255, 255, 255, 0.08);
}

.ctx-item.danger {
  color: #ff8080;
}

.ctx-item.danger:hover {
  background: rgba(255, 107, 107, 0.16);
  color: #ffb8b8;
}

/* Fullscreen Lightbox */
.lightbox-backdrop {
  position: fixed;
  inset: 0;
  z-index: 260;
  background: rgba(0, 0, 0, 0.82);
  backdrop-filter: blur(10px);
  display: grid;
  place-items: center;
  padding: 24px;
}

.lightbox-box {
  width: min(860px, 94vw);
  max-height: 92vh;
  border-radius: 18px;
  background: #161618;
  color: #f5f5f7;
  border: 1px solid rgba(255, 255, 255, 0.14);
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.65);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.lightbox-head {
  padding: 12px 16px;
  background: rgba(255, 255, 255, 0.03);
  border-bottom: 1px solid rgba(255, 255, 255, 0.09);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.lightbox-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  color: #f5f5f7;
}

.lightbox-title .lime {
  color: var(--accent-light);
  flex-shrink: 0;
}

.lightbox-title strong {
  font-size: 13.5px;
  font-weight: 600;
  color: #f5f5f7;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.lightbox-meta {
  font-size: 12px;
  color: rgba(255, 255, 255, 0.62);
  white-space: nowrap;
}

.lightbox-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.lightbox-dl-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 13px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.1);
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: #f5f5f7;
  font-size: 12.5px;
  font-weight: 500;
  text-decoration: none;
  white-space: nowrap;
  transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.lightbox-dl-btn:hover {
  background: var(--accent-soft);
  border-color: var(--accent-border);
  color: var(--accent-light);
}

.lightbox-close-btn {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.08);
  color: rgba(255, 255, 255, 0.86);
  display: grid;
  place-items: center;
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease;
}

.lightbox-close-btn:hover {
  background: rgba(255, 255, 255, 0.18);
  color: #ffffff;
}

.lightbox-stage {
  flex: 1;
  min-height: 0;
  background: #0a0a0c;
  display: grid;
  place-items: center;
  padding: 16px;
}

.lightbox-video {
  max-width: 100%;
  max-height: 76vh;
  border-radius: 10px;
  background: #000000;
}

.task-row {
  flex-shrink: 0;
  width: 100%;
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
  overflow: hidden;
  padding: 10px 11px;
  border-radius: 10px;
  background: var(--panel-2);
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.task-row.done {
  border-color: rgba(168, 85, 247, 0.36);
}

.task-row.error {
  border-color: rgba(255, 107, 107, 0.45);
}

.task-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  min-width: 0;
  max-width: 100%;
}

.task-top b {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}

.task-top-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.copy-log-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 7px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.06);
  color: rgba(255, 255, 255, 0.78);
  font-size: 11px;
  line-height: 1.3;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.copy-log-btn:hover {
  background: rgba(255, 255, 255, 0.14);
  border-color: rgba(255, 255, 255, 0.28);
  color: #ffffff;
}

.copy-log-btn.copied {
  border-color: var(--accent-border);
  background: var(--accent-soft);
  color: var(--accent-light);
}

.state {
  font-size: 11px;
  color: var(--accent-light);
  white-space: nowrap;
}

.task-row.error .state {
  color: var(--danger);
}

.task-row p {
  margin: 0;
  font-size: 12px;
  line-height: 1.45;
  color: var(--muted);
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
  word-break: break-word;
  white-space: pre-wrap;
  user-select: text;
}

.task-meta {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 11px;
  color: var(--muted);
  margin-top: 2px;
  min-width: 0;
  max-width: 100%;
}

.task-provider {
  display: block;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10.5px;
  color: rgba(255, 255, 255, 0.58);
}

.task-meta-sub {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 8px;
  min-width: 0;
  max-width: 100%;
  font-variant-numeric: tabular-nums;
}

.task-time {
  color: rgba(255, 255, 255, 0.56);
  white-space: nowrap;
}

.task-duration {
  margin-left: auto;
  white-space: nowrap;
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.live-tab-dot {
  margin-left: 5px;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10px;
  font-weight: 600;
  background: rgba(168, 85, 247, 0.25);
  color: #e9d5ff;
  border: 1px solid rgba(168, 85, 247, 0.5);
}

.live-queue-wrap {
  padding: 10px 12px;
  border-bottom: 1px solid rgba(168, 85, 247, 0.28);
  background: linear-gradient(180deg, rgba(168, 85, 247, 0.12), rgba(17, 15, 26, 0.45));
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.live-error-wrap {
  padding: 10px 12px;
  border-bottom: 1px solid rgba(255, 107, 107, 0.36);
  background: linear-gradient(180deg, rgba(255, 107, 107, 0.16), rgba(34, 14, 18, 0.52));
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  flex-shrink: 0;
}

.live-error-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.live-error-head strong {
  font-size: 12px;
  color: #fecaca;
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.live-error-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.live-error-body {
  font-size: 11.5px;
  line-height: 1.45;
  color: #ffd7d7;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  max-height: 120px;
  overflow-y: auto;
  user-select: text;
}

.live-queue-head {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: #f3e8ff;
}

.live-pulse-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #22d3ee;
  box-shadow: 0 0 8px rgba(34, 211, 238, 0.85);
  animation: livePulse 1.4s ease-in-out infinite;
}

@keyframes livePulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.45; transform: scale(0.8); }
}

.live-run-card {
  border-radius: 10px;
  padding: 9px 10px;
  background: rgba(12, 11, 18, 0.86);
  border: 1px solid rgba(168, 85, 247, 0.35);
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
  overflow: hidden;
}

.live-run-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.live-run-title {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 12px;
  color: #fff;
}

.live-run-title b {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.live-ch-badge {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 999px;
  flex-shrink: 0;
}

.live-ch-badge.mcp {
  background: rgba(6, 182, 212, 0.22);
  color: #67e8f9;
  border: 1px solid rgba(6, 182, 212, 0.45);
}

.live-ch-badge.api {
  background: rgba(168, 85, 247, 0.22);
  color: #d8b4fe;
  border: 1px solid rgba(168, 85, 247, 0.45);
}

.live-run-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.live-elapsed {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: #c4b5fd;
}

.live-stop-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 7px;
  border-radius: 6px;
  border: 1px solid rgba(244, 63, 94, 0.45);
  background: rgba(244, 63, 94, 0.16);
  color: #fda4af;
  font-size: 10px;
  cursor: pointer;
}

.live-stop-btn:hover {
  background: rgba(244, 63, 94, 0.3);
}

.live-run-sub {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 6px;
  min-width: 0;
  font-size: 11px;
  color: rgba(255, 255, 255, 0.72);
}

.live-run-sub span {
  min-width: 0;
  overflow-wrap: anywhere;
}

.live-tid {
  font-family: ui-monospace, monospace;
  font-size: 10px;
  color: rgba(103, 232, 249, 0.85);
  overflow-wrap: anywhere;
}

.live-steps-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.live-step-pill {
  font-size: 10px;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.06);
  color: rgba(255, 255, 255, 0.6);
  border: 1px solid rgba(255, 255, 255, 0.1);
}

.live-step-pill.running {
  background: rgba(168, 85, 247, 0.24);
  color: #f3e8ff;
  border-color: rgba(168, 85, 247, 0.55);
}

.live-step-pill.done {
  background: rgba(16, 185, 129, 0.18);
  color: #6ee7b7;
  border-color: rgba(16, 185, 129, 0.4);
}

.live-step-pill.error {
  background: rgba(244, 63, 94, 0.18);
  color: #fda4af;
  border-color: rgba(244, 63, 94, 0.4);
}

.generating-card {
  border-color: rgba(168, 85, 247, 0.65) !important;
  box-shadow: 0 0 18px rgba(168, 85, 247, 0.22);
  animation: cardBreathe 2.2s ease-in-out infinite;
  cursor: default !important;
}

.generating-card.pending {
  border-color: rgba(34, 211, 238, 0.45) !important;
  box-shadow: 0 0 12px rgba(34, 211, 238, 0.14);
}

@keyframes cardBreathe {
  0%, 100% { border-color: rgba(168, 85, 247, 0.45); }
  50% { border-color: rgba(34, 211, 238, 0.85); }
}

.generating-stage {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 12px 8px;
  background: radial-gradient(circle at 50% 35%, rgba(168, 85, 247, 0.2), rgba(11, 10, 18, 0.96));
  position: relative;
}

.gen-spinner-ring {
  width: 46px;
  height: 46px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  background: rgba(168, 85, 247, 0.14);
  border: 1px solid rgba(168, 85, 247, 0.45);
}

.gen-status-text {
  font-size: 12px;
  color: #f5f3ff;
  text-align: center;
}

.gen-step-sub {
  font-size: 10px;
  color: rgba(255, 255, 255, 0.68);
  text-align: center;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gen-elapsed-pill {
  font-size: 10px;
  font-variant-numeric: tabular-nums;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(34, 211, 238, 0.16);
  color: #67e8f9;
  border: 1px solid rgba(34, 211, 238, 0.35);
}

.gen-ch-tag {
  position: absolute;
  top: 7px;
  left: 7px;
  font-size: 9px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 999px;
}

.gen-ch-tag.mcp {
  background: rgba(6, 182, 212, 0.26);
  color: #67e8f9;
  border: 1px solid rgba(6, 182, 212, 0.5);
}

.gen-ch-tag.api {
  background: rgba(168, 85, 247, 0.26);
  color: #e9d5ff;
  border: 1px solid rgba(168, 85, 247, 0.5);
}

.gen-cancel-chip {
  position: absolute;
  top: 7px;
  right: 7px;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 6px;
  border-radius: 6px;
  border: 1px solid rgba(244, 63, 94, 0.45);
  background: rgba(244, 63, 94, 0.2);
  color: #fda4af;
  font-size: 9px;
  cursor: pointer;
}

.gen-cancel-chip:hover {
  background: rgba(244, 63, 94, 0.36);
}
</style>
