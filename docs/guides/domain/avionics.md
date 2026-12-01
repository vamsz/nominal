# Avionics buses

Decode IRIG 106 Chapter 10 recordings: MIL-STD-1553 and ARINC 429 traffic becomes engineering-unit channels, using
your interface control document (ICD).

**For:** avionics and flight test instrumentation engineers.

## What REDline reads

A Chapter 10 file (`.ch10`, `.c10`) from a flight recorder:

- **TMATS** setup records: shown on the run's Details tab.
- **Time packets** (format 1): tie the recorder's 10 MHz relative time counter to IRIG time, so every bus message gets
  an absolute UTC timestamp.
- **MIL-STD-1553** (format 1): every message, with its own intra-packet time stamp.
- **ARINC 429** (format 0): every word, timed from the packet time and gap times.

## Without an ICD: nothing is lost

Every bus word arrives as a raw channel even before you import an ICD:

| Bus | Raw channel name |
|---|---|
| 1553 | `1553.RT05T.SA02.w03`: remote terminal 5, transmit, subaddress 2, data word 3 |
| 429 | `429.L203.sdi0.raw`: label 203 (octal), SDI 0 |

A built-in table of common ARINC 429 Part 1 labels (air data and inertial) is decoded automatically.

## Import an ICD

**Programs → (program) → Avionics ICDs → Download CSV template**, fill it in, then **Import**. One row per
parameter:

| Column | 1553 | 429 |
|---|---|---|
| `type` | `1553` | `429` |
| `name`, `unit` | Channel name and unit | Channel name and unit |
| `rt`, `tr`, `sa` | Remote terminal, T or R, subaddress | |
| `word` | Data word, 1-based | |
| `label`, `sdi` | | Label in octal; SDI, blank for any |
| `lsb`, `msb` | Bit range, 0–15 | ARINC bit numbers 11–29 |
| `encoding` | `unsigned` or `signed` | `bnr` (two's complement, sign at bit 29) or `unsigned` |
| `range` | | Full scale for BNR (±range) |
| `scale`, `offset` | value = raw × scale + offset | same |

ARINC 429 values are kept only while the SSM reports normal operation, so failure-warning and no-computed-data words
never pollute a plot.

After importing an ICD, re-parse the program's Chapter 10 runs: open each run, **Details → Re-parse** (or
`POST /api/runs/{run_id}/reparse`). The raw file is read again; decoded channels appear next to the raw ones.

## Tips

- Start from the raw channels to confirm the bus traffic you expect is present, then write the ICD rows for the
  parameters you need.
- Keep one ICD per aircraft configuration; ICDs are per program.
- Put limits on decoded channels exactly as on any other channel.
