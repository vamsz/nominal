# Real flight logs

Genuine PX4 flight logs from the official PX4 `pyulog` repository (BSD-3-Clause, © PX4 Development Team):
https://github.com/PX4/pyulog/tree/main/test

| File | Vehicle / hardware | What's in it |
|---|---|---|
| `sample.ulg` | AUAV-X2.1 flight controller | ~3 min real flight, 285 signals, logged errors ("no barometer found") |
| `sample_appended_multiple.ulg` | PX4 | log with appended data sections (tests robust parsing) |
| `sample_logging_tagged_and_default_params.ulg` | PX4 SITL | 2,000+ signals, GPS UTC time, tagged log messages |

Integrity: `SHA256SUMS` (verified by `python testdata/fetch_real.py`).

Need CAN / MAVLink / static-fire data from your own vehicles: drop the files here (or upload in the app) and
add them to `SHA256SUMS`.
