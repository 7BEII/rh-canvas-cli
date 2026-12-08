import { defineStore } from 'pinia';
import { ref, computed } from 'vue';
import { apiClient, type UploadProgressInfo } from '@/api/client';
import type { AppConfig, CanvasSnapshot, ProjectRecord, ProjectStage, ProjectSummary, RhtvBinding } from '@/types/canvas';

export type HomeFilter = 'all' | 'online' | 'test';
export type HomeSort = 'rhtv_order' | 'updated' | 'name';

export const useProjectsStore = defineStore('projects', () => {
  const projects = ref<ProjectSummary[]>([]);
  const stageDirs = ref<{ online: string; test: string } | null>(null);
  const loading = ref(false);
  const error = ref<string | null>(null);
  const backendOnline = ref(false);
  const backendInfo = ref<{ output_dir: string; has_runninghub_key: boolean; has_llm_key: boolean } | null>(null);

  const search = ref('');
  const filter = ref<HomeFilter>('all');
  const sortBy = ref<HomeSort>('rhtv_order');
  const activeProjectId = ref<string | null>(null);
  const activeProjectName = ref('未命名画布');
  const activeProjectStage = ref<ProjectStage>('test');
  const activeProjectCover = ref('');
  const activeProjectPreviewVideo = ref('');
  const activeRhtvBinding = ref<RhtvBinding | null>(null);
  const activeAppConfig = ref<AppConfig | null>(null);
  const syncingRhtv = ref(false);
  const syncProgress = ref<{
    active: boolean;
    phase: 'listing' | 'pulling';
    currentName: string;
    done: number;
    total: number;
    percent: number;
    createdCount: number;
    updatedCount: number;
    skippedCount: number;
    errorCount: number;
  }>({
    active: false,
    phase: 'listing',
    currentName: '',
    done: 0,
    total: 0,
    percent: 0,
    createdCount: 0,
    updatedCount: 0,
    skippedCount: 0,
    errorCount: 0,
  });
  const saving = ref(false);
  const lastSavedAt = ref<string | null>(null);

  function sortAndFilter(items: ProjectSummary[]) {
    const q = search.value.trim().toLowerCase();
    let list = items.filter((p) => !q || p.name.toLowerCase().includes(q));
    if (sortBy.value === 'name') {
      list = [...list].sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
    } else if (sortBy.value === 'rhtv_order') {
      list = [...list].sort((a, b) => {
        const ao = a.rhtv_binding?.remote_order;
        const bo = b.rhtv_binding?.remote_order;
        const aHasOrder = typeof ao === 'number';
        const bHasOrder = typeof bo === 'number';
        if (aHasOrder && bHasOrder) return ao - bo;
        if (aHasOrder) return -1;
        if (bHasOrder) return 1;
        const ar = Number(a.rhtv_binding?.remote_updated_at || 0);
        const br = Number(b.rhtv_binding?.remote_updated_at || 0);
        if (ar !== br) return br - ar;
        return (b.updated_at || '').localeCompare(a.updated_at || '');
      });
    } else {
      list = [...list].sort((a, b) => (b.updated_at || '').localeCompare(a.updated_at || ''));
    }
    return list;
  }

  const onlineProjects = computed(() =>
    sortAndFilter(projects.value.filter((p) => p.stage === 'online')),
  );

  const testProjects = computed(() =>
    sortAndFilter(projects.value.filter((p) => p.stage !== 'online')),
  );

  const onlineCount = computed(() => projects.value.filter((p) => p.stage === 'online').length);
  const testCount = computed(() => projects.value.filter((p) => p.stage !== 'online').length);

  async function checkHealth() {
    try {
      const res = await apiClient.health();
      backendOnline.value = true;
      backendInfo.value = {
        output_dir: res.output_dir,
        has_runninghub_key: res.has_runninghub_key,
        has_llm_key: res.has_llm_key,
      };
    } catch {
      backendOnline.value = false;
      backendInfo.value = null;
    }
  }

  async function refreshList() {
    loading.value = true;
    error.value = null;
    try {
      await checkHealth();
      const res = await apiClient.listProjects();
      projects.value = res.projects.map((p) => ({
        ...p,
        stage: p.stage === 'online' ? 'online' : 'test',
      }));
      if (res.dirs) {
        stageDirs.value = res.dirs;
      }
    } catch (err: any) {
      error.value = err?.message || '加载画布列表失败';
    } finally {
      loading.value = false;
    }
  }

  async function openProject(id: string): Promise<ProjectRecord> {
    const res = await apiClient.getProject(id);
    activeProjectId.value = res.project.id;
    activeProjectName.value = res.project.name;
    activeProjectStage.value = res.project.stage === 'online' ? 'online' : 'test';
    activeProjectCover.value = res.project.cover || '';
    activeProjectPreviewVideo.value = res.project.preview_video || '';
    activeRhtvBinding.value = res.project.rhtv_binding || null;
    activeAppConfig.value = res.project.app_config || null;
    lastSavedAt.value = res.project.updated_at;
    return res.project;
  }

  async function syncPullAll(stage: ProjectStage = 'test') {
    syncingRhtv.value = true;
    syncProgress.value = {
      active: true,
      phase: 'listing',
      currentName: '',
      done: 0,
      total: 0,
      percent: 0,
      createdCount: 0,
      updatedCount: 0,
      skippedCount: 0,
      errorCount: 0,
    };
    try {
      const listRes = await apiClient.listRhtvRemoteCanvases('personal');
      const items = listRes.canvases || [];
      syncProgress.value.phase = 'pulling';
      syncProgress.value.total = items.length;

      const created: Array<{ project_id: string; canvas_id: string; name: string }> = [];
      const updated: Array<{ project_id: string; canvas_id: string; name: string }> = [];
      const skipped: Array<{ canvas_id: string; name: string; reason: string }> = [];
      const errors: Array<{ canvas_id: string; name: string; error: string }> = [];

      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        syncProgress.value.currentName = item.name || item.canvas_id;

        // Incremental fast-skip: already bound in same stage with unchanged remote updated_time & node count
        const remoteUpdated = String(item.updated_time || '').trim();
        const boundUpdated = String(item.bound_remote_updated_at || '').trim();
        const sameStage = !item.bound_stage || item.bound_stage === stage;
        const nodesUnchanged = !item.node_count || item.bound_node_count === item.node_count;
        if (item.bound_project_id && sameStage && remoteUpdated && boundUpdated && remoteUpdated === boundUpdated && nodesUnchanged) {
          skipped.push({ canvas_id: item.canvas_id, name: item.name || item.canvas_id, reason: '远端未更新，已跳过' });
          syncProgress.value.skippedCount = skipped.length;
          syncProgress.value.done = i + 1;
          syncProgress.value.percent = items.length > 0 ? Math.round(((i + 1) / items.length) * 100) : 100;
          continue;
        }

        try {
          const r = await apiClient.syncRhtvPullItem({
            canvas_id: item.canvas_id,
            name: item.name,
            node_count: item.node_count,
            thumbnail: item.thumbnail,
            updated_time: item.updated_time,
            remote_order: item.remote_order,
            stage,
            skip_untitled: true,
            skip_unchanged: true,
            max_nodes: 120,
          });
          if (r.action === 'created') {
            created.push({ project_id: r.project_id || '', canvas_id: item.canvas_id, name: r.name });
            syncProgress.value.createdCount = created.length;
          } else if (r.action === 'updated') {
            updated.push({ project_id: r.project_id || '', canvas_id: item.canvas_id, name: r.name });
            syncProgress.value.updatedCount = updated.length;
          } else {
            skipped.push({ canvas_id: item.canvas_id, name: r.name, reason: r.reason || '' });
            syncProgress.value.skippedCount = skipped.length;
          }
          // Refresh list incrementally so user sees cards appear live
          if (r.action === 'created' || r.action === 'updated') {
            await refreshList();
          }
        } catch (err: any) {
          errors.push({ canvas_id: item.canvas_id, name: item.name, error: err?.message || '同步失败' });
          syncProgress.value.errorCount = errors.length;
        }
        syncProgress.value.done = i + 1;
        syncProgress.value.percent = items.length > 0 ? Math.round(((i + 1) / items.length) * 100) : 100;
      }

      await refreshList();
      return {
        success: true,
        remote_total: items.length,
        created_count: created.length,
        updated_count: updated.length,
        skipped_count: skipped.length,
        error_count: errors.length,
        created,
        updated,
        skipped,
        errors,
      };
    } finally {
      syncingRhtv.value = false;
      syncProgress.value.active = false;
    }
  }

  async function bindProjectRhtv(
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
  ): Promise<ProjectRecord> {
    syncingRhtv.value = true;
    try {
      const res = await apiClient.bindProjectRhtv(projectId, payload);
      if (activeProjectId.value === projectId) {
        activeProjectName.value = res.project.name;
        activeProjectStage.value = res.project.stage === 'online' ? 'online' : 'test';
        activeRhtvBinding.value = res.project.rhtv_binding || null;
        if (res.project.app_config) {
          activeAppConfig.value = res.project.app_config;
        }
        lastSavedAt.value = res.project.updated_at;
      }
      await refreshList();
      return res.project;
    } finally {
      syncingRhtv.value = false;
    }
  }

  async function syncPullActive(): Promise<ProjectRecord | null> {
    if (!activeProjectId.value) return null;
    syncingRhtv.value = true;
    try {
      const res = await apiClient.syncRhtvPullOne(activeProjectId.value);
      activeProjectName.value = res.project.name;
      activeProjectCover.value = res.project.cover || '';
      activeProjectPreviewVideo.value = res.project.preview_video || '';
      activeRhtvBinding.value = res.project.rhtv_binding || null;
      activeAppConfig.value = res.project.app_config || null;
      lastSavedAt.value = res.project.updated_at;
      await refreshList();
      return res.project;
    } finally {
      syncingRhtv.value = false;
    }
  }

  async function syncPushActive() {
    if (!activeProjectId.value) return null;
    syncingRhtv.value = true;
    try {
      const res = await apiClient.syncRhtvPushOne(activeProjectId.value);
      activeRhtvBinding.value = res.project.rhtv_binding || null;
      lastSavedAt.value = res.project.updated_at;
      await refreshList();
      return res;
    } finally {
      syncingRhtv.value = false;
    }
  }

  async function createBlankProject(name = '未命名画布', stage: ProjectStage = 'test'): Promise<ProjectRecord> {
    const res = await apiClient.createProject({ name, stage });
    activeProjectId.value = res.project.id;
    activeProjectName.value = res.project.name;
    activeProjectStage.value = res.project.stage === 'online' ? 'online' : 'test';
    lastSavedAt.value = res.project.updated_at;
    await refreshList();
    return res.project;
  }

  async function importProjectJson(
    name: string,
    snapshot: CanvasSnapshot,
    stage: ProjectStage = 'test',
  ): Promise<ProjectRecord> {
    const res = await apiClient.createProject({ name, snapshot, stage });
    activeProjectId.value = res.project.id;
    activeProjectName.value = res.project.name;
    activeProjectStage.value = res.project.stage === 'online' ? 'online' : 'test';
    lastSavedAt.value = res.project.updated_at;
    await refreshList();
    return res.project;
  }

  async function importProjectZip(file: File, onProgress?: (info: UploadProgressInfo) => void) {
    const res = await apiClient.importProjectZip(file, onProgress);
    await refreshList();
    return res;
  }

  async function importWorkspaceZip(file: File, onProgress?: (info: UploadProgressInfo) => void) {
    const res = await apiClient.importWorkspaceZip(file, onProgress);
    await refreshList();
    return res;
  }

  async function saveActive(
    snapshot: CanvasSnapshot,
    name?: string,
    appConfig?: AppConfig,
    media?: { cover?: string; preview_video?: string },
  ) {
    if (!activeProjectId.value) return;
    saving.value = true;
    try {
      const res = await apiClient.updateProject(activeProjectId.value, {
        name: name ?? activeProjectName.value,
        snapshot,
        ...(appConfig ? { app_config: appConfig } : {}),
        ...(media && media.cover !== undefined ? { cover: media.cover } : {}),
        ...(media && media.preview_video !== undefined ? { preview_video: media.preview_video } : {}),
      });
      activeProjectName.value = res.project.name;
      activeProjectStage.value = res.project.stage === 'online' ? 'online' : 'test';
      activeProjectCover.value = res.project.cover || '';
      activeProjectPreviewVideo.value = res.project.preview_video || '';
      activeRhtvBinding.value = res.project.rhtv_binding || null;
      if (res.project.app_config) {
        activeAppConfig.value = res.project.app_config;
      }
      lastSavedAt.value = res.project.updated_at;
      const idx = projects.value.findIndex((p) => p.id === res.project.id);
      const summary: ProjectSummary = {
        schema_version: res.project.schema_version,
        id: res.project.id,
        name: res.project.name,
        stage: res.project.stage === 'online' ? 'online' : 'test',
        created_at: res.project.created_at,
        updated_at: res.project.updated_at,
        node_count: res.project.node_count,
        cover: res.project.cover || '',
        has_custom_cover: Boolean(res.project.cover),
        ...(res.project.cover ? { thumbnail: res.project.cover } : {}),
        preview_video: res.project.preview_video || '',
        rhtv_binding: res.project.rhtv_binding,
        app_config: res.project.app_config,
      };
      if (idx >= 0) projects.value[idx] = { ...projects.value[idx], ...summary };
      else projects.value.unshift(summary);
    } finally {
      saving.value = false;
    }
  }

  async function renameProject(id: string, name: string) {
    const res = await apiClient.updateProject(id, { name });
    if (activeProjectId.value === id) {
      activeProjectName.value = res.project.name;
    }
    await refreshList();
  }

  async function updateProjectCover(id: string, cover: string) {
    await apiClient.updateProject(id, { cover });
    if (activeProjectId.value === id) {
      activeProjectCover.value = cover;
    }
    await refreshList();
  }

  async function moveProjectStage(id: string, stage: ProjectStage) {
    const res = await apiClient.setProjectStage(id, stage);
    // Publishing from test -> online creates/updates an independent online copy (different id),
    // so only switch activeProjectStage when the active project itself moved.
    if (activeProjectId.value === id && res.project.id === id) {
      activeProjectStage.value = res.project.stage === 'online' ? 'online' : 'test';
    }
    await refreshList();
    return res.project;
  }

  async function publishProject(id: string) {
    return moveProjectStage(id, 'online');
  }

  async function unpublishProject(id: string) {
    return moveProjectStage(id, 'test');
  }

  async function duplicateProject(id: string) {
    await apiClient.duplicateProject(id);
    await refreshList();
  }

  async function deleteProject(id: string) {
    await apiClient.deleteProject(id);
    if (activeProjectId.value === id) {
      activeProjectId.value = null;
    }
    await refreshList();
  }

  function closeEditor() {
    activeProjectId.value = null;
    activeProjectCover.value = '';
    activeProjectPreviewVideo.value = '';
    activeRhtvBinding.value = null;
    activeAppConfig.value = null;
  }

  return {
    projects,
    stageDirs,
    loading,
    error,
    backendOnline,
    backendInfo,
    search,
    filter,
    sortBy,
    activeProjectId,
    activeProjectName,
    activeProjectStage,
    activeProjectCover,
    activeProjectPreviewVideo,
    activeRhtvBinding,
    activeAppConfig,
    syncingRhtv,
    syncProgress,
    saving,
    lastSavedAt,
    onlineProjects,
    testProjects,
    onlineCount,
    testCount,
    checkHealth,
    refreshList,
    openProject,
    syncPullAll,
    bindProjectRhtv,
    syncPullActive,
    syncPushActive,
    createBlankProject,
    importProjectJson,
    importProjectZip,
    importWorkspaceZip,
    saveActive,
    renameProject,
    updateProjectCover,
    moveProjectStage,
    publishProject,
    unpublishProject,
    duplicateProject,
    deleteProject,
    closeEditor,
  };
});
