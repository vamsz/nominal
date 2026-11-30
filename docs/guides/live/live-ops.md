# Live operations

Watch a test while it happens: live plots, live redline alerts, and a recording that becomes a normal run when the
test ends.

**For:** test conductors and range safety, and engineers following a test remotely.

## The Live page

**Live** in the left rail shows every live feed you can see across programs, with its state (receiving or stale),
channel count, alert count and age of the last data, plus sessions recorded in the last 24 hours.

A live session is a run with status `live`. Samples are written to the database as they arrive, so when the test
ends there is nothing to upload: stop the feed and the run is ready, with checks computed.

## Start a feed

Most feeds start from [Connect](connect-sources.md). The Live page's **Start a live feed** offers the same sources
directly:

| Source | Use |
|---|---|
| MAVLink UDP | A vehicle, ground station or simulator sending MAVLink |
| NMEA 0183 UDP | Ship instruments, GNSS, AIS |
| HTTP push | Scripts, rigs, Telegraf, LabVIEW |
| Replay | Replays a recorded run as if live, at 1x to 20x speed: rehearsals, training, demos |
| ADS-B / AIS traffic | Public air and sea traffic for an area (internet installations only) |

## The live view

The live view plots incoming channels on a rolling window, with the same stacked layout and shared cursor as a
recorded run, and an **Events** list of vehicle messages and alerts. The page updates over a WebSocket; nothing
polls.

## Live redline alerts

While a feed is live, REDline evaluates the limits of the program's **open** test points on each incoming batch
(min, max, range and rate). A violation raises a `REDLINE` event on the feed, visible on the Live page and in the
live view, with the channel, the value and the limit. Duration limits are evaluated when the run is complete.

Closed test points do not alert: they are already demonstrated.

## Push from scripts

Create an HTTP push feed (Connect → **Python · LabVIEW · MATLAB · Telegraf** → **Create live channel**), then write
with a program API key:

```sh
# InfluxDB line protocol: measurement field=value [timestamp_ns]
curl -H "Authorization: Bearer $REDLINE_KEY" -H "Content-Type: text/plain" \
     --data-binary 'engine rpm=7200,egt=612.5' \
     https://redline.example/api/live/$FEED_ID/write
```

JSON is accepted with `Content-Type: application/json`:

```json
[{"t_ns": 1796000000000000000, "values": {"engine.rpm": 7200, "engine.egt": 612.5}}]
```

Without a timestamp, the server's receive time is used. From Python:

```python
with client.live_stream(feed_id) as s:
    s.enqueue("engine.rpm", time.time_ns(), 7200.0)
```

Maximum request size is limited; send batches every 100 ms to 1 s rather than one request per sample.

## Stop and save

**Stop** (or **Disconnect** on the Connect page) ends the session. A session with samples becomes a `ready` run;
derived channels and all limits, including duration limits, are computed as for an import. A session that never
received data is marked failed.
