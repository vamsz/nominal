# Edge agent

Capture data at the range or on the vehicle with no network, and sync it to REDline when a link comes up. Nothing is
lost on a dead link, and an interrupted upload resumes where it stopped.

**For:** range engineers and whoever sets up test-site equipment.

## What it does

`redline-edge` is a single static binary (Rust).

- **Captures** by watching a folder for finished recordings (DAQ exports, flight logs copied off an SD card), and/or
  by recording MAVLink from UDP into `.tlog` files, rotated every few minutes.
- **Stores** everything in a local outbox first (store-and-forward).
- **Syncs** when the REDline API answers: files upload in chunks, each checked with SHA-256; the server verifies the
  whole file's checksum on completion. An interrupted upload resumes from the chunks already received.
- **Throttles** to a bandwidth cap so it does not saturate a thin range link.
- **Authenticates** with an Ed25519 key generated on first run. Every request is signed; the server accepts only
  registered, unrevoked devices.

Uploaded files go through the normal [import pipeline](../data/import-data.md): checksum, format, asset, time,
channels, checks, notifications. Duplicates are recognized by checksum, so re-sending is always safe.

## Set up a device

1. Build or copy the binary to the range computer (the build runs in Docker; no Rust toolchain needed on site):

   ```sh
   docker build -f edge/Dockerfile -t redline-edge .
   ```

2. Print the device's public key:

   ```sh
   redline-edge id --store /var/lib/redline-edge
   ```

3. In REDline, **Programs → (program) → Edge devices → Register device**, paste the public key and name the device.
   Uploads from this device land in this program.

4. Run it:

   ```sh
   redline-edge run --api https://redline.example/api --store /var/lib/redline-edge \
                    --watch /data/exports --udp 0.0.0.0:14550 --max-kbps 512
   ```

## Options

| Option | Default | Meaning |
|---|---|---|
| `--api URL` | required | REDline API base URL |
| `--store DIR` | `./redline-store` | Identity key and outbox |
| `--watch DIR` | none | Folder to watch for finished files |
| `--udp ADDR` | none | Record MAVLink from this UDP address into `.tlog` |
| `--rotate S` | 300 | Start a new `.tlog` every S seconds |
| `--max-kbps N` | unlimited | Upload bandwidth cap |
| `--chunk-kib N` | 1024 | Chunk size; smaller on lossy links |
| `--interval S` | 10 | Seconds between sync attempts |
| `--once` | off | Sync the outbox once and exit (for cron or a "sync now" button) |

The agent logs one JSON object per line (`ts`, `event`, `detail`) for collection by your log system.

## Revoke a device

If a range computer is lost, **Revoke** it under Edge devices. Its signature is refused from that moment; data it
already uploaded stays, with the device recorded in the audit log.
