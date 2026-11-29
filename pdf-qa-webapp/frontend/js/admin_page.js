/**
 * Standalone Admin Portal Controller (Section F).
 * Coordinates:
 * 1. Sources: Web crawl sources table, add source modal, preview dry-run, live sync & SSE progress stream.
 * 2. Changes: Rendered unified-diff viewer and historical changelog.
 * 3. Review: Web & PDF review queue, chunk edit/reject, approve, and bulk approval for unflagged items.
 * 4. Data: Per-store counts across web_rules_knowledge_base and pdf_chunks, universal clear danger zone.
 * 5. Links: External links to Log Viewer (8101), KG Visualizer (8102), and State Viewer (8103).
 */

import { api } from "./api.js";

class AdminPage {
  constructor() {
    this.theme = localStorage.getItem("plantdoc-theme") || "dark";
    this.currentReviewStatus = "pending";
    this.eventSource = null;
    this.editingChunkId = null;

    this._cacheElements();
    this._bindEvents();
    this._initSSE();
  }

  _cacheElements() {
    // Theme buttons
    this.themeLightBtn = document.getElementById("theme-light-btn");
    this.themeDarkBtn = document.getElementById("theme-dark-btn");

    // Tab buttons and containers
    this.tabButtons = document.querySelectorAll(".tab-nav-btn");
    this.tabContents = document.querySelectorAll(".tab-content");

    // Live stream elements
    this.syncLiveBanner = document.getElementById("sync-live-banner");
    this.syncLiveMessage = document.getElementById("sync-live-message");
    this.syncLiveCounts = document.getElementById("sync-live-counts");

    // Sources Elements
    this.sourcesTableBody = document.getElementById("sources-table-body");
    this.runsTableBody = document.getElementById("runs-table-body");
    this.btnRefreshSources = document.getElementById("btn-refresh-sources-table");
    this.btnOpenAddSource = document.getElementById("btn-open-add-source-modal");
    this.modalAddSource = document.getElementById("modal-add-source");
    this.formAddSource = document.getElementById("form-add-source");
    this.btnCloseAddSource = document.getElementById("btn-close-add-source-modal");
    this.btnCancelAddSource = document.getElementById("btn-cancel-add-source");
    this.addSourceError = document.getElementById("add-source-error");

    // Preview Modal Elements
    this.modalPreviewSource = document.getElementById("modal-preview-source");
    this.previewModalTitle = document.getElementById("preview-modal-title");
    this.previewModalStatus = document.getElementById("preview-modal-status");
    this.previewModalCounts = document.getElementById("preview-modal-counts");
    this.previewModalWarning = document.getElementById("preview-modal-warning");
    this.previewModalLinks = document.getElementById("preview-modal-links");
    this.btnClosePreview = document.getElementById("btn-close-preview-modal");
    this.btnDonePreview = document.getElementById("btn-done-preview-modal");

    // Changes Elements
    this.changesList = document.getElementById("changes-list");
    this.diffViewerFilename = document.getElementById("diff-viewer-filename");
    this.diffViewerMeta = document.getElementById("diff-viewer-meta");
    this.diffViewerCode = document.getElementById("diff-viewer-code");
    this.btnRefreshChanges = document.getElementById("btn-refresh-changes");

    // Review Elements
    this.reviewItemsContainer = document.getElementById("admin-review-items-container");
    this.reviewItemsCountBadge = document.getElementById("review-items-count-badge");
    this.btnRefreshReview = document.getElementById("btn-refresh-review-items");
    this.btnBulkApproveUnflagged = document.getElementById("btn-bulk-approve-unflagged");
    this.btnBulkApproveAll = document.getElementById("btn-bulk-approve-all");
    this.reviewFilterButtons = document.querySelectorAll(".review-filter-btn");
    this.reviewKindFilterButtons = document.querySelectorAll(".review-kind-filter-btn");
    this.currentReviewKind = "all";
    this.rowTimers = {};
    this.syncingSources = new Set();
    this._toastTimeout = null;

    // Edit Chunk Modal
    this.modalEditChunk = document.getElementById("modal-edit-chunk");
    this.editChunkTextarea = document.getElementById("edit-chunk-textarea");
    this.btnCloseEditChunk = document.getElementById("btn-close-edit-chunk-modal");
    this.btnCancelEditChunk = document.getElementById("btn-cancel-edit-chunk");
    this.btnSaveEditChunk = document.getElementById("btn-save-edit-chunk");
    this.editChunkModalTitle = document.getElementById("edit-chunk-modal-title");
    this.editChunkModalSubtitle = document.getElementById("edit-chunk-modal-subtitle");
    this.inspectChunkSelect = document.getElementById("inspect-chunk-select");
    this.inspectChunkBadges = document.getElementById("inspect-chunk-badges");
    this.chunkSelectorContainer = document.getElementById("chunk-selector-container");
    this.editChunkTextareaWrapper = document.getElementById("edit-chunk-textarea-wrapper");
    this.conflictInspectionView = document.getElementById("conflict-inspection-view");
    this.conflictReasonText = document.getElementById("conflict-reason-text");
    this.conflictPreviewText = document.getElementById("conflict-preview-text");
    this.editChunkStatusNote = document.getElementById("edit-chunk-status-note");

    // Data Elements
    this.metricWebKb = document.getElementById("metric-web-kb");
    this.metricPdfKb = document.getElementById("metric-pdf-kb");
    this.metricReviewPending = document.getElementById("metric-review-pending");
    this.metricCrawlPages = document.getElementById("metric-crawl-pages");
    this.btnRefreshData = document.getElementById("btn-refresh-data-counts");

    // Danger Zone / Clear Chunks
    this.btnOpenClearModal = document.getElementById("btn-open-clear-chunks-modal");
    this.modalClearChunks = document.getElementById("clear-chunks-modal");
    this.btnCloseClearModal = document.getElementById("clear-chunks-modal-close-btn");
    this.btnCancelClearModal = document.getElementById("clear-chunks-cancel-btn");
    this.inputClearConfirm = document.getElementById("clear-chunks-confirm-input");
    this.btnSubmitClear = document.getElementById("clear-chunks-submit-btn");
    this.clearModalError = document.getElementById("clear-chunks-modal-error");
    this.checkboxIncludeWeb = document.getElementById("checkbox-include-web");

    // RBAC Elements
    this.adminRolesContainer = document.getElementById("admin-roles-container");
    this.adminAddRoleForm = document.getElementById("admin-add-role-form");
    this.newRoleNameInput = document.getElementById("new-role-name");
    this.newRoleDescInput = document.getElementById("new-role-desc");
    this.rolesCountBadge = document.getElementById("roles-count-badge");

    // Navigation counts
    this.navSourcesCount = document.getElementById("nav-sources-count");
    this.navChangesCount = document.getElementById("nav-changes-count");
    this.navReviewCount = document.getElementById("nav-review-count");

    // Timed Scrape Scheduler
    this.timedScrapeSourceSelect = document.getElementById("timed-scrape-source-select");
    this.timedScrapeDelayInput = document.getElementById("timed-scrape-delay-input");
    this.btnStartCountdown = document.getElementById("btn-start-countdown-scrape");
    this.btnCancelCountdown = document.getElementById("btn-cancel-countdown-scrape");
    this.liveCountdownBanner = document.getElementById("live-countdown-banner");
    this.liveCountdownDigits = document.getElementById("live-countdown-digits");
    this.countdownSecondsRemaining = document.getElementById("countdown-seconds-remaining");
    this.countdownTargetSourceName = document.getElementById("countdown-target-source-name");
    this.countdownProgressBar = document.getElementById("countdown-progress-bar");
    this.btnStopLiveTimer = document.getElementById("btn-stop-live-timer");
    this.countdownStatusIndicator = document.getElementById("countdown-status-indicator");
    this.timerPresetBtns = document.querySelectorAll(".btn-timer-preset");
    this.scrapeTimerInterval = null;
    this.scrapeTimerTotal = 0;

    // Admin Document Role Permissions
    this.btnRefreshAdminDocRoles = document.getElementById("btn-refresh-admin-doc-roles");
    this.adminDocRolesTableBody = document.getElementById("admin-doc-roles-table-body");
    this.modalAdminEditDocRoles = document.getElementById("modal-admin-edit-doc-roles");
    this.adminDocRoleModalFilename = document.getElementById("admin-doc-role-modal-filename");
    this.adminDocRoleModalDocId = document.getElementById("admin-doc-role-modal-docid");
    this.adminDocRoleCheckboxes = document.getElementById("admin-doc-role-checkboxes");
    this.btnCloseAdminDocRolesModal = document.getElementById("btn-close-admin-doc-roles-modal");
    this.btnCancelAdminDocRoles = document.getElementById("btn-cancel-admin-doc-roles");
    this.btnSaveAdminDocRoles = document.getElementById("btn-save-admin-doc-roles");
    this.currentAdminEditingDocId = null;
    this.allLoadedRoles = [];

    // Admin PDF Upload
    this.adminPdfUploadForm = document.getElementById("admin-pdf-upload-form");
    this.adminPdfUploadInput = document.getElementById("admin-pdf-upload-input");
    this.adminPdfUploadBtn = document.getElementById("admin-pdf-upload-btn");
    this.adminPdfUploadStatus = document.getElementById("admin-pdf-upload-status");
  }

