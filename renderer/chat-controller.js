const conversationHistory = [];
let showChatToast = () => {};
let activeSessionId = null;
let readOnlyReason = "";
let restoredCapabilities = null;
let activeChat = null;
let restoringSession = null;

function bindChatController(dependencies) {
  showChatToast = dependencies.showToast;
  document.querySelector("#chat-stop")?.addEventListener("click", stopChat);
}

async function openChatScreen() {
  await window.chatContext.hideDiscord();
  window.shellController.setDiscordActive(false);
  window.shellController.showScreen("chat");
  window.shellController.closeDrawer();
  try {
    await Promise.all([
      window.chatScopeSelector.refresh(),
      window.modelSelector.prepare(),
    ]);
  } catch (error) {
    showChatToast(error.message, true);
  }
}

async function submitChatQuestion(event) {
  event.preventDefault();
  if (readOnlyReason || activeChat || restoringSession || submitButton().disabled) return;
  const input = document.querySelector("#question-input");
  const question = input.value.trim();
  if (!question) return;
  const turn = {
    question, user: window.conversationView.appendUser(question),
    thinking: window.conversationView.appendThinking(),
  };
  activeChat = turn;
  window.conversationView.resetComposer();
  try {
    const response = await requestAnswer(turn);
    if (activeChat !== turn) return;
    applyAnswer(turn, response);
    refreshHistory(response);
  } catch (error) {
    if (activeChat !== turn) return;
    window.conversationView.removeThinking(turn.thinking);
    window.conversationView.markFailed(turn.user);
    showChatToast(error.message, true);
  } finally {
    if (activeChat === turn) {
      activeChat = null;
      updateSubmitting();
      input.focus();
    }
  }
}

function requestAnswer(turn) {
  const scope = window.chatScopeSelector.getSelectedScope();
  const selection = {
    ...window.modelSelector.getChatSelection(),
    ...window.retrievalModeSelector.getSelection(),
  };
  turn.streaming = ["adaptive", "deep"].includes(selection.retrievalMode);
  updateSubmitting();
  const request = turn.streaming
    ? window.chatContext.askDatabaseStreaming : window.chatContext.askDatabase;
  return request(
    turn.question, conversationHistory.slice(-8), scope, selection, activeSessionId,
    (record) => {
      if (activeChat === turn) window.conversationView.updateThinking(turn.thinking, record);
    },
  );
}

function applyAnswer(turn, response) {
  window.conversationView.markPersisted(turn.user);
  window.conversationView.replaceThinking(
    turn.thinking, response.answer, response.sources || [], response.tool_activity || [],
    response.research,
  );
  conversationHistory.push(
    { role: "user", content: turn.question },
    { role: "assistant", content: response.answer },
  );
  activeSessionId = response.chat_session_id || null;
  window.contextPanel.showSources(response.sources || []);
  window.shellController.openContext();
}

async function refreshHistory(response) {
  try {
    await window.chatHistoryUi?.responseSaved?.(response);
  } catch (error) {
    showChatToast(`Odpověď je uložená, obnova historie selhala. ${error.message}`, true);
  }
}

function submitButton() {
  return document.querySelector("#chat-form button[type='submit']");
}

function updateSubmitting() {
  const submit = submitButton();
  submit.disabled = Boolean(activeChat || restoringSession);
  const stop = document.querySelector("#chat-stop");
  if (stop) {
    stop.classList.toggle("hidden", !activeChat?.streaming);
    submit.classList.toggle("hidden", Boolean(activeChat?.streaming));
  }
  if (!submit.disabled) window.modelSelector.updateAvailability?.();
}

function cancelChat() {
  const turn = activeChat;
  if (!turn) return;
  activeChat = null;
  if (turn.streaming) {
    Promise.resolve(window.chatContext.cancelChat()).catch((error) => showChatToast(error.message, true));
  }
  window.conversationView.removeThinking(turn.thinking);
  turn.user.remove();
  updateSubmitting();
}

function stopChat() {
  if (!activeChat?.streaming) return;
  const input = document.querySelector("#question-input");
  if (!input.value) input.value = activeChat.question;
  cancelChat();
  input.focus();
  showChatToast("Hledání zastaveno.");
}

