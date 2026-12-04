"""PX4 Flight Review connector + File-from-URL connector against the real services. Pass = search returns real logs,
importing the pinned Pixhawk 6X flight by its log id gives a run byte-identical (SHA-256) to testdata's copy, and a
plain URL import (pyulog's sample.ulg on GitHub) does the same.
Usage: python deploy/integrations/px4_review_import.py"""
import hashlib, pathlib, sys, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from kc import call, login  # noqa: E402

REAL = pathlib.Path(__file__).resolve().parents[2] / "testdata/real"
tok = login("lead", "demo-lead")
s, hits = call(tok, "GET", "/connectors/px4/search?q=Pixhawk&limit=5")
assert s == 200 and hits and all(len(h["log_id"]) == 36 for h in hits), (s, hits)
print("search:", [(h["date"], h["vehicle"], h["hardware"]) for h in hits[:3]])
pid = call(tok, "POST", "/programs", {"name": f"INT-px4review-{int(time.time())}"})[1]["id"]


def imported(source: str, ref: str, local: pathlib.Path):
    s, imp = call(tok, "POST", f"/programs/{pid}/imports", {"source": source, "ref": ref})
    assert s == 202, imp
    for _ in range(300):
        imp = next(i for i in call(tok, "GET", f"/programs/{pid}/imports")[1] if i["id"] == imp["id"])
        if imp["status"] in ("done", "failed"):
            break
        time.sleep(2)
    assert imp["status"] == "done", imp.get("error")
    for _ in range(300):
        run = call(tok, "GET", f"/runs/{imp['run_id']}")[1]
        if run["status"] in ("ready", "failed"):
            break
        time.sleep(2)
    same = run["sha256"] == hashlib.sha256(local.read_bytes()).hexdigest()
    print(f"{source}: {imp['bytes']:,} B -> run {run['status']}, {len(run['channels'])} ch, sha256 identical: {same}")
    assert run["status"] == "ready" and same


imported("px4_review", "68e04c81-0be3-45aa-b0d9-c6a2fa3b5374", REAL / "px4_v6x_hexa_flight.ulg")
imported("url", "https://raw.githubusercontent.com/PX4/pyulog/main/test/sample.ulg", REAL / "sample.ulg")
print("connectors: all checks passed")
