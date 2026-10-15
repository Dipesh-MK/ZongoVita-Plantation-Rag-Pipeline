/**
 * Settings module: handles LLM model discovery (local Ollama),
 * remote API validation, and setting the active model across app restarts.
 */

import { api } from "./api.js";

export class SettingsController {
  constructor(app) {
    this.app = app;
    this.availableData = null;
    this.activeConfig = null;

    // DOM Elements
    this.activeModelBannerNameEl = document.getElementById("active-model-banner-name");
    this.activeModelHeaderBadgeEl = document.getElementById("active-model-header-badge");
    this.localModelsListEl = document.getElementById("local-models-list");
    this.rescanBtnEl = document.getElementById("rescan-btn");
    this.rescanIconEl = document.getElementById("rescan-icon");

    // Remote Form Elements
    this.providerSelectEl = document.getElementById("gateway-provider-select");
    this.apiKeyInputEl = document.getElementById("api-key-input");
    this.eyeIconBtnEl = document.getElementById("toggle-eye-btn");
    this.baseUrlInputEl = document.getElementById("base-url-input");
    this.remoteModelInputEl = document.getElementById("remote-model-input");
    this.testConnBtnEl = document.getElementById("test-conn-btn");
    this.saveRemoteBtnEl = document.getElementById("save-remote-btn");
    this.verificationStatusCardEl = document.getElementById("verification-status-card");
    this.verificationStatusTextEl = document.getElementById("verification-status-text");
    this.clearDocsBtnEl = document.getElementById("clear-docs-btn");

    // Data Tab & Modal Elements
    this.refreshDataCountsBtnEl = document.getElementById("refresh-data-counts-btn");
    this.dataPreviewStoresGridEl = document.getElementById("data-preview-stores-grid");
    this.dataPreviewKeptGridEl = document.getElementById("data-preview-kept-grid");
    this.openClearModalBtnEl = document.getElementById("open-clear-chunks-modal-btn");
    this.clearChunksModalEl = document.getElementById("clear-chunks-modal");
    this.clearModalCloseBtnEl = document.getElementById("clear-chunks-modal-close-btn");
    this.clearModalCancelBtnEl = document.getElementById("clear-chunks-cancel-btn");
    this.clearModalConfirmInputEl = document.getElementById("clear-chunks-confirm-input");
    this.clearModalSubmitBtnEl = document.getElementById("clear-chunks-submit-btn");
    this.clearModalErrorEl = document.getElementById("clear-chunks-modal-error");
    this.modalWillDeleteListEl = document.getElementById("modal-will-delete-list");
    this.modalWillKeepListEl = document.getElementById("modal-will-keep-list");
    this.clearReportCardEl = document.getElementById("clear-chunks-report-card");
    this.clearReportStatusBadgeEl = document.getElementById("clear-report-status-badge");
    this.clearReportBodyEl = document.getElementById("clear-chunks-report-body");

    this.latestPreview = null;

    this._bindEvents();
  }

  _bindEvents() {
    // Rescan Local Ports
    if (this.rescanBtnEl) {
      this.rescanBtnEl.addEventListener("click", () => this.rescanLocalPorts());
    }

    // Toggle API Key Visibility
    if (this.eyeIconBtnEl) {
      this.eyeIconBtnEl.addEventListener("click", () => this.togglePasswordVisibility());
    }

    // Provider select change
    if (this.providerSelectEl) {
      this.providerSelectEl.addEventListener("change", () => {
        const val = this.providerSelectEl.value;
        if (val === "openrouter" && this.baseUrlInputEl) {
          this.baseUrlInputEl.value = "https://openrouter.ai/api/v1";
        } else if (val === "openai-compatible" && this.baseUrlInputEl) {
          this.baseUrlInputEl.value = "http://localhost:8080/v1";
        }
      });
    }

    // Test Connection
    if (this.testConnBtnEl) {
      this.testConnBtnEl.addEventListener("click", () => this.testRemoteConnection());
    }

    // Save & Set Active
    if (this.saveRemoteBtnEl) {
      this.saveRemoteBtnEl.addEventListener("click", () => this.saveRemoteConnection());
    }

    // Clear Document Repository button on LLM tab -> switch to Data tab and open Clear Chunks modal
    if (this.clearDocsBtnEl) {
      this.clearDocsBtnEl.addEventListener("click", () => {
        if (this.app?.activateSettingsTab) {
          this.app.activateSettingsTab("data");
        }
        this.openClearChunksModal();
      });
    }

    // Data tab events
    if (this.refreshDataCountsBtnEl) {
      this.refreshDataCountsBtnEl.addEventListener("click", () => this.loadDataPreviewCounts());
    }
    if (this.openClearModalBtnEl) {
      this.openClearModalBtnEl.addEventListener("click", () => this.openClearChunksModal());
    }
    if (this.clearModalCloseBtnEl) {
      this.clearModalCloseBtnEl.addEventListener("click", () => this.closeClearChunksModal());
    }
    if (this.clearModalCancelBtnEl) {
      this.clearModalCancelBtnEl.addEventListener("click", () => this.closeClearChunksModal());
    }
    if (this.clearModalConfirmInputEl) {
      this.clearModalConfirmInputEl.addEventListener("input", () => {
        const val = this.clearModalConfirmInputEl.value;
        if (this.clearModalSubmitBtnEl) {
          this.clearModalSubmitBtnEl.disabled = val !== "CLEAR";
        }
        if (this.clearModalErrorEl) {
          this.clearModalErrorEl.classList.add("hidden");
        }
      });
    }
    if (this.clearModalSubmitBtnEl) {
      this.clearModalSubmitBtnEl.addEventListener("click", () => this.submitClearAllChunks());
    }
  }

