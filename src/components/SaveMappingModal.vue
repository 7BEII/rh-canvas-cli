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
} from 'lucide-vue-next';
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
  canvas.cards.filter((c) => {
    if (c.type !== 'source') return false;
    const mk = c.mediaKind || c.results?.[0]?.kind || 'image';
    return mk === 'image';
  }),
);

const outputCandidates = computed(() => {
  const videos = canvas.cards.filter(
    (c) => (c.type === 'video' || c.type === 'transition' || c.type === 'videoEdit' || c.type === 'save') && !isDepthVideo(c),
  );
  if (videos.length) return videos;
  return canvas.cards.filter((c) => c.type === 'image');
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

function formatInputOption(c: CanvasCard): string {
  const reachTag = selectedOutputId.value && canReach(c.id, selectedOutputId.value) ? '✓ 已连视频' : '未连视频';
  const nextNames = (adjMap.value.get(c.id) || [])
    .map((id) => cardById.value.get(id)?.name)
    .filter(Boolean)
    .slice(0, 2)
    .join(' / ');
  return `${c.name}  [${reachTag}${nextNames ? ` → ${nextNames}` : ''}]`;
}

function formatOutputOption(c: CanvasCard): string {
  const model = c.rhtv?.model_code || c.model || c.type;
  return `${c.name}  (${model})`;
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

    await projects.saveActive(canvas.buildSnapshot(), undefined, nextAppConfig);
    if (publishOnline && projects.activeProjectStage !== 'online') {
      await projects.publishProject(projects.activeProjectId);
      canvas.showToast(
        `已保存并发布到上线版本（测试版独立保留）：loadimage → ${inCard?.name || '未选'} · save_video → ${outCard?.name || '未选'}`,
      );
    } else {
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
            <span class="slot-desc">小程序用户上传照片写入此节点</span>
          </div>
          <select v-model="selectedInputId" class="field slot-select">
            <option value="">-- 请选择用户输入图片节点 --</option>
            <option v-for="c in inputCandidates" :key="c.id" :value="c.id">
              {{ formatInputOption(c) }}
            </option>
          </select>

          <div v-if="selectedInputCard" class="preview-row">
            <div class="thumb-box">
              <img v-if="selectedInputThumb" :src="selectedInputThumb" :alt="selectedInputCard.name" referrerpolicy="no-referrer" />
              <ImageIcon v-else :size="20" class="muted-ico" />
            </div>
            <div class="preview-meta">
              <div class="node-name-line">
                <strong>{{ selectedInputCard.name }}</strong>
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
            <span class="slot-desc">小程序最终返回给用户的成品视频节点</span>
          </div>
          <select v-model="selectedOutputId" class="field slot-select">
            <option value="">-- 请选择最终输出视频节点 --</option>
            <option v-for="c in outputCandidates" :key="c.id" :value="c.id">
              {{ formatOutputOption(c) }}
            </option>
          </select>

          <div v-if="selectedOutputCard" class="preview-row">
            <div class="thumb-box">
              <video
                v-if="selectedOutputThumb && /\.(mp4|mov|webm|mkv)(\?|$)/i.test(selectedOutputThumb)"
                :src="selectedOutputThumb"
                muted
                playsinline
              />
              <img v-else-if="selectedOutputThumb" :src="selectedOutputThumb" :alt="selectedOutputCard.name" referrerpolicy="no-referrer" />
              <Film v-else :size="20" class="muted-ico" />
            </div>
            <div class="preview-meta">
              <div class="node-name-line">
                <strong>{{ selectedOutputCard.name }}</strong>
                <span class="node-id-tag">{{ selectedOutputCard.rhtv?.node_key || selectedOutputCard.id }}</span>
              </div>
              <div class="node-flow-line">
                <span>模型：</span>
                <span>{{ selectedOutputCard.rhtv?.model_code || selectedOutputCard.model || selectedOutputCard.type }}</span>
              </div>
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
  width: 540px;
  max-width: 100%;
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

.slot-desc {
  font-size: 11.5px;
  color: var(--muted);
}

.slot-select {
  cursor: pointer;
  font-size: 12.5px;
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
