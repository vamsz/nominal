"""REDline Python SDK: everything the UI does, from a script. Standard library only (air-gap friendly).

    import redline
    rl = redline.Client.login()                       # device flow: approve in your browser once
    p = rl.create_program("UAS-7 Flight Test")
    run = rl.upload(p["id"], "sortie-07.ulg")         # waits until parsed + checked
    d = rl.data(run["id"], ["vehicle_local_position.z"])
    print(rl.ask("How high did sortie 7 fly?", run_id=run["id"]))
"""

import json
import pathlib
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["Client", "RedlineError"]
__version__ = "0.2.0"


class RedlineError(Exception):
    def __init__(self, status: int, detail):
        super().__init__(f"HTTP {status}: {detail}")
        self.status, self.detail = status, detail


class Client:
    def __init__(self, url: str = "http://localhost:3000/api", token: str = "", *, refresh_token: str = "",
                 issuer: str = "http://localhost:8080/realms/redline", client_id: str = "redline-sdk"):
        self.url, self.token, self._refresh_token = url.rstrip("/"), token, refresh_token
        self._issuer, self._client_id = issuer.rstrip("/"), client_id

    # ---------- auth ----------

    @classmethod
    def login(cls, url: str = "http://localhost:3000/api", issuer: str = "http://localhost:8080/realms/redline",
              client_id: str = "redline-sdk", timeout_s: int = 300) -> "Client":
        """OAuth 2.0 device authorization grant (RFC 8628): prints a URL, you approve in the browser."""
        oidc = f"{issuer.rstrip('/')}/protocol/openid-connect"
        dev = _post_form(f"{oidc}/auth/device", {"client_id": client_id, "scope": "openid"})
        print(f"To sign in, open {dev.get('verification_uri_complete') or dev['verification_uri']}"
              f"  (code: {dev['user_code']})", flush=True)
        interval, deadline = dev.get("interval", 5), time.time() + timeout_s
        while time.time() < deadline:
            time.sleep(interval)
            try:
                tok = _post_form(f"{oidc}/token", {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                                   "device_code": dev["device_code"], "client_id": client_id})
                return cls(url, tok["access_token"], refresh_token=tok.get("refresh_token", ""), issuer=issuer,
                           client_id=client_id)
            except RedlineError as e:
                err = e.detail.get("error") if isinstance(e.detail, dict) else ""
                if err == "slow_down":
                    interval += 5
                elif err != "authorization_pending":
                    raise
        raise TimeoutError("device login not approved in time")

    def _refresh(self) -> bool:
        if not self._refresh_token:
            return False
        tok = _post_form(f"{self._issuer}/protocol/openid-connect/token", {
            "grant_type": "refresh_token", "refresh_token": self._refresh_token, "client_id": self._client_id})
        self.token, self._refresh_token = tok["access_token"], tok.get("refresh_token", self._refresh_token)
        return True

    # ---------- transport ----------

    def _call(self, method: str, path: str, body=None, *, raw: bytes | None = None, ctype: str = "application/json",
              retry: bool = True):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"authorization": f"Bearer {self.token}", "content-type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                payload = r.read()
                if "json" in r.headers.get("content-type", ""):
                    return json.loads(payload) if payload else None
                return payload.decode()
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry and self._refresh():
                return self._call(method, path, body, raw=raw, ctype=ctype, retry=False)
            text = e.read().decode(errors="replace")
            try:
                detail = json.loads(text).get("detail", text)
            except ValueError:
                detail = text
            raise RedlineError(e.code, detail) from None

    def get(self, path):
        return self._call("GET", path)

    def post(self, path, body=None):
        return self._call("POST", path, body)

    # ---------- programs, runs, data ----------

    def me(self):
        return self.get("/me")

    def programs(self):
        return self.get("/programs")

    def create_program(self, name: str, description: str = ""):
        return self.post("/programs", {"name": name, "description": description})

    def runs(self, program_id: str):
        return self.get(f"/programs/{program_id}/runs")

    def run(self, run_id: str):
        return self.get(f"/runs/{run_id}")

    def upload(self, program_id: str, path, *, dbc=None, name: str = "", test_points: list[str] = (),
               wait: bool = True, timeout_s: int = 900):
        """Upload a log (CSV, .ulg, .tlog, CAN .log/.blf + dbc). Same bytes twice → same run (idempotent).
        test_points: ids of the test points this run executes; their limits judge it."""
        parts = [("file", pathlib.Path(path))] + ([("dbc", pathlib.Path(dbc))] if dbc else [])
        b = secrets.token_hex(16)
        body = b"".join(
            f'--{b}\r\nContent-Disposition: form-data; name="{field}"; filename="{p.name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode() + p.read_bytes() + b"\r\n" for field, p in parts)
        if name:
            body += f'--{b}\r\nContent-Disposition: form-data; name="name"\r\n\r\n{name}\r\n'.encode()
        body += f"--{b}--\r\n".encode()
        run = self._call("POST", f"/programs/{program_id}/runs", raw=body, ctype=f"multipart/form-data; boundary={b}")
        return self.wait(run["id"], timeout_s) if wait else run

    def wait(self, run_id: str, timeout_s: int = 900):
        deadline = time.time() + timeout_s
        while (r := self.run(run_id))["status"] in ("queued", "parsing"):
            if time.time() > deadline:
                raise TimeoutError(f"run {run_id} still {r['status']}")
            time.sleep(0.5)
        if r["status"] == "failed":
            raise RedlineError(422, r["error"])
        return r

    def channels(self, run_id: str):
        return self.run(run_id)["channels"]

    def data(self, run_id: str, channels: list[str], t0: float | None = None, t1: float | None = None,
             max_points: int = 2000) -> dict:
        """Min/max-downsampled series by channel *name* → {name: {"t": [...], "min": [...], "max": [...]}}."""
        ids = {c["name"]: c["id"] for c in self.channels(run_id)}
        missing = [n for n in channels if n not in ids]
        if missing:
            raise KeyError(f"channels not in run: {missing}")
        q = {"channels": ",".join(ids[n] for n in channels), "max_points": max_points}
        if t0 is not None:
            q["t0"] = t0
        if t1 is not None:
            q["t1"] = t1
        res = self.get(f"/runs/{run_id}/data?{urllib.parse.urlencode(q)}")
        return {n: res["channels"][ids[n]] for n in channels}

    def tag(self, run_id: str, tags: list[str] | None = None, *, notes: str | None = None, asset_id: str | None = None):
        body = {k: v for k, v in {"tags": tags, "notes": notes, "asset_id": asset_id}.items() if v is not None}
        return self._call("PATCH", f"/runs/{run_id}", body)

    def search(self, query: str):
        return self.get(f"/search?q={urllib.parse.quote(query)}")

    # ---------- assets + fleet ----------

    def assets(self):
        return self.get("/assets")

    def create_asset(self, name: str, kind: str = "vehicle", serial: str = ""):
        return self.post("/assets", {"name": name, "kind": kind, "serial": serial})

    def fleet_trend(self, channel: str, asset_id: str | None = None):
        q = {"channel": channel, **({"asset_id": asset_id} if asset_id else {})}
        return self.get(f"/fleet/trend?{urllib.parse.urlencode(q)}")

    # ---------- range test ----------

    def create_requirement(self, program_id: str, code: str, title: str, text: str = ""):
        return self.post(f"/programs/{program_id}/requirements", {"code": code, "title": title, "text": text})

    def test_plans(self, program_id: str):
        return self.get(f"/programs/{program_id}/test-plans")

    def create_test_plan(self, program_id: str, name: str, description: str = ""):
        return self.post(f"/programs/{program_id}/test-plans", {"name": name, "description": description})

    def test_plan(self, plan_id: str):
        return self.get(f"/test-plans/{plan_id}")

    def add_test_point(self, plan_id: str, code: str, title: str, limits: list[dict], *, conditions: str = "",
                       requirement_id: str | None = None, scope: str = "linked", window: dict | None = None):
        """limits: [{"channel": "MotorStatus.ChamberPressure", "kind": "max", "hi": 50}, ...]
        scope: "linked" judges only runs linked to this test point; "program" judges every run (safety redlines).
        window: evaluate only where a condition holds, e.g. {"channel": "vehicle_status.nav_state", "op": "==",
        "value": 3}."""
        return self.post(f"/test-plans/{plan_id}/test-points", {
            "code": code, "title": title, "limits": limits, "conditions": conditions,
            "requirement_id": requirement_id, "scope": scope, "window": window})

    def link_run(self, point_id: str, run_id: str):
        """This run executes this test point: its limits now judge the run."""
        return self._call("PUT", f"/test-points/{point_id}/runs/{run_id}")

    def checks(self, run_id: str):
        return self.get(f"/runs/{run_id}/checks")

    def close_test_point(self, point_id: str, run_id: str, note: str = ""):
        return self.post(f"/test-points/{point_id}/close", {"run_id": run_id, "note": note})

    def create_finding(self, program_id: str, title: str, **fields):
        return self.post(f"/programs/{program_id}/findings", {"title": title, **fields})

    def report(self, plan_id: str, path=None) -> str:
        html = self.get(f"/test-plans/{plan_id}/report")
        if path:
            pathlib.Path(path).write_text(html, encoding="utf-8")
        return html

    # ---------- formulas + workbooks ----------

    def create_formula(self, program_id: str, name: str, expression: str, unit: str = ""):
        return self.post(f"/programs/{program_id}/formulas", {"name": name, "expression": expression, "unit": unit})

    def formulas(self, program_id: str):
        return self.get(f"/programs/{program_id}/formulas")

    def create_workbook(self, program_id: str, name: str, channels: list[str]):
        return self.post(f"/programs/{program_id}/workbooks", {"name": name, "channels": channels})

    # ---------- AI analyst ----------

    def ask(self, question: str, *, run_id: str | None = None, program_id: str | None = None) -> str:
        body = {"messages": [{"role": "user", "content": question}], "run_id": run_id, "program_id": program_id}
        return self.post("/analyst/chat", body)["reply"]


    # ---- live feeds (Live Ops) ----
    def start_live(self, program_id: str, kind: str = "push", name: str = "", **opts):
        """kind: push | mavlink_udp (port=) | sbs_tcp (host=, port=30003) | opensky (bbox=[lat0, lon0, lat1, lon1]) | replay (source_run_id=, speed=)."""
        return self.post(f"/programs/{program_id}/live", {"kind": kind, "name": name, **opts})

    def stop_live(self, run_id: str):
        return self.post(f"/live/{run_id}/stop")

    def live_stream(self, run_id: str, *, flush_s: float = 0.5, fallback: str | None = None) -> "LiveStream":
        return LiveStream(self, run_id, flush_s, fallback)


class LiveStream:
    """Batching writer for a push feed: enqueue(channel, t_ns, value); flushed every flush_s in the background.
    If the link drops, batches go to the `fallback` JSONL file; LiveStream.resend(client, run_id, path) uploads them.

        with client.live_stream(feed_id, fallback="unsent.jsonl") as s:
            s.enqueue("engine.rpm", time.time_ns(), 7200.0)
    """

    def __init__(self, client: Client, run_id: str, flush_s: float = 0.5, fallback: str | None = None):
        self.client, self.run_id, self.flush_s, self.fallback = client, run_id, flush_s, fallback
        self._buf: dict[int, dict[str, float]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        self.flush()

    def enqueue(self, channel: str, t_ns: int, value: float):
        with self._lock:
            self._buf.setdefault(int(t_ns), {})[channel] = float(value)

    def flush(self):
        with self._lock:
            points, self._buf = [{"t_ns": t, "values": v} for t, v in self._buf.items()], {}
        if not points:
            return
        try:
            self.client.post(f"/live/{self.run_id}/write", points)
        except (RedlineError, OSError):
            if not self.fallback:
                raise
            with open(self.fallback, "a", encoding="utf-8") as f:
                f.write(json.dumps(points) + "\n")

    def _loop(self):
        while not self._stop.wait(self.flush_s):
            self.flush()

    @staticmethod
    def resend(client: Client, run_id: str, path: str):
        for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                client.post(f"/live/{run_id}/write", json.loads(line))


def _post_form(url: str, fields: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(),
                                 headers={"content-type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        try:
            raise RedlineError(e.code, json.loads(body)) from None
        except ValueError:
            raise RedlineError(e.code, body) from None
