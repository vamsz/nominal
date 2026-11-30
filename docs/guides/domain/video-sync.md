# Video sync

Play range and onboard video on the same timeline as the data. Move the plot cursor and the video jumps to that
frame; play the video and the cursor follows.

**For:** test engineers reviewing events, and anyone briefing a test.

## Three ways video arrives

| Source | How it aligns |
|---|---|
| **GoPro MP4** with GPMF telemetry | Imported as a run. Telemetry (GPS, accelerometer, gyro) and frames share the camera's clock: aligned exactly. |
| **STANAG 4609** motion imagery (MPEG-2 TS: `.ts`, `.mpg`, `.m2ts`) | Imported as a run. The KLV metadata (MISB ST 0601) is decoded into channels and the video is remuxed for the browser. Each KLV packet carries its own UTC time stamp, so the metadata and frames share a clock. |
| **Any camera video** attached to an existing run | Aligned with a manual offset: the run time, in seconds, at the video's first frame. |

## Attach a range or onboard camera

1. Open the run and the **Videos** panel.
2. Upload the video file.
3. Set the offset. The fast way: find a visible event in both (ignition, touchdown, a light flash), put the plot
   cursor on it, pause the video on the same moment, and choose **Use cursor**.

Several cameras can be attached to one run. Each keeps its own offset.

## STANAG 4609 metadata

From the MISB ST 0601 UAS Datalink Local Set, REDline extracts channels such as:

- platform position (latitude, longitude, altitude) and attitude (heading, pitch, roll),
- sensor position and pointing (azimuth, elevation, field of view),
- frame center and footprint corners.

Plot them like any channel, put limits on them, and see the platform track in Replay.

## Integrity and access

Videos are stored like every upload: immutable, with a SHA-256 checksum. The browser streams them through
short-lived signed links with HTTP range requests, which is what makes scrubbing frame-accurate. The link expires;
access still requires permission to read the run.
