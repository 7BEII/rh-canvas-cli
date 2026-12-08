<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import {
  X,
  Save,
  Sparkles,
  Image as ImageIcon,
  Film,
  CheckCircle2,
  AlertTriangle,
  ArrowRight,
  Wand2,
  Rocket,
  Check,
  ZoomIn,
  ImagePlus,
  Upload,
  RotateCcw,
  Trash2,
  Play,
} from 'lucide-vue-next';
import { apiClient } from '@/api/client';
import { useCanvasStore } from '@/stores/canvas';
import { useProjectsStore } from '@/stores/projects';
import type { AppConfig, CanvasCard } from '@/types/canvas';

const emit = defineEmits<{
  (e: 'close'): void;
}>();

const canvas = useCanvasStore();
const projects = useProjectsStore();

const saving = ref(false);
const selectedInputId = ref('');
const selectedOutputId = ref('');
const coverDraft = ref('');
const previewVideoDraft = ref('');
const uploadingCover = ref(false);
const uploadingVideo = ref(false);
const coverFileInput = ref<HTMLInputElement | null>(null);
const videoFileInput = ref<HTMLInputElement | null>(null);
const historyVideosLoading = ref(false);
const historyVideos = ref<Array<{ url: string; name: string; sub: string; source: 'canvas' | 'history' }>>([]);
const zoomPreview = ref<{ url: string; name: string; isVideo: boolean } | null>(null);

function isVideoUrl(url: string): boolean {
  return /\.(mp4|mov|webm|mkv)(\?|$)/i.test(url);
}

function openZoomMedia(url: string, name: string) {
  if (!url) return;
  zoomPreview.value = {
    url,
    name,
    isVideo: isVideoUrl(url),
  };
}

function openZoomPreview(card: CanvasCard) {
  const url = cardMediaUrl(card);
  if (!url) return;
  openZoomMedia(url, card.name || card.id);
}

function handleHoverVideoEnter(e: Event) {
  const v = e.currentTarget as HTMLVideoElement | null;
  if (!v) return;
  v.play().catch(() => {});
}

function handleHoverVideoLeave(e: Event) {
  const v = e.currentTarget as HTMLVideoElement | null;
  if (!v) return;
  v.pause();
  try {
    v.currentTime = 0;
  } catch {
    // ignore seek error before metadata loads
  }
}

function formatShortTime(iso?: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

async function loadHistoryVideos() {
  historyVideosLoading.value = true;
  try {
    const seen = new Set<string>();
    const list: Array<{ url: string; name: string; sub: string; source: 'canvas' | 'history' }> = [];

    // 1. Current canvas video nodes first
    for (const c of canvas.cards) {
      const url = cardMediaUrl(c);
      if (url && isVideoUrl(url) && !seen.has(url)) {
        seen.add(url);
        list.push({
          url,
          name: c.name || c.id,
          sub: '当前画布节点',
          source: 'canvas',
        });
      }
    }

    // 2. All historical output videos
    const res = await apiClient.listOutputs();
    for (const item of res.outputs || []) {
      if (item.kind !== 'video' || !item.url || seen.has(item.url)) continue;
      seen.add(item.url);
      const label = item.meta?.name || item.name;
      const timeStr = formatShortTime(item.created_at);
      const modelStr = item.meta?.model || item.meta?.provider || '';
      const subParts = [timeStr, modelStr].filter(Boolean);
      list.push({
        url: item.url,
        name: label,
        sub: subParts.join(' · ') || '历史视频',
        source: 'history',
      });
    }
    historyVideos.value = list;
  } catch {
    // ignore fetch error; user can still upload local video
  } finally {
    historyVideosLoading.value = false;
  }
}

async function handleCoverFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  uploadingCover.value = true;
  try {
    const uploaded = await apiClient.uploadAsset(file);
    coverDraft.value = uploaded.asset.url;
    canvas.showToast('封面已上传，点击保存或发布后生效');
  } catch (err: any) {
    canvas.showToast(`封面上传失败：${err?.message || '未知错误'}`);
  } finally {
    uploadingCover.value = false;
  }
}

async function handleVideoFileChange(e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  uploadingVideo.value = true;
  try {
    const uploaded = await apiClient.uploadAsset(file);
    previewVideoDraft.value = uploaded.asset.url;
    canvas.showToast('演示视频已上传，点击保存或发布后生效');
  } catch (err: any) {
    canvas.showToast(`视频上传失败：${err?.message || '未知错误'}`);
  } finally {
    uploadingVideo.value = false;
  }
}

const activeProjectSummary = computed(() =>
  projects.projects.find((p) => p.id === projects.activeProjectId) || null,
);

const effectiveCoverPreview = computed(() => {
  if (coverDraft.value) return coverDraft.value;
  return activeProjectSummary.value?.thumbnail || selectedOutputThumb.value || selectedInputThumb.value || '';
});

function sortByCanvasOrder(cards: CanvasCard[]): CanvasCard[] {
  return [...cards].sort((a, b) => {
    const ax = Number(a.x ?? 0);
    const bx = Number(b.x ?? 0);
    const ay = Number(a.y ?? 0);
    const by = Number(b.y ?? 0);
    // Group nodes in roughly the same vertical column (~180px), then sort top-to-bottom
    const colA = Math.round(ax / 180);
    const colB = Math.round(bx / 180);
    if (colA !== colB) return colA - colB;
    if (ay !== by) return ay - by;
    return ax - bx;
  });
}

