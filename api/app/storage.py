"""MinIO (raw files, immutable) + ClickHouse (samples, long format)."""

import logging
import os
import uuid
from functools import cache

import clickhouse_connect
import numpy as np
from minio import Minio
from minio.error import S3Error
from minio.sseconfig import Rule, SSEConfig

log = logging.getLogger("redline.storage")

MINIO_URL = os.environ.get("MINIO_URL", "http://localhost:9000")
RAW_BUCKET = "raw"
CLICKHOUSE_URL = os.environ.get("CLICKHOUSE_URL", "http://localhost:8123")


@cache
def minio() -> Minio:
    host = MINIO_URL.split("://", 1)[1]
    m = Minio(host, os.environ.get("MINIO_ROOT_USER", ""), os.environ.get("MINIO_ROOT_PASSWORD", ""),
              secure=MINIO_URL.startswith("https"))
    if not m.bucket_exists(RAW_BUCKET):
        m.make_bucket(RAW_BUCKET, object_lock=True)  # object lock ⇒ versioned; raw uploads can't be overwritten
    encrypt_bucket(m, RAW_BUCKET)
    return m


def encrypt_bucket(m: Minio, bucket: str) -> bool:
    """Default server-side encryption (SSE-S3 with the MinIO KMS key) for every new object in the bucket.
    Needs MINIO_KMS_SECRET_KEY (or KES) on the MinIO server; without it objects stay plaintext and we say so."""
    try:
        if m.get_bucket_encryption(bucket) is None:
            m.set_bucket_encryption(bucket, SSEConfig(Rule.new_sse_s3_rule()))
        return True
    except S3Error as e:
        log.warning("bucket %r is NOT encrypted at rest (%s): set MINIO_KMS_SECRET_KEY on MinIO", bucket, e.code)
        return False


@cache
def ch():
    host, port = CLICKHOUSE_URL.split("://", 1)[1].split(":")
    c = clickhouse_connect.get_client(host=host, port=int(port), username=os.environ.get("CLICKHOUSE_USER", "redline"),
                                      password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
                                      autogenerate_session_id=False)  # shared by worker/live threads: no session lock
    c.command(f"""CREATE TABLE IF NOT EXISTS samples (
                   run_id UUID, channel_id UUID, t DateTime64(9) CODEC({T_CODEC}), v Float64 CODEC({V_CODEC})
                 ) ENGINE = MergeTree ORDER BY (run_id, channel_id, t)""")
    _ensure_codecs(c)
    return c


# Time-series codecs: timestamps are near-regular (DoubleDelta), values change slowly (Gorilla). Measured on a real
# 103.7 M-sample run: 902 → 535 MiB (-41 %). Existing parts keep their old codec until merged or OPTIMIZEd.
T_CODEC, V_CODEC = "DoubleDelta, ZSTD(1)", "Gorilla, ZSTD(1)"


def _ensure_codecs(c):
    """Tables created before the codecs: switch the columns (metadata only; new parts use the codecs)."""
    have = dict(c.query("SELECT name, compression_codec FROM system.columns WHERE database = currentDatabase() "
                        "AND table = 'samples' AND name IN ('t', 'v')").result_rows)
    for col, typ, codec in (("t", "DateTime64(9)", T_CODEC), ("v", "Float64", V_CODEC)):
        if "DoubleDelta" not in have.get(col, "") and "Gorilla" not in have.get(col, ""):
            c.command(f"ALTER TABLE samples MODIFY COLUMN {col} {typ} CODEC({codec})")


def put_raw(key: str, fileobj, size: int, sha256: str):
    minio().put_object(RAW_BUCKET, key, fileobj, size, metadata={"sha256": sha256}, part_size=64 * 1024 * 1024)


def get_raw(key: str, path: str):
    minio().fget_object(RAW_BUCKET, key, path)


def delete_run_samples(run_id: uuid.UUID):
    ch().command("DELETE FROM samples WHERE run_id = {r:UUID}", parameters={"r": run_id})


