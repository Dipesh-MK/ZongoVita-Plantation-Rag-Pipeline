/**
 * Review Queue module: human-in-the-loop chunk verification.
 * Displays extracted chunks (text, table, figure) for approval, rejection,
 * content editing, block type re-classification, and manual addition of missed chunks.
 */

import { api } from './api.js';

export class ReviewQueueController {
  constructor(app) {
    this.app = app;
    this.queueData = null;

    // DOM Elements
    this.contentEl = document.getElementById('review-queue-content');
    this.totalBadgeEl = document.getElementById('review-total-badge');
    this.statPendingEl = document.getElementById('stat-pending');
    this.statUnverifiedEl = document.getElementById('stat-unverified');
    this.statVerifiedEl = document.getElementById('stat-verified');
    this.statRejectedEl = document.getElementById('stat-rejected');
    this.sidebarCountEl = document.getElementById('review-queue-count');
  }

  async init() {
    await this.updateBadgeCounts();
  }

  async loadQueue() {
    try {
      this.queueData = await api.getReviewQueue();
      await this.updateStats();
      this.renderQueue();
    } catch (err) {
      console.error('Failed to load review queue:', err);
      if (this.contentEl) {
        this.contentEl.innerHTML = `
          <div class="p-space-xl text-center text-outline font-body-md">
            <span class="material-symbols-outlined text-[48px] text-outline/50 block mb-space-md">error_outline</span>
            Failed to load review queue. Please try again.
          </div>`;
      }
    }
  }

  async updateStats() {
    try {
      const stats = await api.getReviewStats();
      if (this.statPendingEl) this.statPendingEl.textContent = stats.pending || 0;
      if (this.statUnverifiedEl) this.statUnverifiedEl.textContent = stats.unverified || 0;
      if (this.statVerifiedEl) this.statVerifiedEl.textContent = stats.verified || 0;
      if (this.statRejectedEl) this.statRejectedEl.textContent = stats.rejected || 0;
      const pendingTotal = (stats.pending || 0) + (stats.unverified || 0);
      if (this.totalBadgeEl) {
        this.totalBadgeEl.innerHTML = `<span class="w-1.5 h-1.5 rounded-full ${pendingTotal > 0 ? 'bg-yellow-500' : 'bg-secondary'}"></span> ${pendingTotal} Pending`;
      }
    } catch (err) {
      console.error('Failed to update review stats:', err);
    }
  }

  async updateBadgeCounts() {
    try {
      const stats = await api.getReviewStats();
      const pendingTotal = (stats.pending || 0) + (stats.unverified || 0);
      if (this.sidebarCountEl) {
        this.sidebarCountEl.textContent = pendingTotal > 0 ? pendingTotal : '0';
      }
    } catch {
      // Silently fail for badge updates
    }
  }

  renderQueue() {
    if (!this.contentEl) return;
    const docs = this.queueData?.documents || [];

    if (docs.length === 0) {
      this.contentEl.innerHTML = `
        <div class="bg-surface-container-lowest rounded-xl shadow-sm border border-outline-variant/40 p-space-xl text-center">
          <span class="material-symbols-outlined text-[56px] text-outline/40 block mb-space-md">task_alt</span>
          <h3 class="font-headline-sm text-headline-sm text-on-surface mb-space-xs">All Clear</h3>
          <p class="font-body-md text-body-md text-outline max-w-md mx-auto">
            No chunks are waiting for review. Upload a document to begin the ingestion and review process.
          </p>
        </div>`;
      return;
    }

    this.contentEl.innerHTML = '';
    docs.forEach(doc => {
      const card = this._createDocumentCard(doc);
      this.contentEl.appendChild(card);
    });
  }

