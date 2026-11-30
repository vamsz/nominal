# Import data

Bring test files into a program. REDline detects the format, keeps the raw file unchanged, parses every channel and
runs the program's checks automatically.

**For:** Test Engineers and Program Leads (both can write to a program).

## Upload from the browser

1. Open **Import** in the left rail.
2. Pick the program in **Import into program**.
3. Drop files, or a whole folder, onto the drop zone. Folders are walked recursively.

Each file moves through the pipeline shown on the page:
**checksum → format → asset → time → channels → checks → notify**.

The table under **This session** shows progress per file. **Recent imports · all programs** shows the last imports
across every program you can read, with the detected asset and the check result.

## What happens to a file

| Step | What REDline does |
|---|---|
| Checksum | Computes SHA-256. If the same bytes already exist in this program, the existing run is returned and the file is marked *already imported*. Nothing is stored twice. |
| Format | Detects the format from the extension and the first bytes of the file. See [File formats](../../reference/file-formats.md). |
| Raw storage | Stores the original file in object-locked storage. It is never modified or deleted by REDline. |
| Parse | Streams the file into channels: name, unit, timestamps, values. |
| Asset | If the file carries a board-unique hardware ID (PX4: `sys_uuid`, the flight controller's MCU UUID) that matches an asset's serial number, the run is linked to that asset and marked *auto*. |
| Time | Converts to UTC where the file allows it (GPS time in ULog, UTC in NMEA, datetime CSVs). |
| Checks | Computes the program's derived channels, then evaluates its limits on every sample. |
| Notify | Sends `run.ready` or `checks.failed` to the program's webhooks. |

## CAN logs need a DBC

CAN logs (`candump .log`, Vector `.blf`) carry raw frames. Drop the `.dbc` file together with the log and REDline
decodes the signals with it. A CAN log dropped without a DBC is held with the message
*CAN log needs a .dbc: drop it together with the log*.

## Lab CSVs: the Mapping Wizard

REDline reads a plain CSV directly when it has a header row, comma delimiter, time in the first column, and time in
seconds or as ISO datetimes with a time zone. Anything else waits with a **Map columns** button.

The Mapping Wizard asks once:

- **Delimiter and header**: comma, semicolon, tab; header row or not.
- **Orientation**: channels in columns (usual) or in rows.
- **Time column and format**: seconds, milliseconds, microseconds, nanoseconds, or datetime. For datetimes without a
  zone, the logger's UTC offset.
- **Channels**: name and unit for each column; skip the ones you do not need.

Save the mapping as a template. Later files with the same column layout map themselves, in this program and for the
whole lab.

## Upload from scripts and rigs

Everything on this page is available through the API. With a program API key (Program → **Connections** →
**Create key**):

```sh
curl -H "Authorization: Bearer $REDLINE_KEY" \
     -F file=@sortie_042.ulg \
     https://redline.example/api/programs/$PROGRAM_ID/runs
```

The response is the run. Status `201` means a new run; `200` with `"duplicate": true` means those bytes were already
imported. The Python SDK wraps this: see [API](../../reference/api.md).

## Re-parse

When a parser improves, or after you import an ICD for a Chapter 10 recording, re-parse the run with
`POST /api/runs/{run_id}/reparse` (Test Engineer or above). REDline reads the stored raw file again and replaces the
parsed channels. The raw file and its checksum do not change. A re-parse button in the run view is planned.

## Limits

- Browser uploads are sent in one request. On unreliable links use the [Edge agent](../live/edge-agent.md), which
  uploads in checksummed, resumable chunks.
- Duplicate detection is per program. The same file imported into two programs creates two runs.
