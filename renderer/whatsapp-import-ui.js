const whatsappOptions = document.querySelector("#whatsapp-options");
const whatsappConversationSelect = document.querySelector("#whatsapp-conversation-select");
const whatsappConversationName = document.querySelector("#whatsapp-conversation-name");
const whatsappDateOrder = document.querySelector("#whatsapp-date-order");
const whatsappImportButton = document.querySelector("#import-whatsapp-button");
const whatsappProgress = document.querySelector("#whatsapp-import-progress");
const whatsappTextEntry = document.querySelector("#whatsapp-text-entry");
let whatsappUiHost = null;
let selectedWhatsAppFile = null;
let latestWhatsAppPreview = null;
let whatsappPreviewSequence = 0;
let whatsappImportPending = false;
let newWhatsAppConversationId = null;
const whatsappLabels = new Map();

async function openWhatsAppImport() {
  whatsappUiHost.openDrawerPanel("whatsapp");
  await loadWhatsAppConversations();
}

async function loadWhatsAppConversations() {
  try {
    const conversations = await window.chatContext.getWhatsAppConversations();
    const selected = whatsappConversationSelect.value || newWhatsAppConversationId;
    whatsappLabels.clear();
    conversations.forEach((item) => whatsappLabels.set(item.conversation_id, item.display_name));
    const options = conversations.map((conversation) =>
      new Option(`${conversation.display_name} · ${conversation.message_count} zpráv`, conversation.conversation_id));
    whatsappConversationSelect.replaceChildren(new Option("Nová konverzace", ""), ...options);
    if (whatsappLabels.has(selected)) whatsappConversationSelect.value = selected;
    updateWhatsAppImportAvailability();
  } catch (error) {
    whatsappUiHost.showToast(error.message, true);
  }
}

async function selectWhatsAppFile() {
  if (whatsappImportPending) return;
  const file = await window.chatContext.selectWhatsAppExport();
  if (!file) return;
  selectedWhatsAppFile = file;
  newWhatsAppConversationId = null;
  whatsappDateOrder.value = "";
  whatsappTextEntry.replaceChildren();
  whatsappTextEntry.classList.add("hidden");
  document.querySelector("#whatsapp-text-entry-label").classList.add("hidden");
  document.querySelector("#whatsapp-file-name").textContent = selectedWhatsAppFile.fileName;
  whatsappOptions.classList.remove("hidden");
  if (!whatsappConversationSelect.value) {
    whatsappConversationName.value = selectedWhatsAppFile.fileName.replace(/\.(txt|zip)$/i, "");
  }
  await previewWhatsAppFile();
}

async function previewWhatsAppFile() {
  if (!selectedWhatsAppFile || whatsappImportPending) return;
  const sequence = ++whatsappPreviewSequence;
  latestWhatsAppPreview = null;
  whatsappImportButton.disabled = true;
  document.querySelector("#whatsapp-preview-samples").replaceChildren();
  document.querySelector("#whatsapp-preview-status").textContent = "Kontroluji export…";
  try {
    const preview = await window.chatContext.previewWhatsAppExport({
      date_order: whatsappDateOrder.value || null,
      timezone_name: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
      text_entry: whatsappTextEntry.value || null,
    });
    if (sequence !== whatsappPreviewSequence) return;
    latestWhatsAppPreview = preview;
    if (latestWhatsAppPreview.detected_date_order && !whatsappDateOrder.value) {
      whatsappDateOrder.value = latestWhatsAppPreview.detected_date_order;
    }
    renderWhatsAppPreview(latestWhatsAppPreview);
  } catch (error) {
    if (sequence !== whatsappPreviewSequence) return;
    document.querySelector("#whatsapp-preview-status").textContent = error.message;
    whatsappUiHost.showToast(error.message, true);
  }
}

