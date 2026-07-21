/**
 * Memory Reviewer — Vue App Entry
 * Creates the Vue 3 app, registers components, and mounts.
 */

/* eslint-disable no-undef */

const app = Vue.createApp({
  data() {
    return {
      // Raw data
      sourceIndex: null,
      memoryIndex: null,
      manifest: null,

      // UI state
      currentView: 'dashboard',   // 'dashboard' | 'file-list'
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
    };
  },

  computed: {
    sourceItems() {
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
      const [sourceIndex, memoryIndex, manifest] = await Promise.all([
        MemoryAPI.fetchIndex('source_index.json'),
        MemoryAPI.fetchIndex('memory_index.json'),
        MemoryAPI.fetchIndex('index_manifest.json'),
      ]);
      this.sourceIndex = sourceIndex;
      this.memoryIndex = memoryIndex;
      this.manifest = manifest;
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
        const updatedSourceIndex = this.buildUpdatedSourceIndex();
        const updatedMemoryIndex = this.buildUpdatedMemoryIndex(updatedSourceIndex);
        const reviewLog = this.buildReviewLog();

        await MemoryAPI.save({
          'source_index.json': updatedSourceIndex,
          'memory_index.json': updatedMemoryIndex,
          'review_log.json': reviewLog,
        });

        // Update local data
        this.sourceIndex = updatedSourceIndex;
        this.memoryIndex = updatedMemoryIndex;
        this.pendingChanges = {};
        this.showSaveDialog = false;
        this.showToast('success', `已儲存 ${reviewLog.changes.length} 筆變更`);
      } catch (e) {
        console.error('Save failed:', e);
        this.showToast('error', `儲存失敗: ${e.message}`);
      } finally {
        this.saving = false;
      }
    },

    buildUpdatedSourceIndex() {
      const updated = JSON.parse(JSON.stringify(this.sourceIndex));
      updated.generated_at = new Date().toISOString();

      for (const item of updated.items) {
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

      return updated;
    },

    buildUpdatedMemoryIndex(updatedSourceIndex) {
      const updated = JSON.parse(JSON.stringify(this.memoryIndex));
      updated.generated_at = new Date().toISOString();
      updated.source_artifact = 'source_index.json';

      // Rebuild items: include all L1+ from source_index
      const l1PlusItems = updatedSourceIndex.items.filter(
        item => item.memory_level !== 'L0'
      );

      // Build existing memory_index lookup by source_id
      const existingBySourceId = {};
      updated.items.forEach(mi => { existingBySourceId[mi.source_id] = mi; });

      const newItems = l1PlusItems.map(si => {
        const existing = existingBySourceId[si.source_id];
        if (existing) {
          // Update level if changed
          return { ...existing, memory_level: si.memory_level };
        }
        // New entry (was L0, now upgraded)
        return {
          memory_id: si.output_memory_id || si.source_memory_id,
          summary_zh_tw: si.summary_zh_tw,
          content_type: si.content_type,
          memory_level: si.memory_level,
          subject_id: si.subject_id,
          temporal_scope: si.temporal_scope,
          source_id: si.source_id,
          context_scope: si.context_scope,
          valid_from: si.valid_from,
          valid_to: si.valid_to,
          inference_type: si.inference_type,
        };
      });

      updated.items = newItems;
      updated.item_count = newItems.length;

      // Recalculate level counts
      const levelCounts = {};
      newItems.forEach(item => {
        levelCounts[item.memory_level] = (levelCounts[item.memory_level] || 0) + 1;
      });
      updated.level_counts = levelCounts;

      // Recalculate content type counts
      const typeCounts = {};
      newItems.forEach(item => {
        const t = item.content_type || 'unknown';
        typeCounts[t] = (typeCounts[t] || 0) + 1;
      });
      updated.content_type_counts = typeCounts;

      return updated;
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
  },
});

// Register all components
registerComponents(app);

// Mount
app.mount('#app');
