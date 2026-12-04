<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue';
import { X, Save, CheckCircle2, Loader2, Sparkles, Download, Upload } from 'lucide-vue-next';
import { apiClient } from '@/api/client';
import { useCanvasStore } from '@/stores/canvas';
import { useProjectsStore } from '@/stores/projects';

const emit = defineEmits<{
  (e: 'close'): void;
}>();

const canvas = useCanvasStore();
const projects = useProjectsStore();

const saving = ref(false);
const testing = ref(false);
const testingRh = ref(false);
const testingTensor = ref(false);
const testingMcp = ref(false);
const provider = ref<'runninghub' | 'ark' | 'tensor'>('runninghub');
const rhtvMcpEnabled = ref(true);
const canvasRunMode = ref<'mcp' | 'api'>('mcp');
const rhAccount = ref<{ runtime_ready: boolean; logged_in: boolean; user_id: string; site: string; message: string } | null>(null);
const rhAuthPending = ref<{ authorization_id: string; verification_uri: string } | null>(null);
const rhAuthBusy = ref(false);
let rhAuthPollTimer: ReturnType<typeof setInterval> | null = null;
const rhApiKey = ref('');
const arkApiKey = ref('');
const volcAk = ref('');
const volcSk = ref('');
const tensorApiKey = ref('');
const tensorBaseUrl = ref('https://openapi.tensorart.me/canvas-openapi');
const testResult = ref<{ ok: boolean; msg: string } | null>(null);
const rhTestResult = ref<{ ok: boolean; msg: string } | null>(null);
const tensorTestResult = ref<{ ok: boolean; msg: string } | null>(null);
const mcpTestResult = ref<{ ok: boolean; msg: string } | null>(null);
const migrationInput = ref<HTMLInputElement | null>(null);
const migrating = ref(false);
const migrateProgress = ref<{ phase: 'uploading' | 'processing'; percent: number; loaded: number; total: number }>({
  phase: 'uploading',
  percent: 0,
  loaded: 0,
  total: 0,
});

