<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { Check, Link2, RefreshCw, Search, X } from 'lucide-vue-next';
import { apiClient } from '@/api/client';
import { useProjectsStore } from '@/stores/projects';
import { useCanvasStore } from '@/stores/canvas';

interface RemoteCanvasItem {
  canvas_id: string;
  name: string;
  node_count: number;
  thumbnail: string;
  updated_time: string;
  remote_order: number;
  url: string;
  bound_project_id: string;
  bound_project_name: string;
  bound_stage: string;
}

const props = defineProps<{
  projectId: string;
  projectName: string;
  currentCanvasId?: string;
}>();

const emit = defineEmits<{
  close: [];
  bound: [canvasId: string];
}>();

const projects = useProjectsStore();
const canvas = useCanvasStore();

const urlOrId = ref(props.currentCanvasId ? `https://www.runninghub.cn/canvas/${props.currentCanvasId}` : '');
const search = ref('');
const loadingList = ref(false);
const listError = ref('');
const remoteCanvases = ref<RemoteCanvasItem[]>([]);
const selectedRemote = ref<RemoteCanvasItem | null>(null);
const binding = ref(false);
const bindError = ref('');

function normalizeMatch(s: string) {
  return (s || '')
    .normalize('NFKC')
    .toLowerCase()
    .replace(/模版/g, '模板')
    .replace(/[\s:：\-_/\\·.,，。、()（）[\]【】'"`~!?！？+]+/g, '');
}

const filteredCanvases = computed(() => {
  const q = search.value.trim().toLowerCase();
  const targetNorm = normalizeMatch(props.projectName);
  const items = remoteCanvases.value.filter((item) => {
    if (!q) return true;
    return (
      item.name.toLowerCase().includes(q) ||
      item.canvas_id.toLowerCase().includes(q) ||
      item.url.toLowerCase().includes(q)
    );
  });
  return [...items].sort((a, b) => {
    const aCur = a.canvas_id === props.currentCanvasId ? 1 : 0;
    const bCur = b.canvas_id === props.currentCanvasId ? 1 : 0;
    if (aCur !== bCur) return bCur - aCur;
    const aExact = targetNorm && normalizeMatch(a.name) === targetNorm ? 1 : 0;
    const bExact = targetNorm && normalizeMatch(b.name) === targetNorm ? 1 : 0;
    if (aExact !== bExact) return bExact - aExact;
    return a.remote_order - b.remote_order;
  });
});

async function fetchRemoteList() {
  loadingList.value = true;
  listError.value = '';
  try {
    const res = await apiClient.listRhtvRemoteCanvases('personal');
    remoteCanvases.value = res.canvases || [];
    if (props.currentCanvasId) {
      const found = remoteCanvases.value.find((c) => c.canvas_id === props.currentCanvasId);
      if (found) selectedRemote.value = found;
    }
  } catch (err: any) {
    listError.value = err?.message || '获取 RH 线上画布列表失败（仍可直接粘贴画布 URL 或 ID 绑定）';
  } finally {
    loadingList.value = false;
  }
}

function pickRemote(item: RemoteCanvasItem) {
  selectedRemote.value = item;
  urlOrId.value = item.url;
  bindError.value = '';
}

function handleManualInput() {
  bindError.value = '';
  const val = urlOrId.value.trim();
  const matched = remoteCanvases.value.find((c) => c.url === val || c.canvas_id === val);
  selectedRemote.value = matched || null;
}

async function handleConfirmBind() {
  const raw = urlOrId.value.trim();
  if (!raw || binding.value) {
    bindError.value = '请先粘贴 RunningHub 画布 URL / ID，或在下方列表中选择一张画布';
    return;
  }
  binding.value = true;
  bindError.value = '';
  try {
    const picked = selectedRemote.value;
    const updated = await projects.bindProjectRhtv(props.projectId, {
      canvas_url: raw,
      canvas_id: picked?.canvas_id,
      canvas_name: picked?.name,
      thumbnail: picked?.thumbnail,
      updated_time: picked?.updated_time,
      remote_order: picked?.remote_order,
      preserve_name: true,
    });
    if (projects.activeProjectId === props.projectId) {
      canvas.loadSnapshot(updated.snapshot);
    }
    const cid = updated.rhtv_binding?.canvas_id || picked?.canvas_id || raw;
    canvas.showToast(`已绑定 RH 线上画布（${cid}），原有封面、名称与映射配置已保留`);
    emit('bound', cid);
    emit('close');
  } catch (err: any) {
    bindError.value = err?.message || '绑定失败，请确认 URL / ID 正确且已登录对应 RH 账号';
  } finally {
    binding.value = false;
  }
}

onMounted(() => {
  void fetchRemoteList();
});
</script>

<template>
  <Teleport to="body">
    <div class="bind-backdrop" @click.self="emit('close')">
      <div class="bind-modal" role="dialog" aria-modal="true" aria-label="绑定 RunningHub 线上画布">
        <header class="bind-head">
          <div class="bind-title">
            <Link2 :size="16" class="accent-icon" />
            <div>
              <h3>绑定 RunningHub 线上画布</h3>
              <p>目标画布：<strong>{{ projectName }}</strong></p>
            </div>
          </div>
          <button type="button" class="btn icon" title="关闭" @click="emit('close')">
            <X :size="15" />
          </button>
        </header>

        <div class="bind-body">
          <div class="url-box">
            <label class="field-label">粘贴 RH 画布 URL 或 canvas_id</label>
            <div class="url-row">
              <input
                v-model="urlOrId"
                class="field url-input"
                placeholder="例如 https://www.runninghub.cn/canvas/1909... 或直接粘贴 canvas_id"
                @input="handleManualInput"
                @keydown.enter.prevent="handleConfirmBind"
              />
              <button
                type="button"
                class="btn primary"
                :disabled="binding || !urlOrId.trim()"
                @click="handleConfirmBind"
              >
                <RefreshCw v-if="binding" :size="13" class="spin" />
                {{ binding ? '绑定中…' : '确认绑定' }}
              </button>
            </div>
            <p class="hint-text">
              绑定后会从该 RH 线上画布拉取最新节点映射（用于 MCP 运行），并<strong>保留当前画布名称、封面、上线状态与 app_config 映射</strong>。
            </p>
            <div v-if="bindError" class="err-box">{{ bindError }}</div>
          </div>

          <div class="list-section">
            <div class="list-bar">
              <span class="field-label">或从当前 RH 账号的线上画布中选择</span>
              <div class="list-bar-right">
                <div class="search-wrap">
                  <Search :size="13" class="search-ic" />
                  <input
                    v-model="search"
                    class="field search-sm"
                    placeholder="搜索线上画布名或 ID…"
                  />
                </div>
                <button
                  type="button"
                  class="btn icon"
                  title="刷新 RH 线上列表"
                  :disabled="loadingList"
                  @click="fetchRemoteList"
                >
                  <RefreshCw :size="13" :class="{ spin: loadingList }" />
                </button>
              </div>
            </div>

            <div v-if="loadingList && !remoteCanvases.length" class="list-empty">
              正在通过 RHTV MCP 读取当前账号线上画布…
            </div>
            <div v-else-if="listError" class="err-box">{{ listError }}</div>
            <div v-else-if="!filteredCanvases.length" class="list-empty">
              没有找到匹配的 RH 线上画布
            </div>
            <div v-else class="remote-list">
              <button
                v-for="item in filteredCanvases"
                :key="item.canvas_id"
                type="button"
                class="remote-item"
                :class="{
                  active: selectedRemote?.canvas_id === item.canvas_id || urlOrId.includes(item.canvas_id),
                }"
                @click="pickRemote(item)"
              >
                <div class="remote-thumb">
                  <img v-if="item.thumbnail" :src="item.thumbnail" :alt="item.name" referrerpolicy="no-referrer" />
                  <span v-else>◇</span>
                </div>
                <div class="remote-info">
                  <div class="remote-name-row">
                    <strong class="remote-name">{{ item.name }}</strong>
                    <span v-if="item.canvas_id === currentCanvasId" class="tag current">当前已绑</span>
                    <span
                      v-else-if="item.bound_project_id && item.bound_project_id !== projectId"
                      class="tag used"
                      :title="`已被本地画布「${item.bound_project_name}」绑定`"
                    >
                      已绑: {{ item.bound_project_name }}
                    </span>
                  </div>
                  <div class="remote-sub">
                    <span>{{ item.node_count }} 节点</span>
                    <span class="mono">{{ item.canvas_id }}</span>
                  </div>
                </div>
                <div class="remote-check">
                  <Check
                    v-if="selectedRemote?.canvas_id === item.canvas_id || urlOrId.includes(item.canvas_id)"
                    :size="15"
                  />
                </div>
              </button>
            </div>
          </div>
        </div>

        <footer class="bind-foot">
          <button type="button" class="btn" :disabled="binding" @click="emit('close')">取消</button>
          <button
            type="button"
            class="btn primary"
            :disabled="binding || !urlOrId.trim()"
            @click="handleConfirmBind"
          >
            {{ binding ? '正在绑定并拉取映射…' : '绑定选中画布' }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.bind-backdrop {
  position: fixed;
  inset: 0;
  z-index: 950;
  background: rgba(6, 5, 14, 0.72);
  backdrop-filter: blur(6px);
  display: grid;
  place-items: center;
  padding: 20px;
}

.bind-modal {
  width: min(680px, 94vw);
  max-height: 84vh;
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 16px;
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.6);
  overflow: hidden;
}

.bind-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 20px;
  border-bottom: 1px solid var(--line);
}