function cardMediaUrl(card?: CanvasCard | null): string {
  if (!card?.results?.length) return '';
  const idx = card.activeResultIndex ?? card.results.length - 1;
  const item = card.results[Math.max(0, Math.min(card.results.length - 1, idx))];
  return item?.url || item?.dataUrl || '';
}

function isDepthVideo(card: CanvasCard): boolean {
  const mc = String(card.rhtv?.model_code || card.model || '').toLowerCase();
  const nm = String(card.name || '');
  return mc.includes('depth') || nm.includes('深度捕捉');
}

// Build directed adjacency (upstream -> downstream) for DAG reachability
const adjMap = computed(() => {
  const adj = new Map<string, string[]>();
  for (const c of canvas.cards) {
    for (const r of c.refs || []) {
      if (!r.from) continue;
      const list = adj.get(r.from) || [];
      list.push(c.id);
      adj.set(r.from, list);
    }
  }
  return adj;
});

function canReach(srcId: string, dstId: string): boolean {
  if (!srcId || !dstId) return false;
  if (srcId === dstId) return true;
  const seen = new Set<string>([srcId]);
  const stack = [srcId];
  while (stack.length) {
    const cur = stack.pop()!;
    if (cur === dstId) return true;
    for (const nxt of adjMap.value.get(cur) || []) {
      if (!seen.has(nxt)) {
        seen.add(nxt);
        stack.push(nxt);
      }
    }
  }
  return false;
}

const cardById = computed(() => {
  const m = new Map<string, CanvasCard>();
  for (const c of canvas.cards) m.set(c.id, c);
  return m;
});

const inputCandidates = computed(() =>
  sortByCanvasOrder(
    canvas.cards.filter((c) => {
      if (c.type !== 'source') return false;
      const mk = c.mediaKind || c.results?.[0]?.kind || 'image';
      return mk === 'image';
    }),
  ),
);

const outputCandidates = computed(() => {
  const videos = canvas.cards.filter(
    (c) => (c.type === 'video' || c.type === 'transition' || c.type === 'videoEdit' || c.type === 'save') && !isDepthVideo(c),
  );
  if (videos.length) return sortByCanvasOrder(videos);
  return sortByCanvasOrder(canvas.cards.filter((c) => c.type === 'image'));
});

function autoDetectDefaults() {
  const referenced = new Set<string>();
  for (const c of canvas.cards) {
    for (const r of c.refs || []) {
      if (r.from) referenced.add(r.from);
    }
  }

  // 1. Pick best output video
  const outs = outputCandidates.value;
  const sinks = outs.filter((c) => !referenced.has(c.id));
  const poolOut = sinks.length ? sinks : outs;
  let bestOut: CanvasCard | null = null;
  let bestOutScore = -1;
  for (const c of poolOut) {
    const nm = String(c.name || '').toLowerCase();
    const isTest = nm.includes('测试') || nm.includes('test') ? 1 : 0;
    const hasGenImgUp = (c.refs || []).some((r) => cardById.value.get(r.from)?.type === 'image') ? 1 : 0;
    const hasVidRef = (c.refs || []).some((r) => r.kind === 'video') ? 1 : 0;
    const score = (1 - isTest) * 1000 + hasGenImgUp * 100 + hasVidRef * 10 + (c.refs?.length || 0);
    if (score > bestOutScore) {
      bestOutScore = score;
      bestOut = c;
    }
  }
  selectedOutputId.value = bestOut?.id || '';

  // 2. Pick best user portrait input reachable to bestOut
  const srcs = inputCandidates.value;
  const reachable = selectedOutputId.value ? srcs.filter((c) => canReach(c.id, selectedOutputId.value)) : srcs;
  const poolIn = reachable.length ? reachable : srcs;
  const nonPortrait = ['场景', '背景', '服装', '造型', '衣服', '道具', '配饰', '小羊', '固定角色', '裁剪'];
  const portraitWords = ['人脸', '头像', '客户', '原头像', '人物', '主体', 'face', 'subject'];
  const scenePromptWords = ['空镜头', '空场景', '去掉场景', '环境空镜'];
  const charPromptWords = ['三视图', '人物', '人像', '人脸', '女孩', '男孩', '头部', '面部'];

  let bestIn: CanvasCard | null = null;
  let bestInScore = -1;
  for (const c of poolIn) {
    const nm = String(c.name || '');
    const nmLow = nm.toLowerCase();
    const isNonPortrait = nonPortrait.some((w) => nm.includes(w)) ? 1 : 0;
    const isPortraitName = portraitWords.some((w) => nmLow.includes(w)) ? 1 : 0;
    const isGenericImage = nmLow === 'image' || nmLow === 'image1' || nmLow === 'image2' ? 1 : 0;
    let feedsCharFirst = 0;
    let feedsSceneOnly = 0;
    const consumers = (adjMap.value.get(c.id) || [])
      .map((id) => cardById.value.get(id))
      .filter((x): x is CanvasCard => Boolean(x && x.type === 'image'));
    for (const cc of consumers) {
      const pr = `${cc.prompt || ''} ${cc.name || ''}`;
      const isSceneNode =
        scenePromptWords.some((w) => pr.includes(w)) ||
        (String(cc.name || '').includes('场景') && !charPromptWords.some((w) => pr.includes(w)));
      const imgRefs = (cc.refs || []).filter((r) => r.kind === 'image').map((r) => r.from);
      if (!isSceneNode && imgRefs[0] === c.id) feedsCharFirst = 1;
      else if (isSceneNode) feedsSceneOnly = 1;
    }
    if (feedsCharFirst) feedsSceneOnly = 0;
    const score =
      (1 - feedsSceneOnly) * 10000 +
      (1 - isNonPortrait) * 1000 +
      feedsCharFirst * 100 +
      isPortraitName * 10 +
      (1 - isGenericImage);
    if (score > bestInScore) {
      bestInScore = score;
      bestIn = c;
    }
  }
  selectedInputId.value = bestIn?.id || '';
}

function handleModalKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    e.preventDefault();
    if (zoomPreview.value) {
      zoomPreview.value = null;
      return;
    }
    emit('close');
  } else if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && !saving.value) {
    e.preventDefault();
    void handleConfirmSave();
  }
}

onMounted(() => {
  const saved = projects.activeAppConfig;
  const savedIn = saved?.inputs?.[0]?.node_id || '';
  const savedOut = saved?.outputs?.[0]?.node_id || '';
  const inValid = Boolean(savedIn && inputCandidates.value.some((c) => c.id === savedIn));
  const outValid = Boolean(savedOut && outputCandidates.value.some((c) => c.id === savedOut));

  autoDetectDefaults();
  if (inValid) selectedInputId.value = savedIn;
  if (outValid) selectedOutputId.value = savedOut;

  coverDraft.value = projects.activeProjectCover || activeProjectSummary.value?.cover || '';
  previewVideoDraft.value = projects.activeProjectPreviewVideo || activeProjectSummary.value?.preview_video || '';
  void loadHistoryVideos();

  window.addEventListener('keydown', handleModalKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleModalKeydown);
});

const outputSlotKey = computed(() => (selectedOutputCard.value?.type === 'image' ? 'save_image' : 'save_video'));

const selectedInputCard = computed(() => cardById.value.get(selectedInputId.value) || null);
const selectedOutputCard = computed(() => cardById.value.get(selectedOutputId.value) || null);
const selectedInputThumb = computed(() => cardMediaUrl(selectedInputCard.value));
const selectedOutputThumb = computed(() => cardMediaUrl(selectedOutputCard.value));

const directConsumers = computed(() => {
  if (!selectedInputId.value) return [];
  return (adjMap.value.get(selectedInputId.value) || [])
    .map((id) => cardById.value.get(id))
    .filter((c): c is CanvasCard => Boolean(c));
});

const isConnected = computed(() => {
  if (!selectedInputId.value || !selectedOutputId.value) return false;
  return canReach(selectedInputId.value, selectedOutputId.value);
});

const inputLooksSuspicious = computed(() => {
  const nm = String(selectedInputCard.value?.name || '');
  if (['场景', '背景', '服装', '造型', '衣服'].some((w) => nm.includes(w))) {
    return `所选节点名称含「${nm}」，请确认这是否是用户上传的人物照片`;
  }
  if (directConsumers.value.length) {
    const pr = directConsumers.value.map((c) => `${c.name || ''} ${c.prompt || ''}`).join(' ');
    if ((pr.includes('空镜头') || pr.includes('空场景') || pr.includes('去掉场景')) && !pr.includes('三视图') && !pr.includes('人物')) {
      return '所选节点下游是「空场景/背景」生图，可能不是用户人物照片';
    }
  }
  return '';
});

function inputReachLabel(c: CanvasCard): { ok: boolean; text: string } {
  const ok = Boolean(selectedOutputId.value && canReach(c.id, selectedOutputId.value));
  const nextNames = (adjMap.value.get(c.id) || [])
    .map((id) => cardById.value.get(id)?.name)
    .filter(Boolean)
    .slice(0, 2)
    .join(' / ');
  if (!ok) return { ok: false, text: nextNames ? `未连视频 → ${nextNames}` : '未连视频' };
  return { ok: true, text: nextNames ? `✓ → ${nextNames}` : '✓ 已连视频' };
}

function outputModelLabel(c: CanvasCard): string {
  return String(c.rhtv?.model_code || c.model || c.type);
}

