# Assets and fleet

Track the physical hardware behind your data, so every run belongs to a specific vehicle, motor or sensor, and
trends across a fleet are one query away.

**For:** Program Leads and Test Engineers.

## Assets

An asset is a physical item with an identity: a vehicle, motor, sensor, ground station, spacecraft, vessel, UUV,
USV or AUV. Assets are org-wide, so the same airframe can fly in several programs.

Add one under **Assets & fleet → Add asset** with a name, a kind and its **serial number**.

## Automatic linking

When a file carries a board-unique hardware ID that matches an asset's serial number, REDline links the run to that
asset during import and marks it **auto** in the import queue. For PX4 logs this is `sys_uuid`, the flight
controller's MCU UUID. Model names are not used: two identical boards would match.

To use it, enter the flight controller's UUID as the asset's serial. You can read it from the **Details** tab of any
run imported from that vehicle.

A run you link by hand is never overwritten by automatic detection.

## Fleet trend

**Assets & fleet → Fleet trend** plots one channel's per-run minimum, mean and maximum over time, across every run you
can read, or for one asset. Use it to see slow changes that no single test shows:

- motor temperature creeping up over a vehicle's life,
- vibration growing as a propeller or bearing wears,
- battery voltage under load dropping across a pack's cycles.

Enter the exact channel name (for example `battery_status.voltage_v`), optionally pick an asset, and choose
**Show trend**.

## Vessels

Vessels and underwater vehicles have a vessel profile with IMO, MMSI, call sign, hull class, maximum depth and
service intervals, plus a running log. See [Maritime](../domain/maritime.md).
