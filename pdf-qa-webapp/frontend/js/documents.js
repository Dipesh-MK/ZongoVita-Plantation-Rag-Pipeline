/**
 * Documents module: handles upload, drag-and-drop, SSE live ingestion progress,
 * revision confirmation modal, and document repository listing.
 */

import { api } from "./api.js";

export class DocumentsController {
  constructor(app) {
    this.app = app;
    this.documents = [];
    this.currentStagedRevision = null;

    // DOM Elements
    this.uploadZoneEl = document.getElementById("upload-zone");
    this.uploadInputEl = document.getElementById("upload-input");
    this.progressCardEl = document.getElementById("active-progress-card");
    this.progressFilenameEl = document.getElementById("progress-filename");
    this.progressPctEl = document.getElementById("progress-pct");
    this.progressBarEl = document.getElementById("progress-bar-fill");
    this.progressMsgEl = document.getElementById("progress-message");
    this.documentsTableBodyEl = document.getElementById("documents-table-body");
    this.documentsCountBadgeEl = document.getElementById("documents-count-badge");
    this.sidebarDocsCountEl = document.getElementById("sidebar-docs-count");

    // Revision Modal Elements
    this.revisionModalEl = document.getElementById("revision-modal");
    this.revisionModalCloseBtnEl = document.getElementById("revision-modal-close-btn");
    this.revisionSimilarityScoreEl = document.getElementById("revision-similarity-score");
    this.revisionExistingNameEl = document.getElementById("revision-existing-name");
    this.revisionIncomingNameEl = document.getElementById("revision-incoming-name");
    this.revisionKeepBothBtnEl = document.getElementById("revision-keep-both-btn");
    this.revisionReplaceBtnEl = document.getElementById("revision-replace-btn");

    // Document Viewer Modal Elements
    this.viewerModalEl = document.getElementById("document-viewer-modal");
    this.viewerTitleEl = document.getElementById("doc-viewer-title");
    this.viewerMetaEl = document.getElementById("doc-viewer-meta");
    this.viewerIframeEl = document.getElementById("doc-viewer-iframe");
    this.viewerNewTabBtnEl = document.getElementById("doc-viewer-newtab-btn");
    this.viewerCloseBtnEl = document.getElementById("doc-viewer-close-btn");

    this._bindEvents();
  }

  _bindEvents() {
    // Document Viewer Modal close
    if (this.viewerCloseBtnEl) {
      this.viewerCloseBtnEl.addEventListener("click", () => this.closeDocumentViewer());
    }
    if (this.viewerModalEl) {
      this.viewerModalEl.addEventListener("click", (e) => {
        if (e.target === this.viewerModalEl) this.closeDocumentViewer();
      });
    }

    // File Input
    if (this.uploadInputEl) {
      this.uploadInputEl.addEventListener("change", (e) => {
        const file = e.target.files && e.target.files[0];
        if (file) this.uploadFile(file);
      });
    }

    // Drag and Drop
    if (this.uploadZoneEl) {
      this.uploadZoneEl.addEventListener("click", () => {
        if (this.uploadInputEl) this.uploadInputEl.click();
      });

      this.uploadZoneEl.addEventListener("dragover", (e) => {
        e.preventDefault();
        this.uploadZoneEl.classList.add("bg-surface-container-low", "border-primary");
      });

      this.uploadZoneEl.addEventListener("dragleave", (e) => {
        e.preventDefault();
        this.uploadZoneEl.classList.remove("bg-surface-container-low", "border-primary");
      });

      this.uploadZoneEl.addEventListener("drop", (e) => {
        e.preventDefault();
        this.uploadZoneEl.classList.remove("bg-surface-container-low", "border-primary");
        const file = e.dataTransfer.files && e.dataTransfer.files[0];
        if (file) this.uploadFile(file);
      });
    }

    // Revision Modal Actions
    if (this.revisionModalCloseBtnEl) {
      this.revisionModalCloseBtnEl.addEventListener("click", () => this.handleRevisionDecision("reject"));
    }
    if (this.revisionKeepBothBtnEl) {
      this.revisionKeepBothBtnEl.addEventListener("click", () => this.handleRevisionDecision("force_new"));
    }
    if (this.revisionReplaceBtnEl) {
      this.revisionReplaceBtnEl.addEventListener("click", () => this.handleRevisionDecision("supersede"));
    }
  }