function formatBytesMB(bytes: number) {
  if (!bytes || bytes <= 0) return '0.0 MB';
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

async function loadFromBackend() {
  const res = await apiClient.getConfig();
  provider.value = (res.config.video_provider as 'runninghub' | 'ark' | 'tensor') || 'runninghub';
  rhtvMcpEnabled.value = res.config.rhtv_mcp_enabled !== false;
  const rawRm = String(res.config.canvas_run_mode || 'mcp').toLowerCase();
  canvasRunMode.value = rawRm === 'api' || rawRm === 'api_only' ? 'api' : 'mcp';
  rhApiKey.value = res.config.runninghub_api_key || '';
  arkApiKey.value = res.config.ark_api_key || '';
  volcAk.value = res.config.volc_ak || '';
  volcSk.value = res.config.volc_sk || '';
  tensorApiKey.value = res.config.tensor_api_key || '';
  tensorBaseUrl.value = res.config.tensor_base_url || 'https://openapi.tensorart.me/canvas-openapi';
}

function stopRhAuthPolling() {
  if (rhAuthPollTimer) {
    clearInterval(rhAuthPollTimer);
    rhAuthPollTimer = null;
  }
}

async function refreshRhAccount() {
  try {
    const res = await apiClient.getRhtvAccount();
    rhAccount.value = {
      runtime_ready: res.runtime_ready,
      logged_in: res.logged_in,
      user_id: res.user_id || '',
      site: res.site || 'cn',
      message: res.message || '',
    };
  } catch (err: any) {
    rhAccount.value = {
      runtime_ready: false,
      logged_in: false,
      user_id: '',
      site: 'cn',
      message: err?.message || '检测 RH 账号状态失败',
    };
  }
}

async function handleStartRhAuth(forceSwitch = false) {
  stopRhAuthPolling();
  rhAuthBusy.value = true;
  mcpTestResult.value = null;
  try {
    const res = await apiClient.startRhtvAuth(forceSwitch);
    rhAuthPending.value = {
      authorization_id: res.authorization_id,
      verification_uri: res.verification_uri,
    };
    const intervalMs = Math.max(3000, (res.interval_sec || 3) * 1000);
    rhAuthPollTimer = setInterval(async () => {
      if (!rhAuthPending.value) {
        stopRhAuthPolling();
        return;
      }
      try {
        const st = await apiClient.getRhtvAuthStatus(rhAuthPending.value.authorization_id);
        if (st.status === 'APPROVED') {
          stopRhAuthPolling();
          rhAuthPending.value = null;
          await refreshRhAccount();
          mcpTestResult.value = { ok: true, msg: rhAccount.value?.message || 'RunningHub 授权登录成功' };
          canvas.showToast('RunningHub 账号登录成功，已记住登录态');
        } else if (st.status === 'EXPIRED') {
          stopRhAuthPolling();
          rhAuthPending.value = null;
          mcpTestResult.value = { ok: false, msg: '授权已过期或已取消，请重新点击登录' };
        }
      } catch {
        // ignore transient poll errors
      }
    }, intervalMs);
  } catch (err: any) {
    mcpTestResult.value = { ok: false, msg: err?.message || '发起 RunningHub 登录失败' };
  } finally {
    rhAuthBusy.value = false;
  }
}

async function handleLogoutRhAuth() {
  stopRhAuthPolling();
  rhAuthPending.value = null;
  rhAuthBusy.value = true;
  try {
    await apiClient.logoutRhtvAuth();
    await refreshRhAccount();
    mcpTestResult.value = { ok: true, msg: '已退出 RunningHub 登录，可随时登录新账号' };
    canvas.showToast('已退出 RunningHub 登录');
  } catch (err: any) {
    mcpTestResult.value = { ok: false, msg: err?.message || '退出登录失败' };
  } finally {
    rhAuthBusy.value = false;
  }
}

onMounted(async () => {
  try {
    await loadFromBackend();
    void refreshRhAccount();
  } catch (err: any) {
    canvas.showToast(err?.message || '读取配置失败');
  }
});

onBeforeUnmount(() => {
  stopRhAuthPolling();
});

function handleExportWorkspaceZip() {
  const a = document.createElement('a');
  a.href = apiClient.exportWorkspaceZipUrl(true);
  a.download = 'rh-canvas-migration.zip';
  document.body.appendChild(a);
  a.click();
  a.remove();
  canvas.showToast('正在一键打包全部画布、素材与 API 配置…');
}

async function handleExportSettingsJson() {
  try {
    const res = await apiClient.getConfig();
    const { output_dir: _omit, ...portable } = res.config as any;
    const payload = {
      schema_version: 1,
      format: 'rh-canvas-settings',
      exported_at: new Date().toISOString(),
      settings: portable,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `rh-canvas-settings-${new Date().toISOString().slice(0, 10)}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    canvas.showToast('已导出 API 与渠道配置 JSON');
  } catch (err: any) {
    canvas.showToast(`导出失败：${err?.message || '未知错误'}`);
  }
}

async function handleImportMigration(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  migrating.value = true;
  migrateProgress.value = { phase: 'uploading', percent: 1, loaded: 0, total: file.size || 0 };
  try {
    if (file.name.toLowerCase().endsWith('.zip') || file.type.includes('zip')) {
      const res = await projects.importWorkspaceZip(file, (info) => {
        migrateProgress.value.phase = info.phase;
        migrateProgress.value.percent = info.percent;
        if (info.total > 0) {
          migrateProgress.value.loaded = info.loaded;
          migrateProgress.value.total = info.total;
        }
      });
      await loadFromBackend();
      if (res.mode === 'workspace') {
        const total = (res.imported_projects || 0) + (res.updated_projects || 0);
        canvas.showToast(`迁移导入成功：已还原 ${total} 个画布、${res.imported_assets || 0} 份素材与配置`);
      } else {
        canvas.showToast(`已导入画布「${res.project?.name || ''}」`);
      }
      return;
    }
    const raw = JSON.parse(await file.text());
    const cfg = raw?.settings || raw;
    if (!cfg || typeof cfg !== 'object') throw new Error('无效的配置 JSON');
    await apiClient.saveConfig(cfg);
    await loadFromBackend();
    await projects.checkHealth();
    canvas.showToast('已导入 API 与渠道配置');
  } catch (err: any) {
    canvas.showToast(`导入失败：${err?.message || '无效文件'}`);
  } finally {
    migrating.value = false;
  }
}

async function handleTestArk() {
  testing.value = true;
  testResult.value = null;
  try {
    const res = await apiClient.testArkConnection({ ark_api_key: arkApiKey.value.trim() });
    testResult.value = { ok: true, msg: res.message };
  } catch (err: any) {
    testResult.value = { ok: false, msg: err?.message || '连接测试失败' };
  } finally {
    testing.value = false;
  }
}

async function handleTestRunningHub() {
  testingRh.value = true;
  rhTestResult.value = null;
  try {
    const res = await apiClient.testRunningHubConnection({ runninghub_api_key: rhApiKey.value.trim() });
    rhTestResult.value = { ok: true, msg: res.message };
  } catch (err: any) {
    rhTestResult.value = { ok: false, msg: err?.message || '连接测试失败' };
  } finally {
    testingRh.value = false;
  }
}

async function handleTestTensor() {
  testingTensor.value = true;
  tensorTestResult.value = null;
  try {
    const res = await apiClient.testTensorConnection({
      tensor_api_key: tensorApiKey.value.trim(),
      tensor_base_url: tensorBaseUrl.value.trim(),
    });
    tensorTestResult.value = { ok: true, msg: res.message };
  } catch (err: any) {
    tensorTestResult.value = { ok: false, msg: err?.message || '连接测试失败' };
  } finally {
    testingTensor.value = false;
  }
}

async function handleTestMcp() {
  testingMcp.value = true;
  mcpTestResult.value = null;
  try {
    const res = await apiClient.testRhtvMcpConnection();
    mcpTestResult.value = { ok: true, msg: res.message };
    await refreshRhAccount();
  } catch (err: any) {
    mcpTestResult.value = { ok: false, msg: err?.message || 'RHTV MCP 连接测试失败' };
  } finally {
    testingMcp.value = false;
  }
}

async function handleSave() {
  saving.value = true;
  try {
    await apiClient.saveConfig({
      video_provider: provider.value,
      rhtv_mcp_enabled: rhtvMcpEnabled.value,
      rhtv_mcp_bridge_url: '',
      canvas_run_mode: canvasRunMode.value,
      mcp_fallback_to_api: false,
      runninghub_api_key: rhApiKey.value.trim(),
      runninghub_base_url: 'https://www.runninghub.cn',
      ark_api_key: arkApiKey.value.trim(),
      ark_base_url: 'https://ark.cn-beijing.volces.com/api/v3',
      ark_video_model: '',
      ark_image_model: '',
      volc_ak: volcAk.value.trim(),
      volc_sk: volcSk.value.trim(),
      tensor_api_key: tensorApiKey.value.trim(),
      tensor_base_url: tensorBaseUrl.value.trim() || 'https://openapi.tensorart.me/canvas-openapi',
    });
    canvas.canvasRunMode = canvasRunMode.value;
    await projects.checkHealth();
    const msg =
      provider.value === 'runninghub'
        ? '已保存并切换至 RunningHub 渠道'
        : provider.value === 'tensor'
          ? '已保存并切换至 Tensor (Forge) 渠道'
          : '已保存并切换至火山方舟官方渠道';
    canvas.showToast(msg);
    emit('close');
  } catch (err: any) {
    canvas.showToast(err?.message || '保存失败');
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div class="backdrop" @click.self="emit('close')">
    <div class="modal">
      <header class="modal-head">
        <div class="head-title">
          <Sparkles :size="16" class="lime" />
          <h3>模型渠道与 API Key</h3>
        </div>
        <button class="btn icon ghost" type="button" @click="emit('close')">
          <X :size="16" />
        </button>
      </header>

      <div class="modal-body">
        <!-- Channel Switcher -->
        <div class="channel-tabs">
          <button
            type="button"
            class="ch-tab"
            :class="{ active: provider === 'tensor' }"
            @click="provider = 'tensor'"
          >
            Tensor (Forge) 优先
          </button>
          <button
            type="button"
            class="ch-tab"
            :class="{ active: provider === 'runninghub' }"
            @click="provider = 'runninghub'"
          >
            RunningHub 渠道
          </button>
          <button
            type="button"
            class="ch-tab"
            :class="{ active: provider === 'ark' }"
            @click="provider = 'ark'"
          >
            火山方舟官方
          </button>
        </div>

        <!-- RunningHub Panel -->
        <template v-if="provider === 'runninghub'">
          <label class="row">
            <div class="label-row">
              <span>RunningHub API Key（默认开启 realPersonMode，原版真人图直出）</span>
              <button type="button" class="test-btn" :disabled="testingRh" @click="handleTestRunningHub">
                <Loader2 v-if="testingRh" :size="12" class="spin" />
                <CheckCircle2 v-else :size="12" />
                {{ testingRh ? '测试中…' : '测试连通性' }}
              </button>
            </div>
            <input
              v-model="rhApiKey"
              class="field key-input"
              type="password"
              autofocus
              placeholder="粘贴你的 RunningHub API Key…"
              @keydown.enter="handleSave"
            />
          </label>
          <div v-if="rhTestResult" class="test-banner" :class="{ ok: rhTestResult.ok, err: !rhTestResult.ok }">
            {{ rhTestResult.msg }}
          </div>
          <div class="builtin-box">
            <div class="builtin-title">已内置 RunningHub OpenAPI v2 接口</div>
            <div class="model-pills">
              <span class="model-pill">sand-ai/magi-2/*</span>
              <span class="model-pill">seedream-v5.5 / v5-pro / v5-flash</span>
              <span class="model-pill">GPT Image 2.6 (Flare/Sunburst)</span>
              <span class="model-pill">GPT Image 2.5 (Flare/Sunburst)</span>
              <span class="model-pill">Nano Banana 2.1 / Lite</span>
              <span class="model-pill">bytedance/seedance-2.5-token/*</span>
              <span class="model-pill">bytedance/seedance-2.5-flash-token/*</span>
              <span class="model-pill">sparkvideo-2.0 / 2.0-fast / 2.0-mini</span>
              <span class="model-pill">alibaba/wan-3.0 / wan-3.0-prime (R2V/I2V/T2V)</span>
              <span class="model-pill">minimax/hailuo-h3/*</span>
              <span class="model-pill">media/upload/binary</span>
            </div>
          </div>
        </template>

        <!-- Tensor (Forge) Panel -->
        <template v-else-if="provider === 'tensor'">
          <label class="row">
            <div class="label-row">
              <span>Tensor / Forge Access Key（Canvas OpenAPI v1）</span>
              <button type="button" class="test-btn" :disabled="testingTensor" @click="handleTestTensor">
                <Loader2 v-if="testingTensor" :size="12" class="spin" />
                <CheckCircle2 v-else :size="12" />
                {{ testingTensor ? '测试中…' : '测试连通性' }}
              </button>
            </div>
            <input
              v-model="tensorApiKey"
              class="field key-input"
              type="password"
              autofocus
              placeholder="粘贴你的 ak_forge_... Access Key…"
              @keydown.enter="handleSave"
            />
          </label>
          <label class="row">
            <span class="sub-label">接入节点（forge.art 选海外 Tensor，tusi.cn 选国内吐司）</span>
            <select v-model="tensorBaseUrl" class="field">
              <option value="https://openapi.tensorart.me/canvas-openapi">Tensor 海外（openapi.tensorart.me）</option>
              <option value="https://openapi.tusiart.cn/canvas-openapi">吐司国内（openapi.tusiart.cn）</option>
            </select>
          </label>
          <div v-if="tensorTestResult" class="test-banner" :class="{ ok: tensorTestResult.ok, err: !tensorTestResult.ok }">
            {{ tensorTestResult.msg }}
          </div>
          <div class="builtin-box">
            <div class="builtin-title">已内置 Tensor Canvas 生图与视频模型</div>
            <div class="model-pills">
              <span class="model-pill">NANO_BANANA_2 / PRO</span>
              <span class="model-pill">CHATGPT_IMAGE_2</span>
              <span class="model-pill">MIDJOURNEY_V7</span>
              <span class="model-pill">WAN_2_7_IMAGE / VIDEO</span>
              <span class="model-pill">SEEDANCE_2_0(_FAST)</span>
              <span class="model-pill">KLING_V3(_OMNI)</span>
              <span class="model-pill">VIDU_Q3_PRO / PIXVERSE_V6</span>
            </div>
          </div>
        </template>

        <!-- Volcengine Ark Panel -->
        <template v-else>
          <label class="row">
            <div class="label-row">
              <span>火山方舟官方 API Key</span>
              <button type="button" class="test-btn" :disabled="testing" @click="handleTestArk">
                <Loader2 v-if="testing" :size="12" class="spin" />
                <CheckCircle2 v-else :size="12" />
                {{ testing ? '测试中…' : '测试连通性' }}
              </button>
            </div>
            <input
              v-model="arkApiKey"
              class="field key-input"
              type="password"
              placeholder="粘贴你的火山方舟 API Key…"
              @keydown.enter="handleSave"
            />
          </label>

          <div v-if="testResult" class="test-banner" :class="{ ok: testResult.ok, err: !testResult.ok }">
            {{ testResult.msg }}
          </div>

          <div class="aksk-box">
            <div class="builtin-title">自动录入真人图私域资产库（可选 · 填火山 IAM Access Key）</div>
            <div class="split">
              <input v-model="volcAk" class="field" placeholder="Access Key ID (AK)" />
              <input v-model="volcSk" class="field" type="password" placeholder="Secret Access Key (SK)" />
            </div>
          </div>
        </template>

        <!-- RHTV MCP Direct Login & Channel Box -->
        <div class="builtin-box">
          <div class="label-row">
            <span class="builtin-title">RunningHub RHTV MCP 直连登录（无需桥接 · 记住登录态）</span>
            <button type="button" class="test-btn" :disabled="testingMcp" @click="handleTestMcp">
              <Loader2 v-if="testingMcp" :size="12" class="spin" />
              <CheckCircle2 v-else :size="12" />
              {{ testingMcp ? '检测中…' : '检测连接' }}
            </button>
          </div>
          <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:8px;font-size:12px">
            <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
              <input v-model="rhtvMcpEnabled" type="checkbox" />
              <span>启用 RHTV MCP</span>
            </label>
            <select v-model="canvasRunMode" class="field" style="width:auto;min-width:220px;padding:5px 8px">
              <option value="mcp">默认通道：MCP（直连 RH 线上画布）</option>
              <option value="api">默认通道：API（OpenAPI 密钥运行）</option>
            </select>
          </div>

          <div class="rh-auth-row">
            <span class="rh-auth-status" :class="{ ok: rhAccount?.logged_in }">
              {{ rhAccount?.logged_in ? `✓ 已登录（UID: ${rhAccount.user_id}）` : (rhAccount?.message || '尚未登录 RunningHub 账号') }}
            </span>
            <div class="rh-auth-btns">
              <button
                v-if="!rhAccount?.logged_in"
                type="button"
                class="btn sm primary"
                :disabled="rhAuthBusy"
                @click="handleStartRhAuth(false)"
              >
                {{ rhAuthBusy ? '生成授权中…' : '扫码 / 网页登录 RH' }}
              </button>
              <template v-else>
                <button type="button" class="btn sm" :disabled="rhAuthBusy" @click="handleStartRhAuth(true)">
                  切换账号
                </button>
                <button type="button" class="btn sm" :disabled="rhAuthBusy" @click="handleLogoutRhAuth">
                  退出登录
                </button>
              </template>
            </div>
          </div>

          <div v-if="rhAuthPending" class="rh-auth-qr-box">
            <img
              v-if="rhAuthPending.verification_uri"
              class="rh-auth-qr"
              :src="`https://api.qrserver.com/v1/create-qr-code/?size=160x160&data=${encodeURIComponent(rhAuthPending.verification_uri)}`"
              alt="RunningHub 授权二维码"
            />
            <div class="rh-auth-qr-info">
              <div class="rh-auth-qr-title">手机扫码或点击下方链接完成 RunningHub 授权（支持手机验证码 / 微信登录）</div>
              <a
                v-if="rhAuthPending.verification_uri"
                :href="rhAuthPending.verification_uri"
                target="_blank"
                rel="noopener noreferrer"
                class="btn sm primary"
              >
                打开 RunningHub 授权页 ↗
              </a>
              <div class="rh-auth-qr-tip">确认授权后本页面将自动识别并记住登录态…</div>
            </div>
          </div>

          <div v-if="mcpTestResult" class="test-banner" style="margin-top:6px" :class="{ ok: mcpTestResult.ok, err: !mcpTestResult.ok }">
            {{ mcpTestResult.msg }}
          </div>
        </div>

        <!-- Migration Box -->
        <div class="builtin-box migration-box">
          <div class="builtin-title">一键迁移备份（画布 + 素材 + API 配置）</div>
          <div class="migration-actions">
            <button type="button" class="btn sm" @click="handleExportWorkspaceZip">
              <Download :size="13" />
              导出全部画布+配置 (.zip)
            </button>
            <button type="button" class="btn sm" @click="handleExportSettingsJson">
              <Download :size="13" />
              仅导出 API 配置 (.json)
            </button>
            <button type="button" class="btn sm" :disabled="migrating" @click="migrationInput?.click()">
              <Upload :size="13" />
              {{ migrating ? `导入中 ${migrateProgress.percent}%` : '导入配置 (.zip / .json)' }}
            </button>
            <input ref="migrationInput" type="file" accept=".zip,.json,application/zip,application/json" hidden @change="handleImportMigration" />
          </div>
          <div v-if="migrating" class="migrate-progress">
            <div class="migrate-progress-meta">
              <span>{{ migrateProgress.phase === 'uploading' ? '正在上传迁移包…' : '正在解压还原画布与素材…' }}</span>
              <span>
                <template v-if="migrateProgress.phase === 'uploading' && migrateProgress.total > 0">
                  {{ formatBytesMB(migrateProgress.loaded) }} / {{ formatBytesMB(migrateProgress.total) }} ·
                </template>
                {{ migrateProgress.percent }}%
              </span>
            </div>
            <div class="migrate-progress-track">
              <div class="migrate-progress-fill" :style="{ width: `${migrateProgress.percent}%` }" />
            </div>
          </div>
        </div>
      </div>

      <footer class="modal-foot">
        <button class="btn" type="button" @click="emit('close')">取消</button>
        <button class="btn primary" type="button" :disabled="saving" @click="handleSave">
          <Save :size="15" />
          {{ saving ? '保存中…' : '保存' }}
        </button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.backdrop {
  position: fixed;
  inset: 0;
  z-index: 120;
  background: rgba(0, 0, 0, 0.72);
  backdrop-filter: blur(6px);
  display: grid;
  place-items: center;
  padding: 20px;
}

.modal {
  width: min(560px, 100%);
  border-radius: 18px;
  background: var(--surface);
  border: 1px solid var(--line-strong);
  box-shadow: var(--shadow);
  overflow: hidden;
}

.modal-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 15px 18px;
  border-bottom: 1px solid var(--line);
}

.head-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.modal-head h3 {
  margin: 0;
  font-size: 15px;
}

.lime {
  color: var(--accent);
}

.modal-body {
  padding: 18px;
  display: grid;
  gap: 14px;
}

.channel-tabs {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
  padding: 4px;
  border-radius: 12px;
  background: var(--panel);
  border: 1px solid var(--line);
}

.ch-tab {
  border: 1px solid transparent;
  border-radius: 9px;
  padding: 8px 10px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
}

.ch-tab.active {
  background: var(--surface-selected);
  border-color: var(--accent-border);
  color: var(--accent);
  font-weight: 600;
}

.row {
  display: grid;
  gap: 8px;
}

.sub-label {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.45;
}

.label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--muted);
}

.key-input {
  min-height: 40px;
  font-size: 13.5px;
}

.test-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 26px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid var(--line-strong);
  background: var(--surface-group);
  color: var(--text);
  font-size: 11.5px;
  white-space: nowrap;
  flex-shrink: 0;
}

