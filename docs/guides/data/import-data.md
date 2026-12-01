# Import data

Bring test files into a program. REDline detects the format, keeps the raw file unchanged, parses every channel and
runs the program's checks automatically.

**For:** Test Engineers and Program Leads (both can write to a program).

## Upload from the browser

1. Open **Import** in the left rail.
2. Pick the program in **Import into program**.
3. Optional: **Executes test points…** picks the test points these files execute. Their limits then judge the runs
   (see [Limits and checks](../test/limits-checks.md#which-runs-a-test-point-judges)).
4. Drop files, or a whole folder, onto the drop zone. Folders are walked recursively.

Each file moves through the pipeline shown on the page:
**checksum → format → asset → time → channels → checks → notify**.

The table under **This session** shows progress per file. **Recent imports · all programs** shows the last imports
across every program you can read, with the detected asset and the check result.

### Large files and unreliable links

Files over 16 MB go up in 8 MB chunks. The server checks each chunk's SHA-256 and keeps it; a chunk corrupted on the
link is sent again. If the link drops, the browser keeps retrying with back-off and carries on from the last stored
chunk when the link returns. If the tab is closed, drop the same file again into the same program: the upload resumes
from the chunks the server already has. Measured on a real 309 MB PX4 log with the link cut for 4 seconds mid-upload:
the upload completed and the assembled file's SHA-256 matched the original.

## What happens to a file

| Step | What REDline does |
|---|---|
| Checksum | Computes SHA-256. If the same bytes already exist in this program, the existing run is returned and the file is marked *already imported*. Nothing is stored twice. |
| Format | Detects the format from the extension and the first bytes of the file. See [File formats](../../reference/file-formats.md). |
| Raw storage | Stores the original file in object-locked storage. It is never modified or deleted by REDline. |
| Parse | Streams the file into channels: name, unit, timestamps, values. |
| Asset | If the file carries a board-unique hardware ID (PX4: `sys_uuid`, the flight controller's MCU UUID) that matches an asset's serial number, the run is linked to that asset and marked *auto*. |
| Time | Converts to UTC where the file allows it (GPS time in ULog, UTC in NMEA, datetime CSVs). |
| Checks | Computes the program's derived channels, then evaluates the limits of the test points that judge this run (linked, or program-wide) on every sample. |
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

Add `-F test_points=<id>,<id>` to link the run to the test points it executes.

The response is the run. Status `201` means a new run; `200` with `"duplicate": true` means those bytes were already
imported. The Python SDK wraps this: see [API](../../reference/api.md). Large files from scripts can use the same
resumable chunk protocol as the browser (`POST /programs/{id}/uploads`, see [API](../../reference/api.md)).

## Re-parse

When a parser improves, or after you import an ICD for a Chapter 10 recording, open the run and choose
**Details → Re-parse** (Test Engineer or above; API: `POST /api/runs/{run_id}/reparse`). REDline reads the stored
raw file again and rebuilds channels, derived channels and checks. The raw file and its checksum do not change, and
the re-parse is audited.

## Limits

- For unattended capture at the range (watch a folder, sync when a link appears), use the
  [Edge agent](../live/edge-agent.md).
- Duplicate detection is per program. The same file imported into two programs creates two runs.
