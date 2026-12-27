(() => {
  if (window.chatContext) return;

  let sessionPromise = null;
  let activeStream = null;
  let selectedWhatsAppFile = null;
  let eventSource = null;
  const subscribers = { indexing: new Set(), "discord-bot": new Set() };

  async function ensureSession() {
    if (!sessionPromise) {
      sessionPromise = fetch("/api/auth/session").then(readResponse).catch((error) => {
        sessionPromise = null;
        if (error.status === 401) window.location.replace("/login");
        throw error;
      });
    }
    return sessionPromise;
  }

  async function api(path, options = {}) {
    const method = options.method || "GET";
    const headers = { ...(options.headers || {}) };
    if (!["GET", "HEAD"].includes(method)) {
      const session = await ensureSession();
      headers["X-CSRF-Token"] = session.csrf_token;
    }
    const request = { method, headers };
    if (options.body instanceof FormData) request.body = options.body;
    else if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      request.body = JSON.stringify(options.body);
    }
    try {
      if (options.onProgress) headers.Accept = "application/x-ndjson";
      const response = await fetch(`/api${path}`, request);
      if (response.ok && options.onProgress
        && response.headers?.get?.("content-type")?.includes("application/x-ndjson")) {
        return await consumeResponseStream(response, options.onProgress);
      }
      return await readResponse(response);
    } catch (error) {
      if (error.status === 401) window.location.replace("/login");
      throw error;
    }
  }

  async function readResponse(response) {
    const text = await response.text();
    let payload = {};
    try { payload = text ? JSON.parse(text) : {}; }
    catch { payload = { detail: text }; }
    if (!response.ok) {
      throw Object.assign(new Error(payload.detail || `Server vrátil ${response.status}.`), {
        status: response.status,
      });
    }
    return payload;
  }

  function chatRequest(question, history, scope, selection, sessionId) {
    return {
      question, history, scope,
      chat_provider_id: selection.providerId,
      chat_model: selection.model,
      ...(selection.reasoningEffort
        ? { reasoning_effort: selection.reasoningEffort } : {}),
      retrieval_mode: selection.retrievalMode || "deterministic",
      ...(["adaptive", "deep"].includes(selection.retrievalMode)
        ? { evidence_character_limit: selection.evidenceCharacterLimit } : {}),
      ...(sessionId ? { session_id: sessionId } : {}),
    };
  }

  async function askDatabaseStreaming(
    question, history, scope, selection, sessionId, onActivity,
  ) {
    const cancellation = new AbortController();
    activeStream = cancellation;
    const timeoutMs = selection.retrievalMode === "deep" ? 250_000 : 130_000;
    const timer = window.setTimeout(() => cancellation.abort("timeout"), timeoutMs);
    try {
      const session = await ensureSession();
      cancellation.signal.throwIfAborted();
      const response = await fetch("/api/chat/stream", {
        method: "POST", signal: cancellation.signal,
        headers: {
          "Content-Type": "application/json", "X-CSRF-Token": session.csrf_token,
        },
        body: JSON.stringify(chatRequest(question, history, scope, selection, sessionId)),
      });
      if (!response.ok) return readResponse(response);
      return await consumeResponseStream(response, onActivity);
    } catch (error) {
      if (cancellation.signal.reason === "timeout") {
        throw new Error(`Odpověď překročila časový limit ${timeoutMs / 1000} sekund.`);
      }
      if (cancellation.signal.aborted) throw new Error("Odpověď byla zastavena.");
      throw error;
    } finally {
      if (activeStream === cancellation) activeStream = null;
      window.clearTimeout(timer);
    }
  }

  async function consumeResponseStream(response, onActivity) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    let finalResponse = null;
    while (true) {
      const { done, value } = await reader.read();
      pending += decoder.decode(value, { stream: !done });
      const lines = pending.split(/\r?\n/);
      pending = lines.pop() || "";
      for (const line of lines) {
        if (line.trim()) finalResponse = consumeResponseRecord(parseResponseRecord(line), onActivity)
          || finalResponse;
      }
      if (done) break;
    }
    if (pending.trim()) finalResponse = consumeResponseRecord(parseResponseRecord(pending), onActivity)
      || finalResponse;
    if (!finalResponse) throw new Error("Spojení skončilo bez konečného výsledku.");
    return finalResponse;
  }

  function parseResponseRecord(line) {
    try {
      return JSON.parse(line);
    } catch {
      throw Object.assign(new Error("Server vrátil neplatný záznam NDJSON."), {
        code: "MALFORMED_NDJSON",
      });
    }
  }

  function consumeResponseRecord(record, onActivity) {
    if (record.type === "error") {
      throw Object.assign(new Error(record.detail || "Požadavek selhal."), {
        code: record.code,
      });
    }
    if (record.type === "final") return record.response;
    onActivity(record);
    return null;
  }

  function subscribe(type, callback) {
    subscribers[type].add(callback);
    startEvents();
    return () => subscribers[type].delete(callback);
  }

  function startEvents() {
    if (eventSource) return;
    eventSource = new EventSource("/api/events");
    eventSource.onmessage = (event) => {
      const message = JSON.parse(event.data);
      subscribers[message.type]?.forEach((callback) => callback(message.payload));
    };
  }

  function selectWhatsAppExport() {
    return new Promise((resolve) => {
      const input = document.createElement("input");
      let settled = false;
      const finish = (file) => {
        if (settled) return;
        settled = true;
        if (file) selectedWhatsAppFile = file;
        resolve(file ? { fileName: file.name } : null);
      };
      input.type = "file";
      input.accept = ".txt,.zip,text/plain,application/zip";
      input.addEventListener("change", () => finish(input.files?.[0] || null), { once: true });
      window.addEventListener("focus", () => {
        window.setTimeout(() => finish(input.files?.[0] || null), 300);
      }, { once: true });
      input.click();
    });
  }

  async function sendWhatsApp(path, options = {}, onProgress) {
    if (!selectedWhatsAppFile) throw new Error("Nejdřív vyberte WhatsApp export.");
    const form = new FormData();
    form.append("export_file", selectedWhatsAppFile, selectedWhatsAppFile.name);
    Object.entries(options).forEach(([key, value]) => {
      if (value !== null && value !== undefined && value !== "") form.append(key, String(value));
    });
    const result = await api(path, { method: "POST", body: form, onProgress });
    if (onProgress && (result?.conversation_id !== options.conversation_id
      || !Number.isSafeInteger(result.imported_count) || !Number.isSafeInteger(result.duplicate_count))) {
      throw new Error("Import WhatsApp skončil bez platného výsledku.");
    }
    return result;
  }

  async function inviteDiscordBot() {
    const result = await api("/discord-bot/invite");
    window.open(result.invite_url, "_blank", "noopener,noreferrer");
    return { opened: true };
  }

  function discordHistoryQuery(query = {}) {
    const parameters = new URLSearchParams({
      limit: String(query.limit || 25), offset: String(query.offset || 0),
    });
    if (query.guildId) parameters.set("guild_id", query.guildId);
    if (query.channelId) parameters.set("channel_id", query.channelId);
    return parameters.toString();
  }

  window.chatContext = {
    getRuntimeCapabilities: async () => {
      const session = await ensureSession();
      return session.capabilities || api("/runtime");
    },
    getConnectionTarget: () => Promise.resolve({ mode: "web", hasToken: false }),
    testConnectionTarget: () => Promise.reject(new Error("Webový server nemění svůj vlastní cíl.")),
    saveConnectionTarget: () => Promise.reject(new Error("Webový server nemění svůj vlastní cíl.")),
    inspectArchiveMigration: () => Promise.reject(new Error("Migraci lze spustit jen z Electronu.")),
    startArchiveMigration: () => Promise.reject(new Error("Migraci lze spustit jen z Electronu.")),
    pauseArchiveMigration: () => Promise.reject(new Error("Migraci lze spustit jen z Electronu.")),
    resumeArchiveMigration: () => Promise.reject(new Error("Migraci lze spustit jen z Electronu.")),
    getArchiveMigrationStatus: () => Promise.resolve({ available: false, phase: "unavailable" }),
    indexArchiveMigration: () => Promise.reject(new Error("Migraci lze spustit jen z Electronu.")),
    forgetArchiveMigration: () => Promise.resolve({ available: false, phase: "unavailable" }),
    onArchiveMigrationProgress: () => () => {},
    openDiscord: () => Promise.reject(new Error("Lokální Discord scanner je dostupný jen v Electronu.")),
    captureDiscord: () => Promise.reject(new Error("Lokální Discord scanner je dostupný jen v Electronu.")),
    startDiscordScan: () => Promise.reject(new Error("Lokální Discord scanner je dostupný jen v Electronu.")),
    resumeDiscordScan: () => Promise.reject(new Error("Lokální Discord scanner je dostupný jen v Electronu.")),
    stopDiscordScan: () => Promise.resolve({ stopping: false }),
    onDiscordScanProgress: () => () => {},
    onIndexingProgress: (callback) => subscribe("indexing", callback),
    hideDiscord: () => Promise.resolve(),
    askDatabase: (question, history, scope, selection = {}, sessionId = null) => api("/chat", {
      method: "POST",
      body: chatRequest(question, history, scope, selection, sessionId),
    }),
    askDatabaseStreaming,
    cancelChat: () => activeStream?.abort(),
    getChatScopes: () => api("/chat/scopes"),
    listChatSessions: (limit = 10) => api(`/chat/sessions?limit=${limit}`),
    getChatSession: (id) => api(`/chat/sessions/${encodeURIComponent(id)}`),
    renameChatSession: (id, title) => api(`/chat/sessions/${encodeURIComponent(id)}`, {
      method: "PATCH", body: { title },
    }),
    deleteChatSession: (id) => api(`/chat/sessions/${encodeURIComponent(id)}`, {
      method: "DELETE", body: {},
    }),
    getDatabaseOverview: (limit, offset) => api(`/database/overview?limit=${limit}&offset=${offset}`),
    getDatabaseStatus: ({ fresh = false } = {}) =>
      api(`/database/status${fresh ? "?fresh=true" : ""}`),
    refreshReadModel: (scope = "active") => api("/database/read-model/refresh", {
      method: "POST", body: { scope },
    }),
    getDatabaseBreakdowns: () => api("/database/breakdowns"),
    getDatabaseBreakdownPage: (dimension, limit = 50, offset = 0) => {
      const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
      return api(`/database/breakdowns/${encodeURIComponent(dimension)}?${query}`);
    },
    getDatabaseChunkPage: (limit, cursor = null) => api(
      `/database/chunks?limit=${limit}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
    ),
    clearDatabase: (confirmation, deleteHistory = false) => api("/database", { method: "DELETE", body: { confirmation, delete_chat_history: deleteHistory } }),
    retryIndexingJob: (id) => api(`/indexing/jobs/${encodeURIComponent(id)}/retry`, { method: "POST", body: {} }),
    cancelIndexingJob: (id) => api(`/indexing/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST", body: {} }),
    getIndexingJob: (id) => api(`/indexing/jobs/${encodeURIComponent(id)}`),
    getActiveIndexingJobs: () => api("/indexing/jobs?status=active"),
    indexPendingMessages: () => api("/indexing/jobs/pending", { method: "POST", body: {} }),
    getDiscordBotStatus: () => api("/discord-bot/status"),
    connectDiscordBot: (token) => api("/discord-bot/connect", { method: "POST", body: { token } }),
    pauseDiscordBot: () => api("/discord-bot/pause", { method: "POST", body: {} }),
    resumeDiscordBot: () => api("/discord-bot/resume", { method: "POST", body: {} }),
    disconnectDiscordBot: () => api("/discord-bot/disconnect", { method: "POST", body: {} }),
    inviteDiscordBot,
    getDiscordBotSettings: () => api("/discord-bot/settings"),
    updateDiscordBotModel: (model) => api("/discord-bot/settings/model", {
      method: "PUT", body: model,
    }),
    updateDiscordGuildPermissions: (permissions) => api(
      `/discord-bot/guilds/${encodeURIComponent(permissions.guild_id)}/permissions`,
      { method: "PUT", body: permissions },
    ),
    getDiscordGuildRoles: (guildId) =>
      api(`/discord-bot/guilds/${encodeURIComponent(guildId)}/roles`),
    searchDiscordGuildMembers: (guildId, query) => api(
      `/discord-bot/guilds/${encodeURIComponent(guildId)}/members?query=${encodeURIComponent(query)}`,
    ),
    getDiscordSubjectAvailability: (guildId, subjects) => api(
      `/discord-bot/guilds/${encodeURIComponent(guildId)}/subjects/availability`,
      { method: "POST", body: { subjects } },
    ),
    listDiscordBotAnswers: (query = {}) =>
      api(`/discord-bot/answers?${discordHistoryQuery(query)}`),
    getDiscordBotAnswer: (answerId) =>
      api(`/discord-bot/answers/${encodeURIComponent(answerId)}`),
    deleteDiscordBotAnswer: (answerId) => api(
      `/discord-bot/answers/${encodeURIComponent(answerId)}`, { method: "DELETE" },
    ),
    deleteDiscordBotAnswers: (guildId = null) => api(
      `/discord-bot/answers${guildId ? `?guild_id=${encodeURIComponent(guildId)}` : ""}`,
      { method: "DELETE" },
    ),
    onDiscordBotProgress: (callback) => subscribe("discord-bot", callback),
    selectWhatsAppExport,
    previewWhatsAppExport: (options) => sendWhatsApp("/imports/whatsapp/preview", options),
    importWhatsAppExport: (options, onProgress = () => {}) =>
      sendWhatsApp("/imports/whatsapp", options, onProgress),
    getWhatsAppConversations: () => api("/whatsapp/conversations"),
    getSettings: () => api("/settings"),
    saveProvider: (profile) => api("/settings/providers", { method: "POST", body: profile }),
    deleteProvider: (id) => api(`/settings/providers/${encodeURIComponent(id)}`, { method: "DELETE" }),
    listProviderModels: (id) => api(`/settings/providers/${encodeURIComponent(id)}/models`),
    saveChatDefault: (providerId, model) => api("/settings/chat-default", { method: "PUT", body: { providerId, model } }),
    saveChatModel: (model) => api("/settings/chat-models", { method: "POST", body: model }),
    deleteChatModel: (providerId, model) => api("/settings/chat-models", { method: "DELETE", body: { providerId, model } }),
    updateWorkspaceSettings: (timezoneName) => api("/settings/workspace", {
      method: "PUT", body: { timezoneName },
    }),
    createEmbeddingIndex: (input) => api("/settings/embedding-indexes", { method: "POST", body: input }),
    updateEmbeddingIndex: (id, update) => api(`/settings/embedding-indexes/${encodeURIComponent(id)}`, { method: "PATCH", body: update }),
    activateEmbeddingIndex: (id) => api("/settings/active-embedding-index", { method: "PUT", body: { indexId: id } }),
    syncEmbeddingIndex: (id) => api(`/settings/embedding-indexes/${encodeURIComponent(id)}/sync`, { method: "POST", body: {} }),
    rebuildEmbeddingIndex: (id) => api(`/settings/embedding-indexes/${encodeURIComponent(id)}/rebuild`, { method: "POST", body: {} }),
    deleteEmbeddingIndex: (id) => api(`/settings/embedding-indexes/${encodeURIComponent(id)}`, { method: "DELETE" }),
  };

  void ensureSession().catch(() => {});

  document.body.classList.add("web-runtime");
  const logoutButton = document.querySelector("#settings-logout-button");
  logoutButton?.classList.remove("hidden");
  logoutButton?.addEventListener("click", async () => {
    await api("/auth/logout", { method: "POST", body: {} });
    window.location.replace("/login");
  });
  const providerDescription = document.querySelector("#provider-list")
    ?.closest(".settings-card")?.querySelector("p");
  if (providerDescription) {
    providerDescription.textContent =
      "API klíče pro chat i embedding/indexing jsou šifrované v úložišti serveru.";
  }
})();
