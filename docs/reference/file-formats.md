# File formats

What REDline reads, how it recognizes each format, and what it extracts. Formats are detected from the file's first
bytes where possible, so a misnamed file still imports correctly.

| Format | Extensions | Detected by | Extracted |
|---|---|---|---|
| PX4 ULog | `.ulg` | magic `ULog` header | every logged topic and field, units, parameters and changes, logged messages, hardware and firmware info, GPS-derived UTC time |
| MAVLink telemetry log | `.tlog` | 8-byte µs timestamp followed by a MAVLink v1/v2 frame | every message and field, decoded with pymavlink |
| CSV | `.csv` | text with a delimiter | one channel per column; units from headers like `alt [m]` or `alt (m)`; anything non-standard through the [Mapping Wizard](../guides/data/import-data.md#lab-csvs-the-mapping-wizard) |
| CAN candump | `.log` | candump text format | signals decoded with the DBC dropped alongside |
| CAN Vector BLF | `.blf` | extension | signals decoded with the DBC |
| NMEA 0183 / AIS | `.nmea`, `.txt` (also `.log`) | `$` or `!` sentences with checksums | position, speed, heading, depth, wind; AIS targets; UTC time |
| NMEA 2000 | `.n2k` (Actisense), canboat JSON | content | decoded PGNs |
| GoPro MP4 | `.mp4` | `ftyp` box | the video, plus GPMF telemetry (GPS, accelerometer, gyro) on the camera's clock |
| STANAG 4609 | `.ts`, `.mpg`, `.m2ts` | MPEG-2 TS sync bytes | MISB ST 0601 KLV as channels; the video remuxed for the browser |
| IRIG 106 Chapter 10 | `.ch10`, `.c10` | packet sync `0xEB25` | TMATS, IRIG time, MIL-STD-1553 messages, ARINC 429 words; decoded with the program's ICDs |
| RASP motor file | `.eng` | extension | thrust curve and motor data for static fire analysis |
| Sea-Bird CTD | `.cnv` | header content | conductivity, temperature, depth, salinity and other sensors |
| Triton sonar | `.xtf` | magic bytes | sonar pings for the waterfall view, navigation |
| ROS 2 bag | `.mcap`, `.db3` (one file) | MCAP magic; `.db3` by extension | every numeric field of every topic as `<topic>.<field.path>` (custom message types too, read from the bag's own schemas); sensor time from `header.stamp`; quaternions also as roll/pitch/yaw in degrees; SI units per REP 103; `/rosout` and `std_msgs/String` topics as events; GPS topics on the map. Images, point clouds and maps are kept in the raw file but not plotted |

## Rules that apply to every format

- The raw file is stored unchanged with its SHA-256 before parsing begins.
- Non-finite values (NaN, infinity) are dropped at import.
- Timestamps are stored at nanosecond resolution. Where the file allows it, the run is aligned to UTC.
- An unsupported file is rejected with the list of supported types; nothing is stored.

## Real sample files

`testdata/real/` contains genuine logs for every major format, each pinned by SHA-256. Verify them with
`python testdata/fetch_real.py`.
