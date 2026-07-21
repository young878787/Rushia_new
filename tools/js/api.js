/**
 * Memory Reviewer — API Module
 * fetch wrapper for reading index files, bilingual files, and saving changes.
 */

const MemoryAPI = {
  /** @type {Map<string, {data: object, segmentMap: Map<number, object>}>} */
  _bilingualCache: new Map(),

  /**
   * Fetch a JSON file from data/memory/index/.
   * @param {string} filename - e.g. "source_index.json"
   */
  async fetchIndex(filename) {
    const url = `/api/index/${encodeURIComponent(filename)}`;
    const res = await fetch(url);
    if (!res.ok) throw new Error(`Failed to fetch ${filename}: ${res.status}`);
    return res.json();
  },

  /**
   * Fetch a bilingual JSON file by its relative path (as stored in source_index).
   * Returns { data, segmentMap } where segmentMap is Map<segment_index, segment>.
   * Results are cached.
   * @param {string} bilingualPath - e.g. "data/translated/雜談/filename.bilingual.json"
   */
  async fetchBilingual(bilingualPath) {
    if (this._bilingualCache.has(bilingualPath)) {
      return this._bilingualCache.get(bilingualPath);
    }

    // Strip "data/translated/" prefix for the API endpoint
    const rel = bilingualPath.replace(/^data\/translated\//, '');
    const parts = rel.split('/');
    const encoded = parts.map(p => encodeURIComponent(p)).join('/');
    const res = await fetch(`/api/bilingual/${encoded}`);
    if (!res.ok) throw new Error(`Failed to fetch bilingual: ${res.status}`);
    const data = await res.json();

    // Build segment_index → segment lookup (handles non-contiguous indices)
    const segmentMap = new Map();
    if (data.segments) {
      for (const seg of data.segments) {
        segmentMap.set(seg.segment_index, seg);
      }
    }

    const result = { data, segmentMap };
    this._bilingualCache.set(bilingualPath, result);
    return result;
  },

  /**
   * Save modified index files to the server.
   * @param {Object<string, object>} files - { "source_index.json": {...}, ... }
   */
  async save(files) {
    const res = await fetch('/api/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ files }),
    });
    if (!res.ok) throw new Error(`Save failed: ${res.status}`);
    return res.json();
  },
};