  async init() {
    await this.loadLLMSettings();
    await this.loadDataPreviewCounts();
  }

  async loadLLMSettings() {
    try {
      this.availableData = await api.getAvailableLLMs();
      this.activeConfig = this.availableData.active;
      this.renderActiveBanner();
      this.renderLocalModels();
    } catch (err) {
      console.error("Failed to load LLM settings:", err);
    }
  }

  async loadDataPreviewCounts() {
    try {
      const preview = await api.getClearChunksPreview();
      this.latestPreview = preview;
      this.renderDataPreviewCounts(preview);
      return preview;
    } catch (err) {
      console.error("Failed to load data preview counts:", err);
      return null;
    }
  }

  renderDataPreviewCounts(preview) {
    const stores = preview?.stores || {};
    const kept = preview?.kept || {};

    const storeLabels = [
      { key: "chunks", label: "SQLite Chunks", icon: "segment" },
      { key: "vector_store", label: "Qdrant Vectors", icon: "scatter_plot" },
      { key: "graph_nodes", label: "Graph Nodes", icon: "Account_Tree" },
      { key: "graph_edges", label: "Graph Edges", icon: "timeline" },
      { key: "review_queue", label: "Review Queue", icon: "rate_review" },
      { key: "documents", label: "Documents Table", icon: "description" },
      { key: "dedup_registry", label: "Dedup Registry", icon: "fingerprint" },
      { key: "image_files", label: "Extracted Images", icon: "image" },
    ];

    if (this.dataPreviewStoresGridEl) {
      this.dataPreviewStoresGridEl.innerHTML = storeLabels
        .map(({ key, label }) => {
          const val = Number(stores[key] ?? 0);
          return `
            <div class="p-space-md rounded-lg bg-surface-container-low border border-outline-variant/40 flex flex-col justify-between">
              <span class="font-label-sm text-label-sm text-outline uppercase font-code-sm">${this._escapeHtml(label)}</span>
              <span class="font-headline-md text-headline-md text-on-surface font-code-md mt-1" data-store-count="${this._escapeHtml(key)}">${val}</span>
            </div>
          `;
        })
        .join("");
    }

    const keptLabels = [
      { key: "uploaded_pdfs", label: "Source PDFs (data/uploads)" },
      { key: "chat_sessions", label: "Chat Sessions" },
      { key: "chat_messages", label: "Chat Messages & Citations" },
      { key: "logs_events", label: "Observability Events (logs.db)" },
    ];

    if (this.dataPreviewKeptGridEl) {
      this.dataPreviewKeptGridEl.innerHTML = keptLabels
        .map(({ key, label }) => {
          const val = Number(kept[key] ?? 0);
          return `
            <div class="p-space-md rounded-lg bg-surface-container-low/60 border border-outline-variant/30 flex flex-col justify-between">
              <span class="font-label-sm text-label-sm text-outline uppercase font-code-sm">${this._escapeHtml(label)}</span>
              <span class="font-headline-sm text-headline-sm text-primary font-code-md mt-1" data-kept-count="${this._escapeHtml(key)}">${val}</span>
            </div>
          `;
        })
        .join("");
    }
  }

