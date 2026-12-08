import type {
  AppSettings,
  CanvasCard,
  CanvasSnapshot,
  CardResult,
  ProjectRecord,
  ProjectStage,
  ProjectSummary,
  TaskLogEntry,
} from '@/types/canvas';

const API_BASE = '/api';

export interface UploadProgressInfo {
  phase: 'uploading' | 'processing';
  percent: number;
  loaded: number;
  total: number;
}

function uploadFormWithProgress<T>(
  path: string,
  form: FormData,
  onProgress?: (info: UploadProgressInfo) => void,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${API_BASE}${path}`);

    xhr.upload.onprogress = (ev) => {
      if (!onProgress) return;
      if (ev.lengthComputable && ev.total > 0) {
        const rawPct = Math.round((ev.loaded / ev.total) * 95);
        onProgress({
          phase: 'uploading',
          percent: Math.min(95, Math.max(1, rawPct)),
          loaded: ev.loaded,
          total: ev.total,
        });
      }
    };

    xhr.upload.onload = () => {
      onProgress?.({
        phase: 'processing',
        percent: 96,
        loaded: 0,
        total: 0,
      });
    };

    xhr.onerror = () => {
      reject(new Error('网络异常或连接中断，请检查服务状态后重试'));
    };

    xhr.ontimeout = () => {
      reject(new Error('上传超时，请检查文件体积或网络环境'));
    };

    xhr.onload = () => {
      let data: any = null;
      try {
        data = JSON.parse(xhr.responseText || '{}');
      } catch {
        if (xhr.status === 413) {
          reject(new Error('文件体积超过服务器上传限制 (HTTP 413)'));
          return;
        }
        reject(new Error(`后端响应异常 (HTTP ${xhr.status})`));
        return;
      }
      if (xhr.status < 200 || xhr.status >= 300 || data?.success === false) {
        reject(new Error(data?.error || data?.message || `HTTP ${xhr.status}`));
        return;
      }
      onProgress?.({
        phase: 'processing',
        percent: 100,
        loaded: 0,
        total: 0,
      });
      resolve(data as T);
    };

    xhr.send(form);
  });
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (!(options.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      cache: 'no-store',
      ...options,
      headers,
    });
  } catch (err: any) {
    if (err?.name === 'AbortError') throw err;
    throw new Error('无法连接本地后端服务（127.0.0.1:5188），或等待超时连接中断，请确认 Python 后端正在运行后重试');
  }

  let data: any;
  try {
    data = await res.json();
  } catch {
    throw new Error(`后端响应异常 (HTTP ${res.status})，请确认 Python 服务已启动`);
  }

  if (!res.ok || data?.success === false) {
    throw new Error(data?.error || data?.message || `HTTP ${res.status}`);
  }
  return data as T;
}

export const apiClient = {
  health() {
    return request<{
      success: boolean;
      service: string;
      version: string;
      boot_id?: string;
      output_dir: string;
      has_ark_key: boolean;
      has_runninghub_key: boolean;
      has_tensor_key: boolean;
      has_llm_key: boolean;
    }>('/health');
  },

  restartServer() {
    return request<{ success: boolean; restarting: boolean; boot_id?: string }>('/server/restart', {
      method: 'POST',
    });
  },

  async restartServerAndWait(timeoutMs = 20000): Promise<boolean> {
    let oldBootId = '';
    try {
      const res = await this.restartServer();
      oldBootId = res.boot_id || '';
    } catch {
      // Server may close the socket right as it exits; continue polling
    }
    const deadline = Date.now() + timeoutMs;
    await new Promise((r) => window.setTimeout(r, 900));
    while (Date.now() < deadline) {
      try {
        const h = await this.health();
        if (h.success && (!oldBootId || !h.boot_id || h.boot_id !== oldBootId)) {
          return true;
        }
      } catch {
        // Still restarting
      }
      await new Promise((r) => window.setTimeout(r, 600));
    }
    return false;
  },

  testArkConnection(payload?: { ark_api_key?: string; ark_base_url?: string }) {
    return request<{ success: boolean; message: string; status_code?: number }>('/ark/test', {
      method: 'POST',
      body: JSON.stringify(payload || {}),
    });
  },

  testRunningHubConnection(payload?: { runninghub_api_key?: string; runninghub_base_url?: string }) {
    return request<{ success: boolean; message: string; status_code?: number }>('/runninghub/test', {
      method: 'POST',
      body: JSON.stringify(payload || {}),
    });
  },

  testTensorConnection(payload?: { tensor_api_key?: string; tensor_base_url?: string }) {
    return request<{ success: boolean; message: string; status_code?: number }>('/tensor/test', {
      method: 'POST',
      body: JSON.stringify(payload || {}),
    });
  },

  testRhtvMcpConnection() {
    return request<{
      success: boolean;
      message: string;
      transport?: string;
      user_id?: string;
      site?: string;
    }>('/rhtv/test', {
      method: 'POST',
      body: JSON.stringify({}),
    });
  },

  getRhtvAccount() {
    return request<{
      success: boolean;
      runtime_ready: boolean;
      logged_in: boolean;
      user_id: string;
      site: string;
      transport?: string;
      message: string;
    }>('/rhtv/auth/account');
  },

  startRhtvAuth(forceSwitch = false) {
    return request<{
      success: boolean;
      authorization_id: string;
      verification_uri: string;
      interval_sec: number;
      expires_at?: string;
    }>('/rhtv/auth/start', {
      method: 'POST',
      body: JSON.stringify({ force_switch: forceSwitch }),
    });
  },

  getRhtvAuthStatus(authorizationId: string) {
    return request<{
      success: boolean;
      status: 'PENDING' | 'APPROVED' | 'EXPIRED';
      raw_status: string;
      account?: {
        logged_in: boolean;
        user_id: string;
        site: string;
        message: string;
      } | null;
    }>(`/rhtv/auth/status?authorization_id=${encodeURIComponent(authorizationId)}`);
  },

  logoutRhtvAuth() {
    return request<{
      success: boolean;
      logged_in: boolean;
      message: string;
    }>('/rhtv/auth/logout', {
      method: 'POST',
      body: JSON.stringify({}),
    });
  },

  syncRhtvPullAll(payload?: { stage?: ProjectStage; skip_untitled?: boolean; max_nodes?: number }) {
    return request<{
      success: boolean;
      remote_total: number;
      created_count: number;
      updated_count: number;
      skipped_count: number;
      error_count: number;
      created: Array<{ project_id: string; canvas_id: string; name: string }>;
      updated: Array<{ project_id: string; canvas_id: string; name: string }>;
      skipped: Array<{ canvas_id: string; name: string; reason: string }>;
      errors: Array<{ canvas_id: string; name: string; error: string }>;
    }>('/rhtv/sync/pull-all', {
      method: 'POST',
      body: JSON.stringify(payload || {}),
    });
  },

  syncRhtvPullItem(payload: {
    canvas_id: string;
    name?: string;
    node_count?: number;
    thumbnail?: string;
    updated_time?: string;
    remote_order?: number;
    stage?: ProjectStage;
    skip_untitled?: boolean;
    skip_unchanged?: boolean;
    max_nodes?: number;
  }) {
    return request<{
      success: boolean;
      action: 'created' | 'updated' | 'skipped';
      canvas_id: string;
      name: string;
      project_id?: string;
      reason?: string;
      project?: ProjectRecord;
    }>('/rhtv/sync/pull-item', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  listRhtvRemoteCanvases(space = 'personal') {
    const qs = `?space=${encodeURIComponent(space)}`;
    return request<{
      success: boolean;
      total: number;
      canvases: Array<{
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
        bound_remote_updated_at?: string;
        bound_node_count?: number;
      }>;
    }>(`/rhtv/canvases${qs}`);
  },

  bindProjectRhtv(
    projectId: string,
    payload: {
      canvas_id?: string;
      canvas_url?: string;
      canvas_name?: string;
      thumbnail?: string;
      updated_time?: string;
      remote_order?: number;
      preserve_name?: boolean;
    },
  ) {
    return request<{
      success: boolean;
      action: string;
      canvas_id: string;
      project: ProjectRecord;
    }>(`/projects/${encodeURIComponent(projectId)}/rhtv/bind`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  syncRhtvPullOne(projectId: string, canvasId?: string) {
    return request<{ success: boolean; action: string; project: ProjectRecord }>(
      `/projects/${encodeURIComponent(projectId)}/rhtv/pull`,
      {
        method: 'POST',
        body: JSON.stringify(canvasId ? { canvas_id: canvasId } : {}),
      },
    );
  },

  syncRhtvPushOne(projectId: string) {
    return request<{
      success: boolean;
      canvas_id: string;
      pushed_count: number;
      project: ProjectRecord;
    }>(`/projects/${encodeURIComponent(projectId)}/rhtv/push`, {
      method: 'POST',
      body: JSON.stringify({}),
    });
  },

  aiCompletePrompts(
    projectId: string,
    payload?: { card_id?: string; overwrite?: boolean; snapshot?: CanvasSnapshot; model?: string },
  ) {
    return request<{
      success: boolean;
      updated_count: number;
      error_count: number;
      updated: Array<{
        card_id: string;
        name: string;
        type: string;
        model: string;
        prompt: string;
        length: number;
      }>;
      errors: Array<{ card_id: string; name: string; type: string; error: string }>;
      project: ProjectRecord;
    }>(`/projects/${encodeURIComponent(projectId)}/ai-complete-prompts`, {
      method: 'POST',
      body: JSON.stringify(payload || {}),
    });
  },

  startCanvasRun(
    projectId: string,
    payload?: { mode?: string; snapshot?: CanvasSnapshot; target_node_key?: string },
  ) {
    return request<{ success: boolean; run_id: string; status: string }>(
      `/projects/${encodeURIComponent(projectId)}/run-canvas`,
      {
        method: 'POST',
        body: JSON.stringify(payload || {}),
      },
    );
  },

  getCanvasRun(runId: string) {
    return request<{
      success: boolean;
      run_id: string;
      project_id: string;
      project_name?: string;
      canvas_id?: string;
      mode: string;
      active_channel: string;
      fallback_triggered: boolean;
      fallback_reason: string;
      status: 'running' | 'done' | 'error' | 'canceled';
      current_step_index: number;
      current_card_id: string;
      current_card_name: string;
      created_at?: string;
      finished_at?: string | null;
      steps: Array<{
        index: number;
        card_id: string;
        card_name: string;
        card_type: string;
        node_key: string;
        status: string;
        channel: string;
        task_id: string;
        message: string;
        results: CardResult[];
      }>;
      card_updates: Record<
        string,
        {
          results: CardResult[];
          activeResultIndex: number;
          status: string;
          provider: string;
        }
      >;
      error?: string | null;
    }>(`/canvas-runs/${encodeURIComponent(runId)}`);
  },

  listCanvasRuns(projectId?: string) {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
    return request<{
      success: boolean;
      runs: Array<{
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
        steps: Array<{
          index: number;
          card_id: string;
          card_name: string;
          card_type: string;
          node_key: string;
          status: string;
          channel: string;
          task_id: string;
          message: string;
        }>;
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
      }>;
    }>(`/canvas-runs${qs}`);
  },

  cancelCanvasRun(runId: string) {
    return request<{ success: boolean; cancelled: boolean; message: string }>(
      `/canvas-runs/${encodeURIComponent(runId)}/cancel`,
      { method: 'POST', body: JSON.stringify({}) },
    );
  },

  listProjects(stage?: ProjectStage) {
    const qs = stage ? `?stage=${encodeURIComponent(stage)}` : '';
    return request<{
      success: boolean;
      projects: ProjectSummary[];
      dirs?: { online: string; test: string };
    }>(`/projects${qs}`);
  },

  getProject(id: string) {
    return request<{ success: boolean; project: ProjectRecord }>(`/projects/${encodeURIComponent(id)}`);
  },

  createProject(payload: { name: string; snapshot?: CanvasSnapshot; stage?: ProjectStage }) {
    return request<{ success: boolean; project: ProjectRecord }>('/projects', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  updateProject(
    id: string,
    payload: {
      name?: string;
      snapshot?: CanvasSnapshot;
      cover?: string;
      preview_video?: string;
      app_config?: import('@/types/canvas').AppConfig;
    },
  ) {
    return request<{ success: boolean; project: ProjectRecord }>(`/projects/${encodeURIComponent(id)}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  },

  setProjectStage(id: string, stage: ProjectStage) {
    return request<{ success: boolean; project: ProjectRecord }>(
      `/projects/${encodeURIComponent(id)}/stage`,
      {
        method: 'POST',
        body: JSON.stringify({ stage }),
      },
    );
  },

  duplicateProject(id: string) {
    return request<{ success: boolean; project: ProjectRecord }>(
      `/projects/${encodeURIComponent(id)}/duplicate`,
      { method: 'POST' },
    );
  },

  deleteProject(id: string) {
    return request<{ success: boolean }>(`/projects/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
  },

  exportProjectZipUrl(id: string) {
    return `${API_BASE}/projects/${encodeURIComponent(id)}/export-zip`;
  },

  exportSelectedProjectsZipUrl(projectIds: string[]) {
    if (projectIds.length === 1) {
      return `${API_BASE}/projects/${encodeURIComponent(projectIds[0])}/export-zip`;
    }
    const ids = projectIds.map((id) => encodeURIComponent(id)).join(',');
    return `${API_BASE}/projects/export-zip?ids=${ids}`;
  },

  async exportSelectedProjectsZip(projectIds: string[]): Promise<{ blob: Blob; filename: string }> {
    const res = await fetch(`${API_BASE}/projects/export-zip`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_ids: projectIds }),
    });
    if (!res.ok) {
      let msg = `导出失败 (HTTP ${res.status})`;
      try {
        const data = await res.json();
        if (data?.error) msg = data.error;
      } catch {
        // ignore
      }
      throw new Error(msg);
    }
    const disp = res.headers.get('Content-Disposition') || '';
    const utfMatch = disp.match(/filename\*=UTF-8''([^;]+)/i);
    const plainMatch = disp.match(/filename="?([^";]+)"?/i);
    const filename = utfMatch
      ? decodeURIComponent(utfMatch[1])
      : plainMatch
        ? plainMatch[1]
        : `rh-canvas-batch-${projectIds.length}.zip`;
    return { blob: await res.blob(), filename };
  },

  importProjectZip(file: File, onProgress?: (info: UploadProgressInfo) => void) {
    const form = new FormData();
    form.append('file', file);
    return uploadFormWithProgress<{
      success: boolean;
      mode?: 'project' | 'batch' | 'workspace';
      project?: ProjectRecord;
      projects?: ProjectRecord[];
      imported_projects?: number;
      updated_projects?: number;
      imported_assets: number;
      restored_settings?: boolean;
    }>('/projects/import-zip', form, onProgress);
  },

  exportWorkspaceZipUrl(includeSecrets = true) {
    return `${API_BASE}/workspace/export-zip?include_secrets=${includeSecrets ? '1' : '0'}`;
  },

  importWorkspaceZip(file: File, onProgress?: (info: UploadProgressInfo) => void) {
    const form = new FormData();
    form.append('file', file);
    return uploadFormWithProgress<{
      success: boolean;
      mode: 'project' | 'workspace';
      project?: ProjectRecord;
      projects?: ProjectRecord[];
      imported_projects?: number;
      updated_projects?: number;
      imported_assets: number;
      restored_settings?: boolean;
    }>('/workspace/import-zip', form, onProgress);
  },

  uploadAsset(file: File) {
    const form = new FormData();
    form.append('file', file);
    return request<{
      success: boolean;
      asset: {
        kind: 'image' | 'video' | 'audio';
        name: string;
        url: string;
        path: string;
      };
    }>('/assets/input', {
      method: 'POST',
      body: form,
    });
  },

  getConfig() {
    return request<{ success: boolean; config: AppSettings }>('/config');
  },

  saveConfig(config: Partial<AppSettings>) {
    return request<{ success: boolean; config: AppSettings }>('/config', {
      method: 'POST',
      body: JSON.stringify(config),
    });
  },

  async runNode(
    payload: { card: CanvasCard; upstream: Array<{ ref: CanvasCard['refs'][number]; card: CanvasCard }> },
    signal?: AbortSignal,
  ): Promise<{
    success: boolean;
    results: CardResult[];
    provider: string;
    message: string;
    task: TaskLogEntry;
  }> {
    const start = await request<{ success: boolean; run_id: string; status: string }>('/nodes/run-async', {
      method: 'POST',
      body: JSON.stringify(payload),
      signal,
    });
    const runId = start.run_id;
    let consecutivePollErrors = 0;

    while (true) {
      if (signal?.aborted) {
        throw new DOMException('Aborted', 'AbortError');
      }
      await new Promise<void>((resolve, reject) => {
        const timer = window.setTimeout(() => {
          signal?.removeEventListener('abort', onAbort);
          resolve();
        }, 1800);
        const onAbort = () => {
          window.clearTimeout(timer);
          reject(new DOMException('Aborted', 'AbortError'));
        };
        if (signal) {
          if (signal.aborted) {
            window.clearTimeout(timer);
            reject(new DOMException('Aborted', 'AbortError'));
            return;
          }
          signal.addEventListener('abort', onAbort, { once: true });
        }
      });

      try {
        const state = await request<{
          success: boolean;
          status: 'running' | 'done' | 'error';
          result?: {
            success: boolean;
            results: CardResult[];
            provider: string;
            message: string;
            task: TaskLogEntry;
          };
          error?: string;
        }>(`/nodes/runs/${encodeURIComponent(runId)}`, { signal });
        consecutivePollErrors = 0;
        if (state.status === 'done' && state.result) {
          return state.result;
        }
        if (state.status === 'error') {
          throw new Error(state.error || '节点运行失败');
        }
      } catch (err: any) {
        if (err?.name === 'AbortError') throw err;
        // Re-throw real backend errors (task failed or missing); tolerate brief transient network blips
        const msg = String(err?.message || '');
        const isTransient = msg.includes('无法连接本地后端服务') || msg.includes('Failed to fetch');
        if (!isTransient || ++consecutivePollErrors >= 5) {
          throw err;
        }
      }
    }
  },

  cancelNode(nodeId: string) {
    return request<{ success: boolean; cancelled: boolean; message: string }>('/nodes/cancel', {
      method: 'POST',
      body: JSON.stringify({ node_id: nodeId }),
    });
  },

  listTasks(limit = 50) {
    return request<{ success: boolean; tasks: TaskLogEntry[] }>(`/tasks?limit=${limit}`);
  },

  listOutputs() {
    return request<{
      success: boolean;
      outputs: Array<{
        name: string;
        rel_path: string;
        kind: 'video' | 'image';
        url: string;
        size: number;
        mtime: number;
        created_at: string;
        meta?: {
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
          created_at?: string;
        } | null;
      }>;
    }>('/outputs');
  },

  deleteOutput(relPath: string) {
    return request<{ success: boolean }>(`/outputs/${relPath.split('/').map(encodeURIComponent).join('/')}`, {
      method: 'DELETE',
    });
  },
};
