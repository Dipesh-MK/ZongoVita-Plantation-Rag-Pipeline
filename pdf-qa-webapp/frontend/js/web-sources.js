/**
 * Web Sources Management Controller.
 * Handles listing, adding, refreshing, and pausing/resuming web crawl sources.
 */

import { api } from "./api.js";

export class WebSourcesController {
  constructor(app) {
    this.app = app;

    // View elements
    this.container = document.getElementById("view-web-sources");
    this.sourcesList = document.getElementById("web-sources-list");
    this.sourcesBadge = document.getElementById("web-sources-badge");
    this.btnRefreshAll = document.getElementById("btn-refresh-all-sources");
    this.btnOpenAddModal = document.getElementById("btn-open-add-source-modal");

    // Add Source Modal
    this.addModal = document.getElementById("modal-add-source");
    this.addForm = document.getElementById("form-add-source");
    this.btnCancelAdd = document.getElementById("btn-cancel-add-source");
  }

  async init() {
    if (this.btnRefreshAll) {
      this.btnRefreshAll.addEventListener("click", () => this._handleRefreshAll());
    }

    if (this.btnOpenAddModal) {
      this.btnOpenAddModal.addEventListener("click", () => this._openAddModal());
    }

    if (this.btnCancelAdd && this.addModal) {
      this.btnCancelAdd.addEventListener("click", () => {
        this.addModal.style.display = "none";
      });
    }

    if (this.addForm) {
      this.addForm.addEventListener("submit", (e) => this._handleSubmitAddSource(e));
    }

    await this.loadSources().catch((e) => console.warn("Failed initial sources load:", e));
  }

  async loadSources() {
    if (!this.sourcesList) return;
    try {
      const data = await api.listWebSources();
      const sources = data.sources || [];

      if (this.sourcesBadge) {
        this.sourcesBadge.textContent = String(sources.length);
      }

      this.sourcesList.innerHTML = "";

      if (sources.length === 0) {
        this.sourcesList.innerHTML = `
          <div class="p-8 rounded-lg border border-dashed border-outline-variant text-center bg-surface-container-low/40">
            <span class="material-symbols-outlined text-[36px] text-outline mb-2">travel_explore</span>
            <h3 class="font-headline-sm text-sm font-semibold text-on-surface">No Web Sources Configured</h3>
            <p class="font-body-sm text-xs text-outline mt-1 max-w-sm mx-auto">
              Add a documentation seed URL to begin URL-agnostic discovery, polite ingestion, and review.
            </p>
          </div>
        `;
        return;
      }

      sources.forEach((src) => {
        const card = this._createSourceCard(src);
        this.sourcesList.appendChild(card);
      });
    } catch (err) {
      console.error("Failed to load web sources:", err);
      if (this.sourcesList) {
        this.sourcesList.innerHTML = `
          <div class="p-4 rounded bg-error-container text-on-error-container text-xs">
            Failed to load web sources: ${this._escapeHtml(err.message)}
          </div>
        `;
      }
    }
  }

