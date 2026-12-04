"""ESA-AD pandas pickles -> plain .npz (t_ns int64, v float64), with a restricted unpickler: only the pandas/numpy
classes a DataFrame needs may be loaded, so a tampered pickle cannot run code. Usage: esa_convert.py <zip> <outdir>"""
import io
import pathlib
import pickle
import sys
import zipfile

import numpy as np

ALLOWED_MODULES = ("pandas.", "numpy.")
ALLOWED_NAMES = {"builtins.slice", "builtins.object", "datetime.datetime", "datetime.timedelta"}


class Safe(pickle.Unpickler):
    def find_class(self, module, name):
        full = f"{module}.{name}"
        if full in ALLOWED_NAMES or ((module in ("numpy", "pandas") or module.startswith(ALLOWED_MODULES)) and not name.startswith("_load")
                                     and "eval" not in name and "exec" not in name and "system" not in name):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"blocked {full}")


src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
z = zipfile.ZipFile(src)
for n in z.namelist():
    if n.endswith(".csv"):
        (out / pathlib.Path(n).name).write_bytes(z.read(n))
for n in sorted(x for x in z.namelist() if "/channels/" in x and x.endswith(".zip")):
    name = pathlib.Path(n).stem
    dest = out / f"{name}.npz"
    if dest.exists():
        continue
    inner = zipfile.ZipFile(io.BytesIO(z.read(n)))
    df = Safe(io.BytesIO(inner.read(inner.namelist()[0]))).load()
    t = df.index.values.astype("datetime64[ns]").astype(np.int64)
    v = df.iloc[:, 0].to_numpy(dtype=np.float64)
    np.savez(dest, t=t, v=v)
    print(name, len(t), str(df.index[0]), str(df.index[-1]), flush=True)
