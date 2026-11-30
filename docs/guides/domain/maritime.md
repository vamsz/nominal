# Maritime

Test data for surface and underwater vessels: vessel records, sea trials, navigation, dives, acoustics, endurance
and sonar.

**For:** naval test engineers, USV / UUV / AUV teams, and sea trial authorities.

## Data REDline reads

| Format | Source |
|---|---|
| NMEA 0183 (`.nmea`, `.txt`, live UDP) | GNSS, depth sounders, wind, heading, AIS |
| NMEA 2000 (Actisense `.n2k`, canboat JSON) | Bridge instrument networks |
| Sea-Bird `.cnv` | CTD profiles: conductivity, temperature, depth, salinity |
| Triton `.xtf` | Side-scan and multibeam sonar |
| MAVLink / ULog | ArduSub and PX4 marine vehicles |

All maritime parsers use only the Python standard library and numpy: no external decoders to install on an
air-gapped site.

## Vessel records

**Sea & Maritime → Add vessel** creates a vessel profile on an asset: IMO, MMSI, call sign, hull class, maximum
operating depth, baseline hours and service interval. The **Living Record Log** keeps entries (maintenance,
incidents, modifications) against the vessel; open items are resolved with a note. Service is due when operating
hours since the last service pass the interval.

## Run analysis

A vessel run gets a **Maritime** tab with:

| Analysis | Shows |
|---|---|
| Navigation drift | Position error between navigation sources over the run |
| Dive profile | Depth over time, dives detected, maximum depth versus the vessel's rating |
| Acoustic | Power spectral density of hydrophone or vibration channels |
| Endurance | Battery or fuel use, and projected endurance |
| Comms quality | Link quality and dropouts |
| Sonar | Waterfall from XTF sonar records |
| Weather | Attach weather observations and overlay them on the run |
| Planned route | Attach the planned route; cross-track error (XTE) along the run |

## Sea trial certification

**Sea Trial Validation & Certification** validates a trial run against its acceptance criteria and records the
result on the vessel. Criteria are evaluated on the recorded data, and the result links to the raw files by checksum,
like every closure in REDline.

## Live

Point ship instruments, OpenCPN, Signal K or an AIS receiver at UDP 10110–10119. See
[Connect a source](../live/connect-sources.md).