async function handleConfirmSave(publishOnline = false) {
  if (!projects.activeProjectId) return;
  saving.value = true;
  try {
    const prev = projects.activeAppConfig;
    const defaultAppId = `app-${projects.activeProjectId.replace(/^canvas-/, '').slice(0, 8) || 'online'}`;
    const outCard = selectedOutputCard.value;
    const inCard = selectedInputCard.value;
    const outKind = outCard?.type === 'image' ? 'image' : 'video';

    const nextAppConfig: AppConfig = {
      enabled: prev?.enabled ?? true,
      app_id: prev?.app_id || defaultAppId,
      description: prev?.description || '',
      inputs: inCard
        ? [
            {
              key: 'loadimage',
              label: inCard.name || '输入图片',
              node_id: inCard.id,
              kind: 'image',
              required: true,
            },
          ]
        : [],
      outputs: outCard
        ? [
            {
              key: outKind === 'video' ? 'save_video' : `save_${outKind}`,
              label: outCard.name || (outKind === 'video' ? '输出视频' : '输出产物'),
              node_id: outCard.id,
              kind: outKind,
            },
          ]
        : [],
    };

    await projects.saveActive(canvas.buildSnapshot(), undefined, nextAppConfig, {
      cover: coverDraft.value,
      preview_video: previewVideoDraft.value,
    });
    if (publishOnline && projects.activeProjectStage !== 'online') {
      await projects.publishProject(projects.activeProjectId);
      canvas.showToast(
        `已保存并发布到上线版本（测试版独立保留）：loadimage → ${inCard?.name || '未选'} · save_video → ${outCard?.name || '未选'}`,
      );
    } else {
      await projects.refreshList();
      const stageLabel = projects.activeProjectStage === 'online' ? '上线版本' : '测试版本';
      canvas.showToast(
        `已保存到${stageLabel}：loadimage → ${inCard?.name || '未选'} · save_video → ${outCard?.name || '未选'}`,
      );
    }
    emit('close');
  } catch (err: any) {
    canvas.showToast(`保存失败：${err?.message || '未知错误'}`);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div class="modal-mask" @pointerdown.self="emit('close')">
    <div class="modal-card" @pointerdown.stop>
      <header class="modal-head">
        <div class="head-left">
          <Save :size="16" class="head-icon" />
          <div>
            <h3>保存画布 · 确认小程序节点映射</h3>
            <p class="head-sub">
              {{ projects.activeProjectName }}
              <span v-if="projects.activeRhtvBinding?.canvas_id" class="cid-pill">
                RH {{ projects.activeRhtvBinding.canvas_id }}
              </span>
            </p>
          </div>
        </div>
        <button type="button" class="close-btn" title="关闭" @click="emit('close')">
          <X :size="16" />
        </button>
      </header>

      <div class="modal-body">
        <!-- 1. loadimage -->
        <section class="slot-box">
          <div class="slot-head">
            <span class="slot-key in"><ImageIcon :size="13" /> loadimage</span>
            <span class="slot-desc">小程序用户上传照片写入此节点（按画布位置从左到右、从上到下编号）</span>
          </div>

          <div v-if="inputCandidates.length" class="node-grid">
            <div
              v-for="(c, idx) in inputCandidates"
              :key="c.id"
              class="node-pick-card"
              :class="{ active: selectedInputId === c.id }"
              role="button"
              tabindex="0"
              @click="selectedInputId = c.id"
              @keydown.enter.prevent="selectedInputId = c.id"
            >
              <div class="pick-thumb">
                <img
                  v-if="cardMediaUrl(c)"
                  :src="cardMediaUrl(c)"
                  :alt="c.name"
                  loading="lazy"
                  referrerpolicy="no-referrer"
                />
                <ImageIcon v-else :size="22" class="muted-ico" />
                <span class="order-badge">#{{ idx + 1 }}</span>
                <span v-if="selectedInputId === c.id" class="picked-badge" title="已选中">
                  <Check :size="11" />
                </span>
                <button
                  v-if="cardMediaUrl(c)"
                  type="button"
                  class="zoom-btn"
                  title="查看大图"
                  @click.stop="openZoomPreview(c)"
                >
                  <ZoomIn :size="12" />
                </button>
              </div>
              <div class="pick-info">
                <div class="pick-name" :title="c.name">{{ c.name }}</div>
                <div
                  class="pick-sub"
                  :class="{ ok: inputReachLabel(c).ok, warn: !inputReachLabel(c).ok }"
                  :title="inputReachLabel(c).text"
                >
                  {{ inputReachLabel(c).text }}
                </div>
              </div>
            </div>
          </div>
          <div v-else class="empty-candidates">当前画布没有可选的输入图片节点</div>

          <div v-if="selectedInputCard" class="preview-row">
            <div class="thumb-box" @click="openZoomPreview(selectedInputCard)">
              <img v-if="selectedInputThumb" :src="selectedInputThumb" :alt="selectedInputCard.name" referrerpolicy="no-referrer" />
              <ImageIcon v-else :size="20" class="muted-ico" />
            </div>
            <div class="preview-meta">
              <div class="node-name-line">
                <strong>#{{ inputCandidates.findIndex((x) => x.id === selectedInputCard?.id) + 1 }} {{ selectedInputCard.name }}</strong>
                <span class="node-id-tag">{{ selectedInputCard.rhtv?.node_key || selectedInputCard.id }}</span>
              </div>
              <div class="node-flow-line">
                <span>下游连向：</span>
                <b v-if="directConsumers.length">{{ directConsumers.map((c) => c.name).join('、') }}</b>
                <em v-else class="warn-txt">暂无下游连线</em>
              </div>
            </div>
          </div>
        </section>

        <!-- 2. save_video -->
        <section class="slot-box">
          <div class="slot-head">
            <span class="slot-key out"><Film :size="13" /> {{ outputSlotKey }}</span>
            <span class="slot-desc">小程序最终返回给用户的成品节点（点击缩略图切换）</span>
          </div>

          <div v-if="outputCandidates.length" class="node-grid">
            <div
              v-for="(c, idx) in outputCandidates"
              :key="c.id"
              class="node-pick-card out-card"
              :class="{ active: selectedOutputId === c.id }"
              role="button"
              tabindex="0"
              @click="selectedOutputId = c.id"
              @keydown.enter.prevent="selectedOutputId = c.id"
            >
              <div class="pick-thumb">
                <video
                  v-if="cardMediaUrl(c) && isVideoUrl(cardMediaUrl(c))"
                  :src="cardMediaUrl(c)"
                  muted
                  playsinline
                  preload="metadata"
                />
                <img
                  v-else-if="cardMediaUrl(c)"
                  :src="cardMediaUrl(c)"
                  :alt="c.name"
                  loading="lazy"
                  referrerpolicy="no-referrer"
                />
                <Film v-else :size="22" class="muted-ico" />
                <span class="order-badge">#{{ idx + 1 }}</span>
                <span v-if="selectedOutputId === c.id" class="picked-badge out" title="已选中">
                  <Check :size="11" />
                </span>
                <button
                  v-if="cardMediaUrl(c)"
                  type="button"
                  class="zoom-btn"
                  title="查看大图/视频"
                  @click.stop="openZoomPreview(c)"
                >
                  <ZoomIn :size="12" />
                </button>
              </div>
              <div class="pick-info">
                <div class="pick-name" :title="c.name">{{ c.name }}</div>
                <div class="pick-sub" :title="outputModelLabel(c)">{{ outputModelLabel(c) }}</div>
              </div>
            </div>
          </div>
          <div v-else class="empty-candidates">当前画布没有可选的输出节点</div>

          <div v-if="selectedOutputCard" class="preview-row">
            <div class="thumb-box" @click="openZoomPreview(selectedOutputCard)">
              <video
                v-if="selectedOutputThumb && isVideoUrl(selectedOutputThumb)"
                :src="selectedOutputThumb"
                muted
                playsinline
                preload="metadata"
              />
              <img v-else-if="selectedOutputThumb" :src="selectedOutputThumb" :alt="selectedOutputCard.name" referrerpolicy="no-referrer" />
              <Film v-else :size="20" class="muted-ico" />
            </div>
            <div class="preview-meta">
              <div class="node-name-line">
                <strong>#{{ outputCandidates.findIndex((x) => x.id === selectedOutputCard?.id) + 1 }} {{ selectedOutputCard.name }}</strong>
                <span class="node-id-tag">{{ selectedOutputCard.rhtv?.node_key || selectedOutputCard.id }}</span>
              </div>
              <div class="node-flow-line">
                <span>模型：</span>
                <span>{{ outputModelLabel(selectedOutputCard) }}</span>
              </div>
            </div>
          </div>
        </section>

        <!-- 3. 预览封面与演示视频 -->
        <section class="slot-box">
          <div class="slot-head">
            <span class="slot-key cover"><ImagePlus :size="13" /> 预览封面 · 卡片视频</span>
            <span class="slot-desc">一个卡片对应一个演示视频（可选历史记录）与自定义封面图</span>
          </div>

          <div class="media-pair-grid">
            <!-- 3a. 自定义卡片封面 -->
            <div class="media-panel">
              <div
                class="media-preview-box"
                :title="effectiveCoverPreview ? '点击放大预览封面' : '暂无封面'"
                @click="effectiveCoverPreview && openZoomMedia(effectiveCoverPreview, '卡片封面预览')"
              >
                <video
                  v-if="effectiveCoverPreview && isVideoUrl(effectiveCoverPreview)"
                  :src="effectiveCoverPreview"
                  muted
                  loop
                  playsinline
                  preload="metadata"
                  @mouseenter="handleHoverVideoEnter"
                  @mouseleave="handleHoverVideoLeave"
                />
                <img
                  v-else-if="effectiveCoverPreview"
                  :src="effectiveCoverPreview"
                  alt="卡片封面"
                  referrerpolicy="no-referrer"
                />
                <ImageIcon v-else :size="20" class="muted-ico" />
                <span class="media-pill" :class="{ custom: Boolean(coverDraft) }">
                  {{ coverDraft ? '自定义封面' : '默认封面' }}
                </span>
              </div>
              <div class="media-panel-info">
                <div class="media-panel-title">卡片封面</div>
                <div class="media-panel-sub">
                  {{ coverDraft ? '已使用自定义上传封面' : '未上传时自动使用画布缩略图' }}
                </div>
                <div class="media-panel-actions">
                  <button
                    type="button"
                    class="mini-btn primary"
                    :disabled="uploadingCover"
                    @click="coverFileInput?.click()"
                  >
                    <Upload :size="11" />
                    <span>{{ uploadingCover ? '上传中…' : '上传封面' }}</span>
                  </button>
                  <button
                    v-if="coverDraft"
                    type="button"
                    class="mini-btn"
                    title="清除自定义封面，恢复默认"
                    @click="coverDraft = ''"
                  >
                    <RotateCcw :size="11" />
                    <span>恢复默认</span>
                  </button>
                </div>
              </div>
              <input
                ref="coverFileInput"
                type="file"
                accept="image/*,video/*"
                hidden
                @change="handleCoverFileChange"
              />
            </div>

            <!-- 3b. 卡片演示视频（一个卡片一个视频） -->
            <div class="media-panel">
              <div
                class="media-preview-box"
                :title="previewVideoDraft ? '点击放大播放演示视频' : '未绑定演示视频'"
                @click="previewVideoDraft && openZoomMedia(previewVideoDraft, '卡片演示视频')"
              >
                <video
                  v-if="previewVideoDraft"
                  :src="previewVideoDraft"
                  muted
                  loop
                  playsinline
                  preload="metadata"
                  @mouseenter="handleHoverVideoEnter"
                  @mouseleave="handleHoverVideoLeave"
                />
                <Film v-else :size="20" class="muted-ico" />
                <span class="media-pill" :class="{ custom: Boolean(previewVideoDraft) }">
                  {{ previewVideoDraft ? '已绑视频' : '未选视频' }}
                </span>
              </div>
              <div class="media-panel-info">
                <div class="media-panel-title">卡片演示视频</div>
                <div class="media-panel-sub" :title="previewVideoDraft || ''">
                  {{
                    previewVideoDraft
                      ? historyVideos.find((v) => v.url === previewVideoDraft)?.name || '已选择 1 个演示视频'
                      : '从下方历史记录任选一个，或上传本地视频'
                  }}
                </div>
                <div class="media-panel-actions">
                  <button
                    type="button"
                    class="mini-btn"
                    :disabled="uploadingVideo"
                    @click="videoFileInput?.click()"
                  >
                    <Upload :size="11" />
                    <span>{{ uploadingVideo ? '上传中…' : '上传视频' }}</span>
                  </button>
                  <button
                    v-if="previewVideoDraft"
                    type="button"
                    class="mini-btn danger"
                    title="移除该卡片的演示视频"
                    @click="previewVideoDraft = ''"
                  >
                    <Trash2 :size="11" />
                    <span>清空</span>
                  </button>
                </div>
              </div>
              <input
                ref="videoFileInput"
                type="file"
                accept="video/*"
                hidden
                @change="handleVideoFileChange"
              />
            </div>
          </div>

          <!-- 历史视频选择器 -->
          <div class="history-video-wrap">
            <div class="history-video-head">
              <span>选择历史记录视频（悬停预览 · 单击绑定到此卡片）</span>
              <span class="history-count">{{ historyVideosLoading ? '加载中…' : `共 ${historyVideos.length} 个` }}</span>
            </div>
            <div v-if="historyVideos.length" class="node-grid history-grid">
              <div
                v-for="(hv, idx) in historyVideos"
                :key="hv.url"
                class="node-pick-card cover-card"
                :class="{ active: previewVideoDraft === hv.url }"
                role="button"
                tabindex="0"
                @click="previewVideoDraft = previewVideoDraft === hv.url ? '' : hv.url"
                @keydown.enter.prevent="previewVideoDraft = previewVideoDraft === hv.url ? '' : hv.url"
              >
                <div class="pick-thumb history-thumb">
                  <video
                    :src="hv.url"
                    muted
                    loop
                    playsinline
                    preload="metadata"
                    @mouseenter="handleHoverVideoEnter"
                    @mouseleave="handleHoverVideoLeave"
                  />
                  <span class="order-badge">
                    <Play :size="9" class="inline-play" />
                    {{ hv.source === 'canvas' ? '画布' : `#${idx + 1}` }}
                  </span>
                  <span v-if="previewVideoDraft === hv.url" class="picked-badge cover" title="已选为卡片视频">
                    <Check :size="11" />
                  </span>
                  <button
                    type="button"
                    class="zoom-btn"
                    title="放大播放视频"
                    @click.stop="openZoomMedia(hv.url, hv.name)"
                  >
                    <ZoomIn :size="12" />
                  </button>
                </div>
                <div class="pick-info">
                  <div class="pick-name" :title="hv.name">{{ hv.name }}</div>
                  <div class="pick-sub" :title="hv.sub">{{ hv.sub }}</div>
                </div>
              </div>
            </div>
            <div v-else-if="!historyVideosLoading" class="empty-candidates">
              暂无历史生成视频，可点击上方「上传视频」自定义添加
            </div>
          </div>
        </section>

        <!-- Live connectivity & safety check -->
        <div
          class="check-banner"
          :class="{
            ok: isConnected && !inputLooksSuspicious,
            warn: !isConnected || Boolean(inputLooksSuspicious),
          }"
        >
          <CheckCircle2 v-if="isConnected && !inputLooksSuspicious" :size="15" />
          <AlertTriangle v-else :size="15" />
          <div class="check-text">
            <template v-if="isConnected && !inputLooksSuspicious">
              <span class="chain-line">
                <b>loadimage</b>（{{ selectedInputCard?.name }}）
                <ArrowRight :size="12" class="inline-arrow" />
                <template v-if="directConsumers.length && directConsumers[0].id !== selectedOutputId">
                  {{ directConsumers[0].name }}
                  <ArrowRight :size="12" class="inline-arrow" />
                </template>
                <b>{{ outputSlotKey }}</b>（{{ selectedOutputCard?.name }}）
              </span>
            </template>
            <template v-else-if="inputLooksSuspicious">
              {{ inputLooksSuspicious }}
            </template>
            <template v-else>
              所选 <b>loadimage</b> 未连线到 <b>save_video</b>，请核对是否选错图片或视频节点！
            </template>
          </div>
        </div>
      </div>

      <footer class="modal-foot">
        <button type="button" class="btn ghost" title="按当前连线拓扑重新自动推荐" @click="autoDetectDefaults">
          <Wand2 :size="13" /> 重新智能推荐
        </button>
        <div class="foot-right">
          <button type="button" class="btn" @click="emit('close')">取消</button>
          <template v-if="projects.activeProjectStage !== 'online'">
            <button type="button" class="btn" :disabled="saving" @click="handleConfirmSave(false)">
              <Sparkles :size="13" />
              <span>{{ saving ? '保存中…' : '仅保存测试版' }}</span>
            </button>
            <button type="button" class="btn primary" :disabled="saving" @click="handleConfirmSave(true)">
              <Rocket :size="13" />
              <span>{{ saving ? '发布中…' : '保存并发布上线' }}</span>
            </button>
          </template>
          <button v-else type="button" class="btn primary" :disabled="saving" @click="handleConfirmSave(false)">
            <Sparkles :size="13" />
            <span>{{ saving ? '保存中…' : '确认并保存上线版' }}</span>
          </button>
        </div>
      </footer>
    </div>

    <!-- Lightbox zoom preview -->
    <div v-if="zoomPreview" class="zoom-mask" @pointerdown.self="zoomPreview = null">
      <div class="zoom-card" @pointerdown.stop>
        <div class="zoom-head">
          <span>{{ zoomPreview.name }}</span>
          <button type="button" class="close-btn" title="关闭预览" @click="zoomPreview = null">
            <X :size="16" />
          </button>
        </div>
        <div class="zoom-media">
          <video v-if="zoomPreview.isVideo" :src="zoomPreview.url" controls autoplay muted playsinline />
          <img v-else :src="zoomPreview.url" :alt="zoomPreview.name" referrerpolicy="no-referrer" />
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.modal-mask {
  position: fixed;
  inset: 0;
  z-index: 220;
  background: rgba(6, 4, 14, 0.72);
  backdrop-filter: blur(8px);
  display: grid;
  place-items: center;
  padding: 20px;
}

.modal-card {
  width: 720px;
  max-width: 100%;
  max-height: 90vh;
  background: var(--panel);
  border: 1px solid var(--line-strong);
  border-radius: 18px;
  box-shadow: var(--shadow);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.modal-head {
  padding: 15px 18px;
  border-bottom: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.head-icon {
  color: var(--accent-light);
  flex-shrink: 0;
}

.modal-head h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 700;
  color: var(--text);
}

.head-sub {
  margin: 2px 0 0;
  font-size: 11.5px;
  color: var(--muted);
  display: flex;
  align-items: center;
  gap: 6px;
}

.cid-pill {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent-light);
  font-size: 10.5px;
}

.close-btn {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  border: 0;
  background: transparent;
  color: var(--muted);
  display: grid;
  place-items: center;
}

.close-btn:hover {
  background: rgba(255, 255, 255, 0.08);
  color: #ffffff;
}

.modal-body {
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow-y: auto;
  min-height: 0;
}

.slot-box {
  padding: 12px;
  border-radius: 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.slot-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.slot-key {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 700;
}

.slot-key.in {
  background: rgba(6, 182, 212, 0.16);
  color: #67e8f9;
  border: 1px solid rgba(6, 182, 212, 0.36);
}

.slot-key.out {
  background: rgba(245, 158, 11, 0.16);
  color: #fcd34d;
  border: 1px solid rgba(245, 158, 11, 0.36);
}

.slot-key.cover {
  background: rgba(168, 85, 247, 0.18);
  color: #d8b4fe;
  border: 1px solid rgba(168, 85, 247, 0.4);
}

.media-pair-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

@media (max-width: 600px) {
  .media-pair-grid {
    grid-template-columns: 1fr;
  }
}

.media-panel {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
  border-radius: 10px;
  background: var(--bg-primary);
  border: 1px solid var(--line);
  min-width: 0;
}

.media-preview-box {
  position: relative;
  width: 62px;
  height: 76px;
  flex-shrink: 0;
  border-radius: 8px;
  background: var(--panel);
  border: 1px solid var(--line);
  overflow: hidden;
  display: grid;
  place-items: center;
  cursor: zoom-in;
}

.media-preview-box img,
.media-preview-box video {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.media-pill {
  position: absolute;
  left: 3px;
  bottom: 3px;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 9.5px;
  font-weight: 600;
  background: rgba(9, 11, 20, 0.78);
  color: #d1d5db;
  backdrop-filter: blur(4px);
}

.media-pill.custom {
  background: rgba(147, 51, 234, 0.88);
  color: #ffffff;
}

.media-panel-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.media-panel-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
}

.media-panel-sub {
  font-size: 10.5px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.media-panel-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 2px;
}

.mini-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  border-radius: 7px;
  font-size: 11px;
  font-weight: 500;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.04);
  color: var(--text);
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;
}

