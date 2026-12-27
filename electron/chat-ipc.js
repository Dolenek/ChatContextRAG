class ChatIpcController {
  constructor(ipcMain, getBackendClient) {
    this.ipcMain = ipcMain;
    this.streams = new Map();
    this.getBackendClient = getBackendClient;
  }

  register() {
    this.ipcMain.handle("database:ask-stream", (event, input) => (
      this.streamAnswer(event, input)
    ));
    this.ipcMain.handle("database:cancel-stream", (event, requestId) => {
      const stream = this.streams.get(requestId);
      if (!stream || stream.sender !== event.sender) return false;
      stream.cancellation.abort();
      return true;
    });
  }

  async streamAnswer(event, input) {
    if (!input.requestId || this.streams.has(input.requestId)) {
      throw new Error("Neplatný identifikátor požadavku.");
    }
    let finalResponse = null;
    const cancellation = new AbortController();
    const timeout = input.request.retrieval_mode === "deep"
      ? { timeoutMs: 250_000 } : { timeoutMs: 130_000 };
    const abort = () => cancellation.abort();
    this.streams.set(input.requestId, { sender: event.sender, cancellation });
    event.sender.once?.("destroyed", abort);
    try {
      await this.getBackendClient().streamNdjson(
        "/chat/stream", input.request,
        (record) => {
          if (cancellation.signal.aborted) return;
          if (record.type === "final") finalResponse = record.response;
          else if (record.type === "error") throw streamError(record);
          else this.forwardActivity(event, input.requestId, record);
        },
        { ...timeout, signal: cancellation.signal },
      );
    } finally {
      this.streams.delete(input.requestId);
      event.sender.removeListener?.("destroyed", abort);
    }
    if (!finalResponse) throw streamError({
      code: "missing_final", detail: "Chat stream skončil bez finální odpovědi.",
    });
    return finalResponse;
  }

  forwardActivity(event, requestId, record) {
    if (event.sender.isDestroyed()) return;
    event.sender.send("database:chat-progress", { requestId, record });
  }
}

function streamError(record) {
  return Object.assign(new Error(record.detail || "Adaptivní chat selhal."), {
    code: record.code || "CHAT_STREAM_ERROR",
  });
}

module.exports = { ChatIpcController };
