const { readBody, readJson, securityHeaders, sendJson } = require("./http-utils");
const { SettingsRouter } = require("./settings-router");
const { MigrationRouter } = require("./migration-router");
const { DiscordRouter } = require("./discord-router");
const { importErrorRecord, IMPORT_STREAM } = require("../runtime/whatsapp-stream");

class ApiRouter {
  constructor(options) {
    this.backend = options.backend;
    this.discord = options.discord;
    this.events = options.events;
    this.monitor = options.monitor;
    this.settings = new SettingsRouter(options.settings);
    this.migrations = new MigrationRouter(options.backend, options.monitor);
    this.discordRoutes = new DiscordRouter(options.discord);
  }

  async handle(request, response, url, identity) {
    const pathname = url.pathname;
    if (request.method === "GET" && pathname === "/api/runtime") {
      return this.json(response, runtimeCapabilities());
    }
    if (request.method === "GET" && pathname === "/api/events") {
      this.events.connect(request, response);
      return true;
    }
    if (pathname.startsWith("/api/settings")) {
      return this.settings.handle(request, response, pathname);
    }
    if (pathname.startsWith("/api/migrations")) {
      return this.migrations.handle(request, response, pathname, identity);
    }
    if (pathname.startsWith("/api/discord-bot")) {
      return this.discordRoutes.handle(request, response, url);
    }
    if (pathname.startsWith("/api/imports/whatsapp")) {
      return this.handleWhatsApp(request, response, pathname);
    }
    if (request.method === "GET" && pathname === "/api/whatsapp/conversations") {
      return this.proxy(response, this.backend.get(
        "/ingestion/conversations?source_type=whatsapp",
      ));
    }
    if (request.method === "POST" && pathname === "/api/chat/stream") {
      return this.handleChatStream(request, response);
    }
    return this.handleBackendFacade(request, response, url);
  }

  async handleChatStream(request, response) {
    const body = await readJson(request);
    const cancellation = new AbortController();
    const handleClose = () => {
      if (!response.writableEnded) cancellation.abort();
    };
    response.on("close", handleClose);
    startNdjsonResponse(response);
    try {
      await this.backend.streamNdjson("/chat/stream", body, (record) => {
        if (!response.destroyed) writeNdjson(response, record);
      }, { timeoutMs: body?.retrieval_mode === "deep" ? 250_000 : 130_000, signal: cancellation.signal });
    } catch (error) {
      if (!cancellation.signal.aborted && !response.destroyed) {
        writeNdjson(response, streamTransportError(error));
      }
    } finally {
      response.off("close", handleClose);
      if (!response.destroyed) response.end();
    }
    return true;
  }

  async handleWhatsApp(request, response, pathname) {
    if (request.method !== "POST") return false;
    const allowed = new Set(["/api/imports/whatsapp/preview", "/api/imports/whatsapp"]);
    if (!allowed.has(pathname)) return false;
    const payload = await readBody(request, 101 * 1024 * 1024);
    const backendPath = pathname.slice("/api".length);
    const headers = {
      "Content-Type": request.headers["content-type"] || "application/octet-stream",
    };
    const upload = (options) => this.backend.raw("POST", backendPath, payload, headers, options);
    if (backendPath.endsWith("/preview")) return this.proxy(response, upload());
    if (request.headers.accept === IMPORT_STREAM) return streamImport(response, upload);
    return this.proxy(response, upload({ onProgress: () => {} }));
  }

  async handleBackendFacade(request, response, url) {
    const route = matchBackendRoute(request.method, url.pathname);
    if (!route) return false;
    const path = `${route}${url.search}`;
    const body = ["POST", "PUT", "PATCH", "DELETE"].includes(request.method)
      ? await readJson(request) : undefined;
    const mode = route === "/chat" ? body?.retrieval_mode : null;
    const options = mode === "deep" ? { timeoutMs: 250_000 }
      : mode === "adaptive" ? { timeoutMs: 130_000 } : {};
    const result = await this.backend.request(request.method, path, body, {}, options);
    this.monitorResult(request.method, route, result);
    return this.json(response, result);
  }

  monitorResult(method, path, result) {
    if (method === "POST" && path.endsWith("/finish")) {
      this.monitor.startSessionJobs(result);
      return;
    }
    if (method !== "POST") return;
    if (result.job_id) this.monitor.start(result.job_id);
    if (result.active_job_id) this.monitor.start(result.active_job_id);
  }

