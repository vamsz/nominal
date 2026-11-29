# Real data only

Everything REDline is tested and demoed with is a genuine recording from public sources. Nothing is synthetic.
Fetch / verify: `python testdata/fetch_real.py` (SHA-256 pinned in `SHA256SUMS`).

| File | What it is | Source / license |
|---|---|---|
| `sample.ulg` | AUAV-X2.1 PX4 log, 3 min bench handling, 288 signals, logged errors | PX4/pyulog test data, BSD-3 |
| `sample_appended_multiple.ulg` | Pixhawk 4 Pro PX4 log with appended data sections | PX4/pyulog test data, BSD-3 |
| `px4_v6x_hexa_flight.ulg` | 93 s hexarotor flight to 20 m, Pixhawk 6X, PX4 v1.17, 2,944 signals | public log on review.px4.io |
| `ardusub_bench.tlog` | ArduSub (BlueROV-class UUV) MAVLink telemetry on the bench, 220 signals | mavlink/rust-mavlink test data, MIT/Apache-2.0 |
| `kenworth_t660_drive.log` | J1939 bus, 2015 Kenworth T660 (PACCAR MX-13), 411 s yard drive with hard ABS stops | Colorado State University heavy-vehicle CAN data |
| `j1939_demo.dbc` | SAE J1939 DBC: EEC1 engine speed, CCVS1 wheel speed (matched by PGN) | CSS-Electronics/api-examples, MIT |
| `px4_review_search.json` | real PX4 Flight Review search response ("hexarotor") | review.px4.io |
| `sample_imu.csv` | `sensor_combined` of `sample.ulg` as CSV (ulog2csv layout) | derived from `sample.ulg` |
| `kenworth_t660_60s.blf` | first 60 s of the Kenworth capture in Vector BLF | derived from `kenworth_t660_drive.log` |

Derived files are format conversions of the real recordings; no values are invented.
Have recordings from your own vehicles, rigs or ranges? Add them here and to `SHA256SUMS`.