function resetConversation(scopeLabel = currentScopeLabel()) {
  restoringSession = null;
  cancelChat();
  conversationHistory.length = 0;
  activeSessionId = null;
  restoredCapabilities = null;
  scopeAvailabilityChanged(window.chatScopeSelector.isAvailable?.() ?? true);
  window.contextPanel.clear();
  window.chatHistoryUi?.setActiveSession?.(null);
  window.conversationView.reset(scopeLabel);
}

function startNewChat() {
  window.modelSelector.releaseSessionSelection();
  window.shellController.showScreen("chat");
  window.shellController.closeDrawer();
  resetConversation();
  document.querySelector("#question-input").focus();
}

async function restoreSession(sessionId) {
  cancelChat();
  const restore = {};
  restoringSession = restore;
  updateSubmitting();
  try {
    await window.chatContext.hideDiscord();
    if (restore !== restoringSession) return;
    window.shellController.setDiscordActive(false);
    window.shellController.showScreen("chat");
    window.shellController.closeDrawer();
    const [session] = await Promise.all([
      window.chatContext.getChatSession(sessionId),
      window.chatScopeSelector.refresh(),
      window.modelSelector.prepare(),
    ]);
    if (restore === restoringSession) applyRestoredSession(session);
  } catch (error) {
    if (restore === restoringSession) showChatToast(error.message, true);
  } finally {
    if (restore === restoringSession) {
      restoringSession = null;
      updateSubmitting();
    }
  }
}

function applyRestoredSession(session) {
  const sourceAvailable = window.chatScopeSelector.restoreScope(session.scope);
  const modelAvailable = window.modelSelector.restoreSelection(
    session.chat_provider_id, session.chat_model, session.reasoning_effort,
  );
  const retrievalAvailable = window.retrievalModeSelector.restore(
    session.retrieval_mode, session.evidence_character_limit,
  );
  conversationHistory.splice(
    0, conversationHistory.length,
    ...session.messages.map(({ role, content }) => ({ role, content })),
  );
  renderRestoredMessages(session.messages);
  activeSessionId = session.session_id;
  window.chatHistoryUi.setActiveSession(activeSessionId);
  restoredCapabilities = { modelAvailable, retrievalAvailable };
  scopeAvailabilityChanged(sourceAvailable);
}

function renderRestoredMessages(messages) {
  window.conversationView.renderMessages(messages);
  window.contextPanel.clear();
}

function scopeAvailabilityChanged(sourceAvailable) {
  if (!sourceAvailable) cancelChat();
  setReadOnly(restoredSessionBlockReason(
    sourceAvailable,
    restoredCapabilities?.modelAvailable ?? true,
    restoredCapabilities?.retrievalAvailable ?? true,
  ));
}

function restoredSessionBlockReason(sourceAvailable, modelAvailable, retrievalAvailable) {
  const missing = [];
  if (!sourceAvailable) missing.push("původní zdroj");
  if (!modelAvailable) missing.push("původní model");
  if (!retrievalAvailable) missing.push("původní režim vyhledávání");
  if (!missing.length) return "";
  return `Původní kontext už není dostupný (${missing.join(" a ")}). `
    + "Chat zůstává jen pro čtení; "
    + "výběrem jiného zdroje nebo modelu založíte nový chat.";
}

function setReadOnly(reason) {
  readOnlyReason = reason;
  const notice = document.querySelector("#chat-readonly-notice");
  notice.textContent = reason;
  notice.classList.toggle("hidden", !reason);
  document.querySelector("#question-input").disabled = Boolean(reason);
  window.modelSelector.updateAvailability?.();
}

function currentScopeLabel() {
  const selected = document.querySelector("#chat-scope-select").selectedOptions[0];
  return selected?.textContent.split(" · ")[0] || "všemi zprávami";
}

window.chatController = {
  bind: bindChatController,
  isSubmitting: () => Boolean(activeChat || restoringSession),
  isReadOnly: () => Boolean(readOnlyReason),
  open: openChatScreen,
  resetConversation,
  restoreSession,
  scopeAvailabilityChanged,
  startNewChat,
  submitQuestion: submitChatQuestion,
};