  async init() {
    await this.loadDocuments();
  }

  async loadDocuments() {
    try {
      const data = await api.listDocuments();
      this.documents = data.documents || [];
      this.renderDocumentsTable();
      this.updateCounts();
    } catch (err) {
      console.error("Failed to load documents:", err);
    }
  }

  updateCounts() {
    const total = this.documents.length;
    const text = `${total} PDF${total === 1 ? "" : "s"}`;
    if (this.documentsCountBadgeEl) {
      this.documentsCountBadgeEl.textContent = `${total} Ingested`;
    }
    if (this.sidebarDocsCountEl) {
      this.sidebarDocsCountEl.textContent = text;
    }
    if (this.app?.chat?.updateDocumentCountBadge) {
      this.app.chat.updateDocumentCountBadge();
    }
  }

  renderDocumentsTable() {
    if (!this.documentsTableBodyEl) return;
    this.documentsTableBodyEl.innerHTML = "";

    if (this.documents.length === 0) {
      this.documentsTableBodyEl.innerHTML = `
        <tr>
          <td colspan="6" class="py-8 text-center text-outline font-body-md">
            No documents ingested yet. Drop an industrial PDF manual above to begin.
          </td>
        </tr>
      `;
      return;
    }

    this.documents.forEach((doc) => {
      const tr = document.createElement("tr");
      tr.className = "hover:bg-surface-container-low transition-colors group cursor-pointer";

      const uploadedDate = doc.uploaded_at
        ? new Date(doc.uploaded_at).toLocaleDateString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })
        : "Unknown";

      const isSuperseded = doc.status === "superseded";

      tr.innerHTML = `
        <td class="py-space-md px-space-lg">
          <div class="flex items-center gap-space-sm">
            <div class="w-8 h-8 rounded-DEFAULT ${isSuperseded ? "bg-surface-container text-outline" : "bg-surface-container-high text-primary"} flex items-center justify-center shrink-0">
              <span class="material-symbols-outlined text-[18px]">picture_as_pdf</span>
            </div>
            <div>
              <span class="font-headline-sm text-headline-sm text-on-surface group-hover:text-primary transition-colors block">
                ${this._escapeHtml(doc.filename)}
              </span>
              <span class="font-code-sm text-code-sm text-outline">
                Doc ID: ${doc.doc_id.slice(0, 8)}... • v${doc.version}
              </span>
            </div>
          </div>
        </td>
        <td class="py-space-md px-space-md">
          <span class="font-code-sm text-code-sm px-2 py-0.5 rounded-DEFAULT ${doc.doc_type === 'scanned' ? 'bg-orange-500/10 text-orange-400 border border-orange-500/30' : 'bg-surface-container text-on-surface'}">
            ${doc.doc_type === 'scanned' ? 'Scanned' : 'Digital PDF'}
          </span>
        </td>
        <td class="py-space-md px-space-md">
          ${
            isSuperseded
              ? `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-DEFAULT bg-surface-container text-outline font-label-sm text-label-sm font-code-sm">
                   Superseded
                 </span>`
              : `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-DEFAULT bg-surface-container text-secondary font-label-sm text-label-sm font-code-sm">
                   <span class="material-symbols-outlined text-[13px]">verified</span>
                   Active
                 </span>`
          }
        </td>
        <td class="py-space-md px-space-md text-right font-code-sm text-code-sm text-on-surface">
          ${doc.chunk_count || "—"} chunks
        </td>
        <td class="py-space-md px-space-md font-code-sm text-code-sm text-outline">
          ${uploadedDate}
        </td>
        <td class="py-space-md px-space-lg text-right">
          <div class="flex items-center justify-end gap-space-xs">
            <button class="review-doc-btn p-1.5 hover:text-primary hover:bg-surface-container text-outline rounded-DEFAULT transition-colors" title="Review Chunks" type="button">
              <span class="material-symbols-outlined text-[20px]">rate_review</span>
            </button>
            <button class="view-doc-btn p-1.5 hover:text-primary hover:bg-surface-container text-outline rounded-DEFAULT transition-colors" title="View Document PDF" type="button">
              <span class="material-symbols-outlined text-[20px]">visibility</span>
            </button>
          </div>
        </td>
      `;

      const reviewBtn = tr.querySelector(".review-doc-btn");
      if (reviewBtn) {
        reviewBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          this.app?.switchView("review-queue");
        });
      }

      const viewBtn = tr.querySelector(".view-doc-btn");
      if (viewBtn) {
        viewBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          this.openDocumentViewer(doc);
        });
      }

      tr.addEventListener("click", () => {
        this.openDocumentViewer(doc);
      });

      this.documentsTableBodyEl.appendChild(tr);
    });
  }

  openDocumentViewer(doc, page = 1, snippet = "", secTitle = "") {
    if (!this.viewerModalEl) {
      this.viewerModalEl = document.getElementById("document-viewer-modal");
      this.viewerTitleEl = document.getElementById("doc-viewer-title");
      this.viewerMetaEl = document.getElementById("doc-viewer-meta");
      this.viewerIframeEl = document.getElementById("doc-viewer-iframe");
      this.viewerNewTabBtnEl = document.getElementById("doc-viewer-newtab-btn");
      this.viewerCloseBtnEl = document.getElementById("doc-viewer-close-btn");
    }
    if (!this.viewerModalEl) return;
    const pNum = Math.max(1, Number(page || 1));
    const rawUrl = api.getDocumentFileUrl(doc.doc_id);
    const fileUrl = `${rawUrl}#page=${pNum}`;

    if (this.viewerTitleEl) {
      this.viewerTitleEl.textContent = doc.filename || doc.doc_title || "Document Viewer";
    }
    if (this.viewerMetaEl) {
      const pageInfo = `Page ${pNum}`;
      const secInfo = secTitle ? ` • ${secTitle}` : "";
      this.viewerMetaEl.textContent = `${pageInfo}${secInfo} • Doc: ${(doc.filename || doc.doc_id || "").slice(0, 32)}`;
    }
    // Reset and reload iframe to ensure page hash navigation triggers
    if (this.viewerIframeEl) {
      this.viewerIframeEl.src = "about:blank";
      setTimeout(() => {
        if (this.viewerIframeEl) {
          this.viewerIframeEl.src = fileUrl;
        }
      }, 40);
    }
    if (this.viewerNewTabBtnEl) {
      this.viewerNewTabBtnEl.href = fileUrl;
    }

    // Highlighted chunk snippet panel
    const highlightBoxEl = document.getElementById("doc-viewer-chunk-highlight");
    const snippetTextEl = document.getElementById("doc-viewer-chunk-text");
    const chunkBadgeEl = document.getElementById("doc-viewer-chunk-badge");
    if (highlightBoxEl && snippetTextEl) {
      if (snippet && snippet.trim()) {
        snippetTextEl.textContent = snippet;
        if (chunkBadgeEl) chunkBadgeEl.textContent = secTitle ? `Section: ${secTitle} • Page ${pNum}` : `Page ${pNum}`;
        highlightBoxEl.style.display = "block";
      } else {
        highlightBoxEl.style.display = "none";
      }
    }

    this.viewerModalEl.style.display = "flex";
  }

  closeDocumentViewer() {
    if (!this.viewerModalEl) {
      this.viewerModalEl = document.getElementById("document-viewer-modal");
    }
    if (!this.viewerModalEl) return;
    this.viewerModalEl.style.display = "none";
    if (this.viewerIframeEl) {
      this.viewerIframeEl.src = "about:blank";
    }
  }

  async uploadFile(file) {
    if (!file.name.toLowerCase().endsWith(".pdf")) {
      alert("Only PDF files are supported.");
      return;
    }

    this.showProgress(file.name);

    await api.uploadDocumentWithProgress(file, {
      onProgress: (event) => {
        this.updateProgressBar(event.percent || 50, event.message || "Processing...");
      },
      onExactDuplicate: (data) => {
        this.hideProgress();
        alert(`Upload Rejected (409 Conflict):\n${data.message || "Exact duplicate document."}`);
      },
      onRevisionCandidate: (data) => {
        this.hideProgress();
        this.showRevisionModal(data);
      },
      onComplete: (event) => {
        const isScanned = event.is_scanned;
        const scanMsg = isScanned ? " (Scanned PDF processed via Vision Model & OCR)" : "";
        this.updateProgressBar(100, (event.message || "Ingestion complete!") + scanMsg);
        setTimeout(() => {
          this.hideProgress();
          this.loadDocuments();
          if (this.app?.reviewQueue) {
            this.app.reviewQueue.updateBadgeCounts();
          }
          const chunkCount = event.chunks_count || "All";
          if (confirm(`Document Ingestion Complete!${scanMsg}\n\n${chunkCount} chunks (text, tables, figures) were segmented and queued for Human-in-the-Loop review.\n\nOpen Review Queue now to verify, edit, or re-classify chunks?`)) {
            this.app?.switchView("review-queue");
          }
        }, 1000);
      },
      onError: (err) => {
        this.hideProgress();
        alert(`Document ingestion failed: ${err.message}`);
      },
    });
  }

  showProgress(filename) {
    if (!this.progressCardEl) return;
    this.progressCardEl.classList.remove("hidden");
    if (this.progressFilenameEl) this.progressFilenameEl.textContent = filename;
    this.updateProgressBar(5, "Initializing layout detector...");
  }

  updateProgressBar(percent, message) {
    if (this.progressPctEl) this.progressPctEl.textContent = `${percent}%`;
    if (this.progressBarEl) this.progressBarEl.style.width = `${percent}%`;
    if (this.progressMsgEl) this.progressMsgEl.textContent = message;
  }

  hideProgress() {
    if (this.progressCardEl) this.progressCardEl.classList.add("hidden");
  }

  showRevisionModal(data) {
    this.currentStagedRevision = data;
    if (!this.revisionModalEl) return;

    const scorePct = Math.round((data.similarity_score || 0.95) * 100);
    if (this.revisionSimilarityScoreEl) {
      this.revisionSimilarityScoreEl.textContent = `${scorePct}% Match`;
    }
    if (this.revisionExistingNameEl) {
      this.revisionExistingNameEl.textContent = `Document ID: ${data.matched_doc_id}`;
    }
    if (this.revisionIncomingNameEl) {
      this.revisionIncomingNameEl.textContent = `${data.filename} (Target Version: v${data.version || 2})`;
    }

    this.revisionModalEl.classList.remove("hidden");
  }

  async handleRevisionDecision(action) {
    if (!this.currentStagedRevision) return;
    const stagedId = this.currentStagedRevision.staged_id;

    if (this.revisionModalEl) {
      this.revisionModalEl.classList.add("hidden");
    }

    try {
      const res = await api.confirmRevision(stagedId, action);
      this.currentStagedRevision = null;
      if (action !== "reject") {
        alert(res.message || "Document versioning updated.");
        await this.loadDocuments();
      }
    } catch (err) {
      alert("Error confirming revision: " + err.message);
    }
  }

  _escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }
}