.test-btn:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.test-banner {
  padding: 9px 11px;
  border-radius: 10px;
  font-size: 12px;
}

.test-banner.ok {
  background: var(--accent-soft);
  color: var(--accent-light);
  border: 1px solid var(--accent-border);
}

.test-banner.err {
  background: rgba(255, 107, 107, 0.14);
  color: #ffc2c2;
  border: 1px solid rgba(255, 107, 107, 0.4);
}

.aksk-box,
.builtin-box {
  padding: 11px 12px;
  border-radius: 12px;
  background: var(--panel);
  border: 1px solid var(--line);
  display: grid;
  gap: 8px;
}

.split {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.builtin-title {
  font-size: 11.5px;
  color: var(--muted);
}

.model-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.model-pill {
  padding: 2px 8px;
  border-radius: 6px;
  background: var(--surface-group);
  border: 1px solid var(--line);
  font-size: 11px;
  color: rgba(255, 255, 255, 0.78);
  font-family: ui-monospace, Consolas, monospace;
}

.modal-foot {
  padding: 12px 18px;
  border-top: 1px solid var(--line);
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.migration-box {
  margin-top: 2px;
}

.rh-auth-row {
  margin-top: 10px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.rh-auth-status {
  font-size: 12px;
  color: #cbd5e1;
}

.rh-auth-status.ok {
  color: #86efac;
  font-weight: 500;
}

.rh-auth-btns {
  display: flex;
  gap: 8px;
}

.rh-auth-qr-box {
  margin-top: 10px;
  padding: 12px;
  border-radius: 10px;
  background: rgba(168, 85, 247, 0.1);
  border: 1px solid rgba(192, 132, 252, 0.35);
  display: flex;
  align-items: center;
  gap: 14px;
}

.rh-auth-qr {
  width: 128px;
  height: 128px;
  border-radius: 8px;
  background: #ffffff;
  padding: 6px;
  flex-shrink: 0;
}

.rh-auth-qr-info {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.rh-auth-qr-title {
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink);
}

.rh-auth-qr-tip {
  font-size: 11px;
  color: #d8b4fe;
}

.migration-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.migrate-progress {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.migrate-progress-meta {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #d8b4fe;
  font-variant-numeric: tabular-nums;
}

.migrate-progress-track {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.1);
  overflow: hidden;
}

.migrate-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #9333ea, #c084fc);
  transition: width 0.18s ease;
}

.btn.sm {
  padding: 6px 10px;
  font-size: 12px;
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
