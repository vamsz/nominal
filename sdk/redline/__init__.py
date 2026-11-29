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

    def upload(self, program_id: str, path, *, dbc=None, name: str = "", wait: bool = True, timeout_s: int = 900):
        """Upload a log (CSV, .ulg, .tlog, CAN .log/.blf + dbc). Same bytes twice → same run (idempotent)."""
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
                       requirement_id: str | None = None):
        """limits: [{"channel": "MotorStatus.ChamberPressure", "kind": "max", "hi": 50}, ...]"""
        return self.post(f"/test-plans/{plan_id}/test-points", {
            "code": code, "title": title, "limits": limits, "conditions": conditions,
            "requirement_id": requirement_id})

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