  async openClearChunksModal() {
    const preview = (await this.loadDataPreviewCounts()) || this.latestPreview || { stores: {}, kept: {} };
    const s = preview.stores || {};
    const k = preview.kept || {};

    if (this.modalWillDeleteListEl) {
      const items = [
        `chunks table (${Number(s.chunks ?? 0)} rows)`,
        `vector_store collection (${Number(s.vector_store ?? 0)} vectors)`,
        `graph_nodes (${Number(s.graph_nodes ?? 0)} nodes)`,
        `graph_edges (${Number(s.graph_edges ?? 0)} edges)`,
        `review_queue (${Number(s.review_queue ?? 0)} pending items)`,
        `documents table (${Number(s.documents ?? 0)} records)`,
        `dedup_registry (${Number(s.dedup_registry ?? 0)} hash/near-dup entries)`,
        `image_files in data/images (${Number(s.image_files ?? 0)} files)`,
      ];
      this.modalWillDeleteListEl.innerHTML = items
        .map((txt) => `<li class="flex items-center gap-1.5"><span class="text-error">•</span><span>${this._escapeHtml(txt)}</span></li>`)
        .join("");
    }

    if (this.modalWillKeepListEl) {
      const keptItems = [
        `Uploaded source PDFs in data/uploads (${Number(k.uploaded_pdfs ?? 0)} files)`,
        `Chat sessions (${Number(k.chat_sessions ?? 0)}) & messages (${Number(k.chat_messages ?? 0)})`,
        `Observability logs in data/logs.db (${Number(k.logs_events ?? 0)} events)`,
        `Evaluation datasets in data/eval`,
        `LLM connection settings`,
      ];
      this.modalWillKeepListEl.innerHTML = keptItems
        .map((txt) => `<li class="flex items-center gap-1.5"><span class="text-primary">✓</span><span>${this._escapeHtml(txt)}</span></li>`)
        .join("");
    }

    if (this.clearModalConfirmInputEl) {
      this.clearModalConfirmInputEl.value = "";
    }
    if (this.clearModalSubmitBtnEl) {
      this.clearModalSubmitBtnEl.disabled = true;
    }
    if (this.clearModalErrorEl) {
      this.clearModalErrorEl.classList.add("hidden");
      this.clearModalErrorEl.textContent = "";
    }
    if (this.clearChunksModalEl) {
      this.clearChunksModalEl.classList.remove("hidden");
    }
    if (this.clearModalConfirmInputEl) {
      this.clearModalConfirmInputEl.focus();
    }
  }

  closeClearChunksModal() {
    if (this.clearChunksModalEl) {
      this.clearChunksModalEl.classList.add("hidden");
    }
  }

  async submitClearAllChunks() {
    const confirmToken = this.clearModalConfirmInputEl ? this.clearModalConfirmInputEl.value : "";
    if (confirmToken !== "CLEAR") {
      if (this.clearModalErrorEl) {
        this.clearModalErrorEl.textContent = "Please type CLEAR in uppercase to confirm.";
        this.clearModalErrorEl.classList.remove("hidden");
      }
      return;
    }

    try {
      if (this.clearModalSubmitBtnEl) {
        this.clearModalSubmitBtnEl.disabled = true;
        this.clearModalSubmitBtnEl.textContent = "Clearing & backing up...";
      }

      const report = await api.clearAllChunks("CLEAR", {
        reason: "ui_danger_zone_clear_all_chunks",
        backup: true,
      });

      this.closeClearChunksModal();
      this.renderClearReport(report);

      // Refresh preview counts, documents table, review queue, and chat citations
      await this.loadDataPreviewCounts();
      if (this.app?.documents?.loadDocuments) {
        await this.app.documents.loadDocuments();
      }
      if (this.app?.reviewQueue?.loadQueue) {
        await this.app.reviewQueue.loadQueue();
      }
      if (this.app?.chat?.updateDocumentCountBadge) {
        await this.app.chat.updateDocumentCountBadge();
      }
      if (this.app?.chat?.refreshActiveSessionCitations) {
        await this.app.chat.refreshActiveSessionCitations();
      }
    } catch (err) {
      if (this.clearModalErrorEl) {
        this.clearModalErrorEl.textContent = err.message || "Failed to clear chunks.";
        this.clearModalErrorEl.classList.remove("hidden");
      }
    } finally {
      if (this.clearModalSubmitBtnEl) {
        this.clearModalSubmitBtnEl.disabled =
          (this.clearModalConfirmInputEl ? this.clearModalConfirmInputEl.value : "") !== "CLEAR";
        this.clearModalSubmitBtnEl.innerHTML = `
          <span class="material-symbols-outlined text-[18px]">delete_forever</span>
          <span>Confirm &amp; Clear All Chunks</span>
        `;
      }
    }
  }

