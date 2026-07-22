/**
 * Memory Reviewer — Vue App Entry
 * Creates the Vue 3 app, registers components, and mounts.
 *
 * dataSource: 'raw' | 'reviewed'
 *   raw      → 載入 source_index.json + memory_index.json（原始資料）
 *   reviewed → 載入 reviewed_index.json（review 後產出，可再編輯）
 */

/* eslint-disable no-undef */

const LEVEL_ORDER = { L3: 0, L2: 1, L1: 2, L0: 3 };

const app = Vue.createApp({
  data() {
    return {
      // Raw data
      sourceIndex: null,
      memoryIndex: null,
      manifest: null,
      reviewedIndex: null,

      // Data source toggle
      dataSource: 'raw',           // 'raw' | 'reviewed'
      reviewedExists: false,       // reviewed_index.json 是否存在

      // UI state
      currentView: 'dashboard',    // 'dashboard' | 'file-list'
      selectedFilePath: null,
      selectedMemory: null,
      selectedBilingualSegment: null,
      loadingBilingual: false,
      showSaveDialog: false,
      saving: false,
      loading: true,
      error: null,

      // Change tracking: { [source_id]: { originalLevel, newLevel, reason, timestamp } }
      pendingChanges: {},

      // Toast
      toast: null,
      toastTimer: null,

      // Hot-reload heartbeat
      _serverId: null,
      _heartbeatTimer: null,
    };
  },

  computed: {
    sourceItems() {
      if (this.dataSource === 'reviewed' && this.reviewedIndex) {
        return this.reviewedIndex.items || [];
      }
      return this.sourceIndex?.items || [];
    },

    pendingChangeCount() {
      return Object.keys(this.pendingChanges).length;
    },

    fileGroups() {
      const groups = {};
      this.sourceItems.forEach(item => {
        const path = item.memory_artifact_path;
        if (!groups[path]) {
          groups[path] = {
            path,
            shortName: this.getShortName(path),
            items: [],
            levelCounts: { L0: 0, L1: 0, L2: 0, L3: 0 },
          };
        }
        const level = this.getEffectiveLevel(item);
        groups[path].items.push(item);
        groups[path].levelCounts[level] = (groups[path].levelCounts[level] || 0) + 1;
      });
      // Sort by item count descending
      return Object.values(groups).sort((a, b) => b.items.length - a.items.length);
    },

    currentFileItems() {
      if (!this.selectedFilePath) return [];
      return this.sourceItems.filter(
        item => item.memory_artifact_path === this.selectedFilePath
      );
    },

    currentFileName() {
      return this.selectedFilePath ? this.getShortName(this.selectedFilePath) : '';
    },
  },

  methods: {
    // ── Data Loading ───────────────────────────────────────

    async loadData() {
      // 永遠載入 raw 資料
      const [sourceIndex, memoryIndex, manifest] = await Promise.all([
        MemoryAPI.fetchIndex('source_index.json'),
        MemoryAPI.fetchIndex('memory_index.json'),
        MemoryAPI.fetchIndex('index_manifest.json'),
      ]);
      this.sourceIndex = sourceIndex;
      this.memoryIndex = memoryIndex;
      this.manifest = manifest;

      // 嘗試載入 reviewed 資料（不存在時靜默忽略）
      try {
        const reviewedIndex = await MemoryAPI.fetchIndex('reviewed_index.json');
        this.reviewedIndex = reviewedIndex;
        this.reviewedExists = true;
      } catch {
        this.reviewedIndex = null;
        this.reviewedExists = false;
      }
    },

    switchDataSource(source) {
      if (source === this.dataSource) return;
      if (source === 'reviewed' && !this.reviewedExists) {
        this.showToast('error', 'reviewed_index.json 尚未產出，請先在 raw 模式下儲存變更');
        return;
      }

      // 有未儲存的變更時警告
      if (this.pendingChangeCount > 0) {
        if (!confirm(`有 ${this.pendingChangeCount} 筆未儲存變更，切換將會捨棄。確定？`)) {
          return;
        }
      }

      this.dataSource = source;
      this.pendingChanges = {};
      this.selectedMemory = null;
      this.selectedBilingualSegment = null;
      this.currentView = 'dashboard';
      this.selectedFilePath = null;
    },

    // ── Navigation ─────────────────────────────────────────

    selectFile(path) {
      this.selectedFilePath = path;
      this.selectedMemory = null;
      this.selectedBilingualSegment = null;
      this.currentView = 'file-list';
    },

    goBack() {
      if (this.currentView === 'file-list') {
        this.currentView = 'dashboard';
        this.selectedFilePath = null;
        this.selectedMemory = null;
        this.selectedBilingualSegment = null;
      }
    },

    async selectMemory(item) {
      this.selectedMemory = item;
      this.selectedBilingualSegment = null;

      // Load bilingual text for evidence
      const bilingualPath = item.source_paths?.bilingual;
      const evidenceRef = item.evidence_refs?.[0];
      if (!bilingualPath || !evidenceRef) return;

      this.loadingBilingual = true;
      try {
        const { segmentMap } = await MemoryAPI.fetchBilingual(bilingualPath);
        this.selectedBilingualSegment = segmentMap.get(evidenceRef.segment_index) || null;
      } catch (e) {
        console.error('Failed to load bilingual:', e);
        this.selectedBilingualSegment = null;
      } finally {
        this.loadingBilingual = false;
      }
    },

    // ── Upgrade/Downgrade ──────────────────────────────────

    upgradeMemory(sourceId, newLevel, reason) {
      const item = this.sourceItems.find(i => i.source_id === sourceId);
      if (!item) return;

      // Revert: remove pending change
      if (reason === '__revert__') {
        const copy = { ...this.pendingChanges };
        delete copy[sourceId];
        this.pendingChanges = copy;
        return;
      }

      // No actual change
      if (newLevel === item.memory_level && !this.pendingChanges[sourceId]) {
        return;
      }

      // If reverting to original level, remove the pending change
      if (newLevel === item.memory_level) {
        const copy = { ...this.pendingChanges };
        delete copy[sourceId];
        this.pendingChanges = copy;
        return;
      }

      this.pendingChanges = {
        ...this.pendingChanges,
        [sourceId]: {
          originalLevel: item.memory_level,
          newLevel,
          reason: reason || 'manually_upgraded',
          timestamp: new Date().toISOString(),
        },
      };
    },

    // ── Save ───────────────────────────────────────────────

    async saveChanges() {
      this.saving = true;
      try {
        const reviewedIndex = this.buildReviewedIndex();
        const reviewLog = this.buildReviewLog();

        await MemoryAPI.save({
          'reviewed_index.json': reviewedIndex,
          'review_log.json': reviewLog,
        });

        // 更新本地資料
        this.reviewedIndex = reviewedIndex;
        this.reviewedExists = true;
        this.pendingChanges = {};
        this.showSaveDialog = false;
        this.showToast('success', `已儲存 ${reviewLog.changes.length} 筆變更至 reviewed_index.json`);
      } catch (e) {
        console.error('Save failed:', e);
        this.showToast('error', `儲存失敗: ${e.message}`);
      } finally {
        this.saving = false;
      }
    },

    /**
     * 建立 reviewed_index.json — 沿用 source_index.json 的 schema，套用 pending changes。
     * items 排序：L3 → L2 → L1 → L0
     */
    buildReviewedIndex() {
      // 基礎資料來源：如果已在 reviewed 模式，以 reviewedIndex 為底；否則用 sourceIndex
      const baseItems = this.dataSource === 'reviewed' && this.reviewedIndex
        ? JSON.parse(JSON.stringify(this.reviewedIndex.items))
        : JSON.parse(JSON.stringify(this.sourceIndex.items));

      // 套用 pending changes
      for (const item of baseItems) {
        const change = this.pendingChanges[item.source_id];
        if (!change) continue;

        const oldLevel = item.memory_level;
        item.memory_level = change.newLevel;
        item.classification_status = 'manually_reviewed';
        item.classification_reason = change.reason === 'manually_upgraded'
          ? `manually_upgraded (${oldLevel}→${change.newLevel})`
          : change.reason;

        // Upgrade from L0
        if (oldLevel === 'L0' && change.newLevel !== 'L0') {
          delete item.exclusion_reason;
          if (!item.output_memory_id) {
            item.output_memory_id = item.source_memory_id;
          }
        }

        // Downgrade to L0
        if (oldLevel !== 'L0' && change.newLevel === 'L0') {
          item.output_memory_id = null;
          item.exclusion_reason = 'manually_downgraded';
        }

        // Upgrade history
        if (!item.upgrade_history) item.upgrade_history = [];
        item.upgrade_history.push({
          from: oldLevel,
          to: change.newLevel,
          reason: change.reason,
          timestamp: change.timestamp,
        });
      }

      // 排序：L3 → L2 → L1 → L0，同 level 保持原順序
      baseItems.sort((a, b) => {
        const valA = LEVEL_ORDER[a.memory_level] !== undefined ? LEVEL_ORDER[a.memory_level] : 9;
        const valB = LEVEL_ORDER[b.memory_level] !== undefined ? LEVEL_ORDER[b.memory_level] : 9;
        return valA - valB;
      });

      // 沿用 source_index.json 的 schema
      return {
        schema_version: this.sourceIndex.schema_version || 2,
        artifact_type: this.sourceIndex.artifact_type || 'memory_source_index',
        generated_at: new Date().toISOString(),
        item_count: baseItems.length,
        items: baseItems,
      };
    },

    buildReviewLog() {
      const itemMap = {};
      this.sourceItems.forEach(item => { itemMap[item.source_id] = item; });

      return {
        schema_version: 1,
        artifact_type: 'memory_review_log',
        generated_at: new Date().toISOString(),
        change_count: Object.keys(this.pendingChanges).length,
        changes: Object.entries(this.pendingChanges).map(([sourceId, change]) => ({
          source_id: sourceId,
          summary: itemMap[sourceId]?.summary_zh_tw || '',
          from_level: change.originalLevel,
          to_level: change.newLevel,
          reason: change.reason,
          timestamp: change.timestamp,
        })),
      };
    },

    // ── Utilities ──────────────────────────────────────────

    getShortName(path) {
      if (!path) return '';
      const parts = path.split('/');
      let name = parts[parts.length - 1];
      name = name.replace('.memory.json', '');
      name = name.replace(/ \(2\)_\(Vocals\)/g, '');
      return name;
    },

    getEffectiveLevel(item) {
      const change = this.pendingChanges[item.source_id];
      return change ? change.newLevel : item.memory_level;
    },

    showToast(type, message) {
      if (this.toastTimer) clearTimeout(this.toastTimer);
      this.toast = { type, message };
      this.toastTimer = setTimeout(() => { this.toast = null; }, 3500);
    },

    // ── Hot-reload heartbeat ───────────────────────────────

    startHeartbeat() {
      this._heartbeatTimer = setInterval(async () => {
        const id = await MemoryAPI.heartbeat();
        if (id === null) return; // server 不可達，忽略
        if (this._serverId === null) {
          // 第一次連線，記錄 ID
          this._serverId = id;
        } else if (id !== this._serverId) {
          // server 已重啟，自動刷新
          console.log('🔄 Server 已重啟，自動重新載入頁面...');
          location.reload();
        }
      }, 2000);
    },
  },

  async mounted() {
    try {
      await this.loadData();
    } catch (e) {
      this.error = e.message;
      console.error('Failed to load data:', e);
    } finally {
      this.loading = false;
    }

    // 啟動 heartbeat 偵測
    this.startHeartbeat();
  },

  beforeUnmount() {
    if (this._heartbeatTimer) {
      clearInterval(this._heartbeatTimer);
    }
  },
});

// Register all components
registerComponents(app);

// Mount
app.mount('#app');