.bind-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

.accent-icon {
  color: #22d3ee;
  flex-shrink: 0;
}

.bind-title h3 {
  margin: 0;
  font-size: 15px;
}

.bind-title p {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.bind-body {
  padding: 16px 20px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.field-label {
  display: block;
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
  margin-bottom: 8px;
}

.url-row {
  display: flex;
  gap: 8px;
}

.url-input {
  flex: 1;
  min-width: 0;
}

.hint-text {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.5;
}

.err-box {
  margin-top: 8px;
  padding: 8px 12px;
  border-radius: 8px;
  background: rgba(239, 68, 68, 0.14);
  border: 1px solid rgba(239, 68, 68, 0.35);
  color: #fca5a5;
  font-size: 12px;
}

.list-section {
  display: flex;
  flex-direction: column;
  min-height: 220px;
}

.list-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}

.list-bar .field-label {
  margin-bottom: 0;
}

.list-bar-right {
  display: flex;
  align-items: center;
  gap: 6px;
}

.search-wrap {
  position: relative;
}

.search-ic {
  position: absolute;
  left: 9px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--muted);
  pointer-events: none;
}

.search-sm {
  width: 210px;
  padding-left: 28px;
  height: 30px;
  font-size: 12px;
}

.list-empty {
  padding: 28px 14px;
  text-align: center;
  font-size: 12px;
  color: var(--muted);
  border: 1px dashed var(--line);
  border-radius: 10px;
}

