const { consumeNdjsonResponse } = require("./ndjson-stream");

const IMPORT_STREAM = "application/x-ndjson";

function checkResult(result) {
  const counts = [result?.imported_count, result?.duplicate_count, result?.skipped_count];
  if (!counts.every((count) => Number.isSafeInteger(count) && count >= 0)
    || counts.reduce((sum, count) => sum + count, 0) !== result?.parsed_count
    || typeof result?.conversation_id !== "string") {
    throw new Error("Import WhatsApp skončil bez platného výsledku.");
  }
  return result;
}

function importErrorRecord(invalid) {
  return {
    type: "error", code: invalid ? "invalid_export" : "import_failed",
    detail: invalid ? "Zkontrolujte formát exportu, pořadí data a časové pásmo."
      : "Import WhatsApp selhal. Zkuste znovu stejný soubor a konverzaci.",
  };
}

function importError(record) {
  const invalid = record.code === "invalid_export";
  const message = importErrorRecord(invalid).detail;
  return Object.assign(new Error(message), { statusCode: invalid ? 400 : 502 });
}

async function consumeImport(response, onProgress, refreshTimeout) {
  let finalResult;
  let previous;
  await consumeNdjsonResponse(response, (record) => {
    if (finalResult) throw new Error("Neplatné ukončení importu WhatsApp.");
    if (record?.type === "error") throw importError(record);
    if (record?.type === "final") {
      finalResult = checkResult(record.response);
      if (previous?.total_count != null && previous.total_count !== finalResult.parsed_count) {
        throw new Error("Nesouhlasí celkový počet zpráv importu WhatsApp.");
      }
      return;
    }
    const { type, processed_count, total_count } = record || {};
    const validTotal = total_count === null ? processed_count === 0
      : Number.isSafeInteger(total_count) && total_count >= processed_count;
    if (type !== "progress" || !validTotal || !Number.isSafeInteger(processed_count)
      || processed_count < (previous?.processed_count ?? 0)
      || (previous?.total_count != null && previous.total_count !== total_count)) {
      throw new Error("Neplatný průběh importu WhatsApp.");
    }
    if (processed_count !== previous?.processed_count || total_count !== previous?.total_count) {
      refreshTimeout();
    }
    previous = { type, processed_count, total_count };
    return onProgress(previous);
  });
  return checkResult(finalResult);
}

module.exports = { checkResult, consumeImport, importErrorRecord, IMPORT_STREAM };
