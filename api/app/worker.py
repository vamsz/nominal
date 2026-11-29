"""Ingest worker: raw file (MinIO) → parse → samples (ClickHouse) + channel catalog (Postgres).

Run: arq app.worker.WorkerSettings
Idempotent: every attempt first clears the run's previous samples/channels.
"""

import asyncio
import os
import tempfile
import time
import uuid

import numpy as np
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import delete

from . import parsers, storage
from .db import SessionLocal
from .models import AuditLog, Channel, Run

REDIS = RedisSettings(host=os.environ.get("REDIS_HOST", "localhost"))


def ingest(run_id: uuid.UUID) -> None:
    started = time.perf_counter()
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        run.status, run.error = "parsing", ""
        db.commit()
        try:
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "source" + os.path.splitext(run.filename)[1].lower())  # readers key off ext
                storage.get_raw(run.object_key, path)
                dbc = None
                if run.dbc_key:
                    dbc = os.path.join(d, "decode.dbc")
                    storage.get_raw(run.dbc_key, dbc)
                storage.delete_run_samples(run.id)
                db.execute(delete(Channel).where(Channel.run_id == run.id))
                t0, t1, total, seen = None, None, 0, set()
                for c in parsers.parse(path, run.format, dbc):
                    ok = np.isfinite(c.v)
                    t_ns, v = c.t_ns[ok], c.v[ok]
                    name = c.name[:255]
                    if not len(v) or name in seen:
                        continue
                    seen.add(name)
                    ch = Channel(run_id=run.id, name=name, unit=c.unit[:32], sample_count=len(v),
                                 v_min=float(v.min()), v_max=float(v.max()), v_mean=float(v.mean()))
                    db.add(ch)
                    db.flush()
                    storage.insert_samples(run.id, ch.id, t_ns, v)
                    t0 = int(t_ns.min()) if t0 is None else min(t0, int(t_ns.min()))
                    t1 = int(t_ns.max()) if t1 is None else max(t1, int(t_ns.max()))
                    total += len(v)
            if not seen:
                raise ValueError("no numeric channels found in file")
            run.t_start_ns, run.t_end_ns, run.sample_count, run.status = t0, t1, total, "ready"
            db.add(AuditLog(org_id=run.org_id, actor_sub="system:worker", action="run.ingested", target_type="run",
                            target_id=str(run.id), detail={"channels": len(seen), "samples": total,
                                                           "seconds": round(time.perf_counter() - started, 2)}))
            db.commit()
        except Exception as e:
            # ponytail: failures are marked, not retried — a bad file stays bad; POST /runs/{id}/reparse retries.
            db.rollback()
            run = db.get(Run, run_id)
            run.status, run.error = "failed", f"{type(e).__name__}: {e}"[:2000]
            db.commit()


async def parse_run(ctx, run_id: str):
    await asyncio.to_thread(ingest, uuid.UUID(run_id))


def enqueue(run_id: uuid.UUID):
    async def go():
        pool = await create_pool(REDIS)
        try:
            await pool.enqueue_job("parse_run", str(run_id))
        finally:
            await pool.aclose()

    # ponytail: one short-lived Redis pool per upload; keep a shared pool if uploads/sec ever matters.
    asyncio.run(go())


class WorkerSettings:
    functions = [parse_run]
    redis_settings = REDIS
    job_timeout = 3600
    max_jobs = 4
