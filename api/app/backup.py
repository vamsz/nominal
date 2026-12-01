"""Backup helpers that run inside the API image (it already has the MinIO / ClickHouse / Postgres clients):

    python -c "from app.backup import cli; cli()" CMD DIR    (the release build is compiled: no python -m)

    objects-dump DIR      raw bucket → DIR/objects/<key> + DIR/objects.json
    objects-restore DIR   DIR → a (fresh) raw bucket, object lock on, sha256 metadata kept
    verify DIR            restored stack vs the backup manifest — the restore drill's proof

verify recomputes the SHA-256 of every restored raw file and compares it with the run's recorded hash (the integrity
promise: raw data is immutable and provable), checks every run's sample count in ClickHouse, the audit log row count,
and that the audit log still refuses UPDATE (append-only trigger restored with the schema)."""

import hashlib
import json
import pathlib
import sys

from sqlalchemy import select, text

from . import storage


def objects_dump(out: pathlib.Path) -> dict:
    m = storage.minio()
    root = out / "objects"
    items = []
    for o in m.list_objects(storage.RAW_BUCKET, recursive=True):
        dest = root / o.object_name
        dest.parent.mkdir(parents=True, exist_ok=True)
        m.fget_object(storage.RAW_BUCKET, o.object_name, str(dest))
        sha = hashlib.sha256(dest.read_bytes()).hexdigest()
        items.append({"key": o.object_name, "size": o.size, "sha256": sha})
    (out / "objects.json").write_text(json.dumps(items, indent=1), encoding="utf-8")
    return {"objects": len(items), "bytes": sum(i["size"] for i in items)}


def objects_restore(src: pathlib.Path) -> dict:
    items = json.loads((src / "objects.json").read_text(encoding="utf-8"))
    for i in items:
        p = src / "objects" / i["key"]
        with open(p, "rb") as f:
            storage.put_raw(i["key"], f, p.stat().st_size, i["sha256"])
    return {"objects": len(items)}


def verify(src: pathlib.Path) -> dict:
    from .db import SessionLocal
    from .models import Run

    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str):
        checks.append({"check": name, "passed": bool(ok), "detail": detail})

    m = storage.minio()
    with SessionLocal() as db:
        runs = list(db.scalars(select(Run)))
        check(
            "runs restored", len(runs) == manifest["postgres"]["runs"], f"{len(runs)} of {manifest['postgres']['runs']}"
        )
        bad, verified = [], 0
        for r in runs:
            if not r.object_key:
                continue  # live sessions have no raw file
            try:
                resp = m.get_object(storage.RAW_BUCKET, r.object_key)
                h = hashlib.sha256()
                for chunk in resp.stream(1 << 20):
                    h.update(chunk)
                resp.close()
                resp.release_conn()
                if h.hexdigest() == r.sha256:
                    verified += 1
                else:
                    bad.append(r.name)
            except Exception as e:  # noqa: BLE001
                bad.append(f"{r.name}: {e}")
        check(
            "raw files byte-identical (SHA-256 recomputed vs run record)",
            not bad,
            f"{verified} verified" + (f", mismatched: {bad[:5]}" if bad else ""),
        )
        ch_counts = {
            str(k): v for k, v in storage.ch().query("SELECT run_id, count() FROM samples GROUP BY run_id").result_rows
        }
        want = manifest["clickhouse"]["per_run"]
        diff = [k for k in set(want) | set(ch_counts) if want.get(k, 0) != ch_counts.get(k, 0)]
        check(
            "time series restored exactly (samples per run = backup snapshot)",
            not diff,
            f"{sum(ch_counts.values()):,} samples in {len(ch_counts)} runs" + (f", differ: {diff[:5]}" if diff else ""),
        )
        short = [r.name for r in runs if r.status == "ready" and ch_counts.get(str(r.id), 0) < r.sample_count]
        check(
            "no run lost samples vs its catalog (formula channels may add more)",
            not short,
            "every ready run has at least its catalogued samples" if not short else f"short: {short[:5]}",
        )
        n_audit = db.scalar(text("SELECT count(*) FROM audit_log"))
        check(
            "audit log restored",
            n_audit == manifest["postgres"]["audit_rows"],
            f"{n_audit} of {manifest['postgres']['audit_rows']} rows",
        )
        try:
            db.execute(text("UPDATE audit_log SET action = action WHERE id = (SELECT min(id) FROM audit_log)"))
            db.rollback()
            check("audit log still append-only", False, "UPDATE was accepted")
        except Exception:  # noqa: BLE001  the trigger refused it, as it must
            db.rollback()
            check("audit log still append-only", True, "UPDATE refused by trigger")
    return {"passed": all(c["passed"] for c in checks), "checks": checks}


def cli():
    cmd, d = sys.argv[1], pathlib.Path(sys.argv[2])
    fn = {"objects-dump": objects_dump, "objects-restore": objects_restore, "verify": verify}[cmd]
    print(json.dumps(fn(d), default=str))