  renderClearReport(report) {
    if (!this.clearReportCardEl || !this.clearReportBodyEl) return;
    this.clearReportCardEl.classList.remove("hidden");

    if (this.clearReportStatusBadgeEl) {
      this.clearReportStatusBadgeEl.textContent = (report.status || "ok").toUpperCase();
    }

    const stores = report.stores || {};
    const storeRows = Object.entries(stores)
      .map(([name, info]) => {
        const cb = Number(info.count_before ?? 0);
        const ca = Number(info.count_after ?? 0);
        const st = info.status || "ok";
        return `
          <div class="flex items-center justify-between py-1 border-b border-outline-variant/20">
            <span class="font-semibold text-on-surface">${this._escapeHtml(name)}</span>
            <span class="text-outline">${cb} → ${ca} (${this._escapeHtml(st)})</span>
          </div>
        `;
      })
      .join("");

    const backupPath = report.backup_path || "None (backup disabled)";
    this.clearReportBodyEl.innerHTML = `
      <div class="p-space-sm rounded-DEFAULT bg-surface-container-low border border-outline-variant/40 space-y-1">
        <div><span class="text-outline">Backup Directory:</span> <code class="text-primary font-semibold break-all" id="clear-report-backup-path">${this._escapeHtml(backupPath)}</code></div>
        <div><span class="text-outline">Trace ID:</span> <code class="text-on-surface">${this._escapeHtml(report.trace_id || "")}</code></div>
        <div><span class="text-outline">Timestamp:</span> <span>${this._escapeHtml(report.timestamp || "")}</span></div>
      </div>
      <div class="pt-2 space-y-0.5">
        ${storeRows}
      </div>
    `;
  }

  renderActiveBanner() {
    const model = this.activeConfig?.model || "Not configured";
    if (this.activeModelBannerNameEl) {
      this.activeModelBannerNameEl.textContent = model;
    }
    if (this.activeModelHeaderBadgeEl) {
      this.activeModelHeaderBadgeEl.textContent = model;
    }
  }

  renderLocalModels() {
    if (!this.localModelsListEl) return;
    this.localModelsListEl.innerHTML = "";

    const ollamaOnline = this.availableData?.ollama?.online;
    const models = this.availableData?.ollama?.models || [];
    const activeModelName = this.activeConfig?.model || null;

    if (!ollamaOnline || models.length === 0) {
      this.localModelsListEl.innerHTML = `
        <div class="p-space-md rounded-DEFAULT bg-surface-container-low text-outline font-body-sm">
          No local Ollama models detected. Ensure Ollama is running at <code class="font-code-sm text-primary">http://localhost:11434</code>.
        </div>
      `;
      return;
    }

    models.forEach((mName) => {
      const isActive =
        mName === activeModelName ||
        mName === activeModelName + ":latest" ||
        activeModelName === mName + ":latest";

      const card = document.createElement("div");
      card.className = `relative rounded-DEFAULT p-space-md shadow-sm transition-all cursor-pointer ${
        isActive
          ? "bg-surface-container-lowest border-l-4 border-primary"
          : "bg-surface-container-lowest hover:bg-surface-container-low border border-outline-variant/40"
      }`;

      card.innerHTML = `
        <div class="flex items-start justify-between gap-space-md">
          <div class="flex items-start gap-space-md min-w-0">
            <div class="pt-0.5">
              <span class="material-symbols-outlined text-[20px] ${isActive ? "text-primary" : "text-outline"}">
                ${isActive ? "radio_button_checked" : "radio_button_unchecked"}
              </span>
            </div>
            <div class="space-y-1 min-w-0">
              <div class="flex items-center flex-wrap gap-2">
                <span class="font-code-md text-code-md font-semibold text-on-surface truncate">${this._escapeHtml(mName)}</span>
                <span class="font-label-sm text-label-sm px-1.5 py-0.2 rounded-DEFAULT bg-secondary-container/20 text-on-secondary-fixed-variant font-code-sm">LOCAL OLLAMA</span>
                ${
                  isActive
                    ? `<span class="font-label-sm text-label-sm px-1.5 py-0.2 rounded-DEFAULT bg-primary text-on-primary font-code-sm font-semibold">ACTIVE</span>`
                    : ""
                }
              </div>
              <div class="flex items-center flex-wrap gap-x-space-md gap-y-1 text-outline font-body-sm text-body-sm">
                <span class="flex items-center gap-1 text-on-surface">
                  <span class="w-1.5 h-1.5 rounded-full bg-primary-container"></span>
                  Reachable (Port 11434)
                </span>
                <span class="font-code-sm text-code-sm">Industrial Multimodal Ready</span>
              </div>
            </div>
          </div>
          <div class="shrink-0 flex flex-col items-end gap-1">
            ${
              !isActive
                ? `<button class="select-model-btn px-space-sm py-1 rounded-DEFAULT bg-surface-container text-on-surface hover:bg-primary hover:text-on-primary font-label-sm text-label-sm transition-colors" type="button">
                     Select Model
                   </button>`
                : `<span class="font-code-sm text-code-sm text-primary font-semibold">In Use</span>`
            }
          </div>
        </div>
      `;

      card.addEventListener("click", () => this.selectLocalModel(mName));
      this.localModelsListEl.appendChild(card);
    });
  }

