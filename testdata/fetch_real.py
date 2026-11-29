"""Download real-world flight logs (public, from the official PX4 pyulog repository, BSD-3) into testdata/real/.

    python testdata/fetch_real.py

Each file is pinned by SHA-256 so tests and demos always use the exact same real data.
These are genuine PX4 flight logs (hundreds of topics, multi-instance sensors, params, appended data).
"""

import hashlib
import pathlib
import sys
import urllib.request

OUT = pathlib.Path(__file__).parent / "real"
BASE = "https://raw.githubusercontent.com/PX4/pyulog/main/test/"
FILES = {  # name: sha256 (filled on first verified download; mismatch = refuse)
    "sample.ulg": None,
    "sample_appended_multiple.ulg": None,
    "sample_logging_tagged_and_default_params.ulg": None,
}
PINS = OUT / "SHA256SUMS"


def main():
    OUT.mkdir(exist_ok=True)
    pins = dict(line.split()[::-1] for line in PINS.read_text().splitlines() if line.strip()) if PINS.exists() else {}
    for name in FILES:
        dest = OUT / name
        if not dest.exists():
            print("downloading", name, flush=True)
            urllib.request.urlretrieve(BASE + name, dest)
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()
        if name in pins and pins[name] != digest:
            sys.exit(f"{name}: SHA-256 mismatch ({digest} != pinned {pins[name]}); delete it and re-run")
        pins[name] = digest
        print(f"  {digest[:16]}…  {dest.stat().st_size / 1e6:6.2f} MB  {name}")
    PINS.write_text("".join(f"{h}  {n}\n" for n, h in sorted(pins.items())))


if __name__ == "__main__":
    main()
