/**
 * Chat module: handles chat sessions, message rendering, SSE streaming, and deletion.
 */

import { api } from "./api.js";

export class ChatController {
  constructor(app) {
    this.app = app;
    this.activeSessionId = null;
    this.sessions = [];
    this.isStreaming = false;
    this.activeChunkIds = null;

    // DOM Elements
    this.sessionsListEl = document.getElementById("sessions-list");
    this.messagesContainerEl = document.getElementById("messages-container");
    this.chatInputEl = document.getElementById("chat-input");
    this.sendBtnEl = document.getElementById("send-btn");
    this.newChatBtnEl = document.getElementById("new-chat-btn");
    this.sessionTitleHeaderEl = document.getElementById("session-title-header");
    this.renameSessionBtnEl = document.getElementById("rename-session-btn");
    this.ingestedCountBadgeEl = document.getElementById("ingested-count-badge");
    this.groundedModeToggleEl = document.getElementById("grounded-mode-toggle");

    const savedGrounded = localStorage.getItem("plantdoc_grounded_mode");
    this.groundedMode = savedGrounded === null ? true : savedGrounded === "true";
    if (this.groundedModeToggleEl) {
      this.groundedModeToggleEl.checked = this.groundedMode;
    }

    this._bindEvents();
  }

  _bindEvents() {
    if (this.groundedModeToggleEl) {
      this.groundedModeToggleEl.addEventListener("change", () => {
        this.groundedMode = Boolean(this.groundedModeToggleEl.checked);
        localStorage.setItem("plantdoc_grounded_mode", String(this.groundedMode));
      });
    }

    // New Chat
    if (this.newChatBtnEl) {
      this.newChatBtnEl.addEventListener("click", () => this.startNewChat());
    }

    // Send Button
    if (this.sendBtnEl) {
      this.sendBtnEl.addEventListener("click", () => this.sendMessage());
    }

    // Input Keydown (Enter to send, Shift+Enter for newline)
    if (this.chatInputEl) {
      this.chatInputEl.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey) {
          e.preventDefault();
          this.sendMessage();
        }
      });
    }

    // Rename Session
    if (this.renameSessionBtnEl) {
      this.renameSessionBtnEl.addEventListener("click", () => this.promptRenameSession());
    }

    // Global shortcut Ctrl+N
    window.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "n") {
        e.preventDefault();
        this.startNewChat();
      }
    });
  }

  async init() {
    await this.updateDocumentCountBadge();
    await this.loadSessions();
    if (this.sessions.length > 0) {
      await this.loadSession(this.sessions[0].session_id);
    } else {
      this.startNewChat();
    }
  }

  async updateDocumentCountBadge() {
    try {
      const [data, preview] = await Promise.all([
        api.listDocuments(),
        api.getClearChunksPreview().catch(() => null),
      ]);
      if (preview && Array.isArray(preview.active_chunk_ids)) {
        this.activeChunkIds = new Set(preview.active_chunk_ids.map(String));
      }
      const count = data.documents ? data.documents.length : 0;
      if (this.ingestedCountBadgeEl) {
        if (count === 0) {
          this.ingestedCountBadgeEl.textContent = "No manuals ingested yet";
        } else if (count === 1) {
          this.ingestedCountBadgeEl.textContent = "1 manual ingested";
        } else {
          this.ingestedCountBadgeEl.textContent = `${count} manuals ingested`;
        }
      }
    } catch (err) {
      console.error("Failed to load documents count:", err);
      if (this.ingestedCountBadgeEl) {
        this.ingestedCountBadgeEl.textContent = "No manuals ingested yet";
      }
    }
  }

  async refreshActiveSessionCitations() {
    await this.updateDocumentCountBadge();
    if (this.activeSessionId) {
      await this.loadSession(this.activeSessionId);
    }
  }

  async loadSessions() {
    try {
      const data = await api.listSessions();
      this.sessions = data.sessions || [];
      this.renderSidebarSessions();
    } catch (err) {
      console.error("Failed to load sessions:", err);
    }
  }

  renderSidebarSessions() {
    if (!this.sessionsListEl) return;
    this.sessionsListEl.innerHTML = "";

    if (this.sessions.length === 0) {
      this.sessionsListEl.innerHTML = `
        <div class="px-space-md py-space-sm text-outline text-body-sm italic">
          No past sessions yet.
        </div>
      `;
      return;
    }

    // Group sessions by date: Today, Yesterday, Older
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const yesterday = new Date(today);
    yesterday.setDate(yesterday.getDate() - 1);
    const lastWeek = new Date(today);
    lastWeek.setDate(lastWeek.getDate() - 7);

    const groups = {
      Today: [],
      Yesterday: [],
      "Previous 7 Days": [],
      Older: [],
    };

    this.sessions.forEach((s) => {
      const d = new Date(s.updated_at || s.created_at);
      if (d >= today) {
        groups.Today.push(s);
      } else if (d >= yesterday) {
        groups.Yesterday.push(s);
      } else if (d >= lastWeek) {
        groups["Previous 7 Days"].push(s);
      } else {
        groups.Older.push(s);
      }
    });

    Object.entries(groups).forEach(([groupName, items]) => {
      if (items.length === 0) return;

      const groupHeader = document.createElement("div");
      groupHeader.className =
        "px-space-md py-space-xs font-label-sm text-label-sm text-outline uppercase tracking-wider mt-2";
      groupHeader.textContent = groupName;
      this.sessionsListEl.appendChild(groupHeader);

      items.forEach((s) => {
        const isActive = s.session_id === this.activeSessionId;
        const itemEl = document.createElement("div");
        itemEl.className = `group relative flex items-center justify-between px-space-md py-1.5 rounded-DEFAULT transition-colors cursor-pointer ${
          isActive ? "bg-surface-container text-primary font-semibold" : "hover:bg-surface-container-low text-on-surface"
        }`;

        // Format relative time
        const timeAgo = this._formatTimeAgo(s.updated_at || s.created_at);

        itemEl.innerHTML = `
          <div class="flex items-center gap-space-sm min-w-0 pr-6">
            <span class="material-symbols-outlined text-outline text-[16px] shrink-0">chat_bubble_outline</span>
            <div class="truncate">
              <p class="font-body-sm text-body-sm truncate">${this._escapeHtml(s.title || "Untitled Chat")}</p>
              <span class="font-code-sm text-code-sm text-outline">${timeAgo}</span>
            </div>
          </div>
          <button class="delete-session-btn absolute right-2 opacity-0 group-hover:opacity-100 p-1 text-outline hover:text-error transition-all" title="Delete Chat" type="button">
            <span class="material-symbols-outlined text-[15px]">delete</span>
          </button>
        `;

        itemEl.addEventListener("click", (e) => {
          if (e.target.closest(".delete-session-btn")) return;
          this.loadSession(s.session_id);
          this.app.switchView("chat");
        });

        const deleteBtn = itemEl.querySelector(".delete-session-btn");
        deleteBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          this.deleteSession(s.session_id);
        });

        this.sessionsListEl.appendChild(itemEl);
      });
    });
  }

  async loadSession(sessionId) {
    this.activeSessionId = sessionId;
    try {
      const data = await api.getSession(sessionId);
      const session = data.session;
      if (!session) return;

      this.updateHeaderTitle(session.title);
      this.renderMessages(session.messages || []);
      this.renderSidebarSessions();
    } catch (err) {
      console.error("Failed to load session:", err);
    }
  }

  startNewChat() {
    this.activeSessionId = null;
    this.updateHeaderTitle("New Diagnostic Chat");
    this.renderMessages([]);
    this.renderSidebarSessions();
    if (this.chatInputEl) {
      this.chatInputEl.value = "";
      this.chatInputEl.focus();
    }
  }

  updateHeaderTitle(title) {
    if (this.sessionTitleHeaderEl) {
      this.sessionTitleHeaderEl.textContent = title || "Diagnostic Session";
    }
  }

  async promptRenameSession() {
    if (!this.activeSessionId) return;
    const current = this.sessionTitleHeaderEl ? this.sessionTitleHeaderEl.textContent : "";
    const newTitle = prompt("Enter new title for this session:", current);
    if (newTitle && newTitle.trim()) {
      try {
        await api.renameSession(this.activeSessionId, newTitle.trim());
        this.updateHeaderTitle(newTitle.trim());
        await this.loadSessions();
      } catch (err) {
        alert("Failed to rename session: " + err.message);
      }
    }
  }

  async deleteSession(sessionId) {
    if (!confirm("Are you sure you want to delete this chat session?")) return;
    try {
      await api.deleteSession(sessionId);
      if (this.activeSessionId === sessionId) {
        this.startNewChat();
      }
      await this.loadSessions();
    } catch (err) {
      alert("Failed to delete session: " + err.message);
    }
  }

  renderMessages(messages) {
    if (!this.messagesContainerEl) return;
    this.messagesContainerEl.innerHTML = "";

    // Welcome node if empty
    if (messages.length === 0) {
      this.messagesContainerEl.innerHTML = `
        <div class="flex flex-col items-center justify-center py-16 text-center text-outline space-y-3">
          <div class="w-12 h-12 rounded-xl bg-surface-container flex items-center justify-center text-primary">
            <span class="material-symbols-outlined text-[28px]">chat</span>
          </div>
          <h3 class="font-headline-sm text-headline-sm text-on-surface">Diagnostic Chat</h3>
          <p class="font-body-md text-body-md max-w-md text-outline">
            Ask a question about an uploaded document.
          </p>
        </div>
      `;
      return;
    }

    messages.forEach((msg) => {
      this.appendMessageBubble(
        msg.role,
        msg.content,
        msg.timestamp,
        false,
        msg.citations || [],
        msg.message_id || null
      );
    });

    this.scrollToBottom();
  }

  appendMessageBubble(role, content, timestamp = null, scroll = true, citations = [], messageId = null) {
    if (!this.messagesContainerEl) return null;

    const msgUid = messageId || `msg-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    const timeStr = timestamp
      ? new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      : new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

    const bubbleWrapper = document.createElement("div");
    bubbleWrapper.dataset.messageId = msgUid;

    if (role === "user") {
      bubbleWrapper.className = "flex justify-end w-full animate-fade-in";
      bubbleWrapper.innerHTML = `
        <div class="max-w-2xl bg-primary/40 rounded-xl p-space-md text-surface-bright shadow-md space-y-2">
          <div class="flex items-center justify-between text-secondary-fixed">
            <div class="flex items-center gap-1.5">
              <span class="material-symbols-outlined text-[15px]">person</span>
              <span class="font-label-sm text-label-sm tracking-wider uppercase">You</span>
            </div>
            <span class="font-code-sm text-code-sm text-outline-variant">${timeStr}</span>
          </div>
          <p class="font-body-lg text-body-lg text-inverse-on-surface leading-relaxed whitespace-pre-wrap">${this._escapeHtml(content)}</p>
        </div>
      `;
    } else {
      bubbleWrapper.className = "flex items-start gap-space-md max-w-4xl animate-fade-in";
      bubbleWrapper.innerHTML = `
        <div class="w-8 h-8 rounded-lg bg-secondary-container/20 text-secondary-container flex items-center justify-center shrink-0 mt-1 shadow-sm">
          <span class="material-symbols-outlined text-[18px]">smart_toy</span>
        </div>
        <div class="flex-1 space-y-space-sm min-w-0">
          <div class="flex flex-wrap items-center gap-space-sm">
            <span class="font-headline-sm text-headline-sm text-surface-bright font-semibold">Assistant</span>
            <span class="font-code-sm text-code-sm text-outline-variant">${timeStr}</span>
          </div>
          <div class="assistant-thinking-slot"></div>
          <div class="assistant-content space-y-space-md font-body-md text-body-md text-surface-variant leading-relaxed whitespace-pre-wrap">${this._formatMarkdownSimple(content, citations, msgUid)}</div>
          <div class="assistant-sources-slot"></div>
        </div>
      `;
      this._renderSourcesSection(bubbleWrapper, citations, msgUid);
    }

    this.messagesContainerEl.appendChild(bubbleWrapper);
    if (scroll) this.scrollToBottom();
    return bubbleWrapper;
  }

  _renderSourcesSection(bubbleWrapper, citations, msgUid) {
    const slot = bubbleWrapper.querySelector(".assistant-sources-slot");
    if (!slot) return;
    slot.innerHTML = "";

    // Render nothing when there are no real citations
    if (!Array.isArray(citations) || citations.length === 0) {
      return;
    }

    const detailsEl = document.createElement("details");
    detailsEl.id = `sources-details-${msgUid}`;
    detailsEl.open = true; // Open by default for immediate accessibility
    detailsEl.className = "mt-2 rounded-lg bg-surface-container-highest/15 border border-outline-variant/30 overflow-hidden";

    const summaryEl = document.createElement("summary");
    summaryEl.className = "px-space-md py-2 cursor-pointer select-none flex items-center justify-between text-secondary-fixed font-code-sm text-code-sm hover:bg-surface-container-highest/25 transition-colors";
    summaryEl.innerHTML = `
      <span class="inline-flex items-center gap-1.5 font-semibold">
        <span class="material-symbols-outlined text-[15px]">menu_book</span>
        <span>Sources (${citations.length})</span>
      </span>
      <span class="text-outline-variant text-[11px]">Click to collapse</span>
    `;
    detailsEl.appendChild(summaryEl);

    const listEl = document.createElement("div");
    listEl.className = "divide-y divide-outline-variant/20 px-space-md py-2 space-y-3";

    citations.forEach((cit, citIdx) => {
      const idx = cit.index ?? cit.source_index ?? (citIdx + 1);
      let docName = cit.doc_title || cit.doc_id || "Document";
      if (docName.startsWith("[domain:")) {
        const parts = docName.split("|");
        docName = parts[parts.length - 1].trim();
      }
      const pStart = Number(cit.page ?? (cit.page_numbers?.[0] ?? 0)) + 1;
      const pEnd = Number(cit.page_end ?? cit.page ?? (cit.page_numbers?.[cit.page_numbers.length - 1] ?? 0)) + 1;
      const pageLabel = pStart === pEnd ? `p. ${pStart}` : `pp. ${pStart}-${pEnd}`;
      const secTitle = cit.section_title || "";
      const snippet = cit.content || cit.snippet || cit.text_snippet || "";
      const isAiCaption = Boolean(cit.is_ai_generated || cit.block_type === "figure" || cit.caption_tag);
      const isNoLongerIndexed = Boolean(
        this.activeChunkIds instanceof Set &&
        cit.chunk_id &&
        !this.activeChunkIds.has(String(cit.chunk_id))
      );

      const item = document.createElement("div");
      item.id = `source-${msgUid}-${idx}`;
      item.className = "pt-2 first:pt-0 text-code-sm space-y-2 transition-colors rounded-lg p-2.5 cursor-pointer hover:bg-surface-container-highest/30 border border-transparent hover:border-primary/40 group";
      item.title = "Click anywhere to open document at this page and view highlighted evidence chunk";

      item.innerHTML = `
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2">
            <span class="px-2 py-0.5 rounded bg-primary-container text-on-primary font-code-sm font-bold text-xs">[${this._escapeHtml(String(idx))}]</span>
            <span class="text-surface-bright font-semibold group-hover:text-primary transition-colors">${this._escapeHtml(docName)}</span>
            <span class="text-secondary-fixed font-code-sm">• ${this._escapeHtml(pageLabel)}</span>
            ${secTitle ? `<span class="text-outline-variant font-code-sm">• ${this._escapeHtml(secTitle)}</span>` : ""}
            ${
              isAiCaption
                ? `<span class="px-1.5 py-0.5 rounded-DEFAULT bg-tertiary/20 text-tertiary border border-tertiary/40 font-code-sm text-[11px]">AI-generated caption</span>`
                : ""
            }
            ${
              isNoLongerIndexed
                ? `<span class="px-1.5 py-0.5 rounded-DEFAULT bg-outline/20 text-outline-variant border border-outline-variant/40 font-code-sm text-[11px] italic">source no longer indexed</span>`
                : ""
            }
          </div>
          <button type="button" class="open-pdf-btn inline-flex items-center gap-1.5 px-3 py-1 rounded bg-primary/20 hover:bg-primary text-primary hover:text-on-primary font-code-sm text-xs font-semibold shadow-sm transition-all">
            <span class="material-symbols-outlined text-[15px]">picture_as_pdf</span>
            <span>Open PDF (${pageLabel})</span>
          </button>
        </div>
        <div class="mt-1 p-2.5 rounded-lg bg-surface-container-low border border-outline-variant/30 text-surface-bright font-body-sm text-xs leading-relaxed select-text whitespace-pre-wrap max-h-56 overflow-y-auto">${this._escapeHtml(snippet)}</div>
      `;

      item.addEventListener("click", () => {
        this.openChunkInDocViewer(cit);
      });

      listEl.appendChild(item);
    });

    detailsEl.appendChild(listEl);
    slot.appendChild(detailsEl);

    // Wire inline [n] citation links inside this bubble to open document and highlight chunk
    const links = bubbleWrapper.querySelectorAll(".inline-citation-link");
    links.forEach((link) => {
      link.addEventListener("click", (e) => {
        e.preventDefault();
        const citIdx = Number(link.getAttribute("data-cit-idx"));
        const matchedCit = citations.find(c => Number(c.index ?? c.source_index) === citIdx);
        detailsEl.open = true;
        const targetId = link.getAttribute("data-target-id");
        const targetEl = document.getElementById(targetId);
        if (targetEl) {
          targetEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
          targetEl.classList.add("bg-primary/20");
          setTimeout(() => targetEl.classList.remove("bg-primary/20"), 1600);
        }
        if (matchedCit) {
          this.openChunkInDocViewer(matchedCit);
        }
      });
    });
  }

  async openChunkInDocViewer(cit) {
    if (!cit) return;
    let docs = this.app?.documents?.documents || [];
    if (docs.length === 0 && this.app?.documents?.loadDocuments) {
      await this.app.documents.loadDocuments();
      docs = this.app?.documents?.documents || [];
    }

    let chunkData = null;
    if (cit.chunk_id && (!cit.doc_id || !cit.content || cit.page === undefined)) {
      try {
        const res = await api.getChunk(cit.chunk_id);
        if (res && res.chunk) {
          chunkData = res.chunk;
        }
      } catch (e) {
        console.warn("Could not fetch remote chunk details:", e);
      }
    }

    const docId = cit.doc_id || chunkData?.doc_id;
    let doc = docs.find((d) => d.doc_id === docId);

    if (!doc && (cit.doc_title || chunkData?.filename)) {
      const searchTitle = (chunkData?.filename || cit.doc_title || "").toLowerCase();
      doc = docs.find((d) => {
        const fn = d.filename.toLowerCase();
        return fn === searchTitle || fn.includes(searchTitle) || searchTitle.includes(fn);
      });
    }

    if (!doc && docId) {
      doc = { doc_id: docId, filename: chunkData?.filename || cit.doc_title || "Document" };
    }

    if (!doc && docs.length > 0) {
      doc = docs[0];
    }

    if (!doc) {
      alert("Unable to locate document for this citation.");
      return;
    }

    let pageNum = 1;
    if (cit.page !== undefined && cit.page !== null) {
      pageNum = Number(cit.page) + 1;
    } else if (chunkData && chunkData.page !== undefined && chunkData.page !== null) {
      pageNum = Number(chunkData.page) + 1;
    } else if (Array.isArray(cit.page_numbers) && cit.page_numbers.length > 0) {
      pageNum = Number(cit.page_numbers[0]) + 1;
    }

    const snippet = cit.content || chunkData?.content || cit.snippet || cit.text_snippet || "";
    const secTitle = cit.section_title || chunkData?.parent_section_id || "";

    this.app?.documents?.openDocumentViewer(doc, pageNum, snippet, secTitle);
  }

  async sendMessage() {
    if (this.isStreaming) return;
    const text = this.chatInputEl ? this.chatInputEl.value.trim() : "";
    if (!text) return;

    this.chatInputEl.value = "";
    this.isStreaming = true;
    if (this.sendBtnEl) this.sendBtnEl.disabled = true;

    // Clear empty state illustration if first message
    const emptyState = this.messagesContainerEl.querySelector(".py-16");
    if (emptyState) emptyState.remove();

    // 1. Append User Message
    this.appendMessageBubble("user", text);

    // 2. Append Assistant Placeholder with animated thinking step indicator
    const assistantBubble = this.appendMessageBubble("assistant", "");
    const contentEl = assistantBubble.querySelector(".assistant-content");
    const thinkingSlot = assistantBubble.querySelector(".assistant-thinking-slot");
    const msgUid = assistantBubble.dataset.messageId;

    if (thinkingSlot) {
      thinkingSlot.innerHTML = `
        <div class="thinking-step-box inline-flex items-center gap-2.5 px-3 py-1.5 rounded-lg bg-surface-container-highest/30 border border-primary/30 text-surface-bright font-code-sm text-xs mb-2 shadow-sm animate-fade-in">
          <span class="material-symbols-outlined text-[15px] text-primary animate-spin">progress_activity</span>
          <span class="thinking-step-label text-primary font-medium">Thinking...</span>
          <span class="inline-flex items-center gap-1">
            <span class="w-1.5 h-1.5 rounded-full bg-primary animate-bounce" style="animation-delay: 0ms;"></span>
            <span class="w-1.5 h-1.5 rounded-full bg-primary animate-bounce" style="animation-delay: 150ms;"></span>
            <span class="w-1.5 h-1.5 rounded-full bg-primary animate-bounce" style="animation-delay: 300ms;"></span>
          </span>
        </div>
      `;
    }

    let fullResponse = "";
    const activeSession = this.activeSessionId;
    const grounded = this.groundedModeToggleEl ? Boolean(this.groundedModeToggleEl.checked) : this.groundedMode;

    await api.sendMessageStream(text, activeSession, {
      grounded,
      onSessionInfo: (info) => {
        if (!this.activeSessionId && info.session_id) {
          this.activeSessionId = info.session_id;
        }
      },
      onStep: (stepText) => {
        const stepLabel = assistantBubble.querySelector(".thinking-step-label");
        if (stepLabel) {
          stepLabel.textContent = stepText;
        }
      },
      onToken: (token) => {
        if (thinkingSlot) thinkingSlot.innerHTML = "";
        fullResponse += token;
        if (contentEl) {
          contentEl.innerHTML = this._formatMarkdownSimple(fullResponse, [], msgUid);
        }
        this.scrollToBottom();
      },
      onDone: (doneEvent) => {
        this.isStreaming = false;
        if (this.sendBtnEl) this.sendBtnEl.disabled = false;
        if (thinkingSlot) thinkingSlot.innerHTML = "";
        const citations = Array.isArray(doneEvent?.citations) ? doneEvent.citations : [];
        const finalMsgId = doneEvent?.message_id || msgUid;
        assistantBubble.dataset.messageId = finalMsgId;
        if (contentEl) {
          contentEl.innerHTML = this._formatMarkdownSimple(fullResponse, citations, finalMsgId);
        }
        this._renderSourcesSection(assistantBubble, citations, finalMsgId);
        this.scrollToBottom();
        this.loadSessions();
      },
      onError: (err) => {
        this.isStreaming = false;
        if (this.sendBtnEl) this.sendBtnEl.disabled = false;
        if (thinkingSlot) thinkingSlot.innerHTML = "";
        if (contentEl) {
          contentEl.innerHTML = `<span class="text-error font-code-sm">Error: ${this._escapeHtml(err.message)}</span>`;
        }
      },
    });
  }

  scrollToBottom() {
    if (this.messagesContainerEl) {
      this.messagesContainerEl.scrollTop = this.messagesContainerEl.scrollHeight;
    }
  }

  _formatTimeAgo(isoString) {
    if (!isoString) return "";
    const d = new Date(isoString);
    const diffSec = Math.floor((new Date() - d) / 1000);
    if (diffSec < 60) return "Just now";
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    return `${Math.floor(diffSec / 86400)}d ago`;
  }

  _escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }

  _formatMarkdownSimple(text, citations = [], msgUid = "") {
    if (!text) return "";
    const validIndices = new Set(
      Array.isArray(citations) ? citations.map((c, i) => Number(c.index ?? c.source_index ?? (i + 1))) : []
    );
    // Basic formatting for code blocks, bold, lists, and linebreaks
    let formatted = this._escapeHtml(text);
    // Code blocks ```code```
    formatted = formatted.replace(
      /```([\s\S]*?)```/g,
      '<pre class="p-space-sm rounded-lg bg-surface-container-highest/20 font-code-sm text-code-sm overflow-x-auto my-2"><code>$1</code></pre>'
    );
    // Inline code `code`
    formatted = formatted.replace(
      /`([^`]+)`/g,
      '<code class="px-1.5 py-0.5 rounded-DEFAULT bg-surface-container-highest/30 text-secondary-container font-code-sm">$1</code>'
    );
    // Bold **text**
    formatted = formatted.replace(/\*\*([^*]+)\*\*/g, '<strong class="text-surface-bright font-semibold">$1</strong>');
    // Link inline [n] markers when backed by real citations
    if (validIndices.size > 0 && msgUid) {
      formatted = formatted.replace(/\[(\d+)\]/g, (match, numStr) => {
        const idx = Number(numStr);
        if (!validIndices.has(idx)) return match;
        const targetId = `source-${msgUid}-${idx}`;
        return `<a href="#${targetId}" data-target-id="${targetId}" data-cit-idx="${idx}" class="inline-citation-link px-1.5 py-0.5 mx-0.5 rounded bg-primary-container/90 hover:bg-primary text-on-primary font-code-sm text-xs font-bold underline decoration-dotted cursor-pointer inline-flex items-center gap-0.5 shadow-sm transition-all" title="Click to inspect citation & view highlighted chunk in document">[${idx}]</a>`;
      });
    }
    return formatted;
  }
}
