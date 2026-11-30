"""Ingest runs in a spawned process pool (parallel uploads use parallel cores); a dead child never loses the job."""

import asyncio
import uuid
from concurrent.futures.process import BrokenProcessPool

import pytest
from arq import Retry

from app import worker


def test_pool_is_spawned_with_one_process_per_job():
    pool = worker._procs()
    try:
        assert pool._max_workers == worker.WorkerSettings.max_jobs
        assert pool._mp_context.get_start_method() == "spawn"  # no inherited DB connections
    finally:
        pool.shutdown()
    assert worker.WorkerSettings.on_startup is worker.startup


def test_crashed_child_gets_a_fresh_pool_and_the_job_is_retried():
    class Dead:
        def submit(self, *a, **k):
            raise BrokenProcessPool("child OOM-killed")

    ctx = {"procs": Dead()}
    with pytest.raises(Retry):
        asyncio.run(worker.parse_run(ctx, str(uuid.uuid4())))
    assert not isinstance(ctx["procs"], Dead)
    ctx["procs"].shutdown()