def insert_samples(run_id: uuid.UUID, channel_id: uuid.UUID, t_ns: np.ndarray, v: np.ndarray):
    # Only (t, v) cross the wire as one packed numpy buffer; ClickHouse fills the constant ids server-side.
    # ~2.8M rows/s vs ~1.2M with per-row UUID serialization. ids are uuid.UUID objects → safe to inline.
    sql = (f"INSERT INTO samples SELECT toUUID('{uuid.UUID(str(run_id))}'), toUUID('{uuid.UUID(str(channel_id))}'), "
           "fromUnixTimestamp64Nano(t), v FROM input('t Int64, v Float64') FORMAT RowBinary")
    step = 5_000_000  # bounded memory per request (80 MB)
    for i in range(0, len(t_ns), step):
        rec = np.empty(min(step, len(t_ns) - i), dtype=[("t", "<i8"), ("v", "<f8")])
        rec["t"], rec["v"] = t_ns[i:i + step], v[i:i + step]
        ch().command(sql, data=rec.tobytes())


def _ch_uuid(u: uuid.UUID) -> bytes:
    """ClickHouse RowBinary UUID = two little-endian UInt64 (high half first)."""
    b = u.bytes
    return b[7::-1] + b[15:7:-1]


FLUSH_BATCH_SAMPLES = 500_000


def _flush_many(run_id: uuid.UUID, items: list[tuple[uuid.UUID, np.ndarray, np.ndarray]], n: int):
    rec = np.empty(n, dtype=[("c", "V16"), ("t", "<i8"), ("v", "<f8")])
    i = 0
    for cid, t, v in items:
        rec["c"][i:i + len(t)] = np.frombuffer(_ch_uuid(cid), dtype="V16")[0]
        rec["t"][i:i + len(t)], rec["v"][i:i + len(t)] = t, v
        i += len(t)
    ch().command(f"INSERT INTO samples SELECT toUUID('{uuid.UUID(str(run_id))}'), c, fromUnixTimestamp64Nano(t), v "
                 "FROM input('c UUID, t Int64, v Float64') FORMAT RowBinary", data=rec.tobytes())


def insert_many(run_id: uuid.UUID, items: list[tuple[uuid.UUID, np.ndarray, np.ndarray]]):
    """Many channels in bounded RowBinary batches (real PX4 logs have 2,000+ channels; 1 GB logs stream)."""
    chunk: list[tuple[uuid.UUID, np.ndarray, np.ndarray]] = []
    chunk_n = 0
    for cid, t, v in items:
        pos = 0
        while pos < len(t):
            take = min(len(t) - pos, FLUSH_BATCH_SAMPLES - chunk_n)
            chunk.append((cid, t[pos:pos + take], v[pos:pos + take]))
            chunk_n += take
            pos += take
            if chunk_n >= FLUSH_BATCH_SAMPLES:
                _flush_many(run_id, chunk, chunk_n)
                chunk, chunk_n = [], 0
    if chunk_n:
        _flush_many(run_id, chunk, chunk_n)


def fetch_channel(run_id: uuid.UUID, channel_id: uuid.UUID) -> tuple[np.ndarray, np.ndarray]:
    """Every sample of one channel, as numpy (packed RowBinary → zero-copy frombuffer)."""
    raw = ch().raw_query(
        "SELECT toUnixTimestamp64Nano(t), v FROM samples WHERE run_id = {r:UUID} AND channel_id = {c:UUID} "
        "ORDER BY t FORMAT RowBinary", parameters={"r": run_id, "c": channel_id})
    rec = np.frombuffer(raw, dtype=[("t", "<i8"), ("v", "<f8")])
    return rec["t"].copy(), rec["v"].copy()


def delete_channel_samples(run_id: uuid.UUID, channel_ids: list[uuid.UUID]):
    if channel_ids:
        ch().command("DELETE FROM samples WHERE run_id = {r:UUID} AND channel_id IN {c:Array(UUID)}",
                     parameters={"r": run_id, "c": channel_ids})


