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

    // DOM Elements
    this.sessionsListEl = document.getElementById("sessions-list");
    this.messagesContainerEl = document.getElementById("messages-container");
    this.chatInputEl = document.getElementById("chat-input");
    this.sendBtnEl = document.getElementById("send-btn");
    this.newChatBtnEl = document.getElementById("new-chat-btn");
    this.sessionTitleHeaderEl = document.getElementById("session-title-header");
    this.renameSessionBtnEl = document.getElementById("rename-session-btn");
    this.ingestedCountBadgeEl = document.getElementById("ingested-count-badge");

    this._bindEvents();
  }

  _bindEvents() {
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
      const data = await api.listDocuments();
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
      this.appendMessageBubble(msg.role, msg.content, msg.timestamp, false);
    });

    this.scrollToBottom();
  }

  appendMessageBubble(role, content, timestamp = null, scroll = true) {
    if (!this.messagesContainerEl) return null;

    const timeStr = timestamp
      ? new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      : new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

    const bubbleWrapper = document.createElement("div");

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
          <div class="assistant-content space-y-space-md font-body-md text-body-md text-surface-variant leading-relaxed whitespace-pre-wrap">${this._formatMarkdownSimple(content)}</div>
        </div>
      `;
    }

    this.messagesContainerEl.appendChild(bubbleWrapper);
    if (scroll) this.scrollToBottom();
    return bubbleWrapper;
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

    // 2. Append Assistant Placeholder
    const assistantBubble = this.appendMessageBubble("assistant", "");
    const contentEl = assistantBubble.querySelector(".assistant-content");

    let fullResponse = "";
    const activeSession = this.activeSessionId;

    await api.sendMessageStream(text, activeSession, {
      onSessionInfo: (info) => {
        if (!this.activeSessionId && info.session_id) {
          this.activeSessionId = info.session_id;
        }
      },
      onToken: (token) => {
        fullResponse += token;
        if (contentEl) {
          contentEl.innerHTML = this._formatMarkdownSimple(fullResponse);
        }
        this.scrollToBottom();
      },
      onDone: (doneEvent) => {
        this.isStreaming = false;
        if (this.sendBtnEl) this.sendBtnEl.disabled = false;
        this.loadSessions();
      },
      onError: (err) => {
        this.isStreaming = false;
        if (this.sendBtnEl) this.sendBtnEl.disabled = false;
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

  _formatMarkdownSimple(text) {
    if (!text) return "";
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
    return formatted;
  }
}
