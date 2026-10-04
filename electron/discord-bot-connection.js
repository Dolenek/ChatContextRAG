const { Events } = require("discord.js");

class DiscordBotConnection {
  constructor(controller) {
    this.controller = controller;
  }

  async restore() {
    try {
      const token = this.controller.tokenStore.load();
      this.controller.hasStoredToken = Boolean(token);
      this.controller.enabled = this.controller.hasStoredToken && storedBotEnabled(this.controller.tokenStore);
      if (!token || !this.controller.enabled) return this.controller.status();
      return await this.controller.connect(token, false);
    } catch (error) {
      this.controller.lastError = error.message;
      return this.controller.status();
    }
  }

  async connect(token, shouldSave = true) {
    if (!token?.trim()) throw new Error("Discord bot token je prázdný.");
    if (this.controller.client) await this.controller.disconnect(false);
    const client = this.controller.createClient();
    this.controller.client = client;
    const ready = new Promise((resolve, reject) => {
      client.once(Events.ClientReady, resolve);
      client.once(Events.Error, reject);
    });
    try {
      await client.login(token.trim());
      await ready;
      if (shouldSave) this.controller.tokenStore.save(token);
      this.controller.tokenStore.setEnabled?.(true);
      this.controller.hasStoredToken = true;
      this.controller.enabled = true;
      this.controller.lastError = null;
      await this.controller.loadStates();
      await this.controller.directory.refresh();
      await this.controller.commands.register(this.controller.client);
      this.controller.batcher.start();
      void this.controller.catchUpTrackedChannels().catch((error) => {
        this.controller.lastError = error.message;
        this.controller.onProgress({ type: "error", error: error.message });
      });
      return this.controller.status();
    } catch (error) {
      this.controller.batcher.stop();
      client.destroy();
      this.controller.client = null;
      this.controller.lastError = error.message;
      throw new Error(`Discord bot se nepodařilo připojit: ${error.message}`);
    }
  }

  async pause() {
    if (!this.controller.hasStoredToken) throw new Error("Discord bot nemá uložený token.");
    await this.controller.disconnect(false);
    this.controller.tokenStore.setEnabled?.(false);
    this.controller.enabled = false;
    this.controller.lastError = null;
    return this.controller.status();
  }

  async resume() {
    if (this.controller.client?.isReady()) return this.controller.status();
    const token = this.controller.tokenStore.load();
    if (!token) throw new Error("Discord bot nemá uložený token.");
    this.controller.hasStoredToken = true;
    return this.controller.connect(token, false);
  }

  async disconnect(forgetToken = true) {
    this.controller.batcher.stop();
    await this.controller.batcher.flushAll();
    this.controller.client?.destroy();
    this.controller.client = null;
    if (forgetToken) {
      this.controller.tokenStore.clear();
      this.controller.hasStoredToken = false;
      this.controller.enabled = false;
      this.controller.lastError = null;
    }
    return this.controller.status();
  }

}

function storedBotEnabled(tokenStore) { return tokenStore.isEnabled?.() ?? true; }

module.exports = { DiscordBotConnection };
