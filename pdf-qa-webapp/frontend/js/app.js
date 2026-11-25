/**
 * Main application coordinator: view routing and theme management.
 */

import { ChatController } from "./chat.js?v=3.0";
import { DocumentsController } from "./documents.js?v=3.0";
import { SettingsController } from "./settings.js?v=3.0";
import { ReviewQueueController } from "./review-queue.js?v=3.0";
import { WebSourcesController } from "./web-sources.js?v=3.0";

class App {
  constructor() {
    this.currentView = "chat";
    this.theme = localStorage.getItem("plantdoc-theme") || "dark";

    // View Containers
    this.viewChat = document.getElementById("view-chat");
    this.viewDocuments = document.getElementById("view-documents");
    this.viewSettings = document.getElementById("view-settings");
    this.viewReviewQueue = document.getElementById("view-review-queue");
    this.viewWebSources = document.getElementById("view-web-sources");

    // Nav Links
    this.navChat = document.getElementById("nav-chat");
    this.navDocuments = document.getElementById("nav-documents");
    this.navSettings = document.getElementById("nav-settings");
    this.navReviewQueue = document.getElementById("nav-review-queue");
    this.navWebSources = document.getElementById("nav-web-sources");

    // Theme Buttons
    this.themeLightBtn = document.getElementById("theme-light-btn");
    this.themeDarkBtn = document.getElementById("theme-dark-btn");

    // Sub-controllers
    this.chat = new ChatController(this);
    this.documents = new DocumentsController(this);
    this.settings = new SettingsController(this);
    this.reviewQueue = new ReviewQueueController(this);
    this.webSources = new WebSourcesController(this);

    this._bindEvents();
  }

  _bindEvents() {
    // Navigation
    if (this.navChat) {
      this.navChat.addEventListener("click", (e) => {
        e.preventDefault();
        this.switchView("chat");
      });
    }
    if (this.navDocuments) {
      this.navDocuments.addEventListener("click", (e) => {
        e.preventDefault();
        this.switchView("documents");
      });
    }
    if (this.navReviewQueue) {
      this.navReviewQueue.addEventListener("click", (e) => {
        e.preventDefault();
        this.switchView("review-queue");
      });
    }
    if (this.navWebSources) {
      this.navWebSources.addEventListener("click", (e) => {
        e.preventDefault();
        this.switchView("web-sources");
      });
    }
    if (this.navSettings) {
      this.navSettings.addEventListener("click", (e) => {
        e.preventDefault();
        this.switchView("settings");
      });
    }

    // Header tune badge click -> open settings
    const headerSettingsBtn = document.getElementById("header-settings-btn");
    if (headerSettingsBtn) {
      headerSettingsBtn.addEventListener("click", (e) => {
        e.preventDefault();
        this.switchView("settings");
      });
    }

    // Theme toggle
    if (this.themeLightBtn) {
      this.themeLightBtn.addEventListener("click", () => this.setTheme("light"));
    }
    if (this.themeDarkBtn) {
      this.themeDarkBtn.addEventListener("click", () => this.setTheme("dark"));
    }

    // Settings sub-tabs
    const tabBtnLLM = document.getElementById("tab-btn-llm");
    const tabBtnAppearance = document.getElementById("tab-btn-appearance");
    const tabBtnData = document.getElementById("tab-btn-data");
    const tabContentLLM = document.getElementById("tab-content-llm");
    const tabContentAppearance = document.getElementById("tab-content-appearance");
    const tabContentData = document.getElementById("tab-content-data");

    const activateSettingsTab = (activeTab) => {
      const tabs = [
        { key: "llm", btn: tabBtnLLM, pane: tabContentLLM },
        { key: "appearance", btn: tabBtnAppearance, pane: tabContentAppearance },
        { key: "data", btn: tabBtnData, pane: tabContentData },
      ];
      tabs.forEach(({ key, btn, pane }) => {
        if (!btn || !pane) return;
        if (key === activeTab) {
          pane.classList.remove("hidden");
          btn.className =
            "flex items-center gap-space-sm px-space-md py-1.5 rounded-DEFAULT font-label-md text-label-md bg-surface-container-lowest text-primary shadow-sm transition-all";
        } else {
          pane.classList.add("hidden");
          btn.className =
            "flex items-center gap-space-sm px-space-md py-1.5 rounded-DEFAULT font-label-md text-label-md text-outline hover:text-on-surface transition-all";
        }
      });
      if (activeTab === "data" && this.settings?.loadDataPreviewCounts) {
        this.settings.loadDataPreviewCounts();
      }
    };

    this.activateSettingsTab = activateSettingsTab;

    if (tabBtnLLM) tabBtnLLM.addEventListener("click", () => activateSettingsTab("llm"));
    if (tabBtnAppearance) tabBtnAppearance.addEventListener("click", () => activateSettingsTab("appearance"));
    if (tabBtnData) tabBtnData.addEventListener("click", () => activateSettingsTab("data"));
  }

