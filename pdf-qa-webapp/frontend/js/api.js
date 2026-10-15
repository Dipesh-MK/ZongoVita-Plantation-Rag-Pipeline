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
  async sendMessageStream(message, sessionId, { grounded = true, onSessionInfo, onStep, onToken, onDone, onError }) {
    try {
      const res = await fetch(`${API_BASE}/chat/send`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message,
          session_id: sessionId || null,
          grounded: Boolean(grounded),
        }),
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

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n\n");
        buffer = lines.pop(); // Keep incomplete tail in buffer

        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed.startsWith("data: ")) continue;
          const jsonStr = trimmed.slice(6);
          try {
            const event = JSON.parse(jsonStr);
            if (event.type === "session_info" && onSessionInfo) {
              onSessionInfo(event);
            } else if (event.type === "step" && onStep) {
              onStep(event.step);
            } else if (event.type === "token" && onToken) {
              onToken(event.token);
            } else if (event.type === "done" && onDone) {
              onDone(event);
            } else if (event.type === "error" && onError) {
              onError(new Error(event.detail));
            }
          } catch (e) {
            console.warn("SSE JSON parse error:", e, jsonStr);
          }
        }
      }
    } catch (err) {
      if (onError) onError(err);
      else console.error("Stream error:", err);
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

  /**
   * Uploads PDF with live SSE progress callback.
   */
  async uploadDocumentWithProgress(file, { onProgress, onRevisionCandidate, onExactDuplicate, onComplete, onError }) {
    const formData = new FormData();
    formData.append("file", file);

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
};
