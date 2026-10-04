const { DiscordBotConnection } = require("./discord-bot-connection");
const { DiscordBotBatcher } = require("./discord-bot-batcher");
const { DiscordBotChannelSynchronizer, maximumId } = require("./discord-bot-channel-sync");
const { discordChannelContext, discordMessageToInput } = require("./discord-bot-message");
const { DiscordBotCommands } = require("./discord-bot-commands");
const { DiscordBotAccessPolicy } = require("./discord-bot-access");
const { DiscordBotDirectory } = require("./discord-bot-directory");
const { DiscordBotQuestionHandler } = require("./discord-bot-questions");
const { DiscordBotStateStore } = require("./discord-bot-state-store");
const { discordBotInviteUrl, discordBotStatus } = require("./discord-bot-status");
const { createDiscordBotClient } = require("./discord-bot-client");

class DiscordBotController {
  constructor(options) {
    this.connection = new DiscordBotConnection(this);
    this.api = options.api;
    this.onProgress = options.onProgress || (() => {});
    this.tokenStore = options.tokenStore || createElectronTokenStore();
    this.client = null;
    this.hasStoredToken = false;
    this.enabled = false;
    this.stateStore = new DiscordBotStateStore(this.api);
    this.states = this.stateStore.states;
    this.lastError = null;
    this.directory = new DiscordBotDirectory({
      api: this.api, getClient: () => this.client,
    });
    this.access = new DiscordBotAccessPolicy(() => this.directory.current());
    this.batcher = new DiscordBotBatcher({
      ...this.api, onProgress: this.onProgress,
      onStored: (context, messages) => this.updateCursor(context, messages),
    });
    this.synchronizer = new DiscordBotChannelSynchronizer({
      ...this.api, saveState: (state) => this.saveState(state),
      onProgress: this.onProgress,
    });
    this.commands = this.createCommands();
    this.questions = new DiscordBotQuestionHandler({
      api: this.api, getSettings: () => this.directory.current(),
      access: this.access, onProgress: this.onProgress,
    });
  }

  createCommands() {
    return new DiscordBotCommands({
      getState: (id) => this.states.get(id),
      refreshState: (id) => this.refreshState(id),
      setState: (id, state) => this.states.set(id, state),
      deleteState: (id) => this.states.delete(id),
      saveState: (state) => this.saveState(state),
      synchronizer: this.synchronizer,
      canManage: (member, guildId) => this.access.permits(member, guildId, "sync"),
    });
  }

  async restore() { return this.connection.restore(); }

  async connect(token, shouldSave = true) { return this.connection.connect(token, shouldSave); }

  createClient() {
    return createDiscordBotClient(this);
  }

  async handleLiveMessage(message) {
    try {
      if (message.partial) message = await message.fetch();
      const state = this.states.get(message.channelId);
      if (!state?.tracking_enabled) return;
      this.batcher.add(discordMessageToInput(message), discordChannelContext(message.channel));
    } catch (error) {
      this.lastError = error.message;
      this.onProgress({ type: "error", conversationId: message.channelId, error: error.message });
    }
  }

  async handleInteraction(interaction) {
    try {
      await this.commands.handle(interaction);
    } catch (error) {
      this.lastError = error.message;
      this.onProgress({ type: "error", error: error.message });
    }
  }

  async handleQuestion(message) {
    try {
      await this.questions.handle(message, this.client?.user?.id);
    } catch (error) {
      this.lastError = error.message;
      this.onProgress({
        type: "error", conversationId: message.channelId, error: error.message,
      });
    }
  }

  async loadStates() {
    await this.stateStore.load();
  }

  async saveState(state) {
    return this.stateStore.save(state);
  }

  async refreshState(channelId) {
    return this.stateStore.refresh(channelId);
  }

  async updateCursor(context, messages) {
    const current = this.states.get(context.conversation_id);
    if (!current) return;
    const newest = messages.reduce(
      (cursor, message) => maximumId(cursor, message.external_id), current.newest_cursor,
    );
    await this.saveState({ ...current, newest_cursor: newest, last_error: null });
  }

  async catchUpTrackedChannels() {
    for (const state of this.states.values()) {
      if (!state.tracking_enabled) continue;
      try {
        const channel = await this.client.channels.fetch(state.conversation_id);
        if (!channel?.isTextBased()) continue;
        const result = await this.synchronizer.catchUp(channel, state);
        this.states.set(state.conversation_id, result.state);
      } catch (error) {
        await this.stateStore.update(state.conversation_id, (current) => ({
          ...current, last_error: error.message,
        }));
      }
    }
  }

  inviteUrl() {
    return discordBotInviteUrl(this.client);
  }

  status() {
    return discordBotStatus(this);
  }

  async pause() { return this.connection.pause(); }

  async resume() { return this.connection.resume(); }

  async disconnect(forgetToken = true) { return this.connection.disconnect(forgetToken); }

  async shutdown() { return this.disconnect(false); }

}

function createElectronTokenStore() {
  const { DiscordBotTokenStore } = require("./discord-bot-token-store");
  const { ToggleableSecretStore } = require("../runtime/toggleable-secret-store");
  const secretStore = new DiscordBotTokenStore();
  return new ToggleableSecretStore(secretStore, `${secretStore.filePath}.state.json`);
}

module.exports = { DiscordBotController };
