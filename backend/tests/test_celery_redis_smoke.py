"""Redis-backed Celery smoke test: the pinned celery/kombu/redis set must publish a task to a real Redis broker, and a worker must run it
and return the result. Starts a throwaway redis-server on a free port; skipped when the binary is not installed."""
import shutil
import socket
import subprocess
import time

import pytest
from celery import Celery

pytestmark = pytest.mark.skipif(shutil.which("redis-server") is None, reason="redis-server is not installed")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def redis_url():
    port = _free_port()
    proc = subprocess.Popen(["redis-server", "--port", str(port), "--save", "", "--appendonly", "no", "--bind", "127.0.0.1"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("redis-server did not start")
        yield f"redis://127.0.0.1:{port}/0"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_kombu_is_the_staging_tested_pin():
    import kombu
    assert kombu.__version__ == "5.6.2"


def test_a_task_round_trips_through_a_redis_broker_and_result_backend(redis_url):
    app = Celery("smoke", broker=redis_url, backend=redis_url)
    app.conf.update(task_serializer="json", result_serializer="json", accept_content=["json"], task_acks_late=True, worker_prefetch_multiplier=1)

    @app.task(name="smoke.add")
    def add(a, b):
        return a + b

    from celery.contrib.testing.worker import start_worker
    with start_worker(app, perform_ping_check=False, pool="solo", loglevel="WARNING"):
        assert add.delay(2, 3).get(timeout=30) == 5