  _createSourceCard(src) {
    const card = document.createElement("div");
    card.className =
      "p-4 rounded-lg bg-surface-container-low border border-outline-variant/70 shadow-xs space-y-3";
    card.dataset.sourceId = src.source_id;

    const isActive = src.status !== "paused";
    const statusChip = isActive
      ? `<span class="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600 font-code-sm text-xs font-semibold">Active</span>`
      : `<span class="px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-600 font-code-sm text-xs font-semibold">Paused</span>`;

    let seeds = [];
    try {
      seeds = typeof src.seed_urls === "string" ? JSON.parse(src.seed_urls) : src.seed_urls || [];
    } catch {
      seeds = [String(src.seed_urls)];
    }

    const stats = src.stats || { discovered: 0, approved: 0, fetched: 0 };

    card.innerHTML = `
      <div class="flex flex-wrap items-start justify-between gap-2">
        <div class="space-y-1 max-w-xl">
          <div class="flex items-center gap-2">
            <h3 class="font-headline-sm text-sm font-bold text-on-surface">${this._escapeHtml(src.name)}</h3>
            ${statusChip}
          </div>
          <p class="font-code-sm text-xs text-outline break-all">${this._escapeHtml(seeds.join(", "))}</p>
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          <button type="button" class="btn-discover-source px-2.5 py-1 rounded bg-blue-600 text-white hover:bg-blue-700 font-headline-sm text-xs font-semibold shadow-xs transition-colors flex items-center gap-1" title="Discover candidate URLs via sitemaps and BFS">
            <span class="material-symbols-outlined text-[14px]">travel_explore</span>
            1. Discover
          </button>
          <button type="button" class="btn-approve-source px-2.5 py-1 rounded bg-emerald-600 text-white hover:bg-emerald-700 font-headline-sm text-xs font-semibold shadow-xs transition-colors flex items-center gap-1" title="Approve candidate URLs for fetching">
            <span class="material-symbols-outlined text-[14px]">check_circle</span>
            2. Approve
          </button>
          <button type="button" class="btn-fetch-source px-2.5 py-1 rounded bg-amber-600 text-white hover:bg-amber-700 font-headline-sm text-xs font-semibold shadow-xs transition-colors flex items-center gap-1" title="Fetch approved URLs, extract content, and stage in Review Queue">
            <span class="material-symbols-outlined text-[14px]">download</span>
            3. Fetch & Ingest
          </button>
          <button type="button" class="btn-refresh-source px-2.5 py-1 rounded bg-surface-container border border-outline-variant hover:bg-surface-container-high text-on-surface font-headline-sm text-xs font-medium transition-colors flex items-center gap-1" title="Check conditional GET for modified pages">
            <span class="material-symbols-outlined text-[14px]">sync</span>
            Refresh
          </button>
          <button type="button" class="btn-toggle-pause px-2 py-1 rounded border border-outline-variant hover:bg-surface-container font-headline-sm text-xs font-medium text-on-surface transition-colors">
            ${isActive ? "Pause" : "Resume"}
          </button>
          <button type="button" class="btn-delete-source px-2 py-1 text-error hover:bg-error-container/20 rounded font-code-sm text-xs transition-colors" title="Delete source">
            <span class="material-symbols-outlined text-[16px]">delete</span>
          </button>
        </div>
      </div>

      <!-- Pipeline Status / Progress Message Banner -->
      <div class="status-banner hidden px-3 py-1.5 rounded text-xs font-body-sm transition-all"></div>

      <!-- Stats Metrics Bar -->
      <div class="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-outline-variant/40 text-xs">
        <div class="flex flex-wrap items-center gap-3">
          <span class="text-outline font-body-sm">Scope: <strong class="text-on-surface">${this._escapeHtml(src.scope?.mode || "same_host")}</strong></span>
          <span class="text-outline font-body-sm">Depth: <strong class="text-on-surface">${src.max_depth || 2}</strong></span>
          <span class="text-outline font-body-sm">Max Pages: <strong class="text-on-surface">${src.max_pages || 200}</strong></span>
          <span class="text-outline font-body-sm">Discovered: <strong class="text-blue-500 font-code-sm text-sm">${stats.discovered || 0}</strong></span>
          <span class="text-outline font-body-sm">Approved: <strong class="text-emerald-600 font-code-sm text-sm">${stats.approved || 0}</strong></span>
          <span class="text-outline font-body-sm">Fetched: <strong class="text-amber-600 font-code-sm text-sm">${stats.fetched || 0}</strong></span>
        </div>
        <div class="flex items-center gap-2">
          <button type="button" class="btn-toggle-urls text-primary hover:underline font-code-sm text-xs flex items-center gap-1">
            <span class="material-symbols-outlined text-[14px]">list</span>
            <span>View URLs (<span class="url-count">${(stats.discovered || 0) + (stats.approved || 0) + (stats.fetched || 0)}</span>)</span>
          </button>
          <a href="#" class="btn-goto-review text-amber-600 hover:underline font-headline-sm text-xs font-semibold flex items-center gap-1">
            <span class="material-symbols-outlined text-[14px]">rate_review</span>
            <span>Review Queue</span>
          </a>
        </div>
      </div>

      <!-- URLs Drawer / Table Container -->
      <div class="urls-drawer hidden pt-3 border-t border-outline-variant/30 space-y-2">
        <div class="flex items-center justify-between text-xs text-outline">
          <span class="font-semibold">Discovered & Fetched URLs</span>
          <span class="text-xs">Showing up to 100 entries</span>
        </div>
        <div class="urls-table-container max-h-56 overflow-y-auto rounded border border-outline-variant/60 bg-surface-container-lowest text-xs">
          <div class="p-3 text-outline text-center">Loading URLs...</div>
        </div>
      </div>
    `;

    const statusBanner = card.querySelector(".status-banner");
    const showStatus = (text, type = "info") => {
      statusBanner.classList.remove("hidden", "bg-blue-500/10", "text-blue-600", "bg-emerald-500/10", "text-emerald-700", "bg-error/10", "text-error");
      if (type === "success") {
        statusBanner.classList.add("bg-emerald-500/10", "text-emerald-700");
      } else if (type === "error") {
        statusBanner.classList.add("bg-error/10", "text-error");
      } else {
        statusBanner.classList.add("bg-blue-500/10", "text-blue-600");
      }
      statusBanner.innerHTML = text;
    };

    // 1. Discover Action
    const discoverBtn = card.querySelector(".btn-discover-source");
    discoverBtn.addEventListener("click", async () => {
      discoverBtn.disabled = true;
      discoverBtn.innerHTML = `<span class="material-symbols-outlined text-[14px] animate-spin">sync</span> Discovering...`;
      showStatus("Step 1/3: Reading sitemaps and BFS link hierarchy. This may take a few moments...", "info");
      try {
        const res = await api.discoverWebSource(src.source_id);
        showStatus(`Discovery completed: found <strong>${res.discovered_count}</strong> candidate URLs. Next: click <strong>2. Approve</strong> to approve them for fetching.`, "success");
        await this.loadSources();
      } catch (err) {
        showStatus(`Discovery failed: ${err.message}`, "error");
      } finally {
        discoverBtn.disabled = false;
        discoverBtn.innerHTML = `<span class="material-symbols-outlined text-[14px]">travel_explore</span> 1. Discover`;
      }
    });

    // 2. Approve Action
    const approveBtn = card.querySelector(".btn-approve-source");
    approveBtn.addEventListener("click", async () => {
      approveBtn.disabled = true;
      approveBtn.innerHTML = `<span class="material-symbols-outlined text-[14px] animate-spin">sync</span> Approving...`;
      showStatus("Step 2/3: Approving candidate URLs up to max pages limit...", "info");
      try {
        const res = await api.approveWebSourceUrls(src.source_id, 0.0);
        showStatus(`Approved <strong>${res.approved_count}</strong> URLs. Next: click <strong>3. Fetch & Ingest</strong> to scrape, chunk, and stage them.`, "success");
        await this.loadSources();
      } catch (err) {
        showStatus(`Approval failed: ${err.message}`, "error");
      } finally {
        approveBtn.disabled = false;
        approveBtn.innerHTML = `<span class="material-symbols-outlined text-[14px]">check_circle</span> 2. Approve`;
      }
    });

    // 3. Fetch Action
    const fetchBtn = card.querySelector(".btn-fetch-source");
    fetchBtn.addEventListener("click", async () => {
      fetchBtn.disabled = true;
      fetchBtn.innerHTML = `<span class="material-symbols-outlined text-[14px] animate-spin">sync</span> Fetching...`;
      showStatus("Step 3/3: Polite fetching in progress (obeying robots.txt, 2s rate limit, SSRF guard). Extracting content and staging into Review Queue...", "info");
      try {
        const res = await api.fetchWebSourceUrls(src.source_id);
        if (res.status === "noop") {
          showStatus(res.message, "info");
        } else {
          showStatus(`Fetch completed: <strong>${res.fetched_count}</strong> pages fetched, <strong>${res.chunks_staged}</strong> chunks staged in <a href="#" class="underline font-bold goto-review-link">Review Queue</a>.`, "success");
          const link = statusBanner.querySelector(".goto-review-link");
          if (link) {
            link.addEventListener("click", (e) => {
              e.preventDefault();
              if (this.app?.switchView) this.app.switchView("review-queue");
            });
          }
        }
        await this.loadSources();
      } catch (err) {
        showStatus(`Fetch failed: ${err.message}`, "error");
      } finally {
        fetchBtn.disabled = false;
        fetchBtn.innerHTML = `<span class="material-symbols-outlined text-[14px]">download</span> 3. Fetch & Ingest`;
      }
    });

    // Goto Review Queue link
    const gotoReviewLink = card.querySelector(".btn-goto-review");
    if (gotoReviewLink) {
      gotoReviewLink.addEventListener("click", (e) => {
        e.preventDefault();
        if (this.app?.switchView) this.app.switchView("review-queue");
      });
    }

    // Toggle URLs Drawer
    const toggleUrlsBtn = card.querySelector(".btn-toggle-urls");
    const urlsDrawer = card.querySelector(".urls-drawer");
    const urlsTableContainer = card.querySelector(".urls-table-container");
    toggleUrlsBtn.addEventListener("click", async () => {
      const isHidden = urlsDrawer.classList.contains("hidden");
      if (isHidden) {
        urlsDrawer.classList.remove("hidden");
        toggleUrlsBtn.querySelector("span:last-child").textContent = "Hide URLs";
        try {
          const uData = await api.listWebSourceUrls(src.source_id, 100);
          const urls = uData.urls || [];
          if (urls.length === 0) {
            urlsTableContainer.innerHTML = `<div class="p-4 text-center text-outline">No URLs registered yet. Run <strong>1. Discover</strong> to find candidate pages.</div>`;
          } else {
            let rows = urls.map(u => {
              let badgeClass = "bg-surface-container text-outline";
              if (u.status === "discovered") badgeClass = "bg-blue-500/15 text-blue-600";
              else if (u.status === "approved") badgeClass = "bg-emerald-500/15 text-emerald-600";
              else if (u.status === "fetched") badgeClass = "bg-amber-500/15 text-amber-700";
              else if (u.status === "failed") badgeClass = "bg-error/15 text-error";

              const rel = u.relevance !== null && u.relevance !== undefined ? (u.relevance * 100).toFixed(0) + "%" : "-";
              return `
                <tr class="border-b border-outline-variant/30 hover:bg-surface-container-low">
                  <td class="p-2"><span class="px-1.5 py-0.5 rounded text-[10px] font-semibold ${badgeClass}">${u.status}</span></td>
                  <td class="p-2 max-w-xs truncate" title="${this._escapeHtml(u.canonical_url)}">
                    <a href="${this._escapeHtml(u.canonical_url)}" target="_blank" class="text-primary hover:underline">${this._escapeHtml(u.canonical_url)}</a>
                  </td>
                  <td class="p-2 text-center text-outline">${u.depth}</td>
                  <td class="p-2 text-right font-code-sm font-semibold">${rel}</td>
                </tr>
              `;
            }).join("");

            urlsTableContainer.innerHTML = `
              <table class="w-full text-left border-collapse">
                <thead class="bg-surface-container text-outline font-semibold border-b border-outline-variant/50 sticky top-0">
                  <tr>
                    <th class="p-2">Status</th>
                    <th class="p-2">Canonical URL</th>
                    <th class="p-2 text-center">Depth</th>
                    <th class="p-2 text-right">Relevance</th>
                  </tr>
                </thead>
                <tbody>${rows}</tbody>
              </table>
            `;
          }
        } catch (err) {
          urlsTableContainer.innerHTML = `<div class="p-3 text-error">Failed to load URLs: ${err.message}</div>`;
        }
      } else {
        urlsDrawer.classList.add("hidden");
        toggleUrlsBtn.querySelector("span:last-child").textContent = `View URLs (${(stats.discovered || 0) + (stats.approved || 0) + (stats.fetched || 0)})`;
      }
    });

    // Bind Refresh
    const refreshBtn = card.querySelector(".btn-refresh-source");
    refreshBtn.addEventListener("click", async () => {
      refreshBtn.disabled = true;
      refreshBtn.innerHTML = `<span class="material-symbols-outlined text-[14px] animate-spin">sync</span> Checking...`;
      showStatus("Checking conditional GET (ETag / If-Modified-Since) for modifications...", "info");
      try {
        const res = await api.refreshWebSource(src.source_id, true);
        showStatus(`Refresh check finished: evaluated <strong>${res.refreshed_count}</strong> URLs.`, "success");
        await this.loadSources();
      } catch (e) {
        showStatus(`Refresh error: ${e.message}`, "error");
      } finally {
        refreshBtn.disabled = false;
        refreshBtn.innerHTML = `<span class="material-symbols-outlined text-[14px]">sync</span> Refresh`;
      }
    });

    // Bind Toggle Pause
    const pauseBtn = card.querySelector(".btn-toggle-pause");
    pauseBtn.addEventListener("click", async () => {
      try {
        await api.togglePauseWebSource(src.source_id);
        await this.loadSources();
      } catch (e) {
        alert(`Failed to toggle pause status: ${e.message}`);
      }
    });

    // Bind Delete
    const deleteBtn = card.querySelector(".btn-delete-source");
    deleteBtn.addEventListener("click", async () => {
      if (!confirm(`Are you sure you want to delete source '${src.name}'?`)) return;
      try {
        await api.deleteWebSource(src.source_id);
        await this.loadSources();
      } catch (e) {
        alert(`Delete failed: ${e.message}`);
      }
    });

    return card;
  }

