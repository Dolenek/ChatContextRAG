const fs = require("node:fs/promises");
const path = require("node:path");

async function whatsappForm(filePath, options) {
  if (!filePath) throw new Error("Nejdřív vyberte WhatsApp export.");
  const payload = await fs.readFile(filePath);
  const form = new FormData();
  form.append("export_file", new Blob([payload]), path.basename(filePath));
  for (const [key, value] of Object.entries(options)) {
    if (value !== null && value !== undefined && value !== "") form.append(key, String(value));
  }
  return form;
}

async function importWithProgress(sender, requestId, upload) {
  const controller = new AbortController();
  const close = () => controller.abort();
  const onProgress = (record) => {
    if (controller.signal.aborted || sender.isDestroyed()) return;
    sender.send("whatsapp:progress", { requestId, record });
  };
  if (sender.isDestroyed()) close();
  else sender.once("destroyed", close);
  try {
    return await upload({ onProgress, signal: controller.signal });
  } finally {
    sender.off("destroyed", close);
  }
}

module.exports = { whatsappForm, importWithProgress };