  async proxy(response, promise) {
    return this.json(response, await promise);
  }

  json(response, body) {
    sendJson(response, 200, body);
    return true;
  }
}

async function streamImport(response, upload) {
  const cancellation = new AbortController();
  const close = () => cancellation.abort();
  const send = (record) => {
    if (!response.destroyed && !cancellation.signal.aborted) writeNdjson(response, record);
  };
  if (response.destroyed) return true;
  response.on("close", close);
  startNdjsonResponse(response);
  try {
    const result = await upload({ onProgress: send, signal: cancellation.signal });
    send({ type: "final", response: result });
  } catch (error) {
    const invalid = [400, 422].includes(error?.statusCode);
    send(importErrorRecord(invalid));
  } finally {
    response.off("close", close);
    if (!response.destroyed) response.end();
  }
  return true;
}

function matchBackendRoute(method, pathname) {
  const exact = new Map([
    ["GET /api/chat/scopes", "/chat/scopes"],
    ["GET /api/chat/sessions", "/chat/sessions"],
    ["POST /api/chat", "/chat"],
    ["GET /api/database/status", "/database/status"],
    ["POST /api/database/read-model/refresh", "/database/read-model/refresh"],
    ["GET /api/database/breakdowns", "/database/breakdowns"],
    ["GET /api/database/chunks", "/database/chunks"],
    ["GET /api/database/overview", "/database/overview"],
    ["GET /api/database/resume-point", "/database/resume-point"],
    ["DELETE /api/database", "/database"],
    ["POST /api/indexing/jobs/pending", "/indexing/jobs/pending"],
    ["GET /api/indexing/jobs", "/indexing/jobs"],
    ["POST /api/ingestion/sessions", "/ingestion/sessions"],
    ["POST /api/messages/import", "/messages/import"],
  ]);
  const direct = exact.get(`${method} ${pathname}`);
  if (direct) return direct;
  return matchParameterizedRoute(method, pathname);
}

function matchParameterizedRoute(method, pathname) {
  const breakdown = pathname.match(
    /^\/api\/database\/breakdowns\/(channels|authors|embedding-models)$/,
  );
  if (breakdown && method === "GET") {
    return `/database/breakdowns/${breakdown[1]}`;
  }
  const chatSession = pathname.match(/^\/api\/chat\/sessions\/([^/]+)$/);
  if (chatSession && ["GET", "PATCH", "DELETE"].includes(method)) {
    return `/chat/sessions/${encodeURIComponent(decodeURIComponent(chatSession[1]))}`;
  }
  const job = pathname.match(/^\/api\/indexing\/jobs\/([^/]+)(?:\/(retry|cancel))?$/);
  if (job && ((method === "GET" && !job[2]) || (method === "POST" && job[2]))) {
    return `/indexing/jobs/${encodeURIComponent(decodeURIComponent(job[1]))}${job[2] ? `/${job[2]}` : ""}`;
  }
  const finish = pathname.match(/^\/api\/ingestion\/sessions\/([^/]+)\/finish$/);
  if (finish && method === "POST") {
    return `/ingestion/sessions/${encodeURIComponent(decodeURIComponent(finish[1]))}/finish`;
  }
  return null;
}

function runtimeCapabilities() {
  return {
    mode: "web", embeddedDiscord: false, discordBot: true, fileUpload: true,
    migrationExport: false, migrationImport: true, migrationProtocolVersion: 1,
  };
}

function startNdjsonResponse(response) {
  response.writeHead(200, {
    ...securityHeaders,
    "Content-Type": "application/x-ndjson; charset=utf-8",
    "Cache-Control": "no-store",
    "X-Accel-Buffering": "no",
  });
  response.flushHeaders?.();
}

function writeNdjson(response, record) {
  response.write(`${JSON.stringify(record)}\n`);
}

function streamTransportError(error) {
  const timeout = error?.code === "BACKEND_TIMEOUT";
  return {
    type: "error",
    code: timeout ? "timeout" : "stream_transport_error",
    detail: timeout ? "Adaptivní odpověď překročila časový limit."
      : "Spojení s chatovacím backendem bylo přerušeno.",
  };
}

module.exports = { ApiRouter, matchBackendRoute, runtimeCapabilities };
