"""Time a synthetic multipart upload through the gateway in a fresh test schema."""
import argparse
import asyncio
import json
import os
import secrets
import socket
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, Response

from backend.ingestion_routes import register_ingestion_routes
from backend.normalization import SourceMessageNormalizer
from backend.raw_repository import PostgresRawMessageRepository
from backend.services import MessageIngestionService
from backend.testing_database import isolated_database_dsn
from backend.whatsapp_import import WhatsAppImportCoordinator
from benchmarks.ingestion import verify
from benchmarks.whatsapp import fixture


def import_app(dsn, token):
    raw = PostgresRawMessageRepository(dsn, available_providers=lambda: [])
    raw.ensure_schema()
    service = MessageIngestionService(SourceMessageNormalizer(), raw, None)
    app = FastAPI()

    @app.middleware("http")
    async def restrict_fixture(request: Request, call_next):
        if request.url.path != "/imports/whatsapp" or request.headers.get("x-fixture") != token:
            return Response(status_code=404)
        return await call_next(request)

    register_ingestion_routes(app, service, WhatsAppImportCoordinator(service))
    return app


@asynccontextmanager
async def loopback_api(app):
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if running.done():
                        await running
                        raise RuntimeError("The test API stopped before it was ready.")
                    await asyncio.sleep(0.01)
            yield listener.getsockname()[1]
        finally:
            server.should_exit = True
            await running


async def run_client(port, token, payload, size, retry):
    client = Path(__file__).with_suffix(".js")
    process = await asyncio.create_subprocess_exec(
        "node", str(client), str(port), str(size), "retry" if retry else "once",
        env={**os.environ, "FIXTURE_TOKEN": token},
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    output, _ = await process.communicate(payload)
    if process.returncode:
        raise RuntimeError("Gateway upload or response validation failed.")
    return json.loads(output)


async def measure(size, retry):
    payload = fixture(size)
    if len(payload) > 50 * 1024 * 1024:
        raise ValueError("Synthetic export exceeds the 50 MiB text limit.")
    token = secrets.token_urlsafe(24)
    with isolated_database_dsn() as dsn:
        async with loopback_api(import_app(dsn, token)) as port:
            report = await run_client(port, token, payload, size, retry)
        verify(dsn, size)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages", type=int, default=20_000)
    parser.add_argument("--retry", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.messages <= 1_300_000:
        parser.error("Choose between 1 and 1,300,000 rows within the 50 MiB text limit.")
    print(json.dumps(asyncio.run(measure(args.messages, args.retry))))
