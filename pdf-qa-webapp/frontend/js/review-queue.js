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

  // ---------------------------------------------------------------------------
  // Stage 3 Web Review Queue Integration
  // ---------------------------------------------------------------------------
  async initWebQueue() {
    this.webItemsContainer = document.getElementById("review-queue-items-list");
    this.statusFilterEl = document.getElementById("filter-review-status");
    this.flagFilterEl = document.getElementById("filter-review-flag");
    this.refreshBtn = document.getElementById("btn-refresh-review-queue");
    this.bulkApproveBtn = document.getElementById("btn-bulk-approve-zero-risk");
    this.badgeEl = document.getElementById("review-queue-badge");

    // Modal elements
    this.detailModal = document.getElementById("review-detail-modal");
    this.closeModalBtn = document.getElementById("btn-close-review-modal");
    this.toggleExtractedBtn = document.getElementById("btn-toggle-extracted");
    this.toggleRawBtn = document.getElementById("btn-toggle-raw");
    this.extractedPane = document.getElementById("modal-content-extracted-pane");
    this.rawPane = document.getElementById("modal-content-raw-pane");
    this.chunksListEl = document.getElementById("modal-chunks-list");
    this.modalApproveBtn = document.getElementById("btn-modal-approve-item");
    this.modalRejectBtn = document.getElementById("btn-modal-reject-item");

    // Bulk approve modal
    this.bulkModal = document.getElementById("bulk-approve-confirm-modal");
    this.bulkCancelBtn = document.getElementById("btn-bulk-approve-cancel");
    this.bulkConfirmBtn = document.getElementById("btn-bulk-approve-confirm");
    this.bulkCountDisplay = document.getElementById("bulk-approve-count-display");

    this._bindWebQueueEvents();
    await this.loadWebQueue();
  }

  _bindWebQueueEvents() {
    if (this.refreshBtn) this.refreshBtn.addEventListener("click", () => this.loadWebQueue());
    if (this.statusFilterEl) this.statusFilterEl.addEventListener("change", () => this.loadWebQueue());
    if (this.flagFilterEl) this.flagFilterEl.addEventListener("change", () => this.loadWebQueue());

    if (this.closeModalBtn && this.detailModal) {
      this.closeModalBtn.addEventListener("click", () => {
        this.detailModal.style.display = "none";
      });
    }

    if (this.toggleExtractedBtn && this.toggleRawBtn) {
      this.toggleExtractedBtn.addEventListener("click", () => {
        this.extractedPane.classList.remove("hidden");
        this.rawPane.classList.add("hidden");
        this.toggleExtractedBtn.className = "px-2.5 py-1 rounded bg-surface-container-lowest text-primary font-code-sm text-xs font-bold shadow-xs";
        this.toggleRawBtn.className = "px-2.5 py-1 rounded text-outline hover:text-on-surface font-code-sm text-xs";
      });

      this.toggleRawBtn.addEventListener("click", () => {
        this.rawPane.classList.remove("hidden");
        this.extractedPane.classList.add("hidden");
        this.toggleRawBtn.className = "px-2.5 py-1 rounded bg-surface-container-lowest text-primary font-code-sm text-xs font-bold shadow-xs";
        this.toggleExtractedBtn.className = "px-2.5 py-1 rounded text-outline hover:text-on-surface font-code-sm text-xs";
      });
    }

    if (this.bulkApproveBtn) {
      this.bulkApproveBtn.addEventListener("click", () => this._openBulkApproveModal());
    }

    if (this.bulkCancelBtn && this.bulkModal) {
      this.bulkCancelBtn.addEventListener("click", () => {
        this.bulkModal.style.display = "none";
      });
    }
  }

  async loadWebQueue() {
    if (!this.webItemsContainer) return;
    const status = this.statusFilterEl ? this.statusFilterEl.value : "pending";
    const flag = this.flagFilterEl ? this.flagFilterEl.value : "";

    try {
      const data = await api.listReviewItems(status, flag);
      const items = data.items || [];

      if (this.badgeEl) {
        const pendingCount = items.filter(it => it.status === "pending").length;
        this.badgeEl.textContent = String(pendingCount);
      }

      if (items.length === 0) {
        this.webItemsContainer.innerHTML = `
          <div class="bg-surface-container-lowest rounded-xl shadow-sm border border-outline-variant/40 p-space-xl text-center">
            <span class="material-symbols-outlined text-[48px] text-outline/40 block mb-space-sm">task_alt</span>
            <h3 class="font-headline-sm text-headline-sm text-on-surface mb-1">Queue Empty</h3>
            <p class="font-body-sm text-body-sm text-outline">No items matching the selected filters.</p>
          </div>
        `;
        return;
      }

      this.webItemsContainer.innerHTML = "";
      items.forEach(it => {
        this.webItemsContainer.appendChild(this._createWebItemCard(it));
      });
    } catch (err) {
      console.error("Failed loading web review queue:", err);
      this.webItemsContainer.innerHTML = `<div class="p-4 text-error font-body-sm">Failed to load review items: ${this._escapeHtml(err.message)}</div>`;
    }
  }

  _createWebItemCard(item) {
    const card = document.createElement("div");
    card.className = "bg-surface-container-lowest rounded-xl shadow-sm border border-outline-variant/40 p-space-md space-y-3 transition-colors hover:border-primary/40";
    card.dataset.itemId = item.item_id;

    const flagChips = (item.flags || []).map(f => {
      const isDangerous = f === "injection_suspect" || f === "ocr_low_conf";
      const bg = isDangerous ? "bg-error/15 text-error border-error/30" : "bg-yellow-500/15 text-yellow-600 border-yellow-500/30";
      return `<span class="px-2 py-0.5 rounded-full border ${bg} font-code-sm text-xs font-semibold">${this._escapeHtml(f)}</span>`;
    }).join(" ");

    const statusBadge = item.status === "approved"
      ? `<span class="px-2 py-0.5 rounded bg-primary/20 text-primary font-code-sm text-xs font-bold">APPROVED</span>`
      : item.status === "rejected"
      ? `<span class="px-2 py-0.5 rounded bg-error/20 text-error font-code-sm text-xs font-bold">REJECTED</span>`
      : `<span class="px-2 py-0.5 rounded bg-yellow-500/20 text-yellow-600 font-code-sm text-xs font-bold">PENDING</span>`;

    card.innerHTML = `
      <div class="flex flex-wrap items-center justify-between gap-space-sm">
        <div class="flex items-center gap-2 min-w-0">
          <span class="px-2 py-0.5 rounded bg-surface-container text-on-surface font-code-sm text-xs font-bold uppercase">${this._escapeHtml(item.kind)}</span>
          <span class="px-2 py-0.5 rounded bg-surface-container text-outline font-code-sm text-xs">${this._escapeHtml(item.doc_status || "current")}</span>
          ${statusBadge}
        </div>
        <div class="text-xs font-code-sm text-outline">${new Date(item.created_at).toLocaleString()}</div>
      </div>

      <div>
        <h4 class="font-headline-sm text-headline-sm text-on-surface font-semibold">${this._escapeHtml(item.page_title || item.url_or_page)}</h4>
        <a href="${this._escapeHtml(item.url_or_page)}" target="_blank" rel="noopener noreferrer" class="font-code-sm text-xs text-primary hover:underline break-all block mt-0.5">
          ${this._escapeHtml(item.url_or_page)}
        </a>
      </div>

      ${flagChips ? `<div class="flex flex-wrap gap-1.5 pt-1">${flagChips}</div>` : `<div class="text-xs font-code-sm text-secondary font-medium flex items-center gap-1"><span class="material-symbols-outlined text-[14px]">check_circle</span> Zero risk flags</div>`}

      <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-outline-variant/30">
        <span class="text-xs font-code-sm text-outline">Source: <code class="text-on-surface">${this._escapeHtml(item.source_id)}</code></span>
        <div class="flex items-center gap-2">
          <button type="button" class="btn-inspect-item px-3 py-1 rounded bg-surface-container hover:bg-surface-container-high text-on-surface font-headline-sm text-xs font-semibold transition-colors">
            Inspect &amp; Verify
          </button>
          ${item.status === "pending" ? `
            <button type="button" class="btn-quick-reject px-3 py-1 rounded bg-error/15 text-error hover:bg-error/25 font-headline-sm text-xs font-semibold transition-colors">
              Reject
            </button>
            <button type="button" class="btn-quick-approve px-3 py-1 rounded bg-primary text-on-primary hover:bg-primary-container font-headline-sm text-xs font-semibold shadow-xs transition-all">
              Approve
            </button>
          ` : ""}
        </div>
      </div>
    `;

    const inspectBtn = card.querySelector(".btn-inspect-item");
    if (inspectBtn) inspectBtn.addEventListener("click", () => this._openDetailModal(item.item_id));

    const quickApproveBtn = card.querySelector(".btn-quick-approve");
    if (quickApproveBtn) quickApproveBtn.addEventListener("click", async () => {
      try {
        await api.approveReviewItem(item.item_id);
        await this.loadWebQueue();
      } catch (e) {
        alert(`Approval failed: ${e.message}`);
      }
    });

    const quickRejectBtn = card.querySelector(".btn-quick-reject");
    if (quickRejectBtn) quickRejectBtn.addEventListener("click", async () => {
      const reason = prompt("Enter rejection reason (optional):", "Rejected during review");
      if (reason === null) return;
      try {
        await api.rejectReviewItem(item.item_id, reason);
        await this.loadWebQueue();
      } catch (e) {
        alert(`Rejection failed: ${e.message}`);
      }
    });

    return card;
  }

  async _openDetailModal(itemId) {
    if (!this.detailModal) return;
    try {
      const detail = await api.getReviewItemDetail(itemId);
      const item = detail.item;
      const chunks = detail.chunks || [];

      document.getElementById("modal-item-title").textContent = item.page_title || item.url_or_page;
      document.getElementById("modal-item-subtitle").textContent = item.url_or_page;
      document.getElementById("modal-chunks-count").textContent = String(chunks.length);

      this.extractedPane.textContent = item.cleaned_markdown || "(Empty Markdown content)";
      this.rawPane.textContent = item.raw_content_preview || "(Empty snapshot text)";

      // Render risk summary
      const flagsSummaryEl = document.getElementById("modal-risk-flags-summary");
      if (flagsSummaryEl) {
        flagsSummaryEl.innerHTML = (item.flags || []).map(f =>
          `<span class="px-2 py-0.5 rounded-full bg-yellow-500/20 text-yellow-600 font-code-sm text-xs font-semibold">${this._escapeHtml(f)}</span>`
        ).join(" ") || `<span class="text-xs font-code-sm text-secondary font-medium">No risk flags</span>`;
      }

      // Render staged chunks
      this.chunksListEl.innerHTML = "";
      chunks.forEach((chk, idx) => {
        const cCard = document.createElement("div");
        cCard.className = "p-3 rounded-lg bg-surface-container-low border border-outline-variant/60 space-y-2";
        cCard.dataset.chunkId = chk.chunk_id;

        const domTags = (chk.domain_ids || []).map(d => `<span class="px-2 py-0.5 rounded bg-surface-container-highest text-surface-bright font-code-sm text-[11px]">${this._escapeHtml(d)}</span>`).join(" ");
        const machTag = (chk.machinery || []).map(m => `<span class="px-2 py-0.5 rounded bg-primary/20 text-primary font-code-sm text-[11px]">${this._escapeHtml(m)}</span>`).join(" ");
        const roleTag = chk.chunk_role ? `<span class="px-2 py-0.5 rounded bg-secondary-container text-on-secondary font-code-sm text-[11px]">${this._escapeHtml(chk.chunk_role)}</span>` : "";

        cCard.innerHTML = `
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="font-code-sm text-xs font-bold text-on-surface">#${idx + 1}</span>
              <span class="font-code-sm text-xs text-outline">${this._escapeHtml(chk.section_path || "General")}</span>
              ${domTags}
              ${machTag}
              ${roleTag}
            </div>
            <div class="flex items-center gap-2">
              <button type="button" class="btn-reject-chunk text-error hover:underline font-code-sm text-xs">Reject Chunk</button>
              <button type="button" class="btn-save-chunk-edit px-2 py-0.5 rounded bg-primary text-on-primary font-code-sm text-xs font-bold shadow-xs">Save Edit</button>
            </div>
          </div>
          <textarea class="chunk-edit-textarea w-full min-h-[80px] p-2 rounded bg-surface-container-lowest text-on-surface font-body-sm text-xs leading-relaxed border border-outline-variant/60 focus:border-primary focus:outline-none">${this._escapeHtml(chk.content)}</textarea>
        `;

        const saveEditBtn = cCard.querySelector(".btn-save-chunk-edit");
        saveEditBtn.addEventListener("click", async () => {
          const val = cCard.querySelector(".chunk-edit-textarea").value.trim();
          if (!val) return;
          try {
            await api.editReviewChunk(itemId, chk.chunk_id, val);
            saveEditBtn.textContent = "Saved!";
            setTimeout(() => { saveEditBtn.textContent = "Save Edit"; }, 1500);
          } catch (e) {
            alert(`Save failed: ${e.message}`);
          }
        });

        const rejectChunkBtn = cCard.querySelector(".btn-reject-chunk");
        rejectChunkBtn.addEventListener("click", async () => {
          try {
            await api.rejectSingleChunk(itemId, chk.chunk_id);
            cCard.classList.add("opacity-40", "line-through");
          } catch (e) {
            alert(`Rejection failed: ${e.message}`);
          }
        });

        this.chunksListEl.appendChild(cCard);
      });

      // Bind modal approve/reject
      if (this.modalApproveBtn) {
        this.modalApproveBtn.onclick = async () => {
          try {
            await api.approveReviewItem(itemId);
            this.detailModal.style.display = "none";
            await this.loadWebQueue();
          } catch (e) {
            alert(`Approve failed: ${e.message}`);
          }
        };
      }

      if (this.modalRejectBtn) {
        this.modalRejectBtn.onclick = async () => {
          const reason = prompt("Enter rejection reason:", "Rejected via review detail");
          if (reason === null) return;
          try {
            await api.rejectReviewItem(itemId, reason);
            this.detailModal.style.display = "none";
            await this.loadWebQueue();
          } catch (e) {
            alert(`Reject failed: ${e.message}`);
          }
        };
      }

      this.detailModal.style.display = "flex";
    } catch (e) {
      alert(`Failed to load item detail: ${e.message}`);
    }
  }

  async _openBulkApproveModal() {
    if (!this.bulkModal) return;
    try {
      const data = await api.listReviewItems("pending");
      const zeroRisk = (data.items || []).filter(it => !it.flags || it.flags.length === 0);
      const count = zeroRisk.length;

      if (count === 0) {
        alert("There are 0 pending items with zero risk flags to bulk approve.");
        return;
      }

      if (this.bulkCountDisplay) this.bulkCountDisplay.textContent = String(count);

      this.bulkConfirmBtn.onclick = async () => {
        try {
          const res = await api.bulkApproveZeroRisk(count);
          alert(`Successfully approved ${res.approved_count} items!`);
          this.bulkModal.style.display = "none";
          await this.loadWebQueue();
        } catch (e) {
          alert(`Bulk approval error: ${e.message}`);
        }
      };

      this.bulkModal.style.display = "flex";
    } catch (e) {
      alert(`Error preparing bulk approval: ${e.message}`);
    }
  }

  _escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }
}
