import threading

from backend.read_models.worker import ReadModelRefreshWorker


class StoreSpy:
    def __init__(self) -> None:
        self.ensure_calls = 0
        self.wake_callback = None

    def ensure_schema(self) -> None:
        self.ensure_calls += 1

    def set_wake_callback(self, callback) -> None:
        self.wake_callback = callback


class BlockingRefresher:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.active_calls = 0
        self.maximum_active_calls = 0

    def refresh_next(self) -> bool:
        self.active_calls += 1
        self.maximum_active_calls = max(self.maximum_active_calls, self.active_calls)
        self.entered.set()
        self.release.wait(timeout=2)
        self.active_calls -= 1
        return False


def test_worker_start_is_nonblocking_idempotent_and_single_threaded() -> None:
    store = StoreSpy()
    refresher = BlockingRefresher()
    worker = ReadModelRefreshWorker(store, refresher, poll_seconds=10)

    worker.start()
    first_thread = worker._thread
    worker.start()
    assert refresher.entered.wait(timeout=1)
    assert worker._thread.is_alive()
    assert worker._thread is first_thread
    assert refresher.maximum_active_calls == 1

    refresher.release.set()
    worker.stop()

    assert store.ensure_calls == 2
    assert worker._thread is None


def test_debounced_writes_dont_poll_postgres_before_they_can_be_claimed():
    from backend.read_models.store import PostgresReadModelStore

    class RecordingTransaction:
        def __init__(self):
            self.invalidations = []

        def execute(self, query, parameters):
            if query.startswith("UPDATE read_model_refresh_state"):
                self.invalidations.append(parameters)

    store = PostgresReadModelStore("unused")
    transaction = RecordingTransaction()
    wakes = []
    store.set_wake_callback(lambda: wakes.append(True))
    for _ in range(2500):
        store.invalidate_all(transaction)
    store.invalidate_index(transaction, "primary")

    assert len(transaction.invalidations) == 2501
    assert transaction.invalidations[-1] == (0, "index:primary")
    assert len(wakes) == 0
    store.invalidate_index(transaction, "primary", immediate=True)
    store.invalidate_all(transaction, immediate=True)
    assert transaction.invalidations[-2:] == [(5, "index:primary"), (5,)]
    assert len(wakes) == 2