def downsample(run_id: uuid.UUID, channel_ids: list[uuid.UUID], t0_ns: int, t1_ns: int, max_points: int) -> dict:
    """Min/max per time bucket → at most ~max_points buckets per channel, any zoom level."""
    bucket = max(1, (t1_ns - t0_ns) // max_points)
    rows = ch().query(
        """SELECT channel_id, intDiv(toUnixTimestamp64Nano(t) - {t0:Int64}, {b:Int64}) AS k,
                  min(toUnixTimestamp64Nano(t)), min(v), max(v)
           FROM samples
           WHERE run_id = {r:UUID} AND channel_id IN {c:Array(UUID)}
             AND t >= fromUnixTimestamp64Nano({t0:Int64}) AND t <= fromUnixTimestamp64Nano({t1:Int64})
           GROUP BY channel_id, k ORDER BY channel_id, k""",
        parameters={"r": run_id, "c": channel_ids, "t0": t0_ns, "t1": t1_ns, "b": bucket}).result_rows
    out: dict[str, dict] = {str(c): {"t_ns": [], "min": [], "max": []} for c in channel_ids}
    for cid, _, t, lo, hi in rows:
        d = out[str(cid)]
        d["t_ns"].append(t)
        d["min"].append(lo)
        d["max"].append(hi)
    return out


def window_stats(run_id: uuid.UUID, t_end_ns: int, base_s: float, recent_s: float) -> dict:
    """Per channel: baseline [end-base-recent, end-recent) count + quartiles, recent [end-recent, end] count + median.
    One aggregation over every channel of the run (see watch.py; numpy reference: watch.window_stats_np)."""
    r0, b0 = t_end_ns - int(recent_s * 1e9), t_end_ns - int((base_s + recent_s) * 1e9)
    rows = ch().query(
        """SELECT channel_id,
                  countIf(t < fromUnixTimestamp64Nano({r0:Int64})),
                  quantilesExactIf(0.25, 0.5, 0.75)(v, t < fromUnixTimestamp64Nano({r0:Int64})),
                  countIf(t >= fromUnixTimestamp64Nano({r0:Int64})),
                  quantileExactIf(0.5)(v, t >= fromUnixTimestamp64Nano({r0:Int64}))
           FROM samples
           WHERE run_id = {r:UUID} AND t >= fromUnixTimestamp64Nano({b0:Int64})
             AND t <= fromUnixTimestamp64Nano({t1:Int64})
           GROUP BY channel_id""",
        parameters={"r": run_id, "r0": r0, "b0": b0, "t1": t_end_ns}).result_rows
    return {str(cid): (nb, *(q if nb else (float("nan"),) * 3), nr, r50 if nr else float("nan"))
            for cid, nb, q, nr, r50 in rows}


def values_at(run_id: uuid.UUID, channel_ids: list[uuid.UUID], t_ns: int, lookback_ns: int) -> dict:
    """Latest sample of each channel at or before t (within lookback): the value table / playback readout."""
    rows = ch().query(
        """SELECT channel_id, argMax(v, t), toUnixTimestamp64Nano(max(t))
           FROM samples
           WHERE run_id = {r:UUID} AND channel_id IN {c:Array(UUID)}
             AND t <= fromUnixTimestamp64Nano({t:Int64}) AND t >= fromUnixTimestamp64Nano({t0:Int64})
           GROUP BY channel_id""",
        parameters={"r": run_id, "c": channel_ids, "t": t_ns, "t0": t_ns - lookback_ns}).result_rows
    return {str(cid): (v, int(ts)) for cid, v, ts in rows}


STAGING_BUCKET = "staging"  # resumable-upload chunks (mutable, deleted after assembly); raw stays immutable


@cache
def _staging():
    m = minio()
    if not m.bucket_exists(STAGING_BUCKET):
        m.make_bucket(STAGING_BUCKET)
    encrypt_bucket(m, STAGING_BUCKET)
    return m


def put_chunk(key: str, data: bytes):
    import io

    _staging().put_object(STAGING_BUCKET, key, io.BytesIO(data), len(data))


def get_chunk(key: str) -> bytes:
    r = _staging().get_object(STAGING_BUCKET, key)
    try:
        return r.read()
    finally:
        r.close()
        r.release_conn()


def delete_chunks(prefix: str):
    m = _staging()
    for o in m.list_objects(STAGING_BUCKET, prefix=prefix, recursive=True):
        m.remove_object(STAGING_BUCKET, o.object_name)