.remote-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 320px;
  overflow-y: auto;
  padding-right: 2px;
}

.remote-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  text-align: left;
  padding: 8px 10px;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.025);
  border: 1px solid var(--line);
  color: var(--text);
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.remote-item:hover {
  border-color: rgba(168, 85, 247, 0.45);
  background: rgba(168, 85, 247, 0.08);
}

.remote-item.active {
  border-color: rgba(34, 211, 238, 0.7);
  background: rgba(6, 182, 212, 0.12);
}

.remote-thumb {
  width: 36px;
  height: 48px;
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.04);
  overflow: hidden;
  display: grid;
  place-items: center;
  flex-shrink: 0;
  color: var(--muted);
  font-size: 14px;
}

.remote-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.remote-info {
  flex: 1;
  min-width: 0;
}

.remote-name-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.remote-name {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 320px;
}

.tag {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 999px;
  font-weight: 600;
}

.tag.current {
  background: rgba(6, 182, 212, 0.22);
  color: #67e8f9;
}

.tag.used {
  background: rgba(255, 255, 255, 0.08);
  color: var(--muted);
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.remote-sub {
  margin-top: 3px;
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 11px;
  color: var(--muted);
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  opacity: 0.85;
}

.remote-check {
  width: 20px;
  display: grid;
  place-items: center;
  color: #22d3ee;
  flex-shrink: 0;
}

.bind-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 20px;
  border-top: 1px solid var(--line);
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