  _bindEvents() {
    // Theme
    if (this.themeLightBtn) this.themeLightBtn.addEventListener("click", () => this.setTheme("light"));
    if (this.themeDarkBtn) this.themeDarkBtn.addEventListener("click", () => this.setTheme("dark"));

    // Tab Navigation
    this.tabButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const targetId = btn.dataset.tab;
        this.switchTab(targetId, btn);
      });
    });

    // Sources events
    if (this.btnRefreshSources) this.btnRefreshSources.addEventListener("click", () => this.loadSources());
    if (this.btnOpenAddSource) this.btnOpenAddSource.addEventListener("click", () => this.openAddSourceModal());
    if (this.btnCloseAddSource) this.btnCloseAddSource.addEventListener("click", () => this.closeAddSourceModal());
    if (this.btnCancelAddSource) this.btnCancelAddSource.addEventListener("click", () => this.closeAddSourceModal());
    if (this.formAddSource) this.formAddSource.addEventListener("submit", (e) => this.submitAddSource(e));

    // Preview events
    if (this.btnClosePreview) this.btnClosePreview.addEventListener("click", () => this.closePreviewModal());
    if (this.btnDonePreview) this.btnDonePreview.addEventListener("click", () => this.closePreviewModal());

    // Changes events
    if (this.btnRefreshChanges) this.btnRefreshChanges.addEventListener("click", () => this.loadChanges());

    // Review events
    if (this.btnRefreshReview) this.btnRefreshReview.addEventListener("click", () => this.loadReviewItems());
    if (this.btnBulkApproveUnflagged) this.btnBulkApproveUnflagged.addEventListener("click", () => this.bulkApproveUnflagged());
    if (this.btnBulkApproveAll) this.btnBulkApproveAll.addEventListener("click", () => this.bulkApproveAll());
    this.reviewFilterButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        this.reviewFilterButtons.forEach((b) => {
          b.className = "review-filter-btn text-xs font-semibold px-2.5 py-1 rounded text-outline hover:text-on-surface";
        });
        btn.className = "review-filter-btn text-xs font-semibold px-2.5 py-1 rounded bg-primary-container text-on-primary";
        this.currentReviewStatus = btn.dataset.status;
        this.loadReviewItems();
      });
    });
    this.reviewKindFilterButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        this.reviewKindFilterButtons.forEach((b) => {
          b.className = "review-kind-filter-btn text-xs font-semibold px-2.5 py-1 rounded text-outline hover:text-on-surface";
        });
        btn.className = "review-kind-filter-btn text-xs font-semibold px-2.5 py-1 rounded bg-primary-container text-on-primary";
        this.currentReviewKind = btn.dataset.kind;
        this.loadReviewItems();
      });
    });

    // Edit Chunk Modal
    if (this.btnCloseEditChunk) this.btnCloseEditChunk.addEventListener("click", () => this.closeEditChunkModal());
    if (this.btnCancelEditChunk) this.btnCancelEditChunk.addEventListener("click", () => this.closeEditChunkModal());
    if (this.btnSaveEditChunk) this.btnSaveEditChunk.addEventListener("click", () => this.saveEditChunk());
    if (this.inspectChunkSelect) {
      this.inspectChunkSelect.addEventListener("change", (e) => {
        const selectedId = e.target.value;
        if (this.currentInspectedChunks) {
          const chk = this.currentInspectedChunks.find((c) => c.chunk_id === selectedId);
          if (chk) this._displayChunk(chk);
        }
      });
    }

    // Data metrics & Danger Zone
    if (this.btnRefreshData) this.btnRefreshData.addEventListener("click", () => this.loadDataCounts());
    if (this.btnOpenClearModal) this.btnOpenClearModal.addEventListener("click", () => this.openClearModal());
    if (this.btnCloseClearModal) this.btnCloseClearModal.addEventListener("click", () => this.closeClearModal());
    if (this.btnCancelClearModal) this.btnCancelClearModal.addEventListener("click", () => this.closeClearModal());
    if (this.inputClearConfirm) {
      this.inputClearConfirm.addEventListener("input", () => {
        const isMatch = (this.inputClearConfirm.value || "").trim() === "CLEAR";
        if (this.btnSubmitClear) this.btnSubmitClear.disabled = !isMatch;
      });
    }
    if (this.btnSubmitClear) this.btnSubmitClear.addEventListener("click", () => this.submitClearChunks());

    // Timed Scrape events
    if (this.btnStartCountdown) this.btnStartCountdown.addEventListener("click", () => this.startCountdownScrape());
    if (this.btnCancelCountdown) this.btnCancelCountdown.addEventListener("click", () => this.stopCountdownScrape());
    if (this.btnStopLiveTimer) this.btnStopLiveTimer.addEventListener("click", () => this.stopCountdownScrape());
    this.timerPresetBtns.forEach(btn => {
      btn.addEventListener("click", () => {
        if (this.timedScrapeDelayInput) this.timedScrapeDelayInput.value = btn.dataset.sec;
      });
    });

    // RBAC
    if (this.adminAddRoleForm) this.adminAddRoleForm.addEventListener("submit", (e) => this.submitAddRole(e));
    if (this.adminPdfUploadForm) this.adminPdfUploadForm.addEventListener("submit", (e) => this.handleAdminPdfUpload(e));
    if (this.btnRefreshAdminDocRoles) this.btnRefreshAdminDocRoles.addEventListener("click", () => this.loadAdminDocRoles());
    if (this.btnCloseAdminDocRolesModal) this.btnCloseAdminDocRolesModal.addEventListener("click", () => this.closeAdminDocRoleModal());
    if (this.btnCancelAdminDocRoles) this.btnCancelAdminDocRoles.addEventListener("click", () => this.closeAdminDocRoleModal());
    if (this.btnSaveAdminDocRoles) this.btnSaveAdminDocRoles.addEventListener("click", () => this.saveAdminDocRoles());
  }

  async init() {
    this.applyTheme();
    await Promise.allSettled([
      this.loadSources(),
      this.loadChanges(),
      this.loadReviewItems(),
      this.loadDataCounts(),
      this.loadRoles(),
      this.loadAdminDocRoles(),
    ]);

    const hash = window.location.hash.replace("#", "");
    if (hash) {
      const targetBtn = Array.from(this.tabButtons).find((btn) => btn.dataset.tab === hash);
      if (targetBtn) {
        this.switchTab(hash, targetBtn);
      }
    }
  }

  // ---------------------------------------------------------------------------
  // Theme & Navigation
  // ---------------------------------------------------------------------------

  setTheme(themeName) {
    this.theme = themeName;
    localStorage.setItem("plantdoc-theme", themeName);
    this.applyTheme();
  }

  applyTheme() {
    const isDark = this.theme === "dark";
    document.documentElement.classList.toggle("dark", isDark);
    if (this.themeLightBtn && this.themeDarkBtn) {
      if (isDark) {
        this.themeDarkBtn.className = "p-1 rounded bg-surface-container-lowest text-primary shadow-xs";
        this.themeLightBtn.className = "p-1 rounded text-outline hover:text-on-surface";
      } else {
        this.themeLightBtn.className = "p-1 rounded bg-surface-container-lowest text-primary shadow-xs";
        this.themeDarkBtn.className = "p-1 rounded text-outline hover:text-on-surface";
      }
    }
  }

  switchTab(targetId, activeBtn) {
    this.tabContents.forEach((c) => c.classList.add("hidden"));
    const targetContent = document.getElementById(targetId);
    if (targetContent) targetContent.classList.remove("hidden");

    this.tabButtons.forEach((btn) => {
      btn.className =
        "tab-nav-btn flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all text-outline hover:text-on-surface hover:bg-surface-container";
    });
    activeBtn.className =
      "tab-nav-btn flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all bg-primary-container text-on-primary shadow-xs";

    if (targetId === "tab-content-sources") this.loadSources();
    if (targetId === "tab-content-changes") this.loadChanges();
    if (targetId === "tab-content-review") this.loadReviewItems();
    if (targetId === "tab-content-data") this.loadDataCounts();
    if (targetId === "tab-content-rbac") {
      this.loadRoles();
      this.loadAdminDocRoles();
    }
  }

  // ---------------------------------------------------------------------------
  // Real-Time SSE Stream (Section F)
  // ---------------------------------------------------------------------------

  _initSSE() {
    if (window.EventSource) {
      this.eventSource = new EventSource("/admin/sync/stream");
      this.eventSource.onmessage = (e) => {
        try {
          const data = JSON.parse(e.data);
          this._handleSSEEvent(data);
        } catch (_) {}
      };
      this.eventSource.onerror = () => {
        // Retry silently
      };
    }
  }

  _handleSSEEvent(data) {
    if (data.type === "progress") {
      if (this.syncLiveBanner) this.syncLiveBanner.classList.remove("hidden");
      if (this.syncLiveMessage) this.syncLiveMessage.textContent = data.message || `Crawling: ${data.url}`;
      if (this.syncLiveCounts) this.syncLiveCounts.textContent = `crawled ${data.crawled} pages`;
    } else if (data.type === "started") {
      if (this.syncLiveBanner) this.syncLiveBanner.classList.remove("hidden");
      if (this.syncLiveMessage) this.syncLiveMessage.textContent = data.message;
    } else if (data.type === "completed") {
      if (this.syncLiveMessage) this.syncLiveMessage.textContent = data.message;
      setTimeout(() => {
        if (this.syncLiveBanner) this.syncLiveBanner.classList.add("hidden");
      }, 5000);
      this.loadSources();
      this.loadDataCounts();
    } else if (data.type === "error") {
      if (this.syncLiveMessage) this.syncLiveMessage.textContent = `Error: ${data.error}`;
      setTimeout(() => {
        if (this.syncLiveBanner) this.syncLiveBanner.classList.add("hidden");
      }, 7000);
    }
  }

  // ---------------------------------------------------------------------------
  // 1. Sources Tab Logic
  // ---------------------------------------------------------------------------

  async loadSources() {
    try {
      const data = await api.listAdminSources();
      const sources = data.sources || [];
      if (this.navSourcesCount) this.navSourcesCount.textContent = String(sources.length);

      // Populate Timed Scrape Source Selector
      if (this.timedScrapeSourceSelect) {
        const curVal = this.timedScrapeSourceSelect.value;
        this.timedScrapeSourceSelect.innerHTML = `<option value="">Select source to scrape...</option>`;
        sources.forEach((s) => {
          const opt = document.createElement("option");
          opt.value = s.name;
          opt.textContent = `${s.name} (${s.url})`;
          if (s.name === curVal || (!curVal && sources.length === 1)) opt.selected = true;
          this.timedScrapeSourceSelect.appendChild(opt);
        });
      }

      if (!this.sourcesTableBody) return;

      // Clean up previous active row timer intervals before re-rendering!
      Object.keys(this.rowTimers).forEach((name) => {
        if (this.rowTimers[name]?.intervalId) {
          clearInterval(this.rowTimers[name].intervalId);
        }
      });
      this.rowTimers = {};

      this.sourcesTableBody.innerHTML = "";

      if (sources.length === 0) {
        this.sourcesTableBody.innerHTML = `
          <tr>
            <td colspan="8" class="py-8 text-center text-outline text-xs">
              No crawl sources registered. Click "+ Add Web Source" to begin config-driven synchronization.
            </td>
          </tr>
        `;
      } else {
        sources.forEach((s) => {
          const tr = document.createElement("tr");
          tr.className = "hover:bg-surface-container-low transition-colors";

          const statusBadge = s.enabled
            ? `<span class="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-700 font-code text-xs font-semibold">Active</span>`
            : `<span class="px-2 py-0.5 rounded-full bg-slate-500/15 text-slate-600 font-code text-xs">Disabled</span>`;

          const lastRun = s.last_run
            ? `<span class="font-code text-xs text-outline">${s.last_run.status} (${s.last_run.finished ? s.last_run.finished.slice(0, 16) : ""})</span>`
            : `<span class="text-xs text-outline italic">Never synced</span>`;

          const safeName = this._safeId(s.name);
          const schedules = this._getSavedSchedules();
          let sched = schedules[s.name];
          if (!sched) {
            // Default: 3h preset, but enabled: false until user activates it
            sched = {
              days: 0,
              hours: 3,
              mins: 0,
              secs: 0,
              totalSec: 10800,
              repeat: true,
              enabled: false,
              nextRun: null,
            };
            this._saveSchedule(s.name, sched);
          }

          const isTimerActive = !!sched.enabled;
          let remaining = sched.totalSec || 10800;
          if (isTimerActive && sched.nextRun) {
            remaining = Math.max(0, Math.floor((sched.nextRun - Date.now()) / 1000));
            if (remaining <= 0) {
              remaining = sched.totalSec || 10800;
              sched.nextRun = Date.now() + remaining * 1000;
              this._saveSchedule(s.name, sched);
            }
          }
          const activeFormatted = this._formatCountdown(remaining);

          tr.innerHTML = `
            <td class="py-3 px-4 font-semibold text-on-surface flex items-center gap-2">
              <span class="material-symbols-outlined text-primary text-[18px]">public</span>
              <span>${this._escape(s.name)}</span>
            </td>
            <td class="py-3 px-4 font-code text-xs text-primary max-w-xs truncate" title="${this._escape(s.url)}">
              <a href="${this._escape(s.url)}" target="_blank" class="hover:underline flex items-center gap-1">
                <span>${this._escape(s.url)}</span>
                <span class="material-symbols-outlined text-[13px]">open_in_new</span>
              </a>
            </td>
            <td class="py-3 px-4 font-code text-xs text-outline">${this._escape(s.backend || "crawl4ai")}</td>
            <td class="py-3 px-4 font-code text-xs font-bold text-on-surface">${s.page_count ?? 0}</td>
            <td class="py-3 px-4 font-code text-xs text-outline">${s.refresh_days ?? 14}d</td>
            <td class="py-3 px-4">${lastRun}</td>
            <td class="py-3 px-4 font-code text-xs">
              <div class="row-timer-ctrl flex flex-wrap items-center gap-1.5 ${isTimerActive ? 'hidden' : ''}" id="row-ctrl-${safeName}">
                <div class="flex items-center gap-0.5 bg-surface-container px-1.5 py-0.5 rounded border border-outline-variant/60" title="Set recurring schedule: Days : Hours : Mins : Secs">
                  <input type="number" min="0" max="365" placeholder="0d" value="${sched.days || 0}" class="row-timer-days w-8 px-1 text-[11px] font-code rounded bg-surface-container-lowest text-center border-0 focus:ring-1 focus:ring-red-500 text-on-surface" title="Days">
                  <span class="text-outline text-[10px] font-bold">:</span>
                  <input type="number" min="0" max="23" placeholder="3h" value="${sched.hours ?? 3}" class="row-timer-hours w-8 px-1 text-[11px] font-code rounded bg-surface-container-lowest text-center border-0 focus:ring-1 focus:ring-red-500 text-on-surface" title="Hours">
                  <span class="text-outline text-[10px] font-bold">:</span>
                  <input type="number" min="0" max="59" placeholder="0m" value="${sched.mins || 0}" class="row-timer-mins w-8 px-1 text-[11px] font-code rounded bg-surface-container-lowest text-center border-0 focus:ring-1 focus:ring-red-500 text-on-surface" title="Minutes">
                  <span class="text-outline text-[10px] font-bold">:</span>
                  <input type="number" min="0" max="59" placeholder="0s" value="${sched.secs || 0}" class="row-timer-sec w-8 px-1 text-[11px] font-code rounded bg-surface-container-lowest text-center border-0 focus:ring-1 focus:ring-red-500 text-on-surface" title="Seconds">
                </div>
                <label class="flex items-center gap-1 text-[10px] text-outline cursor-pointer" title="Auto-repeat again and again every interval">
                  <input type="checkbox" ${sched.repeat !== false ? 'checked' : ''} class="row-timer-repeat rounded text-red-500 focus:ring-red-500">
                  <span>Repeat</span>
                </label>
                <button class="btn-start-row-timer px-2.5 py-1 rounded bg-red-600 hover:bg-red-700 text-white text-[11px] font-bold flex items-center gap-1 shadow-2xs transition-colors" title="Activate recurring scraper">
                  <span class="material-symbols-outlined text-[13px]">play_arrow</span>
                  <span>Start</span>
                </button>
              </div>
              <div class="row-timer-active ${isTimerActive ? '' : 'hidden'} flex items-center gap-2 px-2.5 py-1.5 rounded-md bg-red-500/10 border border-red-500/40 text-red-600 dark:text-red-400 font-code text-xs font-bold" id="row-active-${safeName}">
                <span class="material-symbols-outlined text-[15px] animate-spin text-red-600 dark:text-red-400">sync</span>
                <span class="flex items-center gap-1">
                  <span class="text-[10px] uppercase tracking-wider text-red-700/80 dark:text-red-300/80 font-bold">Auto-Scrape:</span>
                  <span class="row-timer-digits text-red-600 dark:text-red-400 font-black tracking-wider">${activeFormatted}</span>
                </span>
                <div class="flex items-center gap-1 ml-auto">
                  <button class="btn-edit-row-timer px-1.5 py-0.5 rounded bg-surface-container text-outline hover:text-on-surface hover:bg-surface-container-high transition-colors text-[10px] font-semibold" title="Edit interval">
                    Edit
                  </button>
                  <button class="btn-cancel-row-timer px-1.5 py-0.5 rounded bg-red-500/20 text-red-700 dark:text-red-300 hover:bg-red-600 hover:text-white transition-colors text-[10px] font-semibold" title="Pause auto-scraping">
                    Pause
                  </button>
                </div>
              </div>
            </td>
            <td class="py-3 px-4 text-right space-x-1">
              <button class="btn-preview-src px-2.5 py-1 rounded bg-surface-container text-xs text-primary hover:bg-surface-container-high font-semibold transition-colors" data-name="${this._escape(s.name)}" title="Dry-run Preview (D10)">
                Preview
              </button>
              <button class="btn-sync-src px-2.5 py-1 rounded bg-primary-container text-xs text-on-primary hover:bg-primary font-semibold shadow-xs transition-colors" data-name="${this._escape(s.name)}" title="Sync Now (D9)">
                Sync Now
              </button>
              <button class="btn-delete-src px-2 py-1 rounded text-xs text-error hover:bg-error-container font-semibold transition-colors" data-name="${this._escape(s.name)}" title="Delete Source">
                <span class="material-symbols-outlined text-[16px]">delete</span>
              </button>
            </td>
          `;

          // Event handlers
          tr.querySelector(".btn-preview-src").addEventListener("click", () => this.runPreview(s.name));
          tr.querySelector(".btn-sync-src").addEventListener("click", () => this.runSync(s.name));
          tr.querySelector(".btn-delete-src").addEventListener("click", () => this.deleteSource(s.name));

          const btnStart = tr.querySelector(".btn-start-row-timer");
          if (btnStart) btnStart.addEventListener("click", () => this.startRowTimer(s.name, tr));

          const btnCancel = tr.querySelector(".btn-cancel-row-timer");
          if (btnCancel) btnCancel.addEventListener("click", () => this.cancelRowTimer(s.name));

          const btnEdit = tr.querySelector(".btn-edit-row-timer");
          if (btnEdit) {
            btnEdit.addEventListener("click", () => {
              const ctrlDiv = tr.querySelector(`#row-ctrl-${safeName}`);
              const activeDiv = tr.querySelector(`#row-active-${safeName}`);
              if (ctrlDiv && activeDiv) {
                ctrlDiv.classList.toggle("hidden");
              }
            });
          }

          this.sourcesTableBody.appendChild(tr);

          // Automatically start countdown timer on load if enabled!
          if (isTimerActive) {
            this.startRowTimer(s.name, tr, sched, remaining);
          }
        });
      }

      await this.loadRuns();
    } catch (err) {
      console.error("Failed to load sources:", err);
    }
  }

  _safeId(name) {
    return String(name || "").replace(/[^a-zA-Z0-9_-]/g, "_");
  }

  _getSavedSchedules() {
    try {
      return JSON.parse(localStorage.getItem("zongovita_source_schedules") || "{}");
    } catch {
      return {};
    }
  }

  _saveSchedule(name, data) {
    try {
      const all = this._getSavedSchedules();
      all[name] = data;
      localStorage.setItem("zongovita_source_schedules", JSON.stringify(all));
    } catch (e) {
      console.warn("Could not save schedule:", e);
    }
  }

  _formatCountdown(totalSec) {
    const sec = Math.max(0, Math.floor(totalSec));
    const d = Math.floor(sec / 86400);
    const h = Math.floor((sec % 86400) / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d)}d : ${pad(h)}h : ${pad(m)}m : ${pad(s)}s`;
  }

  startRowTimer(sourceName, tr, existingSched = null, initialRemaining = null) {
    const safeName = this._safeId(sourceName);
    const rowEl = tr || document.querySelector(`#row-ctrl-${safeName}`)?.closest("tr");
    const daysInput = rowEl ? rowEl.querySelector(".row-timer-days") : null;
    const hoursInput = rowEl ? rowEl.querySelector(".row-timer-hours") : null;
    const minsInput = rowEl ? rowEl.querySelector(".row-timer-mins") : null;
    const secInput = rowEl ? rowEl.querySelector(".row-timer-sec") : null;
    const repeatCheck = rowEl ? rowEl.querySelector(".row-timer-repeat") : null;
    const ctrlDiv = document.querySelector(`#row-ctrl-${safeName}`);
    const activeDiv = document.querySelector(`#row-active-${safeName}`);
    const digitsSpan = activeDiv ? activeDiv.querySelector(".row-timer-digits") : null;

    let sched = existingSched;
    if (!sched) {
      const days = parseInt(daysInput ? daysInput.value : 0, 10) || 0;
      const hours = parseInt(hoursInput ? hoursInput.value : 0, 10) || 0;
      const mins = parseInt(minsInput ? minsInput.value : 0, 10) || 0;
      const secs = parseInt(secInput ? secInput.value : 0, 10) || 0;

      const calculatedSec = (days * 86400) + (hours * 3600) + (mins * 60) + secs;
      const totalSec = Math.max(5, calculatedSec > 0 ? calculatedSec : 10800);
      const repeat = repeatCheck ? repeatCheck.checked : true;

      sched = {
        days,
        hours,
        mins,
        secs,
        totalSec,
        repeat,
        enabled: true,
        nextRun: Date.now() + totalSec * 1000,
      };
      this._saveSchedule(sourceName, sched);
    } else {
      sched.enabled = true;
      if (!sched.nextRun || sched.nextRun <= Date.now()) {
        sched.nextRun = Date.now() + (sched.totalSec || 10800) * 1000;
      }
      this._saveSchedule(sourceName, sched);
    }

    const totalSec = sched.totalSec || 10800;
    const repeat = sched.repeat !== false;
    let remaining = initialRemaining !== null ? initialRemaining : totalSec;

    if (this.rowTimers[sourceName]?.intervalId) {
      clearInterval(this.rowTimers[sourceName].intervalId);
    }

    if (ctrlDiv) ctrlDiv.classList.add("hidden");
    if (activeDiv) activeDiv.classList.remove("hidden");
    if (digitsSpan) digitsSpan.textContent = this._formatCountdown(remaining);

    let isTriggering = false;

    const intervalId = setInterval(async () => {
      remaining -= 1;
      if (this.rowTimers[sourceName]) {
        this.rowTimers[sourceName].remaining = remaining;
      }
      const currentActive = document.querySelector(`#row-active-${safeName}`);
      const currentDigits = currentActive ? currentActive.querySelector(".row-timer-digits") : null;
      if (currentDigits && remaining > 0) {
        currentDigits.textContent = this._formatCountdown(remaining);
      }

      if (remaining <= 0) {
        if (isTriggering) return;
        isTriggering = true;

        if (currentDigits) currentDigits.textContent = "Syncing...";

        // Reset timer immediately for next cycle if repeating, or cancel
        if (sched && sched.repeat !== false) {
          remaining = totalSec;
          sched.nextRun = Date.now() + totalSec * 1000;
          this._saveSchedule(sourceName, sched);
          if (this.rowTimers[sourceName]) this.rowTimers[sourceName].remaining = remaining;
        } else {
          this.cancelRowTimer(sourceName);
        }

        try {
          await this.runSync(sourceName, false); // Automated sync: no blocking confirm dialog!
        } catch (err) {
          console.error("Auto recurring sync failed for", sourceName, err);
        } finally {
          isTriggering = false;
          const freshActive = document.querySelector(`#row-active-${safeName}`);
          const freshDigits = freshActive ? freshActive.querySelector(".row-timer-digits") : null;
          if (freshDigits && sched && sched.repeat !== false) {
            freshDigits.textContent = this._formatCountdown(remaining);
          }
        }
      }
    }, 1000);

    this.rowTimers[sourceName] = { intervalId, totalSec, repeat, remaining };
  }

  cancelRowTimer(sourceName) {
    if (this.rowTimers[sourceName]) {
      clearInterval(this.rowTimers[sourceName].intervalId);
      delete this.rowTimers[sourceName];
    }
    const sched = this._getSavedSchedules()[sourceName];
    if (sched) {
      sched.enabled = false;
      sched.nextRun = null;
      this._saveSchedule(sourceName, sched);
    }
    const safeName = this._safeId(sourceName);
    const ctrlDiv = document.querySelector(`#row-ctrl-${safeName}`);
    const activeDiv = document.querySelector(`#row-active-${safeName}`);
    if (ctrlDiv) ctrlDiv.classList.remove("hidden");
    if (activeDiv) activeDiv.classList.add("hidden");
  }

  async loadRuns() {
    if (!this.runsTableBody) return;
    try {
      const data = await api.listAdminRuns();
      const runs = data.runs || [];
      this.runsTableBody.innerHTML = "";

      if (runs.length === 0) {
        this.runsTableBody.innerHTML = `<tr><td colspan="6" class="py-4 text-center text-outline">No runs recorded yet.</td></tr>`;
        return;
      }

      runs.slice(0, 25).forEach((r) => {
        const tr = document.createElement("tr");
        tr.className = "hover:bg-surface-container-low transition-colors";
        const countsStr = r.counts ? `NEW: ${r.counts.new || 0} | CHG: ${r.counts.changed || 0} | UNCHG: ${r.counts.unchanged || 0} | REM: ${r.counts.removed || 0}` : "-";
        tr.innerHTML = `
          <td class="py-2.5 px-4 font-bold text-on-surface">${r.run_id}</td>
          <td class="py-2.5 px-4 text-primary">${this._escape(r.source)}</td>
          <td class="py-2.5 px-4 text-outline">${(r.started || "").slice(0, 19)}</td>
          <td class="py-2.5 px-4 text-on-surface">${countsStr}</td>
          <td class="py-2.5 px-4"><span class="px-2 py-0.5 rounded text-[11px] ${r.status === 'success' ? 'bg-emerald-500/15 text-emerald-700' : 'bg-amber-500/15 text-amber-700'}">${r.status}</span></td>
          <td class="py-2.5 px-4 text-outline truncate max-w-xs">${r.warning ? this._escape(r.warning) : "None"}</td>
        `;
        this.runsTableBody.appendChild(tr);
      });
    } catch (err) {
      console.warn("Could not load runs:", err);
    }
  }

  openAddSourceModal() {
    if (this.modalAddSource) {
      if (this.addSourceError) this.addSourceError.classList.add("hidden");
      this.modalAddSource.classList.remove("hidden");
    }
  }

  closeAddSourceModal() {
    if (this.modalAddSource) this.modalAddSource.classList.add("hidden");
  }

  async submitAddSource(e) {
    e.preventDefault();
    const name = document.getElementById("add-src-name").value.trim();
    const url = document.getElementById("add-src-url").value.trim();
    const depth = parseInt(document.getElementById("add-src-depth").value, 10);
    const limit = parseInt(document.getElementById("add-src-limit").value, 10);
    const include = document.getElementById("add-src-include").value.trim();
    const refresh = parseInt(document.getElementById("add-src-refresh").value, 10);

    const payload = {
      name,
      url,
      backend: "crawl4ai",
      limit,
      max_depth: depth,
      include_paths: include ? [include] : null,
      refresh_days: refresh,
      enabled: true,
      render: "auto",
    };

    try {
      await api.addAdminSource(payload);
      this.closeAddSourceModal();
      this.formAddSource.reset();
      await this.loadSources();
    } catch (err) {
      if (this.addSourceError) {
        this.addSourceError.textContent = err.message || "Failed to add source";
        this.addSourceError.classList.remove("hidden");
      }
    }
  }

  async runPreview(name) {
    if (!this.modalPreviewSource) return;
    this.previewModalTitle.textContent = `Dry-Run Preview: ${name}`;
    this.previewModalStatus.textContent = "Crawling Preview (D10)...";
    this.previewModalCounts.textContent = "";
    this.previewModalWarning.classList.add("hidden");
    this.previewModalLinks.innerHTML = "<li class='py-2 text-outline'>Executing dry run...</li>";
    this.modalPreviewSource.classList.remove("hidden");

    try {
      const res = await api.previewAdminSource(name);
      this.previewModalStatus.textContent = res.status || "Complete";
      const counts = res.counts || {};
      this.previewModalCounts.textContent = `NEW: ${counts.new || 0} | CHANGED: ${counts.changed || 0} | UNCHANGED: ${counts.unchanged || 0}`;

      if (res.warning) {
        this.previewModalWarning.textContent = res.warning;
        this.previewModalWarning.classList.remove("hidden");
      }

      this.previewModalLinks.innerHTML = "";
      const pages = res.discovered_pages || [];
      if (pages.length === 0) {
        this.previewModalLinks.innerHTML = "<li class='py-2 text-outline'>No seed pages returned.</li>";
      } else {
        pages.forEach((p) => {
          const li = document.createElement("li");
          li.className = "py-2 flex items-center justify-between gap-4";
          li.innerHTML = `
            <div class="truncate">
              <span class="font-bold text-on-surface">${this._escape(p.title || p.url)}</span>
              <span class="text-outline block text-[11px] truncate">${this._escape(p.url)}</span>
            </div>
            <span class="text-xs text-primary font-semibold shrink-0">${p.length} chars</span>
          `;
          this.previewModalLinks.appendChild(li);
        });
      }
    } catch (err) {
      this.previewModalStatus.textContent = "Error";
      this.previewModalLinks.innerHTML = `<li class='py-2 text-error font-semibold'>${this._escape(err.message)}</li>`;
    }
  }

  closePreviewModal() {
    if (this.modalPreviewSource) this.modalPreviewSource.classList.add("hidden");
  }

  async runSync(name, isManual = true) {
    if (this.syncingSources.has(name)) {
      this.showToast(`Sync for '${name}' is already in progress.`, "warning");
      return;
    }

    if (isManual) {
      if (!confirm(`Trigger live sync for source '${name}' now?`)) return;
    }

    this.syncingSources.add(name);
    this.showToast(`Starting live sync for '${name}'...`, "info");

    try {
      const res = await api.syncAdminSource(name);
      await Promise.allSettled([
        this.loadSources(),
        this.loadChanges(),
        this.loadReviewItems(),
        this.loadRuns(),
        this.loadDataCounts(),
      ]);

      if (res && (res.status === "removal_skipped" || res.warning || (res.counts && res.counts.crawled === 0))) {
        this.showToast(`Sync Notice (${name}): ${res.warning || "0 pages were crawled. The false-removal guard was triggered."}`, "warning");
      } else if (res && res.counts && (res.counts.changed > 0 || res.counts.staged_chunks > 0)) {
        this.showToast(`Sync Complete (${name}): ${res.counts.changed || 0} page(s) changed, ${res.counts.staged_chunks || 0} chunk(s) staged. Check Tab 2 (Changes) and Tab 3 (Review).`, "success");
      } else {
        this.showToast(`Sync Complete (${name}): Content is up to date.`, "info");
      }
    } catch (err) {
      this.showToast(`Sync trigger failed (${name}): ${err.message}`, "error");
    } finally {
      this.syncingSources.delete(name);
    }
  }

  async deleteSource(name) {
    if (!confirm(`Are you sure you want to delete source '${name}'?`)) return;
    try {
      await api.deleteAdminSource(name, true);
      this.showToast(`Deleted source '${name}'.`, "success");
      await this.loadSources();
    } catch (err) {
      this.showToast(`Delete failed: ${err.message}`, "error");
    }
  }

  // ---------------------------------------------------------------------------
  // 2. Changes Tab Logic
  // ---------------------------------------------------------------------------

  async loadChanges() {
    if (!this.changesList) return;
    try {
      const data = await api.listAdminChanges();
      const diffs = data.diffs || [];
      if (this.navChangesCount) this.navChangesCount.textContent = String(diffs.length);

      this.changesList.innerHTML = "";
      if (diffs.length === 0) {
        this.changesList.innerHTML = `<div class="p-4 text-center text-xs text-outline font-code">No diff snapshots recorded yet.</div>`;
        return;
      }

      diffs.forEach((df) => {
        const item = document.createElement("div");
        item.className = "p-3 rounded-lg bg-surface-container-low hover:bg-surface-container border border-outline-variant/30 cursor-pointer transition-colors space-y-1";
        item.innerHTML = `
          <div class="flex items-center justify-between text-xs font-semibold">
            <span class="text-primary font-code truncate max-w-[200px]">${this._escape(df.filename)}</span>
            <span class="text-outline text-[11px] font-code">${df.date}</span>
          </div>
          <div class="text-[11px] text-outline truncate">Source: <span class="font-bold text-on-surface">${this._escape(df.source)}</span></div>
        `;
        item.addEventListener("click", () => this.viewDiff(df.relative_path, df.filename));
        this.changesList.appendChild(item);
      });

      // Automatically display the latest diff
      if (diffs.length > 0) {
        this.viewDiff(diffs[0].relative_path, diffs[0].filename);
      }
    } catch (err) {
      console.warn("Could not load changes:", err);
    }
  }

  async viewDiff(relativePath, filename) {
    if (!this.diffViewerCode) return;
    this.diffViewerFilename.textContent = filename;
    this.diffViewerMeta.textContent = `Path: ${relativePath}`;
    this.diffViewerCode.textContent = "Loading diff...";

    try {
      const res = await api.getAdminDiff(relativePath);
      const lines = (res.diff || "").split("\n");
      const renderedHtml = lines
        .map((ln) => {
          if (ln.startsWith("+") && !ln.startsWith("+++")) {
            return `<span class="text-emerald-500 font-semibold">${this._escape(ln)}</span>`;
          } else if (ln.startsWith("-") && !ln.startsWith("---")) {
            return `<span class="text-red-500 font-semibold">${this._escape(ln)}</span>`;
          } else if (ln.startsWith("@@")) {
            return `<span class="text-sky-400 font-bold">${this._escape(ln)}</span>`;
          }
          return `<span class="text-on-surface">${this._escape(ln)}</span>`;
        })
        .join("\n");

      this.diffViewerCode.innerHTML = renderedHtml || "Empty diff.";
    } catch (err) {
      this.diffViewerCode.textContent = `Failed to load diff: ${err.message}`;
    }
  }

  // ---------------------------------------------------------------------------
  // 3. Review Queue Tab Logic (Web & PDF)
  // ---------------------------------------------------------------------------

  async loadReviewItems() {
    if (!this.reviewItemsContainer) return;
    try {
      const kindParam = this.currentReviewKind === "all" ? null : this.currentReviewKind;
      const data = await api.listAdminReviewItems(this.currentReviewStatus, kindParam);
      const items = data.items || [];
      if (this.navReviewCount && this.currentReviewStatus === "pending" && (!kindParam || kindParam === "all")) {
        this.navReviewCount.textContent = String(items.length);
      }
      if (this.reviewItemsCountBadge) {
        const kindLabel = kindParam ? `, ${kindParam.toUpperCase()}` : "";
        this.reviewItemsCountBadge.textContent = `${items.length} items (${this.currentReviewStatus}${kindLabel})`;
      }

      this.reviewItemsContainer.innerHTML = "";
      if (items.length === 0) {
        this.reviewItemsContainer.innerHTML = `
          <div class="p-8 text-center text-outline text-xs font-code">
            No items in review queue for status '${this.currentReviewStatus}'${kindParam ? ` and kind '${kindParam}'` : ""}.
          </div>
        `;
        return;
      }

      items.forEach((it) => {
        const card = document.createElement("div");
        card.className = "p-4 rounded-xl bg-surface-container-low border border-outline-variant/40 space-y-3";

        const isWeb = it.kind === "web";
        const kindBadge = isWeb
          ? `<span class="px-2 py-0.5 rounded text-[11px] font-code font-bold bg-sky-500/20 text-sky-600">WEB</span>`
          : `<span class="px-2 py-0.5 rounded text-[11px] font-code font-bold bg-purple-500/20 text-purple-600">PDF</span>`;

        const flagsHtml = (it.flags || [])
          .map((f) => `<span class="px-2 py-0.2 rounded text-[10px] bg-red-500/15 text-red-600 font-code font-bold">${this._escape(f)}</span>`)
          .join(" ");

        const hasDiff = it.diff_summary && (it.diff_summary.includes("@@") || it.diff_summary.includes("---") || it.diff_summary.includes("+++"));
        let previewHtml = "";
        let previewLabel = "Cleaned Markdown Preview";

        if (hasDiff) {
          const diffLines = (it.diff_summary || "").split("\n");
          let addCount = 0;
          let delCount = 0;
          const renderedDiff = diffLines
            .map((ln) => {
              if (ln.startsWith("+") && !ln.startsWith("+++")) {
                addCount++;
                return `<span class="text-emerald-500 font-semibold">${this._escape(ln)}</span>`;
              } else if (ln.startsWith("-") && !ln.startsWith("---")) {
                delCount++;
                return `<span class="text-red-500 font-semibold">${this._escape(ln)}</span>`;
              } else if (ln.startsWith("@@")) {
                return `<span class="text-sky-400 font-bold">${this._escape(ln)}</span>`;
              }
              return `<span class="text-on-surface">${this._escape(ln)}</span>`;
            })
            .join("\n");

          previewLabel = `Unified Diff <span class="ml-2 font-normal text-[10px]"><span class="text-emerald-500 font-bold">+${addCount}</span> <span class="text-red-500 font-bold">-${delCount}</span></span>`;
          previewHtml = renderedDiff;
        } else {
          const rawText = it.cleaned_markdown || it.diff_summary || "No cleaned content available.";
          previewHtml = this._escape(rawText.slice(0, 1500));
        }

        const sourceLabel = isWeb
          ? `URL: ${this._escape(it.url_or_page)}`
          : `Document: ${this._escape(it.page_title || it.url_or_page)}`;
        const openLinkText = isWeb ? "Open original" : "View PDF";

        card.innerHTML = `
          <div class="flex items-start justify-between gap-4">
            <div class="space-y-1 min-w-0">
              <div class="flex items-center gap-2 flex-wrap">
                ${kindBadge}
                <span class="text-sm font-bold text-on-surface">${this._escape(it.page_title || it.url_or_page)}</span>
                ${flagsHtml}
              </div>
              <div class="text-xs font-code text-outline truncate flex items-center gap-1">
                <span>${sourceLabel}</span>
                <a href="${this._escape(it.url_or_page)}" target="_blank" class="text-primary hover:underline flex items-center gap-0.5 ml-2 font-bold">
                  <span>${openLinkText}</span>
                  <span class="material-symbols-outlined text-[13px]">open_in_new</span>
                </a>
              </div>
            </div>
            <div class="flex items-center gap-2 shrink-0">
              <button class="btn-inspect-chunks px-2.5 py-1 rounded bg-surface-container text-xs text-on-surface hover:bg-surface-container-high font-semibold transition-colors" data-id="${it.item_id}">
                Inspect Chunks (${it.staged_chunks_count})
              </button>
              ${this.currentReviewStatus === 'pending' ? `
                <button class="btn-approve-item px-3 py-1 rounded bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-semibold shadow-xs transition-colors" data-id="${it.item_id}">
                  Approve
                </button>
                <button class="btn-reject-item px-3 py-1 rounded bg-error hover:bg-red-700 text-white text-xs font-semibold shadow-xs transition-colors" data-id="${it.item_id}">
                  Reject
                </button>
              ` : ''}
            </div>
          </div>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-3 pt-2 text-xs font-code border-t border-outline-variant/20">
            <div>
              <span class="text-outline text-[11px] block font-semibold mb-1">${isWeb ? "Raw Content Preview (Current Full Page)" : "Initial Extracted Content Preview"}</span>
              <div class="p-2.5 rounded bg-surface-container-lowest max-h-48 overflow-y-auto whitespace-pre-wrap select-text text-outline border border-outline-variant/30 leading-relaxed">${this._escape((it.raw_content_preview || "").slice(0, 1000))}</div>
            </div>
            <div>
              <span class="text-outline text-[11px] block font-semibold mb-1">${previewLabel}</span>
              <div class="p-2.5 rounded bg-surface-container-lowest max-h-48 overflow-y-auto whitespace-pre-wrap select-text text-on-surface border border-outline-variant/30 leading-relaxed font-code">${previewHtml}</div>
            </div>
          </div>
        `;

        // Card button events
        card.querySelector(".btn-inspect-chunks").addEventListener("click", () => this.inspectChunks(it.item_id));
        const btnApprove = card.querySelector(".btn-approve-item");
        if (btnApprove) btnApprove.addEventListener("click", () => this.approveItem(it.item_id));
        const btnReject = card.querySelector(".btn-reject-item");
        if (btnReject) btnReject.addEventListener("click", () => this.rejectItem(it.item_id));

        this.reviewItemsContainer.appendChild(card);
      });
    } catch (err) {
      console.warn("Could not load review items:", err);
    }
  }

  async inspectChunks(itemId) {
    try {
      const data = await api.getAdminReviewItem(itemId);
      const item = data.item || {};
      const chunks = data.chunks || [];
      this.currentInspectedChunks = chunks;
      this.currentInspectedItem = item;

      if (this.editChunkModalTitle) {
        this.editChunkModalTitle.textContent = item.page_title || `Review Item ${itemId}`;
      }
      if (this.editChunkModalSubtitle) {
        this.editChunkModalSubtitle.textContent = item.source_id || item.url_or_page || "";
      }

      if (chunks.length === 0) {
        // No staged chunks (e.g. contradiction conflict item)
        if (this.chunkSelectorContainer) this.chunkSelectorContainer.classList.add("hidden");
        if (this.editChunkTextareaWrapper) this.editChunkTextareaWrapper.classList.add("hidden");
        if (this.btnSaveEditChunk) this.btnSaveEditChunk.classList.add("hidden");
        if (this.conflictInspectionView) {
          this.conflictInspectionView.classList.remove("hidden");
          if (this.conflictReasonText) this.conflictReasonText.textContent = item.diff_summary || "Conflict detected";
          if (this.conflictPreviewText) this.conflictPreviewText.textContent = item.raw_content_preview || "No preview available.";
        }
        if (this.editChunkStatusNote) this.editChunkStatusNote.textContent = "Contradiction conflict exception item (0 staged chunks)";
        this.modalEditChunk.classList.remove("hidden");
        return;
      }

      // We have staged chunks
      if (this.conflictInspectionView) this.conflictInspectionView.classList.add("hidden");
      if (this.chunkSelectorContainer) this.chunkSelectorContainer.classList.remove("hidden");
      if (this.editChunkTextareaWrapper) this.editChunkTextareaWrapper.classList.remove("hidden");
      if (this.btnSaveEditChunk) this.btnSaveEditChunk.classList.remove("hidden");

      // Populate chunk selector dropdown
      if (this.inspectChunkSelect) {
        this.inspectChunkSelect.innerHTML = "";
        chunks.forEach((chk, idx) => {
          const opt = document.createElement("option");
          opt.value = chk.chunk_id;
          const label = chk.section_path || chk.section_title || `Chunk ${idx + 1}`;
          opt.textContent = `[${idx + 1}/${chunks.length}] ${label.slice(0, 45)}`;
          this.inspectChunkSelect.appendChild(opt);
        });
      }

      this._displayChunk(chunks[0]);
      this.modalEditChunk.classList.remove("hidden");
    } catch (err) {
      this.showToast(`Failed to load chunks: ${err.message}`, "error");
    }
  }

  _displayChunk(chunk) {
    if (!chunk) return;
    this.editingChunkId = chunk.chunk_id;
    if (this.editChunkTextarea) {
      this.editChunkTextarea.value = chunk.content || chunk.text || "";
    }
    if (this.inspectChunkBadges) {
      const tokens = chunk.tokens_estimate || Math.round((chunk.content || "").length / 4);
      const role = chunk.chunk_role || "general";
      const status = chunk.verification_status || chunk.status || "staged";
      const isVerified = status === "verified" || status === "approved";
      const isRejected = status === "rejected";
      const statusBadge = isVerified
        ? `<span class="px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-600 font-code text-[11px] font-bold uppercase">VERIFIED</span>`
        : isRejected
        ? `<span class="px-2 py-0.5 rounded bg-red-500/20 text-red-600 font-code text-[11px] font-bold uppercase">REJECTED</span>`
        : `<span class="px-2 py-0.5 rounded bg-amber-500/20 text-amber-600 font-code text-[11px] font-bold uppercase">PENDING / STAGED</span>`;
      const anchor = chunk.heading_anchor ? `#${chunk.heading_anchor}` : "";
      this.inspectChunkBadges.innerHTML = `
        ${statusBadge}
        <span class="px-2 py-0.5 rounded bg-surface-container-high font-code text-[11px] text-primary font-semibold">role: ${this._escape(role)}</span>
        <span class="px-2 py-0.5 rounded bg-surface-container font-code text-[11px] text-outline">~${tokens} tokens</span>
        ${anchor ? `<span class="px-2 py-0.5 rounded bg-surface-container font-code text-[11px] text-outline">${this._escape(anchor)}</span>` : ""}
      `;
    }
    if (this.editChunkStatusNote) {
      const status = chunk.verification_status || chunk.status || "staged";
      this.editChunkStatusNote.textContent = `Chunk ID: ${chunk.chunk_id} • Status: ${status.toUpperCase()}`;
    }
  }

  closeEditChunkModal() {
    if (this.modalEditChunk) this.modalEditChunk.classList.add("hidden");
  }

  async saveEditChunk() {
    if (!this.editingChunkId) return;
    const newContent = this.editChunkTextarea.value;
    try {
      await api.editAdminReviewChunk(this.editingChunkId, newContent);
      if (this.currentInspectedChunks) {
        const found = this.currentInspectedChunks.find((c) => c.chunk_id === this.editingChunkId);
        if (found) found.content = newContent;
      }
      this.showToast("Chunk edits saved successfully.", "success");
      if (this.editChunkStatusNote) {
        this.editChunkStatusNote.textContent = `Chunk saved at ${new Date().toLocaleTimeString()}`;
      }
      await this.loadReviewItems();
    } catch (err) {
      this.showToast(`Failed to edit chunk: ${err.message}`, "error");
    }
  }

  async approveItem(itemId) {
    try {
      await api.approveAdminReviewItem(itemId);
      this.showToast(`Approved item #${itemId}.`, "success");
      await this.loadReviewItems();
      await this.loadDataCounts();
    } catch (err) {
      this.showToast(`Approval failed: ${err.message}`, "error");
    }
  }

  async rejectItem(itemId) {
    const reason = prompt("Enter rejection reason (will remember content hash to avoid re-crawl):");
    if (reason === null) return;
    try {
      await api.rejectAdminReviewItem(itemId, reason);
      this.showToast(`Rejected item #${itemId}.`, "info");
      await this.loadReviewItems();
    } catch (err) {
      this.showToast(`Rejection failed: ${err.message}`, "error");
    }
  }

  async bulkApproveUnflagged() {
    if (!confirm("Bulk approve all unflagged pending review items (Decision D4)?")) return;
    try {
      const res = await api.bulkApproveAdminUnflagged();
      this.showToast(`Bulk approval complete: ${res.approved_items_count} items approved, ${res.indexed_chunks_count} chunks indexed.`, "success");
      await this.loadReviewItems();
      await this.loadDataCounts();
    } catch (err) {
      this.showToast(`Bulk approve failed: ${err.message}`, "error");
    }
  }

  async bulkApproveAll() {
    if (!confirm("Force approve ALL pending review items (including flagged items)?")) return;
    try {
      const res = await api.bulkApproveAdminAll();
      this.showToast(`Bulk approval complete: ${res.approved_items_count} items approved, ${res.indexed_chunks_count} chunks indexed.`, "success");
      await this.loadReviewItems();
      await this.loadDataCounts();
    } catch (err) {
      this.showToast(`Bulk approve failed: ${err.message}`, "error");
    }
  }

  // ---------------------------------------------------------------------------
  // 4. Data & Danger Zone Logic
  // ---------------------------------------------------------------------------

  async loadDataCounts() {
    try {
      const data = await api.getAdminDataCounts();
      if (this.metricWebKb) this.metricWebKb.textContent = Number(data.web_rules_knowledge_base || 0).toLocaleString();
      if (this.metricPdfKb) this.metricPdfKb.textContent = Number(data.pdf_knowledge_base || 0).toLocaleString();
      if (this.metricReviewPending) this.metricReviewPending.textContent = Number(data.review_queue?.pending || 0).toLocaleString();
      if (this.metricCrawlPages) this.metricCrawlPages.textContent = Number(data.crawl_pages?.active || 0).toLocaleString();
    } catch (err) {
      console.warn("Could not load data counts:", err);
    }
  }

  openClearModal() {
    if (this.modalClearChunks) {
      this.inputClearConfirm.value = "";
      this.btnSubmitClear.disabled = true;
      if (this.clearModalError) this.clearModalError.classList.add("hidden");
      this.modalClearChunks.classList.remove("hidden");
    }
  }

  closeClearModal() {
    if (this.modalClearChunks) this.modalClearChunks.classList.add("hidden");
  }

  async submitClearChunks() {
    const token = this.inputClearConfirm.value.trim();
    if (token !== "CLEAR") return;

    const includeWeb = this.checkboxIncludeWeb ? this.checkboxIncludeWeb.checked : false;

    try {
      await api.clearAllChunks("CLEAR", {
        reason: "admin_ui_purge",
        backup: true,
        include_web: includeWeb,
      });
      this.closeClearModal();
      this.showToast("Purge completed successfully with automated backup created.", "success");
      await this.loadDataCounts();
      await this.loadSources();
    } catch (err) {
      if (this.clearModalError) {
        this.clearModalError.textContent = err.message || "Purge failed";
        this.clearModalError.classList.remove("hidden");
      }
    }
  }

  // ---------------------------------------------------------------------------
  // 5. RBAC Custom Roles Logic
  // ---------------------------------------------------------------------------

  async loadRoles() {
    if (!this.adminRolesContainer) return;
    try {
      const roles = await api.getRoles();
      if (this.rolesCountBadge) this.rolesCountBadge.textContent = `${roles.length} roles`;
      this.adminRolesContainer.innerHTML = "";

      roles.forEach((r) => {
        const chip = document.createElement("div");
        chip.className = "flex items-center gap-1.5 px-3 py-1 rounded bg-surface-container text-xs font-semibold text-on-surface border border-outline-variant/40";
        chip.innerHTML = `
          <span>${this._escape(r.name)}</span>
          <button class="btn-del-role text-outline hover:text-error ml-1" data-name="${this._escape(r.name)}">
            <span class="material-symbols-outlined text-[14px]">close</span>
          </button>
        `;
        chip.querySelector(".btn-del-role").addEventListener("click", () => this.deleteRole(r.name));
        this.adminRolesContainer.appendChild(chip);
      });
    } catch (err) {
      console.warn("Could not load roles:", err);
    }
  }

  async submitAddRole(e) {
    e.preventDefault();
    const name = this.newRoleNameInput.value.trim();
    const desc = this.newRoleDescInput.value.trim();
    if (!name) return;

    try {
      await api.createRole(name, desc);
      this.newRoleNameInput.value = "";
      this.newRoleDescInput.value = "";
      this.showToast(`Role '${name}' created successfully.`, "success");
      await this.loadRoles();
    } catch (err) {
      this.showToast(`Failed to add role: ${err.message}`, "error");
    }
  }

  async deleteRole(roleName) {
    if (!confirm(`Delete custom role '${roleName}'?`)) return;
    try {
      await api.deleteRole(roleName);
      this.showToast(`Deleted role '${roleName}'.`, "info");
      await this.loadRoles();
    } catch (err) {
      this.showToast(`Failed to delete role: ${err.message}`, "error");
    }
  }

  // ---------------------------------------------------------------------------
  // 5. Timed Scrape Scheduler Logic
  // ---------------------------------------------------------------------------

  startCountdownScrape() {
    const sourceName = this.timedScrapeSourceSelect ? this.timedScrapeSourceSelect.value : "";
    if (!sourceName) {
      this.showToast("Please select a target web source for the timed scrape.", "warning");
      return;
    }

    const sec = parseInt(this.timedScrapeDelayInput.value, 10) || 30;
    if (sec < 3) {
      this.showToast("Please enter a delay of at least 3 seconds.", "warning");
      return;
    }

    if (this.scrapeTimerInterval) {
      clearInterval(this.scrapeTimerInterval);
    }

    this.scrapeTimerTotal = sec;
    let remaining = sec;

    if (this.countdownTargetSourceName) this.countdownTargetSourceName.textContent = sourceName;
    if (this.countdownSecondsRemaining) this.countdownSecondsRemaining.textContent = String(remaining);
    if (this.liveCountdownBanner) this.liveCountdownBanner.classList.remove("hidden");
    if (this.countdownStatusIndicator) {
      this.countdownStatusIndicator.classList.remove("hidden");
      this.countdownStatusIndicator.classList.add("flex");
    }
    if (this.btnStartCountdown) this.btnStartCountdown.classList.add("hidden");
    if (this.btnCancelCountdown) this.btnCancelCountdown.classList.remove("hidden");

    const updateDisplay = () => {
      const mins = Math.floor(remaining / 60);
      const secs = remaining % 60;
      const formatted = `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
      if (this.liveCountdownDigits) this.liveCountdownDigits.textContent = formatted;
      if (this.countdownSecondsRemaining) this.countdownSecondsRemaining.textContent = String(remaining);
      if (this.countdownProgressBar) {
        const pct = Math.max(0, Math.min(100, (remaining / this.scrapeTimerTotal) * 100));
        this.countdownProgressBar.style.width = `${pct}%`;
      }
    };

    updateDisplay();

    this.scrapeTimerInterval = setInterval(async () => {
      remaining -= 1;
      updateDisplay();

      if (remaining <= 0) {
        clearInterval(this.scrapeTimerInterval);
        this.scrapeTimerInterval = null;

        if (this.liveCountdownDigits) this.liveCountdownDigits.textContent = "00:00";
        if (this.liveCountdownBanner) {
          this.liveCountdownBanner.classList.add("ring-2", "ring-emerald-500");
        }
        if (this.countdownSecondsRemaining) {
          this.countdownSecondsRemaining.parentElement.innerHTML = `<span class="text-emerald-400 font-bold">Countdown complete! Initiating scrape...</span>`;
        }

        try {
          await api.triggerAdminSync(sourceName);
          this.showToast(`Timed scrape initiated for '${sourceName}'.`, "success");
        } catch (err) {
          this.showToast(`Timed scrape trigger error: ${err.message}`, "error");
        }

        setTimeout(() => {
          this.stopCountdownScrape();
          this.loadSources();
          this.loadChanges();
          this.loadReviewItems();
        }, 3000);
      }
    }, 1000);
  }

  stopCountdownScrape() {
    if (this.scrapeTimerInterval) {
      clearInterval(this.scrapeTimerInterval);
      this.scrapeTimerInterval = null;
    }
    if (this.liveCountdownBanner) {
      this.liveCountdownBanner.classList.add("hidden");
      this.liveCountdownBanner.classList.remove("ring-2", "ring-emerald-500");
    }
    if (this.countdownStatusIndicator) {
      this.countdownStatusIndicator.classList.add("hidden");
      this.countdownStatusIndicator.classList.remove("flex");
    }
    if (this.btnStartCountdown) this.btnStartCountdown.classList.remove("hidden");
    if (this.btnCancelCountdown) this.btnCancelCountdown.classList.add("hidden");
  }

  // ---------------------------------------------------------------------------
  // 6. Admin Document Role Permissions (RBAC) & Upload
  // ---------------------------------------------------------------------------

  async handleAdminPdfUpload(e) {
    e.preventDefault();
    const file = this.adminPdfUploadInput?.files?.[0];
    if (!file) {
      this.showToast("Please select a PDF file to upload.", "warning");
      return;
    }

    const formData = new FormData();
    formData.append("file", file);
    formData.append("allowed_roles", JSON.stringify(["all"]));

    if (this.adminPdfUploadStatus) {
      this.adminPdfUploadStatus.classList.remove("hidden");
      this.adminPdfUploadStatus.innerHTML = `
        <div class="flex items-center gap-2 text-primary font-semibold">
          <span class="material-symbols-outlined text-[18px] animate-spin">sync</span>
          <span>Uploading and processing "${this._escape(file.name)}"... This may take a moment.</span>
        </div>
      `;
    }
    if (this.adminPdfUploadBtn) this.adminPdfUploadBtn.disabled = true;

    try {
      const res = await fetch("/documents/upload", {
        method: "POST",
        body: formData,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Upload failed");

      if (this.adminPdfUploadStatus) {
        this.adminPdfUploadStatus.innerHTML = `
          <div class="flex items-center gap-2 text-emerald-600 font-semibold">
            <span class="material-symbols-outlined text-[18px]">check_circle</span>
            <span>Successfully ingested "${this._escape(file.name)}" (Doc ID: ${this._escape(data.doc_id || "")}). Document is now configured below.</span>
          </div>
        `;
      }
      if (this.adminPdfUploadInput) this.adminPdfUploadInput.value = "";
      await this.loadAdminDocRoles();
      await this.loadDataCounts();
    } catch (err) {
      if (this.adminPdfUploadStatus) {
        this.adminPdfUploadStatus.innerHTML = `
          <div class="flex items-center gap-2 text-error font-semibold">
            <span class="material-symbols-outlined text-[18px]">error</span>
            <span>Upload failed: ${this._escape(err.message)}</span>
          </div>
        `;
      }
    } finally {
      if (this.adminPdfUploadBtn) this.adminPdfUploadBtn.disabled = false;
    }
  }

  async loadAdminDocRoles() {
    if (!this.adminDocRolesTableBody) return;
    try {
      const data = await api.listDocuments();
      const docs = data.documents || [];
      this.adminDocRolesTableBody.innerHTML = "";

      if (docs.length === 0) {
        this.adminDocRolesTableBody.innerHTML = `
          <tr>
            <td colspan="5" class="py-8 text-center text-outline font-code text-xs">
              No PDF documents ingested yet. Upload documents from Diagnostic Chat or Documents tab.
            </td>
          </tr>
        `;
        return;
      }

      docs.forEach((doc) => {
        const tr = document.createElement("tr");
        tr.className = "hover:bg-surface-container-low transition-colors";

        const roles = doc.allowed_roles || ["all"];
        const isAll = roles.includes("all") || roles.includes("*") || roles.length === 0;

        let rolesHtml = "";
        if (isAll) {
          rolesHtml = `<span class="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-700 font-code font-bold text-[11px]">All Roles (Public)</span>`;
        } else {
          rolesHtml = roles
            .map((r) => `<span class="px-2 py-0.5 rounded bg-surface-container font-code font-semibold text-[11px] text-primary">${this._escape(r)}</span>`)
            .join(" ");
        }

        tr.innerHTML = `
          <td class="py-3 px-4 font-semibold text-on-surface flex items-center gap-2">
            <span class="material-symbols-outlined text-red-500 text-[18px]">picture_as_pdf</span>
            <span class="truncate max-w-xs" title="${this._escape(doc.filename)}">${this._escape(doc.filename)}</span>
          </td>
          <td class="py-3 px-4 font-code text-xs text-outline">${this._escape(doc.doc_id.slice(0, 10))}...</td>
          <td class="py-3 px-4 font-code text-xs font-bold text-on-surface">${doc.chunk_count ?? doc.chunks_count ?? "-"}</td>
          <td class="py-3 px-4 flex flex-wrap gap-1 items-center">${rolesHtml}</td>
          <td class="py-3 px-4 text-right">
            <div class="flex items-center justify-end gap-2">
              <button class="btn-edit-doc-roles px-3 py-1 rounded bg-surface-container hover:bg-surface-container-high text-xs text-primary font-semibold transition-colors shadow-xs" data-id="${doc.doc_id}">
                Edit Permissions
              </button>
              <button class="btn-delete-doc px-2.5 py-1 rounded bg-red-500/10 hover:bg-red-500/20 text-xs text-error font-semibold transition-colors shadow-xs flex items-center gap-1" data-id="${doc.doc_id}" title="Permanently delete document, chunks, and embeddings">
                <span class="material-symbols-outlined text-[14px]">delete</span>
                <span>Delete</span>
              </button>
            </div>
          </td>
        `;

        tr.querySelector(".btn-edit-doc-roles").addEventListener("click", () => this.openAdminDocRoleModal(doc));
        tr.querySelector(".btn-delete-doc").addEventListener("click", () => this.deleteAdminDocument(doc));
        this.adminDocRolesTableBody.appendChild(tr);
      });
    } catch (err) {
      console.warn("Could not load admin document roles:", err);
    }
  }

  async openAdminDocRoleModal(doc) {
    this.currentAdminEditingDocId = doc.doc_id;
    if (this.adminDocRoleModalFilename) this.adminDocRoleModalFilename.textContent = doc.filename;
    if (this.adminDocRoleModalDocId) this.adminDocRoleModalDocId.textContent = `Doc ID: ${doc.doc_id}`;

    if (!this.allLoadedRoles || this.allLoadedRoles.length === 0) {
      try {
        this.allLoadedRoles = await api.getRoles();
      } catch {}
    }

    if (this.adminDocRoleCheckboxes) {
      this.adminDocRoleCheckboxes.innerHTML = "";
      const currentRoles = new Set(doc.allowed_roles || ["all"]);
      const allChecked = currentRoles.has("all") || currentRoles.has("*");

      // All roles checkbox
      const commonDiv = document.createElement("label");
      commonDiv.className = "flex items-center gap-2.5 p-2 rounded bg-surface-container hover:bg-surface-container-high cursor-pointer select-none border border-outline-variant/40";
      commonDiv.innerHTML = `
        <input type="checkbox" value="all" ${allChecked ? "checked" : ""} class="accent-primary w-4 h-4 cursor-pointer" />
        <div>
          <span class="text-xs font-bold text-primary block">Common to All Roles (all)</span>
          <span class="text-[11px] text-outline block">Accessible by any authenticated user regardless of their role.</span>
        </div>
      `;
      this.adminDocRoleCheckboxes.appendChild(commonDiv);

      // Defined roles
      (this.allLoadedRoles || []).forEach((r) => {
        if (r.name.toLowerCase() === "admin") return;
        const isChecked = currentRoles.has(r.name);
        const roleDiv = document.createElement("label");
        roleDiv.className = "flex items-center gap-2.5 p-2 rounded bg-surface-container-low hover:bg-surface-container cursor-pointer select-none border border-outline-variant/30";
        roleDiv.innerHTML = `
          <input type="checkbox" value="${this._escape(r.name)}" ${isChecked ? "checked" : ""} class="accent-primary w-4 h-4 cursor-pointer" />
          <div>
            <span class="text-xs font-semibold text-on-surface block">${this._escape(r.name)}</span>
            ${r.description ? `<span class="text-[11px] text-outline block">${this._escape(r.description)}</span>` : ""}
          </div>
        `;
        this.adminDocRoleCheckboxes.appendChild(roleDiv);
      });

      const allCb = commonDiv.querySelector("input");
      const otherCbs = this.adminDocRoleCheckboxes.querySelectorAll("input:not([value='all'])");

      if (allCb) {
        allCb.addEventListener("change", () => {
          if (allCb.checked) {
            otherCbs.forEach(cb => cb.checked = false);
          }
        });
      }

      otherCbs.forEach(cb => {
        cb.addEventListener("change", () => {
          if (cb.checked && allCb) {
            allCb.checked = false;
          }
        });
      });
    }

    if (this.modalAdminEditDocRoles) this.modalAdminEditDocRoles.classList.remove("hidden");
  }

  closeAdminDocRoleModal() {
    if (this.modalAdminEditDocRoles) this.modalAdminEditDocRoles.classList.add("hidden");
    this.currentAdminEditingDocId = null;
  }

  async saveAdminDocRoles() {
    if (!this.currentAdminEditingDocId) return;
    if (!this.adminDocRoleCheckboxes) return;

    const checked = Array.from(
      this.adminDocRoleCheckboxes.querySelectorAll("input[type='checkbox']:checked")
    ).map(cb => cb.value);

    const rolesToSave = checked.length > 0 ? checked : ["all"];

    try {
      await api.updateDocumentRoles(this.currentAdminEditingDocId, rolesToSave);
      this.closeAdminDocRoleModal();
      await this.loadAdminDocRoles();
      this.showToast(`Updated document role access to: [${rolesToSave.join(", ")}].`, "success");
    } catch (err) {
      this.showToast(`Failed to update document roles: ${err.message}`, "error");
    }
  }

  async deleteAdminDocument(doc) {
    if (!confirm(`Are you sure you want to permanently delete document "${doc.filename}"?\n\nThis will remove the document, all extracted chunks, vector embeddings, and graph connections.`)) {
      return;
    }
    try {
      await api.deleteDocument(doc.doc_id);
      this.showToast(`Permanently deleted document "${doc.filename}".`, "success");
      await this.loadAdminDocRoles();
      await this.loadReviewItems();
      await this.loadDataCounts();
    } catch (err) {
      this.showToast(`Failed to delete document: ${err.message}`, "error");
    }
  }

  // Helper
  _escape(str) {
    if (!str) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  showToast(message, type = "info") {
    let toast = document.getElementById("admin-global-toast");
    if (!toast) {
      toast = document.createElement("div");
      toast.id = "admin-global-toast";
      document.body.appendChild(toast);
    }
    const bgMap = {
      success: "bg-emerald-600 text-white",
      error: "bg-rose-600 text-white",
      warning: "bg-amber-600 text-white",
      info: "bg-slate-800 text-white border border-slate-700",
    };
    const iconMap = {
      success: "check_circle",
      error: "error",
      warning: "warning",
      info: "info",
    };
    toast.className = `fixed bottom-5 right-5 z-50 flex items-center gap-2.5 px-4 py-3 rounded-lg shadow-2xl text-xs font-semibold transition-all transform duration-300 pointer-events-auto ${bgMap[type] || bgMap.info}`;
    toast.innerHTML = `
      <span class="material-symbols-outlined text-[18px]">${iconMap[type] || "info"}</span>
      <span>${this._escape(message)}</span>
    `;
    requestAnimationFrame(() => {
      toast.classList.remove("translate-y-10", "opacity-0");
    });
    clearTimeout(this._toastTimeout);
    this._toastTimeout = setTimeout(() => {
      toast.classList.add("translate-y-10", "opacity-0");
    }, 4500);
  }
}

// Instantiate on load
document.addEventListener("DOMContentLoaded", () => {
  window.adminPage = new AdminPage();
  window.adminPage.init();
});