.mini-btn:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.09);
  border-color: var(--line-strong);
}

.mini-btn.primary {
  background: rgba(147, 51, 234, 0.22);
  border-color: rgba(168, 85, 247, 0.48);
  color: #e9d5ff;
}

.mini-btn.primary:hover:not(:disabled) {
  background: rgba(147, 51, 234, 0.34);
}

.mini-btn.danger {
  color: #fca5a5;
  border-color: rgba(248, 113, 113, 0.32);
}

.mini-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.history-video-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.history-video-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: var(--muted);
}

.history-count {
  font-variant-numeric: tabular-nums;
  color: var(--text-secondary);
}

.history-grid {
  max-height: 158px;
}

.history-thumb {
  height: 78px;
}

.node-pick-card.cover-card:hover {
  border-color: rgba(192, 132, 252, 0.6);
}

.node-pick-card.cover-card.active {
  border-color: #a855f7;
  box-shadow: 0 0 0 2px rgba(168, 85, 247, 0.28);
}

.picked-badge.cover {
  background: #a855f7;
  color: #ffffff;
}

.inline-play {
  display: inline-block;
  vertical-align: -1px;
  margin-right: 2px;
}

.slot-desc {
  font-size: 11.5px;
  color: var(--muted);
}

.node-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(136px, 1fr));
  gap: 8px;
  max-height: 224px;
  overflow-y: auto;
  padding-right: 2px;
}