function renderWhatsAppPreview(preview) {
  if (preview.requires_text_entry) {
    whatsappTextEntry.replaceChildren(
      new Option("Vyberte textový soubor", ""),
      ...preview.available_text_entries.map((entry) => new Option(entry, entry)),
    );
    whatsappTextEntry.classList.remove("hidden");
    document.querySelector("#whatsapp-text-entry-label").classList.remove("hidden");
  }
  const needsDate = preview.requires_date_order && !whatsappDateOrder.value;
  document.querySelector("#whatsapp-preview-status").textContent = preview.requires_text_entry
    ? "ZIP obsahuje více textových souborů. Vyberte jeden."
    : needsDate
    ? `Nalezeno ${preview.message_count} zpráv. Zvolte pořadí data.`
    : `Nalezeno ${preview.message_count} zpráv · média ${preview.media_placeholder_count} · systémové ${preview.system_message_count}`;
  const samples = preview.samples.map((sample) => {
    const item = document.createElement("div");
    item.textContent = `${sample.author}: ${sample.content}`;
    return item;
  });
  document.querySelector("#whatsapp-preview-samples").replaceChildren(...samples);
  updateWhatsAppImportAvailability();
}

function updateWhatsAppImportAvailability() {
  const hasConversation = whatsappConversationSelect.value || whatsappConversationName.value.trim();
  const dateReady = !latestWhatsAppPreview?.requires_date_order || whatsappDateOrder.value;
  const entryReady = !latestWhatsAppPreview?.requires_text_entry || whatsappTextEntry.value;
  whatsappConversationName.disabled = whatsappImportPending || Boolean(whatsappConversationSelect.value);
  for (const control of [whatsappDateOrder, whatsappTextEntry, whatsappConversationSelect,
    document.querySelector("#select-whatsapp-file-button")]) control.disabled = whatsappImportPending;
  whatsappImportButton.textContent = whatsappImportPending ? "Importuji…" : "Importovat a zaindexovat";
  whatsappImportButton.disabled = whatsappImportPending || !latestWhatsAppPreview || !hasConversation
    || !dateReady || !entryReady || !latestWhatsAppPreview.message_count;
}

function showWhatsAppProgress({ processed_count: processed, total_count: total }) {
  if (!whatsappImportPending) return;
  const text = total == null ? "Ověřuji celý export…"
    : `Zpracováno ${processed.toLocaleString("cs-CZ")} z ${total.toLocaleString("cs-CZ")} zpráv.`;
  if (whatsappProgress.textContent !== text) whatsappProgress.textContent = text;
}

async function importWhatsAppFile() {
  if (whatsappImportButton.disabled || whatsappImportPending) return;
  const existingId = whatsappConversationSelect.value;
  const label = existingId
    ? whatsappLabels.get(existingId)
    : whatsappConversationName.value.trim();
  if (!existingId) newWhatsAppConversationId ??= crypto.randomUUID();
  const conversationId = existingId || newWhatsAppConversationId;
  whatsappImportPending = true;
  whatsappProgress.textContent = "Odesílám export…";
  whatsappProgress.classList.remove("hidden");
  updateWhatsAppImportAvailability();
  try {
    const result = await window.chatContext.importWhatsAppExport({
      conversation_id: conversationId, conversation_label: label,
      date_order: whatsappDateOrder.value || null,
      timezone_name: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
      text_entry: latestWhatsAppPreview.text_entry || null,
    }, showWhatsAppProgress);
    whatsappUiHost.showToast(
      `WhatsApp: nově uloženo ${result.imported_count}, duplicity ${result.duplicate_count}.`,
    );
    whatsappUiHost.showImportResult(
      `WhatsApp: nově uloženo ${result.imported_count} zpráv, přeskočeno ${result.duplicate_count} duplicit.`,
    );
    await whatsappUiHost.refreshWorkspaceData();
  } catch (error) {
    whatsappUiHost.showToast(error.message, true);
  } finally {
    whatsappImportPending = false;
    whatsappProgress.classList.add("hidden");
    whatsappProgress.textContent = "";
    updateWhatsAppImportAvailability();
  }
}

document.querySelector("#open-whatsapp-button").addEventListener("click", openWhatsAppImport);
document.querySelector("#select-whatsapp-file-button").addEventListener("click", selectWhatsAppFile);
whatsappDateOrder.addEventListener("change", previewWhatsAppFile);
whatsappTextEntry.addEventListener("change", previewWhatsAppFile);
function changeWhatsAppDestination() {
  newWhatsAppConversationId = null;
  updateWhatsAppImportAvailability();
}

whatsappConversationSelect.addEventListener("change", changeWhatsAppDestination);
whatsappConversationName.addEventListener("input", changeWhatsAppDestination);
whatsappImportButton.addEventListener("click", importWhatsAppFile);

window.whatsappImportUi = { bind: (host) => { whatsappUiHost = host; } };