  async init() {
    this.applyTheme();
    await this.settings.init();
    await this.chat.init();
    if (this.documents?.init) {
      await this.documents.init().catch(e => console.warn("Failed documents.init:", e));
    }
    if (this.reviewQueue?.initWebQueue) {
      await this.reviewQueue.initWebQueue().catch(e => console.warn("Failed initWebQueue:", e));
    }
    if (this.webSources?.init) {
      await this.webSources.init().catch(e => console.warn("Failed webSources.init:", e));
    }
    this.switchView("chat");
  }

  switchView(viewName) {
    this.currentView = viewName;

    // Toggle View DOM
    if (this.viewChat) this.viewChat.classList.toggle("hidden", viewName !== "chat");
    if (this.viewDocuments) this.viewDocuments.classList.toggle("hidden", viewName !== "documents");
    if (this.viewSettings) this.viewSettings.classList.toggle("hidden", viewName !== "settings");
    if (this.viewReviewQueue) this.viewReviewQueue.classList.toggle("hidden", viewName !== "review-queue");
    if (this.viewWebSources) this.viewWebSources.classList.toggle("hidden", viewName !== "web-sources");

    // Update Nav Active State
    const activeClasses = ["bg-surface-container", "text-on-surface", "font-semibold"];
    const inactiveClasses = ["text-on-surface-variant", "hover:bg-surface-container-low", "hover:text-on-surface"];

    [
      { name: "chat", el: this.navChat },
      { name: "documents", el: this.navDocuments },
      { name: "review-queue", el: this.navReviewQueue },
      { name: "web-sources", el: this.navWebSources },
      { name: "settings", el: this.navSettings },
    ].forEach(({ name, el }) => {
      if (!el) return;
      if (name === viewName) {
        el.classList.add(...activeClasses);
        el.classList.remove(...inactiveClasses);
      } else {
        el.classList.remove(...activeClasses);
        el.classList.add(...inactiveClasses);
      }
    });

    if (viewName === "documents") {
      this.documents.loadDocuments();
    } else if (viewName === "settings") {
      this.settings.loadLLMSettings();
    } else if (viewName === "review-queue") {
      this.reviewQueue.loadWebQueue();
    } else if (viewName === "web-sources") {
      this.webSources.loadSources();
    }
  }

  setTheme(theme) {
    this.theme = theme;
    localStorage.setItem("plantdoc-theme", theme);
    this.applyTheme();
  }

  applyTheme() {
    const isDark = this.theme === "dark";
    if (isDark) {
      document.documentElement.classList.add("dark");
    } else {
      document.documentElement.classList.remove("dark");
    }

    if (this.themeLightBtn && this.themeDarkBtn) {
      if (isDark) {
        this.themeDarkBtn.className =
          "p-1 rounded-DEFAULT bg-surface-container-lowest text-primary shadow-xs";
        this.themeLightBtn.className =
          "p-1 rounded-DEFAULT text-outline hover:text-on-surface";
      } else {
        this.themeLightBtn.className =
          "p-1 rounded-DEFAULT bg-surface-container-lowest text-primary shadow-xs";
        this.themeDarkBtn.className =
          "p-1 rounded-DEFAULT text-outline hover:text-on-surface";
      }
    }
  }
}

// Global bootstrap
document.addEventListener("DOMContentLoaded", () => {
  const app = new App();
  window.app = app;
  app.init().catch((err) => console.error("App initialization failed:", err));
});
