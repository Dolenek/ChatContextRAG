"""Report WhatsApp progress without buffering a queue or exposing archive text."""
import asyncio
import json
from threading import Event
from typing import Optional

from fastapi.concurrency import run_in_threadpool


class ImportProgress:
    def __init__(self) -> None:
        self.disconnected = Event()
        self.snapshot = (0, None)

    def update(self, processed: int, total: Optional[int]) -> None:
        if self.disconnected.is_set():
            raise InterruptedError("WhatsApp client disconnected.")
        self.snapshot = (processed, total)

    def record(self) -> str:
        processed, total = self.snapshot
        return _line(type="progress", processed_count=processed, total_count=total)


def _line(**record) -> str:
    return json.dumps(record, ensure_ascii=False) + "\n"


def _run(importer, arguments, progress: ImportProgress) -> str:
    try:
        result = importer.import_export(*arguments, progress=progress.update)
        return _line(type="final", response=result.model_dump(mode="json"))
    except ValueError:
        return _line(
            type="error", code="invalid_export",
            detail="Zkontrolujte formát exportu, pořadí data a časové pásmo.",
        )
    except Exception:
        return _line(
            type="error", code="import_failed",
            detail="Import WhatsApp selhal. Zkuste znovu stejný soubor a konverzaci.",
        )


async def import_records(importer, arguments, heartbeat_seconds=1.0):
    progress = ImportProgress()
    last = progress.record()
    yield last
    task = asyncio.create_task(run_in_threadpool(_run, importer, arguments, progress))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=heartbeat_seconds)
            record = progress.record()
            if not task.done() or record != last:
                yield record
                last = record
        yield await task
    finally:
        # The worker may be inside a transaction. It will close the session
        # without indexing at its next checkpoint, keeping committed batches.
        progress.disconnected.set()