.node-pick-card {
  border-radius: 10px;
  background: var(--bg-primary);
  border: 1.5px solid var(--line);
  overflow: hidden;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  transition: border-color 0.15s ease, transform 0.15s ease, box-shadow 0.15s ease;
}

.node-pick-card:hover {
  border-color: rgba(103, 232, 249, 0.55);
  transform: translateY(-1px);
}

.node-pick-card.active {
  border-color: #22d3ee;
  box-shadow: 0 0 0 2px rgba(34, 211, 238, 0.22);
}

.node-pick-card.out-card:hover {
  border-color: rgba(252, 211, 77, 0.55);
}

.node-pick-card.out-card.active {
  border-color: #f59e0b;
  box-shadow: 0 0 0 2px rgba(245, 158, 11, 0.24);
}

.pick-thumb {
  position: relative;
  width: 100%;
  height: 92px;
  background: var(--panel);
  display: grid;
  place-items: center;
  overflow: hidden;
}

.pick-thumb img,
.pick-thumb video {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.order-badge {
  position: absolute;
  top: 5px;
  left: 5px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(9, 11, 20, 0.78);
  color: #ffffff;
  font-size: 10.5px;
  font-weight: 700;
  border: 1px solid rgba(255, 255, 255, 0.18);
  backdrop-filter: blur(4px);
}

.picked-badge {
  position: absolute;
  top: 5px;
  right: 5px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #06b6d4;
  color: #041016;
  display: grid;
  place-items: center;
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.35);
}