  _createDocumentCard(doc) {
    const el = document.createElement('div');
    el.className = 'bg-surface-container-lowest rounded-xl shadow-sm border border-outline-variant/40 overflow-hidden';
    el.dataset.docId = doc.doc_id;

    const chunkCount = doc.chunks.length;
    const textCount = doc.chunks.filter(c => c.block_type === 'text').length;
    const tableCount = doc.chunks.filter(c => c.block_type === 'table').length;
    const figureCount = doc.chunks.filter(c => c.block_type === 'figure').length;

    el.innerHTML = `
      <div class="p-space-md bg-surface-container-low flex flex-wrap items-center justify-between gap-space-md border-b border-outline-variant cursor-pointer review-doc-header" data-doc-id="${doc.doc_id}">
        <div class="flex items-center gap-space-sm min-w-0">
          <div class="w-9 h-9 rounded-lg bg-surface-container-high text-primary flex items-center justify-center shrink-0">
            <span class="material-symbols-outlined text-[20px]">description</span>
          </div>
          <div class="min-w-0">
            <span class="font-headline-sm text-headline-sm text-on-surface block truncate">${this._escapeHtml(doc.filename)}</span>
            <span class="font-code-sm text-code-sm text-outline">v${doc.version} • ${chunkCount} chunk${chunkCount === 1 ? '' : 's'} waiting for review</span>
          </div>
        </div>
        <div class="flex items-center gap-space-sm shrink-0">
          <button class="add-chunk-toggle-btn flex items-center gap-1 px-space-sm py-1.5 rounded-DEFAULT bg-surface-container text-on-surface hover:bg-surface-container-high transition-colors font-headline-sm text-headline-sm border border-outline-variant" type="button" title="Add chunk missed by layout detection">
            <span class="material-symbols-outlined text-[16px]">add_box</span>
            <span>+ Add Missing Chunk</span>
          </button>
          <button class="approve-all-btn flex items-center gap-1.5 px-space-md py-1.5 rounded-DEFAULT bg-primary-container hover:bg-primary text-on-primary transition-all font-headline-sm text-headline-sm shadow-sm active:translate-y-px" type="button" data-doc-id="${doc.doc_id}">
            <span class="material-symbols-outlined text-[16px]">done_all</span>
            <span>Approve All</span>
          </button>
          <span class="material-symbols-outlined text-[20px] text-outline review-chevron transition-transform">expand_more</span>
        </div>
      </div>

      <!-- Add Missing Chunk Inline Form -->
      <div class="add-chunk-form hidden p-space-md bg-surface-container-low/80 border-b border-outline-variant space-y-space-sm" data-doc-id="${doc.doc_id}">
        <div class="flex items-center justify-between">
          <span class="font-headline-sm text-headline-sm text-on-surface">Add Missing Chunk / Region</span>
          <span class="font-code-sm text-code-sm text-outline">Insert text, table, or diagram missed by layout segmentation</span>
        </div>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-space-sm">
          <div>
            <label class="block font-label-sm text-label-sm text-outline mb-1">Page Number</label>
            <input type="number" class="new-chunk-page w-full h-8 px-2 rounded-DEFAULT bg-surface-container text-on-surface font-code-sm text-code-sm border border-outline-variant focus:outline-none focus:border-primary" value="1" min="1" />
          </div>
          <div>
            <label class="block font-label-sm text-label-sm text-outline mb-1">Block Type</label>
            <select class="new-chunk-type w-full h-8 px-2 rounded-DEFAULT bg-surface-container text-on-surface font-code-sm text-code-sm border border-outline-variant cursor-pointer">
              <option value="text">Text</option>
              <option value="table">Table</option>
              <option value="figure">Figure / Diagram</option>
            </select>
          </div>
        </div>
        <div>
          <label class="block font-label-sm text-label-sm text-outline mb-1">Extracted Content / Caption</label>
          <textarea class="new-chunk-content w-full min-h-[90px] p-2 rounded-DEFAULT bg-surface-container text-on-surface font-body-sm text-body-sm border border-outline-variant focus:outline-none focus:border-primary" placeholder="Enter chunk text content, table data, or diagram caption..."></textarea>
        </div>
        <div class="flex items-center justify-end gap-space-sm pt-1">
          <button type="button" class="cancel-add-chunk-btn px-space-md py-1 rounded-DEFAULT bg-surface-container text-on-surface hover:bg-surface-container-high font-label-md text-label-md transition-colors">Cancel</button>
          <button type="button" class="save-new-chunk-btn px-space-md py-1 rounded-DEFAULT bg-primary text-on-primary hover:bg-primary-container font-label-md text-label-md transition-all shadow-sm">Save & Verify Chunk</button>
        </div>
      </div>

      <!-- Filter Sub-bar -->
      <div class="px-space-md py-2 bg-surface-container-low/40 border-b border-outline-variant/60 flex items-center justify-between gap-space-sm flex-wrap text-code-sm font-code-sm">
        <div class="flex items-center gap-space-xs flex-wrap">
          <span class="text-outline mr-1">Filter:</span>
          <button class="chunk-filter-btn px-2 py-0.5 rounded-DEFAULT bg-primary-container text-on-primary font-semibold" data-filter="all">All (${chunkCount})</button>
          <button class="chunk-filter-btn px-2 py-0.5 rounded-DEFAULT bg-surface-container text-on-surface hover:bg-surface-container-high transition-colors" data-filter="text">Text (${textCount})</button>
          <button class="chunk-filter-btn px-2 py-0.5 rounded-DEFAULT bg-surface-container text-on-surface hover:bg-surface-container-high transition-colors" data-filter="table">Tables (${tableCount})</button>
          <button class="chunk-filter-btn px-2 py-0.5 rounded-DEFAULT bg-surface-container text-on-surface hover:bg-surface-container-high transition-colors" data-filter="figure">Figures (${figureCount})</button>
        </div>
        <span class="text-outline text-[12px]">Click 'Approve' to trust or edit/re-classify each segment</span>
      </div>

      <!-- Chunks Container -->
      <div class="review-doc-chunks p-space-md space-y-space-md" data-doc-id="${doc.doc_id}">
        ${doc.chunks.map(chunk => this._renderChunkCard(chunk)).join('')}
      </div>
    `;

    // Toggle expand/collapse
    const header = el.querySelector('.review-doc-header');
    const chunksContainer = el.querySelector('.review-doc-chunks');
    const chevron = el.querySelector('.review-chevron');
    header.addEventListener('click', (e) => {
      if (e.target.closest('.approve-all-btn') || e.target.closest('.add-chunk-toggle-btn')) return;
      chunksContainer.classList.toggle('hidden');
      chevron.style.transform = chunksContainer.classList.contains('hidden') ? 'rotate(-90deg)' : '';
    });

    // Add Missing Chunk Toggle
    const addChunkBtn = el.querySelector('.add-chunk-toggle-btn');
    const addChunkForm = el.querySelector('.add-chunk-form');
    const cancelAddChunkBtn = el.querySelector('.cancel-add-chunk-btn');
    const saveNewChunkBtn = el.querySelector('.save-new-chunk-btn');

    if (addChunkBtn && addChunkForm) {
      addChunkBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        addChunkForm.classList.toggle('hidden');
      });
    }

    if (cancelAddChunkBtn && addChunkForm) {
      cancelAddChunkBtn.addEventListener('click', () => {
        addChunkForm.classList.add('hidden');
      });
    }

    if (saveNewChunkBtn && addChunkForm) {
      saveNewChunkBtn.addEventListener('click', async () => {
        const pageInput = addChunkForm.querySelector('.new-chunk-page');
        const typeSelect = addChunkForm.querySelector('.new-chunk-type');
        const contentTextarea = addChunkForm.querySelector('.new-chunk-content');

        const pageNum = Math.max(0, (parseInt(pageInput.value, 10) || 1) - 1);
        const blockType = typeSelect.value;
        const content = contentTextarea.value.trim();

        if (!content) {
          alert('Please enter chunk content.');
          return;
        }

        try {
          await api.createChunk(doc.doc_id, {
            page: pageNum,
            block_type: blockType,
            content: content,
          });
          await this.loadQueue();
        } catch (err) {
          alert('Failed to add chunk: ' + err.message);
        }
      });
    }

    // Filter Chips
    el.querySelectorAll('.chunk-filter-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const filter = btn.dataset.filter;
        el.querySelectorAll('.chunk-filter-btn').forEach(b => {
          b.className = 'chunk-filter-btn px-2 py-0.5 rounded-DEFAULT bg-surface-container text-on-surface hover:bg-surface-container-high transition-colors';
        });
        btn.className = 'chunk-filter-btn px-2 py-0.5 rounded-DEFAULT bg-primary-container text-on-primary font-semibold';

        el.querySelectorAll('.review-chunk-card').forEach(card => {
          if (filter === 'all' || card.dataset.blockType === filter) {
            card.classList.remove('hidden');
          } else {
            card.classList.add('hidden');
          }
        });
      });
    });

    // Approve All button
    const approveAllBtn = el.querySelector('.approve-all-btn');
    approveAllBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      this._handleApproveAll(doc.doc_id);
    });

    // Individual chunk action buttons
    el.querySelectorAll('.chunk-action-btn').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const action = btn.dataset.action;
        const chunkId = btn.dataset.chunkId;
        this._handleChunkAction(action, chunkId, btn.closest('.review-chunk-card'));
      });
    });

    // Directly bind re-classify dropdown on each chunk card
    el.querySelectorAll('.chunk-reclassify-select').forEach(select => {
      select.addEventListener('change', async (e) => {
        e.stopPropagation();
        const chunkId = select.dataset.chunkId;
        const newType = select.value;
        try {
          await api.updateChunk(chunkId, { block_type: newType });
          await this.loadQueue();
        } catch (err) {
          alert('Failed to re-classify chunk: ' + err.message);
          await this.loadQueue();
        }
      });
    });

    return el;
  }

  _renderChunkCard(chunk) {
    const typeColors = { text: 'primary', table: 'secondary', figure: 'tertiary' };
    const typeIcons = { text: 'article', table: 'table_chart', figure: 'image' };
    const typeColor = typeColors[chunk.block_type] || 'primary';
    const typeIcon = typeIcons[chunk.block_type] || 'article';
    const confidence = chunk.ocr_confidence;
    const hasConfidence = confidence !== null && confidence !== undefined;
    const confPct = hasConfidence ? Math.round(confidence * 100) : null;
    const confColor = confPct !== null ? (confPct >= 80 ? 'bg-green-500' : confPct >= 50 ? 'bg-yellow-500' : 'bg-red-500') : 'bg-outline';

    let contentPreview = '';
    if (chunk.block_type === 'figure' && chunk.image_path) {
      const imgUrl = api.getChunkImageUrl(chunk.chunk_id);
      contentPreview = `
        <div class="flex flex-col sm:flex-row gap-space-md">
          <div class="sm:w-48 max-w-xs shrink-0 rounded-DEFAULT overflow-hidden border border-outline-variant bg-surface-container">
            <img src="${imgUrl}" alt="Segmented Figure" class="w-full h-32 object-contain bg-black/10" onerror="this.parentElement.style.display='none'" />
          </div>
          <div class="flex-1 min-w-0 space-y-1">
            <span class="font-code-sm text-code-sm text-outline">Vision Model Caption:</span>
            <p class="chunk-content-text font-body-sm text-body-sm text-on-surface whitespace-pre-wrap break-words leading-relaxed">${this._escapeHtml(chunk.content)}</p>
          </div>
        </div>`;
    } else if (chunk.block_type === 'table') {
      contentPreview = `
        <div class="overflow-x-auto">
          <pre class="chunk-content-text font-code-sm text-code-sm text-on-surface whitespace-pre-wrap break-words bg-surface-container-low p-space-sm rounded-DEFAULT max-h-48 overflow-y-auto border border-outline-variant/30">${this._escapeHtml(chunk.content)}</pre>
        </div>`;
    } else {
      contentPreview = `<p class="chunk-content-text font-body-sm text-body-sm text-on-surface whitespace-pre-wrap break-words line-clamp-6 leading-relaxed">${this._escapeHtml(chunk.content)}</p>`;
    }

    return `
      <div class="review-chunk-card chunk-card-${chunk.block_type} rounded-lg bg-surface-container-lowest p-space-md space-y-space-sm" data-chunk-id="${chunk.chunk_id}" data-block-type="${chunk.block_type}">
        <div class="flex items-center justify-between gap-space-sm flex-wrap pb-1 border-b border-outline-variant/30">
          <div class="flex items-center gap-space-sm flex-wrap">
            <span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-DEFAULT bg-${typeColor}/10 text-${typeColor} font-label-sm text-label-sm font-code-sm uppercase font-semibold">
              <span class="material-symbols-outlined text-[14px]">${typeIcon}</span>
              ${chunk.block_type}
            </span>
            <span class="font-code-sm text-code-sm text-outline">Page ${chunk.page + 1}</span>
            ${hasConfidence ? `
              <span class="flex items-center gap-1 font-code-sm text-code-sm text-outline" title="OCR Confidence Score">
                <span class="w-2 h-2 rounded-full ${confColor}"></span>
                <span>OCR: ${confPct}%</span>
              </span>
            ` : ''}
            <span class="font-code-sm text-code-sm px-1.5 py-0.5 rounded-DEFAULT bg-surface-container text-outline">
              Status: ${chunk.verification_status}
            </span>
          </div>

          <div class="flex items-center gap-space-xs">
            <span class="font-label-sm text-label-sm text-outline hidden sm:inline">Type:</span>
            <select class="chunk-reclassify-select h-7 px-1.5 rounded-DEFAULT bg-surface-container text-on-surface font-code-sm text-code-sm border border-outline-variant/60 cursor-pointer" data-chunk-id="${chunk.chunk_id}" title="Re-classify chunk modality">
              <option value="text" ${chunk.block_type === 'text' ? 'selected' : ''}>Text</option>
              <option value="table" ${chunk.block_type === 'table' ? 'selected' : ''}>Table</option>
              <option value="figure" ${chunk.block_type === 'figure' ? 'selected' : ''}>Figure</option>
            </select>
            <button class="chunk-action-btn p-1.5 rounded-DEFAULT hover:bg-surface-container text-outline hover:text-on-surface transition-colors" data-action="edit" data-chunk-id="${chunk.chunk_id}" title="Edit Content" type="button">
              <span class="material-symbols-outlined text-[18px]">edit</span>
            </button>
            <button class="chunk-action-btn p-1.5 rounded-DEFAULT hover:bg-green-500/10 text-outline hover:text-green-500 transition-colors" data-action="approve" data-chunk-id="${chunk.chunk_id}" title="Approve Chunk" type="button">
              <span class="material-symbols-outlined text-[18px]">check_circle</span>
            </button>
            <button class="chunk-action-btn p-1.5 rounded-DEFAULT hover:bg-red-500/10 text-outline hover:text-red-500 transition-colors" data-action="reject" data-chunk-id="${chunk.chunk_id}" title="Reject Chunk" type="button">
              <span class="material-symbols-outlined text-[18px]">cancel</span>
            </button>
          </div>
        </div>

        <div class="chunk-content-area">
          ${contentPreview}
        </div>
      </div>
    `;
  }

  async _handleChunkAction(action, chunkId, cardEl) {
    if (!cardEl) return;
    try {
      if (action === 'approve') {
        await api.updateChunk(chunkId, { verification_status: 'verified' });
        cardEl.classList.add('opacity-40');
        const approveBtn = cardEl.querySelector('.chunk-action-btn[data-action="approve"]');
        if (approveBtn) approveBtn.classList.add('text-green-500');
        await this._refreshAfterAction();
      } else if (action === 'reject') {
        await api.updateChunk(chunkId, { verification_status: 'rejected' });
        cardEl.classList.add('opacity-40');
        const rejectBtn = cardEl.querySelector('.chunk-action-btn[data-action="reject"]');
        if (rejectBtn) rejectBtn.classList.add('text-red-500');
        await this._refreshAfterAction();
      } else if (action === 'edit') {
        this._openEditMode(chunkId, cardEl);
      }
    } catch (err) {
      alert(`Failed to ${action} chunk: ${err.message}`);
    }
  }

  _openEditMode(chunkId, cardEl) {
    const contentArea = cardEl.querySelector('.chunk-content-area');
    const contentText = cardEl.querySelector('.chunk-content-text');
    if (!contentArea || !contentText) return;

    const currentContent = contentText.textContent || '';
    contentArea.innerHTML = `
      <div class="space-y-space-sm pt-1">
        <textarea class="edit-chunk-textarea w-full min-h-[140px] p-space-sm rounded-DEFAULT bg-surface-container-low text-on-surface font-body-sm text-body-sm border border-primary/50 focus:outline-none focus:border-primary resize-y leading-relaxed">${this._escapeHtml(currentContent)}</textarea>
        <div class="flex items-center justify-end gap-space-sm">
          <button class="cancel-edit-btn px-space-md py-1 rounded-DEFAULT bg-surface-container text-on-surface hover:bg-surface-container-high font-label-md text-label-md transition-colors" type="button">Cancel</button>
          <button class="save-edit-btn px-space-md py-1 rounded-DEFAULT bg-primary text-on-primary hover:bg-primary-container font-label-md text-label-md transition-all shadow-sm" type="button">Save Changes</button>
        </div>
      </div>
    `;

    const cancelBtn = contentArea.querySelector('.cancel-edit-btn');
    const saveBtn = contentArea.querySelector('.save-edit-btn');
    const textarea = contentArea.querySelector('.edit-chunk-textarea');

    cancelBtn.addEventListener('click', () => this.loadQueue());
    saveBtn.addEventListener('click', async () => {
      const newContent = textarea.value.trim();
      if (!newContent) return;
      try {
        await api.updateChunk(chunkId, { content: newContent });
        await this.loadQueue();
      } catch (err) {
        alert(`Failed to save: ${err.message}`);
      }
    });
  }

  async _handleApproveAll(docId) {
    if (!confirm('Approve all pending chunks for this document?')) return;
    try {
      const result = await api.approveAllChunks(docId);
      await this.loadQueue();
    } catch (err) {
      alert(`Failed to approve all: ${err.message}`);
    }
  }

  async _refreshAfterAction() {
    await this.updateStats();
    await this.updateBadgeCounts();
  }

  _escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text || '';
    return div.innerHTML;
  }
}
