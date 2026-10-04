class DiscordBotBatcher {
  constructor(options) {
    this.createSession = options.createSession;
    this.importMessages = options.importMessages;
    this.finishSession = options.finishSession;
    this.onStored = options.onStored || (() => {});
    this.onProgress = options.onProgress || (() => {});
    this.idleMs = options.idleMs ?? 30_000;
    this.maximumMs = options.maximumMs ?? 60_000;
    this.maximumMessages = options.maximumMessages || 100;
    this.buffers = new Map();
    this.accepting = true;
  }

  add(message, context) {
    if (!this.accepting) return;
    let buffer = this.buffers.get(context.conversation_id);
    if (!buffer) buffer = this.createBuffer(context);
    buffer.messages.set(message.external_id, message);
    if (buffer.inFlight) return;
    clearTimeout(buffer.retryTimer);
    buffer.retryTimer = null;
    buffer.attempts = 0;
    this.schedule(buffer);
    if (buffer.messages.size >= this.maximumMessages) this.flushAutomatically(buffer);
  }

  createBuffer(context) {
    const buffer = {
      context, messages: new Map(), inFlight: null, attempts: 0,
      idleTimer: null, maximumTimer: null, retryTimer: null,
    };
    this.buffers.set(context.conversation_id, buffer);
    return buffer;
  }

  schedule(buffer) {
    clearTimeout(buffer.idleTimer);
    buffer.idleTimer = setTimeout(() => this.flushAutomatically(buffer), this.idleMs);
    if (!buffer.maximumTimer) {
      buffer.maximumTimer = setTimeout(() => this.flushAutomatically(buffer), this.maximumMs);
    }
  }

  flushAutomatically(buffer) {
    void this.flush(buffer.context.conversation_id).catch(() => {});
  }

  flush(conversationId) {
    const buffer = this.buffers.get(conversationId);
    if (!buffer) return Promise.resolve(null);
    if (buffer.inFlight) return buffer.inFlight;
    this.clearTimers(buffer);
    buffer.inFlight = this.drain(buffer).finally(() => { buffer.inFlight = null; });
    return buffer.inFlight;
  }

  async drain(buffer) {
    let finished = null;
    try {
      while (buffer.messages.size) {
        const messages = [...buffer.messages.values()].slice(0, this.maximumMessages);
        buffer.attempts += 1;
        finished = await this.storeBatch(buffer.context, messages);
        for (const message of messages) {
          if (buffer.messages.get(message.external_id) === message) {
            buffer.messages.delete(message.external_id);
          }
        }
        buffer.attempts = 0;
      }
      this.buffers.delete(buffer.context.conversation_id);
      return finished;
    } catch (error) {
      this.scheduleRetry(buffer, error);
      throw error;
    }
  }

  async storeBatch(context, messages) {
    let session = null;
    try {
      session = await this.createSession(context);
      await this.importMessages(session.session_id, messages);
      const finished = await this.finishSession(session.session_id, "completed");
      await this.onStored(context, messages, finished);
      this.onProgress({ type: "live", conversationId: context.conversation_id, imported: messages.length });
      return finished;
    } catch (error) {
      if (session) await this.finishSession(session.session_id, "stopped").catch(() => {});
      this.onProgress({ type: "error", conversationId: context.conversation_id, error: error.message });
      throw error;
    }
  }

  scheduleRetry(buffer, error) {
    const status = error.statusCode ?? error.status;
    const transient = !status || status === 429 || status >= 500;
    if (!this.accepting || !transient || buffer.attempts >= 3) return;
    buffer.retryTimer = setTimeout(
      () => this.flushAutomatically(buffer), 1000 * buffer.attempts,
    );
  }

  clearTimers(buffer) {
    for (const timerName of ["idleTimer", "maximumTimer", "retryTimer"]) {
      clearTimeout(buffer[timerName]);
      buffer[timerName] = null;
    }
  }

  stop() {
    this.accepting = false;
    for (const buffer of this.buffers.values()) this.clearTimers(buffer);
  }

  start() {
    this.accepting = true;
    for (const buffer of this.buffers.values()) {
      if (buffer.inFlight) continue;
      buffer.attempts = 0;
      this.schedule(buffer);
    }
  }

  async flushAll() {
    const conversationIds = [...this.buffers.keys()];
    return Promise.allSettled(conversationIds.map((id) => this.flush(id)));
  }
}

module.exports = { DiscordBotBatcher };