.picked-badge.out {
  background: #f59e0b;
}

.zoom-btn {
  position: absolute;
  right: 5px;
  bottom: 5px;
  width: 22px;
  height: 22px;
  border-radius: 6px;
  border: 1px solid rgba(255, 255, 255, 0.2);
  background: rgba(9, 11, 20, 0.74);
  color: #ffffff;
  display: grid;
  place-items: center;
  opacity: 0;
  transition: opacity 0.15s ease, background 0.15s ease;
}

.node-pick-card:hover .zoom-btn {
  opacity: 1;
}

.zoom-btn:hover {
  background: rgba(9, 11, 20, 0.94);
}

.pick-info {
  padding: 6px 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.pick-name {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.pick-sub {
  font-size: 10.5px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.pick-sub.ok {
  color: #6ee7b7;
}

.pick-sub.warn {
  color: #fcd34d;
}

.empty-candidates {
  padding: 12px;
  border-radius: 9px;
  background: var(--bg-primary);
  border: 1px dashed var(--line);
  font-size: 12px;
  color: var(--muted);
  text-align: center;
}

.zoom-mask {
  position: fixed;
  inset: 0;
  z-index: 260;
  background: rgba(4, 4, 12, 0.84);
  backdrop-filter: blur(6px);
  display: grid;
  place-items: center;
  padding: 24px;
}

.zoom-card {
  max-width: min(820px, 92vw);
  max-height: 88vh;
  background: var(--panel);
  border: 1px solid var(--line-strong);
  border-radius: 14px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow);
}

.zoom-head {
  padding: 10px 14px;
  border-bottom: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.zoom-media {
  padding: 12px;
  display: grid;
  place-items: center;
  background: #06060d;
  overflow: auto;
}

.zoom-media img,
.zoom-media video {
  max-width: 100%;
  max-height: 74vh;
  border-radius: 8px;
  display: block;
}

.preview-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
  border-radius: 9px;
  background: var(--bg-primary);
  border: 1px solid var(--line);
}

.thumb-box {
  width: 54px;
  height: 54px;
  flex-shrink: 0;
  border-radius: 7px;
  background: var(--panel);
  border: 1px solid var(--line);
  overflow: hidden;
  display: grid;
  place-items: center;
  cursor: zoom-in;
}

.thumb-box img,
.thumb-box video {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.muted-ico {
  color: var(--muted);
}

.preview-meta {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.node-name-line {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.node-name-line strong {
  font-size: 12.5px;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.node-id-tag {
  font-size: 10px;
  color: var(--muted);
  background: rgba(255, 255, 255, 0.06);
  padding: 1px 6px;
  border-radius: 5px;
  flex-shrink: 0;
  max-width: 170px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.node-flow-line {
  font-size: 11px;
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.warn-txt {
  font-style: normal;
  color: var(--warn);
}

.check-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 11px;
  border-radius: 10px;
  font-size: 11.5px;
  line-height: 1.45;
}

.check-banner.ok {
  background: rgba(16, 185, 129, 0.12);
  border: 1px solid rgba(16, 185, 129, 0.36);
  color: #a7f3d0;
}

.check-banner.warn {
  background: rgba(245, 154, 86, 0.14);
  border: 1px solid rgba(245, 154, 86, 0.42);
  color: #fde68a;
}

.check-text {
  flex: 1;
  min-width: 0;
}

.chain-line {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.inline-arrow {
  opacity: 0.75;
}

.modal-foot {
  padding: 12px 18px;
  border-top: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.foot-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