  _openAddModal() {
    if (!this.addModal) return;
    if (this.addForm) this.addForm.reset();
    this.addModal.style.display = "flex";
  }

  async _handleSubmitAddSource(e) {
    e.preventDefault();
    const name = document.getElementById("input-source-name")?.value.trim();
    const seedsRaw = document.getElementById("input-seed-urls")?.value.trim();
    const scopeMode = document.getElementById("select-scope-mode")?.value || "same_host";
    const refreshDays = parseInt(document.getElementById("input-refresh-days")?.value || "14", 10);
    const maxPages = parseInt(document.getElementById("input-max-pages")?.value || "200", 10);
    const maxDepth = parseInt(document.getElementById("input-max-depth")?.value || "2", 10);
    const keywordsRaw = document.getElementById("input-keywords")?.value.trim() || "";

    if (!name || !seedsRaw) {
      alert("Please provide both a source name and at least one seed URL.");
      return;
    }

    const seed_urls = seedsRaw.split("\n").map((u) => u.trim()).filter(Boolean);
    const keywords = keywordsRaw.split(",").map((k) => k.trim()).filter(Boolean);

    try {
      await api.createWebSource({
        name,
        seed_urls,
        scope_mode: scopeMode,
        refresh_days: refreshDays,
        max_pages: maxPages,
        max_depth: maxDepth,
        keywords,
      });
      this.addModal.style.display = "none";
      await this.loadSources();
    } catch (err) {
      alert(`Failed to create source: ${err.message}`);
    }
  }

  async _handleRefreshAll() {
    if (!confirm("Run refresh check across all active sources now?")) return;
    if (this.btnRefreshAll) {
      this.btnRefreshAll.disabled = true;
      this.btnRefreshAll.textContent = "Refreshing All...";
    }
    try {
      const res = await api.refreshAllWebSources(false);
      alert(`Completed refresh for ${res.active_sources_count} active sources (${res.total_urls_checked} URLs evaluated).`);
      await this.loadSources();
    } catch (err) {
      alert(`Refresh-all failed: ${err.message}`);
    } finally {
      if (this.btnRefreshAll) {
        this.btnRefreshAll.disabled = false;
        this.btnRefreshAll.textContent = "Refresh All Active";
      }
    }
  }

  _escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }
}
