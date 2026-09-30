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

    // Clear Document Repository
    if (this.clearDocsBtnEl) {
      this.clearDocsBtnEl.addEventListener("click", () => this.clearAllDocuments());
    }
  }

  async init() {
    await this.loadLLMSettings();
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

  async clearAllDocuments() {
    const confirmed = confirm(
      "Are you sure you want to permanently clear all ingested documents, layout chunks, and OCR caches? This cannot be undone."
    );
    if (!confirmed) return;

    try {
      if (this.clearDocsBtnEl) {
        this.clearDocsBtnEl.disabled = true;
        this.clearDocsBtnEl.textContent = "Clearing...";
      }
      await api.clearDocuments();
      alert("All documents and chunks have been cleared successfully.");

      // Refresh documents table and count badges
      if (this.app?.documents?.loadDocuments) {
        await this.app.documents.loadDocuments();
      }
      if (this.app?.chat?.updateDocumentCountBadge) {
        await this.app.chat.updateDocumentCountBadge();
      }
    } catch (err) {
      alert("Failed to clear documents: " + err.message);
    } finally {
      if (this.clearDocsBtnEl) {
        this.clearDocsBtnEl.disabled = false;
        this.clearDocsBtnEl.innerHTML = `
          <span class="material-symbols-outlined text-[18px]">delete_forever</span>
          <span>Clear All Documents & Chunks</span>
        `;
      }
    }
  }

  _escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }
}
