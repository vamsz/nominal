# Connect a source

Stream data into REDline from the software you already run: ground stations, chart plotters, AIS receivers,
simulators and scripts. You set one option in that application once; from then on REDline connects automatically.

**For:** pilots, test conductors, and test engineers.

## How it works

REDline listens on fixed UDP ports:

| Protocol | Ports |
|---|---|
| MAVLink (PX4, ArduPilot, any MAVLink system) | UDP 14550–14559 |
| NMEA 0183 and AIS | UDP 10110–10119 |

Your application sends to `<REDline server address>:<port>`. REDline does not start or control desktop applications;
browsers cannot do that, by design. It listens, recognizes what arrives, and records.

## Connect an application

1. Open **Connect** in the left rail (or **Connect a source** on Home).
2. Choose the program to record into.
3. Click **Connect** on your application's card. REDline reserves a free port and shows the setting to change in that
   application, with this server's address and the port filled in, and **Copy** buttons.
4. Apply the setting in your application.

The card shows the connection state:

| State | Meaning |
|---|---|
| Waiting for data on :port | REDline is listening; nothing has arrived yet |
| Connected · receiving on :port | Data arrived in the last 10 seconds; it is being recorded |
| No data for N s | Data stopped. The application closed, lost its vehicle, or the network dropped |

Recording starts with the first packet. **Details** opens the setup steps and the live view; **Disconnect** stops
recording and saves the run.

### Settings per application

| Application | Setting |
|---|---|
| QGroundControl | Application Settings → MAVLink → enable MAVLink forwarding, host `server:port` |
| Mission Planner | Ctrl+F → MAVLink Mirror → outbound UDP to `server:port`, write access off |
| MAVProxy | `mavproxy.py --master=<link> --out=udp:server:port` |
| mavlink-router | a `[UdpEndpoint]` with `Address = server`, `Port = port` |
| PX4 (autopilot or SITL) | `mavlink start -u 14590 -o <port> -t <server> -m onboard -r 400000` |
| ArduPilot SITL | `sim_vehicle.py -v ArduCopter --out=udp:server:port` |
| OpenCPN | Options → Connections → network, UDP, address `server`, port, output enabled |
| Signal K | NMEA 0183 output over UDP to `server:port` |
| AIS receiver (rtl-ais, network AIS) | UDP output to `server:port` |

Ground stations forward only while they themselves receive telemetry. With no vehicle or simulator connected,
QGroundControl sends nothing and the card correctly stays on *Waiting*.

## Detected now

REDline watches every free port. Anything already sending appears under **Detected now**, identified from the traffic:

- MAVLink: autopilot and vehicle type from the HEARTBEAT (for example *ArduPilot submarine · sys 1*), message rate,
  sender address.
- NMEA: the sentence types (*RMC, GGA, DBT…*), or *AIS receiver* for AIVDM traffic.

**Connect & record** starts recording that port with one click.

## Feeds with nothing to install

- **ADS-B traffic (OpenSky)** and **AIS traffic (Digitraffic)** pull public traffic for an area. They need internet
  access and are disabled on air-gapped installations.
- **Python · LabVIEW · MATLAB · Telegraf**: creates a live channel your script writes to over HTTP (InfluxDB line
  protocol or JSON) with a program API key. See [Live operations](live-ops.md#push-from-scripts).

## Troubleshooting

| Symptom | Check |
|---|---|
| Stays on Waiting | Is the application itself receiving telemetry? Is the host the server's network address (not `localhost` on another machine)? Is UDP to that port allowed by the firewall? |
| Waiting, and the page shows *localhost* in the steps | You opened REDline as `localhost`. Other machines must use the server's network address, for example `192.168.1.50`. |
| A vehicle appears under Detected now but not on its card | The vehicle sends to a different port than the card reserved. Use **Connect & record** on the detected source. |
| QGroundControl on the same machine as REDline cannot connect to the vehicle | REDline holds UDP 14550–14559 on that machine. Point the vehicle at QGroundControl on another port, and forward from QGroundControl to REDline. |
