/**
 * Documents module: handles upload, drag-and-drop, SSE live ingestion progress,
 * role-based access control (RBAC) governance, custom role creation/deletion,
 * revision confirmation modal, document permissions editing, and document listing.
 */

import { api } from "./api.js";

export class DocumentsController {
  constructor(app) {
    this.app = app;
    this.documents = [];
    this.roles = [];
    this.currentStagedRevision = null;
    this.editingDocId = null;

    // DOM Elements - Document Ingestion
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

    // DOM Elements - Role Management (Admin)
    this.rolesContainerEl = document.getElementById("admin-roles-container");
    this.rolesCountBadgeEl = document.getElementById("roles-count-badge");
    this.addRoleFormEl = document.getElementById("admin-add-role-form");
    this.newRoleNameEl = document.getElementById("new-role-name");
    this.newRoleDescEl = document.getElementById("new-role-desc");
    this.uploadRoleCheckboxesEl = document.getElementById("upload-role-checkboxes");

    // Revision Modal Elements
    this.revisionModalEl = document.getElementById("revision-modal");
    this.revisionModalCloseBtnEl = document.getElementById("revision-modal-close-btn");
    this.revisionSimilarityScoreEl = document.getElementById("revision-similarity-score");
    this.revisionExistingNameEl = document.getElementById("revision-existing-name");
    this.revisionIncomingNameEl = document.getElementById("revision-incoming-name");
    this.revisionKeepBothBtnEl = document.getElementById("revision-keep-both-btn");
    this.revisionReplaceBtnEl = document.getElementById("revision-replace-btn");

    // Role Editor Modal Elements
    this.roleEditorModalEl = document.getElementById("role-editor-modal");
    this.roleEditorDocNameEl = document.getElementById("role-editor-doc-name");
    this.roleEditorCheckboxesEl = document.getElementById("role-editor-checkboxes");
    this.roleEditorCloseBtnEl = document.getElementById("role-editor-close-btn");
    this.roleEditorCancelBtnEl = document.getElementById("role-editor-cancel-btn");
    this.roleEditorSaveBtnEl = document.getElementById("role-editor-save-btn");
    this.modalNewRoleNameEl = document.getElementById("modal-new-role-name");
    this.modalAddRoleBtnEl = document.getElementById("modal-add-role-btn");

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

    // Role Editor Modal close & actions
    if (this.roleEditorCloseBtnEl) {
      this.roleEditorCloseBtnEl.addEventListener("click", () => this.closeRoleEditor());
    }
    if (this.roleEditorCancelBtnEl) {
      this.roleEditorCancelBtnEl.addEventListener("click", () => this.closeRoleEditor());
    }
    if (this.roleEditorSaveBtnEl) {
      this.roleEditorSaveBtnEl.addEventListener("click", () => this.saveDocumentRoles());
    }
    if (this.roleEditorModalEl) {
      this.roleEditorModalEl.addEventListener("click", (e) => {
        if (e.target === this.roleEditorModalEl) this.closeRoleEditor();
      });
    }
    if (this.modalAddRoleBtnEl) {
      this.modalAddRoleBtnEl.addEventListener("click", () => this.handleModalQuickAddRole());
    }
    if (this.modalNewRoleNameEl) {
      this.modalNewRoleNameEl.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          this.handleModalQuickAddRole();
        }
      });
    }

    // Role Creation Form (Section 2)
    if (this.addRoleFormEl) {
      this.addRoleFormEl.addEventListener("submit", async (e) => {
        e.preventDefault();
        const name = this.newRoleNameEl ? this.newRoleNameEl.value.trim() : "";
        const desc = this.newRoleDescEl ? this.newRoleDescEl.value.trim() : "";
        if (!name) return;

        try {
          await api.createRole(name, desc);
          if (this.newRoleNameEl) this.newRoleNameEl.value = "";
          if (this.newRoleDescEl) this.newRoleDescEl.value = "";
          await this.loadRoles();
          if (this.app?.chat?.loadRoles) {
            await this.app.chat.loadRoles();
          }
          this.showToast(`Custom role "${name}" created.`, "success");
        } catch (err) {
          this.showToast("Failed to create role: " + err.message, "error");
        }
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
    await Promise.all([
      this.loadRoles(),
      this.loadDocuments(),
    ]);
  }

  async loadRoles() {
    try {
      const data = await api.getRoles();
      this.roles = Array.isArray(data) ? data : (data.roles || []);
      this.renderRolesChips();
      this.renderUploadRoleCheckboxes();
      if (this.rolesCountBadgeEl) {
        this.rolesCountBadgeEl.textContent = `${this.roles.length} Role${this.roles.length === 1 ? "" : "s"}`;
      }
    } catch (err) {
      console.error("Failed to load roles:", err);
    }
  }

  renderRolesChips() {
    if (!this.rolesContainerEl) return;
    this.rolesContainerEl.innerHTML = "";

    if (this.roles.length === 0) {
      this.rolesContainerEl.innerHTML = `
        <span class="text-outline font-body-sm text-sm italic">No custom roles defined yet.</span>
      `;
      return;
    }

    // Default system roles that shouldn't be accidentally deleted
    const systemProtectedRoles = new Set(["Admin", "Plantation Worker"]);

    this.roles.forEach((r) => {
      const chip = document.createElement("div");
      chip.className = "inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-surface-container text-on-surface text-xs font-medium border border-outline-variant/60 shadow-xs";
      chip.title = r.description || r.name;

      chip.innerHTML = `
        <span class="material-symbols-outlined text-[14px] text-primary">badge</span>
        <span>${this._escapeHtml(r.name)}</span>
        ${
          !systemProtectedRoles.has(r.name)
            ? `<button type="button" class="delete-role-btn ml-1 text-outline hover:text-error transition-colors leading-none" title="Delete role">
                 <span class="material-symbols-outlined text-[13px]">close</span>
               </button>`
            : ""
        }
      `;

      const delBtn = chip.querySelector(".delete-role-btn");
      if (delBtn) {
        delBtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          if (!confirm(`Delete custom role "${r.name}"? Documents tagged with this role will remain, but this role won't appear for new assignments.`)) {
            return;
          }
          try {
            await api.deleteRole(r.name);
            await this.loadRoles();
            if (this.app?.chat?.loadRoles) {
              await this.app.chat.loadRoles();
            }
            this.showToast(`Role "${r.name}" deleted.`, "info");
          } catch (err) {
            this.showToast("Failed to delete role: " + err.message, "error");
          }
        });
      }

      this.rolesContainerEl.appendChild(chip);
    });
  }

  renderUploadRoleCheckboxes() {
    if (!this.uploadRoleCheckboxesEl) return;
    this.uploadRoleCheckboxesEl.innerHTML = "";

    // "Common to All Roles" checkbox
    const commonLabel = document.createElement("label");
    commonLabel.className = "inline-flex items-center gap-2 cursor-pointer text-xs font-medium px-2.5 py-1 rounded bg-surface-container/60 hover:bg-surface-container border border-outline-variant/50 transition-colors select-none";
    commonLabel.innerHTML = `
      <input type="checkbox" value="all" checked class="upload-role-cb accent-primary w-3.5 h-3.5 cursor-pointer" />
      <span class="text-primary font-semibold">Common to All Roles (all)</span>
    `;
    this.uploadRoleCheckboxesEl.appendChild(commonLabel);

    // Each defined role
    this.roles.forEach((r) => {
      if (r.name.toLowerCase() === "admin") return; // Admin has inherent full access
      const lbl = document.createElement("label");
      lbl.className = "inline-flex items-center gap-2 cursor-pointer text-xs font-medium px-2.5 py-1 rounded bg-surface-container/40 hover:bg-surface-container border border-outline-variant/40 transition-colors select-none";
      lbl.innerHTML = `
        <input type="checkbox" value="${this._escapeHtml(r.name)}" class="upload-role-cb accent-primary w-3.5 h-3.5 cursor-pointer" />
        <span class="text-on-surface">${this._escapeHtml(r.name)}</span>
      `;
      this.uploadRoleCheckboxesEl.appendChild(lbl);
    });

    // Uncheck "all" if a specific role is checked, or if "all" is checked uncheck others
    const allCb = commonLabel.querySelector("input");
    const otherCbs = this.uploadRoleCheckboxesEl.querySelectorAll("input:not([value='all'])");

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

  getSelectedUploadRoles() {
    if (!this.uploadRoleCheckboxesEl) return ["all"];
    const checked = Array.from(
      this.uploadRoleCheckboxesEl.querySelectorAll("input[type='checkbox']:checked")
    ).map(cb => cb.value);
    return checked.length > 0 ? checked : ["all"];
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

  _renderRoleBadges(allowedRoles) {
    if (!allowedRoles || allowedRoles.length === 0) {
      return `<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-DEFAULT bg-surface-container text-outline font-label-sm text-xs font-code-sm">Unassigned</span>`;
    }

    const isAll = allowedRoles.includes("all") || allowedRoles.includes("*");
    if (isAll) {
      return `<span class="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-DEFAULT bg-secondary-container/20 text-secondary-fixed border border-secondary-container/40 font-label-sm text-xs font-code-sm font-semibold">
        <span class="material-symbols-outlined text-[13px]">public</span>
        Common (All Roles)
      </span>`;
    }

    return `<div class="flex flex-wrap gap-1 max-w-xs">
      ${allowedRoles.map(r => `
        <span class="inline-flex items-center gap-0.5 px-2 py-0.5 rounded-DEFAULT bg-primary-container/20 text-primary border border-primary/30 font-label-sm text-[11px] font-code-sm">
          <span class="material-symbols-outlined text-[11px]">badge</span>
          ${this._escapeHtml(r)}
        </span>
      `).join("")}
    </div>`;
  }

  renderDocumentsTable() {
    if (!this.documentsTableBodyEl) return;
    this.documentsTableBodyEl.innerHTML = "";

    if (this.documents.length === 0) {
      this.documentsTableBodyEl.innerHTML = `
        <tr>
          <td colspan="7" class="py-8 text-center text-outline font-body-md">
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
        <td class="py-space-md px-space-md role-cell cursor-pointer group hover:bg-surface-container-low/50 transition-colors" title="Click to edit allowed roles">
          <div class="flex items-center flex-wrap gap-1">
            ${this._renderRoleBadges(doc.allowed_roles)}
            <span class="material-symbols-outlined text-[15px] text-outline opacity-40 group-hover:opacity-100 group-hover:text-primary transition-opacity ml-1">edit</span>
          </div>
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
            <button class="edit-roles-btn p-1.5 hover:text-primary hover:bg-surface-container text-outline rounded-DEFAULT transition-colors" title="Edit Allowed Roles" type="button">
              <span class="material-symbols-outlined text-[20px]">badge</span>
            </button>
            <button class="review-doc-btn p-1.5 hover:text-primary hover:bg-surface-container text-outline rounded-DEFAULT transition-colors" title="Review Chunks" type="button">
              <span class="material-symbols-outlined text-[20px]">rate_review</span>
            </button>
            <button class="view-doc-btn p-1.5 hover:text-primary hover:bg-surface-container text-outline rounded-DEFAULT transition-colors" title="View Document PDF" type="button">
              <span class="material-symbols-outlined text-[20px]">visibility</span>
            </button>
          </div>
        </td>
      `;

      const roleCell = tr.querySelector(".role-cell");
      if (roleCell) {
        roleCell.addEventListener("click", (e) => {
          e.stopPropagation();
          this.openRoleEditor(doc);
        });
      }

      const editRolesBtn = tr.querySelector(".edit-roles-btn");
      if (editRolesBtn) {
        editRolesBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          this.openRoleEditor(doc);
        });
      }

      const reviewBtn = tr.querySelector(".review-doc-btn");
      if (reviewBtn) {
        reviewBtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          await this.navigateToReviewQueue(doc.doc_id, doc.filename);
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

  // Navigate smoothly to Section 4 Review Queue for a given document
  async navigateToReviewQueue(docId, filename) {
    const reviewSection = document.getElementById("review-queue-card") || document.getElementById("review-queue-content");
    if (reviewSection) {
      reviewSection.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    if (this.app?.reviewQueue) {
      await this.app.reviewQueue.loadQueue();
    }

    setTimeout(() => {
      const docHeader = document.querySelector(`.review-doc-header[data-doc-id="${docId}"]`) ||
                        document.querySelector(`[data-doc-id="${docId}"]`);
      if (docHeader) {
        const parentCard = docHeader.closest(".bg-surface-container-lowest") || docHeader;
        const chunksContainer = parentCard.querySelector(`.review-doc-chunks`);
        if (chunksContainer && chunksContainer.classList.contains("hidden")) {
          chunksContainer.classList.remove("hidden");
        }
        parentCard.scrollIntoView({ behavior: "smooth", block: "center" });
        parentCard.classList.add("ring-2", "ring-primary", "animate-pulse");
        setTimeout(() => {
          parentCard.classList.remove("ring-2", "ring-primary", "animate-pulse");
        }, 3000);
      } else {
        this.showToast(`All extracted chunks for "${filename}" are already verified (0 pending review).`, "info");
      }
    }, 250);
  }

  // Role Editor Modal Functions
  openRoleEditor(doc) {
    this.editingDocId = doc.doc_id;
    if (!this.roleEditorModalEl) {
      this.roleEditorModalEl = document.getElementById("role-editor-modal");
      this.roleEditorDocNameEl = document.getElementById("role-editor-doc-name");
      this.roleEditorCheckboxesEl = document.getElementById("role-editor-checkboxes");
    }
    if (!this.roleEditorModalEl) return;

    if (this.roleEditorDocNameEl) {
      this.roleEditorDocNameEl.textContent = `${doc.filename} (Doc ID: ${doc.doc_id.slice(0, 8)}...)`;
    }

    if (this.roleEditorCheckboxesEl) {
      this.roleEditorCheckboxesEl.innerHTML = "";
      const currentRoles = new Set(doc.allowed_roles || ["all"]);

      // "Common to All Roles"
      const allChecked = currentRoles.has("all") || currentRoles.has("*");
      const commonDiv = document.createElement("label");
      commonDiv.className = "flex items-center gap-2.5 p-2 rounded bg-surface-container hover:bg-surface-container-high cursor-pointer select-none border border-outline-variant/40";
      commonDiv.innerHTML = `
        <input type="checkbox" value="all" ${allChecked ? "checked" : ""} class="edit-role-cb accent-primary w-4 h-4 cursor-pointer" />
        <div>
          <span class="font-headline-sm text-sm font-semibold text-primary block">Common to All Roles (all)</span>
          <span class="text-xs text-outline block">Accessible by any authenticated user regardless of their role.</span>
        </div>
      `;
      this.roleEditorCheckboxesEl.appendChild(commonDiv);

      // Defined roles
      this.roles.forEach((r) => {
        if (r.name.toLowerCase() === "admin") return;
        const isChecked = currentRoles.has(r.name);
        const roleDiv = document.createElement("label");
        roleDiv.className = "flex items-center gap-2.5 p-2 rounded bg-surface-container-low hover:bg-surface-container cursor-pointer select-none border border-outline-variant/30";
        roleDiv.innerHTML = `
          <input type="checkbox" value="${this._escapeHtml(r.name)}" ${isChecked ? "checked" : ""} class="edit-role-cb accent-primary w-4 h-4 cursor-pointer" />
          <div>
            <span class="font-headline-sm text-sm font-medium text-on-surface block">${this._escapeHtml(r.name)}</span>
            ${r.description ? `<span class="text-xs text-outline block">${this._escapeHtml(r.description)}</span>` : ""}
          </div>
        `;
        this.roleEditorCheckboxesEl.appendChild(roleDiv);
      });

      const allCb = commonDiv.querySelector("input");
      const otherCbs = this.roleEditorCheckboxesEl.querySelectorAll("input:not([value='all'])");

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

    this.roleEditorModalEl.classList.remove("hidden");
  }

  closeRoleEditor() {
    if (this.roleEditorModalEl) {
      this.roleEditorModalEl.classList.add("hidden");
    }
    this.editingDocId = null;
  }

  async handleModalQuickAddRole() {
    if (!this.modalNewRoleNameEl) return;
    const name = this.modalNewRoleNameEl.value.trim();
    if (!name) return;

    try {
      await api.createRole(name, "Custom enterprise role");
      this.modalNewRoleNameEl.value = "";
      await this.loadRoles();
      if (this.app?.chat?.loadRoles) {
        await this.app.chat.loadRoles();
      }

      // If role editor is open, re-render its checkboxes and check the new role
      if (this.editingDocId && this.roleEditorCheckboxesEl) {
        const currentlyChecked = new Set(
          Array.from(this.roleEditorCheckboxesEl.querySelectorAll("input[type='checkbox']:checked")).map(cb => cb.value)
        );
        currentlyChecked.delete("all");
        currentlyChecked.add(name);

        const currentDoc = this.documents.find(d => d.doc_id === this.editingDocId) || {
          doc_id: this.editingDocId,
          filename: this.roleEditorDocNameEl?.textContent || "Document",
          allowed_roles: Array.from(currentlyChecked),
        };
        currentDoc.allowed_roles = Array.from(currentlyChecked);
        this.openRoleEditor(currentDoc);
      }
      this.showToast(`Role "${name}" created and added to document permissions.`, "success");
    } catch (err) {
      this.showToast("Failed to create role: " + err.message, "error");
    }
  }

  async saveDocumentRoles() {
    if (!this.editingDocId) return;
    if (!this.roleEditorCheckboxesEl) return;

    const checked = Array.from(
      this.roleEditorCheckboxesEl.querySelectorAll("input[type='checkbox']:checked")
    ).map(cb => cb.value);

    const rolesToSave = checked.length > 0 ? checked : ["all"];
    const currentDoc = this.documents.find(d => d.doc_id === this.editingDocId);
    const filename = currentDoc ? currentDoc.filename : "document";

    try {
      await api.updateDocumentRoles(this.editingDocId, rolesToSave);
      this.closeRoleEditor();
      await this.loadDocuments();
      this.showToast(`Updated allowed roles for "${filename}" to: [${rolesToSave.join(", ")}].`, "success");
    } catch (err) {
      this.showToast("Failed to update document roles: " + err.message, "error");
    }
  }

  showToast(message, type = "info") {
    let toast = document.getElementById("admin-global-toast");
    if (!toast) {
      toast = document.createElement("div");
      toast.id = "admin-global-toast";
      toast.className = "fixed bottom-5 right-5 z-50 flex items-center gap-2 px-4 py-3 rounded-lg shadow-xl text-sm font-medium transition-all transform duration-300 translate-y-10 opacity-0 pointer-events-none";
      document.body.appendChild(toast);
    }

    const bgMap = {
      success: "bg-emerald-600 text-white",
      error: "bg-red-600 text-white",
      info: "bg-surface-container-high text-on-surface border border-outline-variant",
    };
    const iconMap = {
      success: "check_circle",
      error: "error",
      info: "info",
    };

    toast.className = `fixed bottom-5 right-5 z-50 flex items-center gap-2 px-4 py-3 rounded-lg shadow-xl text-sm font-medium transition-all transform duration-300 pointer-events-auto ${bgMap[type] || bgMap.info}`;
    toast.innerHTML = `
      <span class="material-symbols-outlined text-[18px]">${iconMap[type] || "info"}</span>
      <span>${this._escapeHtml(message)}</span>
    `;

    requestAnimationFrame(() => {
      toast.classList.remove("translate-y-10", "opacity-0");
    });

    clearTimeout(this._toastTimeout);
    this._toastTimeout = setTimeout(() => {
      toast.classList.add("translate-y-10", "opacity-0");
    }, 3500);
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

    const selectedRoles = this.getSelectedUploadRoles();
    this.showProgress(file.name);

    await api.uploadDocumentWithProgress(file, {
      roles: selectedRoles,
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
            if (this.app.reviewQueue.loadQueue) {
              this.app.reviewQueue.loadQueue();
            }
          }
          const chunkCount = event.chunks_count || "All";
          if (confirm(`Document Ingestion Complete!${scanMsg}\n\n${chunkCount} chunks (text, tables, figures) were segmented, tagged with roles [${selectedRoles.join(', ')}], and stored.\n\nScroll to Review Queue now to verify, edit, or re-classify chunks?`)) {
            const rq = document.getElementById('review-queue-content');
            if (rq) rq.scrollIntoView({ behavior: 'smooth', block: 'start' });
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
