/**
 * API client layer communicating with the FastAPI backend.
 */

const API_BASE = ""; // Relative path when served from same host/port

export const api = {
  // System
  async getHealth() {
    const res = await fetch(`${API_BASE}/health`);
    return res.json();
  },

  // LLM Endpoints
  async getAvailableLLMs() {
    const res = await fetch(`${API_BASE}/llm/available`);
    if (!res.ok) throw new Error(`Failed to fetch available LLMs: ${res.statusText}`);
    return res.json();
  },

  async getActiveLLM() {
    const res = await fetch(`${API_BASE}/llm/active`);
    if (!res.ok) throw new Error(`Failed to fetch active LLM: ${res.statusText}`);
    return res.json();
  },

  async connectLLM(provider, model, apiKey = null, baseUrl = null) {
    const res = await fetch(`${API_BASE}/llm/connect`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider,
        model,
        api_key: apiKey,
        base_url: baseUrl,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to connect to LLM");
    }
    return data;
  },

  // Chat Endpoints
  async listSessions() {
    const res = await fetch(`${API_BASE}/chat/sessions`);
    if (!res.ok) throw new Error("Failed to load chat sessions");
    return res.json();
  },

  async getSession(sessionId) {
    const res = await fetch(`${API_BASE}/chat/sessions/${sessionId}`);
    if (!res.ok) throw new Error(`Failed to load session ${sessionId}`);
    return res.json();
  },

  async deleteSession(sessionId) {
    const res = await fetch(`${API_BASE}/chat/sessions/${sessionId}`, {
      method: "DELETE",
    });
    if (!res.ok) throw new Error("Failed to delete session");
    return res.json();
  },

  async renameSession(sessionId, title) {
    const res = await fetch(`${API_BASE}/chat/sessions/${sessionId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!res.ok) throw new Error("Failed to rename session");
    return res.json();
  },

  /**
   * Sends a message and calls onToken/onDone callbacks as Server-Sent Events arrive.
   */
  async sendMessageStream(message, sessionId, { grounded = true, userRole = null, userRoles = null, onSessionInfo, onStep, onToken, onDone, onError }) {
    const controller = new AbortController();
    const INACTIVITY_TIMEOUT_MS = 600000; // 10 minutes for local CPU inference
    let activityTimeout = setTimeout(() => {
      controller.abort(new Error("Assistant response timed out after 10 minutes."));
    }, INACTIVITY_TIMEOUT_MS);

    const resetTimeout = () => {
      clearTimeout(activityTimeout);
      activityTimeout = setTimeout(() => {
        controller.abort(new Error("Assistant stream stalled. Connection timed out."));
      }, INACTIVITY_TIMEOUT_MS);
    };

    try {
      const payload = {
        message,
        session_id: sessionId || null,
        grounded: Boolean(grounded),
        user_role: userRole || null,
      };
      if (userRoles && Array.isArray(userRoles) && userRoles.length) {
        payload.user_roles = userRoles;
      }

      const res = await fetch(`${API_BASE}/chat/send`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `Server returned ${res.status}`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;

        resetTimeout();
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n\n");
        buffer = lines.pop(); // Keep incomplete tail in buffer

        for (const line of lines) {
          const trimmed = line.trim();
          if (trimmed.startsWith(":")) {
            // SSE comment / heartbeat
            resetTimeout();
            continue;
          }
          if (!trimmed.startsWith("data: ")) continue;
          const jsonStr = trimmed.slice(6);
          try {
            const event = JSON.parse(jsonStr);
            resetTimeout();
            if (event.type === "ping") {
              // Server heartbeat ping
              continue;
            } else if (event.type === "session_info" && onSessionInfo) {
              onSessionInfo(event);
            } else if (event.type === "step" && onStep) {
              onStep(event.step);
            } else if (event.type === "token" && onToken) {
              onToken(event.token);
            } else if (event.type === "done" && onDone) {
              clearTimeout(activityTimeout);
              onDone(event);
            } else if (event.type === "error" && onError) {
              clearTimeout(activityTimeout);
              onError(new Error(event.detail));
            }
          } catch (e) {
            console.warn("SSE JSON parse error:", e, jsonStr);
          }
        }
      }
    } catch (err) {
      clearTimeout(activityTimeout);
      const isAbort = err.name === "AbortError" || String(err.message).toLowerCase().includes("aborted");
      const cleanErr = isAbort
        ? new Error("The request timed out or was interrupted while generating. Please try again.")
        : err;
      if (onError) onError(cleanErr);
      else console.error("Stream error:", cleanErr);
    }
  },

  // Document Ingestion Endpoints
  async listDocuments() {
    const res = await fetch(`${API_BASE}/documents`);
    if (!res.ok) throw new Error("Failed to list documents");
    return res.json();
  },

  async getDocument(docId) {
    const res = await fetch(`${API_BASE}/documents/${docId}`);
    if (!res.ok) throw new Error("Failed to get document");
    return res.json();
  },

  async deleteDocument(docId) {
    const res = await fetch(`${API_BASE}/documents/${encodeURIComponent(docId)}`, {
      method: "DELETE",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to delete document");
    return data;
  },

  /**
   * Uploads PDF with live SSE progress callback.
   */
  async uploadDocumentWithProgress(file, { roles = null, onProgress, onRevisionCandidate, onExactDuplicate, onComplete, onError }) {
    const formData = new FormData();
    formData.append("file", file);
    if (roles && roles.length) {
      formData.append("roles", JSON.stringify(roles));
    }

    try {
      const res = await fetch(`${API_BASE}/documents/upload?stream=true`, {
        method: "POST",
        body: formData,
      });

      // Handle Exact Duplicate (409)
      if (res.status === 409) {
        const data = await res.json();
        if (onExactDuplicate) onExactDuplicate(data);
        return;
      }

      // Handle Revision Candidate (202)
      if (res.status === 202) {
        const data = await res.json();
        if (onRevisionCandidate) onRevisionCandidate(data);
        return;
      }

      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || `Upload failed with status ${res.status}`);
      }

      // Stream SSE progress
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n\n");
        buffer = lines.pop();

        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed.startsWith("data: ")) continue;
          const jsonStr = trimmed.slice(6);
          try {
            const event = JSON.parse(jsonStr);
            if (event.type === "progress" && onProgress) {
              onProgress(event);
            } else if (event.type === "complete" && onComplete) {
              onComplete(event);
            }
          } catch (e) {
            console.warn("Upload SSE parse error:", e);
          }
        }
      }
    } catch (err) {
      if (onError) onError(err);
      else console.error("Upload error:", err);
    }
  },

  async confirmRevision(stagedId, action) {
    const res = await fetch(`${API_BASE}/documents/revision/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ staged_id: stagedId, action }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to confirm revision");
    }
    return data;
  },

  getDocumentFileUrl(docId) {
    return `${API_BASE}/documents/${docId}/file`;
  },

  async clearDocuments() {
    const res = await fetch(`${API_BASE}/documents`, {
      method: "DELETE",
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to clear documents");
    }
    return data;
  },
  // Review Queue Endpoints
  async getReviewQueue() {
    const res = await fetch(`${API_BASE}/review/queue`);
    if (!res.ok) throw new Error('Failed to fetch review queue');
    return res.json();
  },

  async getReviewStats() {
    const res = await fetch(`${API_BASE}/review/stats`);
    if (!res.ok) throw new Error('Failed to fetch review stats');
    return res.json();
  },

  async getReviewDocumentChunks(docId) {
    const res = await fetch(`${API_BASE}/review/document/${docId}`);
    if (!res.ok) throw new Error('Failed to fetch document review chunks');
    return res.json();
  },

  async getChunk(chunkId) {
    const res = await fetch(`${API_BASE}/review/chunk/${chunkId}`);
    if (!res.ok) throw new Error("Failed to fetch chunk details");
    return res.json();
  },

  async updateChunk(chunkId, updates) {
    const res = await fetch(`${API_BASE}/review/chunk/${chunkId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(updates),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to update chunk');
    return data;
  },

  async approveAllChunks(docId) {
    const res = await fetch(`${API_BASE}/review/document/${docId}/approve-all`, {
      method: 'POST',
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to approve chunks');
    return data;
  },

  async createChunk(docId, { page = 0, block_type = "text", content = "", bbox = [0, 0, 0, 0] }) {
    const res = await fetch(`${API_BASE}/review/document/${docId}/chunk`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page, block_type, content, bbox, verification_status: "verified" }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Failed to create chunk");
    return data;
  },

  getChunkImageUrl(chunkId) {
    return `${API_BASE}/review/chunk/${chunkId}/image`;
  },

  // Stage 3 Web Review Items
  async listReviewItems(status = null, flag = null) {
    let url = `${API_BASE}/review/items?`;
    if (status) url += `status=${encodeURIComponent(status)}&`;
    if (flag) url += `flag=${encodeURIComponent(flag)}&`;
    const res = await fetch(url);
    if (!res.ok) throw new Error("Failed to load review items");
    return res.json();
  },

  async getReviewItemDetail(itemId) {
    const res = await fetch(`${API_BASE}/review/items/${itemId}`);
    if (!res.ok) throw new Error(`Failed to load review item ${itemId}`);
    return res.json();
  },

  async approveReviewItem(itemId) {
    const res = await fetch(`${API_BASE}/review/items/${itemId}/approve`, { method: "POST" });
    if (!res.ok) throw new Error("Failed to approve review item");
    return res.json();
  },

  async rejectReviewItem(itemId, reason = "") {
    const res = await fetch(`${API_BASE}/review/items/${itemId}/reject?reason=${encodeURIComponent(reason)}`, {
      method: "POST",
    });
    if (!res.ok) throw new Error("Failed to reject review item");
    return res.json();
  },

  async editReviewChunk(itemId, chunkId, newContent) {
    const res = await fetch(`${API_BASE}/review/items/${itemId}/chunk/${chunkId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ new_content: newContent }),
    });
    if (!res.ok) throw new Error("Failed to edit review chunk");
    return res.json();
  },

  async rejectSingleChunk(itemId, chunkId) {
    const res = await fetch(`${API_BASE}/review/items/${itemId}/chunk/${chunkId}/reject`, { method: "POST" });
    if (!res.ok) throw new Error("Failed to reject single chunk");
    return res.json();
  },

  async bulkApproveZeroRisk(confirmCount) {
    const res = await fetch(`${API_BASE}/review/bulk-approve-zero-risk`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm_count: confirmCount }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Bulk approval failed");
    return data;
  },

  // Admin Data Maintenance Endpoints
  async getClearChunksPreview() {
    const res = await fetch(`${API_BASE}/admin/clear-chunks/preview`);
    if (!res.ok) throw new Error("Failed to load clear-chunks preview counts");
    return res.json();
  },

  async clearAllChunks(confirmToken, { reason = "ui_danger_zone_clear_all_chunks", backup = true } = {}) {
    const res = await fetch(`${API_BASE}/admin/clear-chunks`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        confirm: confirmToken,
        reason,
        backup,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `Clear chunks failed with status ${res.status}`);
    }
    return data;
  },

  // Role-Based Access Control (RBAC) Endpoints
  async getRoles() {
    const res = await fetch(`${API_BASE}/admin/roles`);
    if (!res.ok) throw new Error("Failed to load roles");
    return res.json();
  },

  async createRole(name, description = "") {
    const res = await fetch(`${API_BASE}/admin/roles`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, description }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to create role");
    return data;
  },

  async deleteRole(roleName) {
    const res = await fetch(`${API_BASE}/admin/roles/${encodeURIComponent(roleName)}`, {
      method: "DELETE",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to delete role");
    return data;
  },

  async updateDocumentRoles(docId, roles) {
    const res = await fetch(`${API_BASE}/admin/documents/${encodeURIComponent(docId)}/roles`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ roles }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to update document roles");
    return data;
  },

  // ---------------------------------------------------------------------------
  // User Authentication & Session Management
  // ---------------------------------------------------------------------------
  getCurrentUser() {
    try {
      const u = localStorage.getItem("plantdoc_current_user");
      return u ? JSON.parse(u) : null;
    } catch {
      return null;
    }
  },

  setCurrentUser(user) {
    if (user) {
      localStorage.setItem("plantdoc_current_user", JSON.stringify(user));
    } else {
      localStorage.removeItem("plantdoc_current_user");
    }
  },

  logout() {
    localStorage.removeItem("plantdoc_current_user");
    localStorage.removeItem("plantdoc_active_role");
  },

  async signup({ username, full_name, password, email = null, roles = null }) {
    const res = await fetch(`${API_BASE}/auth/signup`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, full_name, password, email, roles }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Signup failed");
    if (data.user) {
      this.setCurrentUser(data.user);
    }
    return data;
  },

  async login({ username, password }) {
    const res = await fetch(`${API_BASE}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Login failed");
    if (data.user) {
      this.setCurrentUser(data.user);
    }
    return data;
  },

  async getMe() {
    const currentUser = this.getCurrentUser();
    if (!currentUser?.id) return null;
    const res = await fetch(`${API_BASE}/auth/me`, {
      headers: { "X-User-ID": currentUser.id },
    });
    if (!res.ok) {
      this.logout();
      return null;
    }
    const data = await res.json();
    if (data.user) this.setCurrentUser(data.user);
    return data.user;
  },

  // ---------------------------------------------------------------------------
  // Enterprise User Directory & Role Assignment (Scale for 1000's of Users)
  // ---------------------------------------------------------------------------
  async listUsers({ search = "", role = "", page = 1, limit = 25 } = {}) {
    const params = new URLSearchParams();
    if (search) params.set("search", search);
    if (role && role !== "all") params.set("role", role);
    params.set("page", page);
    params.set("limit", limit);

    const res = await fetch(`${API_BASE}/admin/users?${params.toString()}`);
    if (!res.ok) throw new Error("Failed to load user directory");
    return res.json();
  },

  async updateUserRoles(userId, roles) {
    const res = await fetch(`${API_BASE}/admin/users/${encodeURIComponent(userId)}/roles`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ roles }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to update user roles");
    return data;
  },

  async bulkUpdateUserRoles({ userIds, action, roles }) {
    const res = await fetch(`${API_BASE}/admin/users/bulk-roles`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_ids: userIds, action, roles }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to execute bulk role assignment");
    return data;
  },

  async seedMockUsers(count = 50) {
    const res = await fetch(`${API_BASE}/admin/users/seed-mock`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ count }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to seed mock users");
    return data;
  },

  async deleteUser(userId) {
    const res = await fetch(`${API_BASE}/admin/users/${encodeURIComponent(userId)}`, {
      method: "DELETE",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to delete user account");
    return data;
  },

  // ---------------------------------------------------------------------------
  // Stage 4 Web Sources Management API
  // ---------------------------------------------------------------------------
  async listWebSources() {
    const res = await fetch(`${API_BASE}/web/sources`);
    if (!res.ok) throw new Error("Failed to load web sources");
    return res.json();
  },

  async createWebSource(sourceData) {
    const res = await fetch(`${API_BASE}/web/sources`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sourceData),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to create web source");
    return data;
  },

  async refreshWebSource(sourceId, force = true) {
    const res = await fetch(`${API_BASE}/web/sources/${encodeURIComponent(sourceId)}/refresh?force=${force}`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to refresh source");
    return data;
  },

  async togglePauseWebSource(sourceId) {
    const res = await fetch(`${API_BASE}/web/sources/${encodeURIComponent(sourceId)}/toggle-pause`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to toggle pause status");
    return data;
  },

  async refreshAllWebSources(force = false) {
    const res = await fetch(`${API_BASE}/web/refresh-all?force=${force}`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to refresh all sources");
    return data;
  },

  async deleteWebSource(sourceId) {
    const res = await fetch(`${API_BASE}/web/sources/${encodeURIComponent(sourceId)}`, {
      method: "DELETE",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to delete web source");
    return data;
  },

  async discoverWebSource(sourceId) {
    const res = await fetch(`${API_BASE}/web/sources/${encodeURIComponent(sourceId)}/discover`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to run discovery");
    return data;
  },

  async approveWebSourceUrls(sourceId, minRelevance = 0.0, maxPages = null) {
    let url = `${API_BASE}/web/sources/${encodeURIComponent(sourceId)}/approve?min_relevance=${minRelevance}`;
    if (maxPages) url += `&max_pages=${maxPages}`;
    const res = await fetch(url, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to approve URLs");
    return data;
  },

  async fetchWebSourceUrls(sourceId) {
    const res = await fetch(`${API_BASE}/web/sources/${encodeURIComponent(sourceId)}/fetch`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to fetch approved pages");
    return data;
  },

  async listWebSourceUrls(sourceId, limit = 100) {
    const res = await fetch(`${API_BASE}/web/sources/${encodeURIComponent(sourceId)}/urls?limit=${limit}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to list URLs");
    return data;
  },

  // ---------------------------------------------------------------------------
  // Admin Sync, Changes, and Review Endpoints (Section F)
  // ---------------------------------------------------------------------------
  async listAdminSources() {
    const res = await fetch(`${API_BASE}/admin/sources`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to load sources");
    return data;
  },

  async addAdminSource(payload) {
    const res = await fetch(`${API_BASE}/admin/sources`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to add source");
    return data;
  },

  async updateAdminSource(name, payload) {
    const res = await fetch(`${API_BASE}/admin/sources/${encodeURIComponent(name)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to update source");
    return data;
  },

  async deleteAdminSource(name, purgeChunks = false) {
    const res = await fetch(`${API_BASE}/admin/sources/${encodeURIComponent(name)}?purge_chunks=${purgeChunks}`, {
      method: "DELETE",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to delete source");
    return data;
  },

  async previewAdminSource(name) {
    const res = await fetch(`${API_BASE}/admin/sources/${encodeURIComponent(name)}/preview`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to preview source");
    return data;
  },

  async syncAdminSource(name) {
    const res = await fetch(`${API_BASE}/admin/sources/${encodeURIComponent(name)}/sync`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to sync source");
    return data;
  },

  async listAdminRuns(source = null, limit = 50) {
    let url = `${API_BASE}/admin/runs?limit=${limit}`;
    if (source) url += `&source=${encodeURIComponent(source)}`;
    const res = await fetch(url);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to load runs");
    return data;
  },

  async listAdminChanges() {
    const res = await fetch(`${API_BASE}/admin/changes`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to load changes");
    return data;
  },

  async getAdminDiff(filePath) {
    const res = await fetch(`${API_BASE}/admin/changes/diff?file_path=${encodeURIComponent(filePath)}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to load diff");
    return data;
  },

  async listAdminReviewItems(status = null, kind = null) {
    let url = `${API_BASE}/admin/review/items?`;
    if (status) url += `status=${encodeURIComponent(status)}&`;
    if (kind) url += `kind=${encodeURIComponent(kind)}&`;
    const res = await fetch(url);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to load review items");
    return data;
  },

  async getAdminReviewItem(itemId) {
    const res = await fetch(`${API_BASE}/admin/review/items/${encodeURIComponent(itemId)}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to load review item");
    return data;
  },

  async approveAdminReviewItem(itemId) {
    const res = await fetch(`${API_BASE}/admin/review/items/${encodeURIComponent(itemId)}/approve`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to approve review item");
    return data;
  },

  async rejectAdminReviewItem(itemId, reason = "") {
    const res = await fetch(`${API_BASE}/admin/review/items/${encodeURIComponent(itemId)}/reject?reason=${encodeURIComponent(reason)}`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to reject review item");
    return data;
  },

  async bulkApproveAdminUnflagged() {
    const res = await fetch(`${API_BASE}/admin/review/bulk-approve`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Bulk approval failed");
    return data;
  },

  async bulkApproveAdminAll() {
    const res = await fetch(`${API_BASE}/admin/review/bulk-approve?include_flagged=true`, {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Bulk approval failed");
    return data;
  },

  async editAdminReviewChunk(chunkId, content) {
    const res = await fetch(`${API_BASE}/admin/review/chunks/${encodeURIComponent(chunkId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to edit chunk");
    return data;
  },

  async getAdminDataCounts() {
    const res = await fetch(`${API_BASE}/admin/data/counts`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Failed to load data counts");
    return data;
  },
};
