/**
 * Memory Reviewer — Vue Components
 * All component option objects, registered via registerComponents(app).
 */

/* eslint-disable no-undef */

function registerComponents(app) {

  // ── Level Badge ──────────────────────────────────────────
  app.component('level-badge', {
    props: {
      level: { type: String, required: true },
      changed: { type: Boolean, default: false },
    },
    template: '#level-badge-template',
  });

  // ── Dashboard View ───────────────────────────────────────
  app.component('dashboard-view', {
    props: {
      sourceItems: { type: Array, required: true },
      fileGroups: { type: Array, required: true },
      pendingChanges: { type: Object, required: true },
    },
    emits: ['select-file'],
    computed: {
      levelStats() {
        const counts = { L0: 0, L1: 0, L2: 0, L3: 0 };
        this.sourceItems.forEach(item => {
          const change = this.pendingChanges[item.source_id];
          const level = change ? change.newLevel : item.memory_level;
          counts[level] = (counts[level] || 0) + 1;
        });
        return counts;
      },
      total() {
        return this.sourceItems.length;
      },
      typeStats() {
        const counts = {};
        this.sourceItems.forEach(item => {
          const t = item.content_type || 'unknown';
          counts[t] = (counts[t] || 0) + 1;
        });
        // Sort by count descending
        return Object.entries(counts)
          .sort((a, b) => b[1] - a[1])
          .reduce((obj, [k, v]) => { obj[k] = v; return obj; }, {});
      },
      levelLabels() {
        return {
          L0: '低價值/外部',
          L1: '單次事件',
          L2: '持久記憶',
          L3: '核心人設',
        };
      },
    },
    template: '#dashboard-template',
  });

  // ── File Memory List ─────────────────────────────────────
  app.component('file-memory-list', {
    props: {
      items: { type: Array, required: true },
      fileName: { type: String, required: true },
      pendingChanges: { type: Object, required: true },
    },
    emits: ['select-memory', 'upgrade'],
    data() {
      return {
        levelFilter: 'all',
        typeFilter: 'all',
        searchQuery: '',
      };
    },
    computed: {
      filteredItems() {
        let result = this.items;

        if (this.levelFilter !== 'all') {
          result = result.filter(item => {
            const change = this.pendingChanges[item.source_id];
            const level = change ? change.newLevel : item.memory_level;
            return level === this.levelFilter;
          });
        }

        if (this.typeFilter !== 'all') {
          result = result.filter(item => item.content_type === this.typeFilter);
        }

        if (this.searchQuery.trim()) {
          const q = this.searchQuery.trim().toLowerCase();
          result = result.filter(item =>
            (item.summary_zh_tw || '').toLowerCase().includes(q) ||
            (item.context_scope || '').toLowerCase().includes(q) ||
            (item.classification_reason || '').toLowerCase().includes(q)
          );
        }

        // Sort: L3 first, then L2, L1, L0 (與大小寫無關且更安全)
        const levelOrder = { 'L3': 0, 'L2': 1, 'L1': 2, 'L0': 3 };
        result = [...result].sort((a, b) => {
          const getLevel = (item) => {
            const change = this.pendingChanges?.[item.source_id];
            const rawLvl = change ? change.newLevel : item.memory_level;
            return String(rawLvl || 'L0').toUpperCase().trim();
          };
          const la = getLevel(a);
          const lb = getLevel(b);
          const valA = levelOrder[la] !== undefined ? levelOrder[la] : 9;
          const valB = levelOrder[lb] !== undefined ? levelOrder[lb] : 9;
          return valA - valB;
        });

        return result;
      },
      contentTypes() {
        const types = new Set();
        this.items.forEach(item => types.add(item.content_type));
        return [...types].sort();
      },
    },
    methods: {
      getEffectiveLevel(item) {
        const change = this.pendingChanges[item.source_id];
        return change ? change.newLevel : item.memory_level;
      },
      hasChange(item) {
        return !!this.pendingChanges[item.source_id];
      },
      shortId(id) {
        return id ? id.substring(0, 16) : '';
      },
    },
    template: '#file-memory-list-template',
  });

  // ── Memory Detail ────────────────────────────────────────
  app.component('memory-detail', {
    props: {
      item: { type: Object, required: true },
      bilingualSegment: { type: Object, default: null },
      loading: { type: Boolean, default: false },
      pendingChange: { type: Object, default: null },
    },
    emits: ['close', 'upgrade'],
    data() {
      return {
        targetLevel: '',
        customReason: '',
      };
    },
    computed: {
      effectiveLevel() {
        return this.pendingChange ? this.pendingChange.newLevel : this.item.memory_level;
      },
      availableLevels() {
        return ['L0', 'L1', 'L2', 'L3'].filter(l => l !== this.effectiveLevel);
      },
      metaFields() {
        const fields = [];
        const add = (key, label) => {
          if (this.item[key] != null && this.item[key] !== '') {
            fields.push({ key, label, value: String(this.item[key]) });
          }
        };
        add('source_id', 'Source ID');
        add('source_memory_id', 'Memory ID');
        add('output_memory_id', 'Output Memory ID');
        add('content_type', '內容類型');
        add('classification_status', '分類狀態');
        add('classification_reason', '分類原因');
        add('inference_type', '推論類型');
        add('temporal_scope', '時間範圍');
        add('valid_from', '起始時間');
        add('valid_to', '結束時間');
        add('subject_id', '主體');
        add('exclusion_reason', '排除原因');
        return fields;
      },
      upgradeHistory() {
        return this.item.upgrade_history || [];
      },
    },
    watch: {
      item() {
        this.targetLevel = '';
        this.customReason = '';
      },
    },
    methods: {
      submitUpgrade() {
        if (!this.targetLevel) return;
        this.$emit('upgrade', this.item.source_id, this.targetLevel, this.customReason.trim());
        this.targetLevel = '';
        this.customReason = '';
      },
      revert() {
        this.$emit('upgrade', this.item.source_id, this.item.memory_level, '__revert__');
      },
    },
    template: '#memory-detail-template',
  });

  // ── Save Dialog ──────────────────────────────────────────
  app.component('save-dialog', {
    props: {
      changes: { type: Object, required: true },
      sourceItems: { type: Array, required: true },
      saving: { type: Boolean, default: false },
    },
    emits: ['confirm', 'cancel'],
    computed: {
      changeList() {
        const itemMap = {};
        this.sourceItems.forEach(item => { itemMap[item.source_id] = item; });

        return Object.entries(this.changes).map(([sourceId, change]) => {
          const item = itemMap[sourceId];
          return {
            sourceId,
            summary: item ? item.summary_zh_tw : sourceId,
            fromLevel: change.originalLevel,
            toLevel: change.newLevel,
            reason: change.reason,
          };
        });
      },
    },
    template: '#save-dialog-template',
  });
}