  async selectLocalModel(modelName) {
    try {
      const res = await api.connectLLM("ollama", modelName, null, "http://localhost:11434");
      this.activeConfig = res.active;
      this.renderActiveBanner();
      this.renderLocalModels();
      alert(`Switched active inference model to: ${modelName}`);
    } catch (err) {
      alert("Failed to activate local model: " + err.message);
    }
  }

  async rescanLocalPorts() {
    if (this.rescanIconEl) this.rescanIconEl.classList.add("animate-spin");
    await this.loadLLMSettings();
    setTimeout(() => {
      if (this.rescanIconEl) this.rescanIconEl.classList.remove("animate-spin");
    }, 600);
  }

  togglePasswordVisibility() {
    if (!this.apiKeyInputEl) return;
    const isPass = this.apiKeyInputEl.type === "password";
    this.apiKeyInputEl.type = isPass ? "text" : "password";
    const icon = document.getElementById("eye-icon");
    if (icon) icon.textContent = isPass ? "visibility_off" : "visibility";
  }

  async testRemoteConnection() {
    const provider = this.providerSelectEl ? this.providerSelectEl.value : "openrouter";
    const apiKey = this.apiKeyInputEl ? this.apiKeyInputEl.value.trim() : "";
    const baseUrl = this.baseUrlInputEl ? this.baseUrlInputEl.value.trim() : "";
    const model = this.remoteModelInputEl ? this.remoteModelInputEl.value.trim() : "openai/gpt-4o-mini";

    if (this.verificationStatusCardEl) {
      this.verificationStatusCardEl.classList.remove("hidden");
    }
    if (this.verificationStatusTextEl) {
      this.verificationStatusTextEl.textContent = "Validating credentials with test call...";
    }

    try {
      await api.connectLLM(provider, model, apiKey, baseUrl);
      if (this.verificationStatusTextEl) {
        this.verificationStatusTextEl.innerHTML = `<span class="text-secondary font-semibold">Connection verified successfully!</span>`;
      }
    } catch (err) {
      if (this.verificationStatusTextEl) {
        this.verificationStatusTextEl.innerHTML = `<span class="text-error font-semibold">Connection failed: ${this._escapeHtml(err.message)}</span>`;
      }
    }
  }

  async saveRemoteConnection() {
    const provider = this.providerSelectEl ? this.providerSelectEl.value : "openrouter";
    const apiKey = this.apiKeyInputEl ? this.apiKeyInputEl.value.trim() : "";
    const baseUrl = this.baseUrlInputEl ? this.baseUrlInputEl.value.trim() : "";
    const model = this.remoteModelInputEl ? this.remoteModelInputEl.value.trim() : "openai/gpt-4o-mini";

    try {
      const res = await api.connectLLM(provider, model, apiKey, baseUrl);
      this.activeConfig = res.active;
      this.renderActiveBanner();
      alert(`Remote model configured and set as active: ${model}`);
    } catch (err) {
      alert("Failed to save remote model: " + err.message);
    }
  }

  _escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }
}
