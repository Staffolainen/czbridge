# czbridge

A lightweight Python service that listens for UDP multicast frames broadcast by a **Moxa NPort** serial-to-Ethernet device connected to a **Carrier/Viessmann ComfortZone RX50** heat pump, parses the proprietary binary protocol, and writes telemetry snapshots to **InfluxDB v2**.

Designed to run as a Docker container with host networking so it can join the same multicast group as the Moxa box without any additional routing.

---

## Huge thanks

This project would not exist without the incredible reverse-engineering work done by **[@qix67](https://github.com/qix67)** in the [comfortzone_heatpump](https://github.com/qix67/comfortzone_heatpump/) project. That repository is the authoritative source for protocol documentation, register maps, and sensor offsets for the ComfortZone family. Go give it a star.

---

## Architecture

```
Moxa NPort (serial → UDP multicast)
  └─► czbridge  (UDP listener + frame parser)
        └─► InfluxDB v2  (time-series storage)
```

Future direction: introduce an MQTT broker (Mosquitto) between czbridge and InfluxDB so that Home Assistant, Telegraf, and other consumers can subscribe independently.

---

## Currently decoded registers

| Field | Description |
|---|---|
| `TE0_Outdoor_temp` | Outdoor temperature |
| `TE1_Flow_water` | Flow water temperature |
| `TE2_Return_water` | Return water temperature |
| `TE3_Indoor_temp` | Indoor temperature |
| `TE4_Hot_gas_temp` | Hot gas temperature |
| `TE5_Exchanger_out` | Heat exchanger outlet |
| `TE6_Evaporator_in` | Evaporator inlet |
| `TE7_Exhaust_air` | Exhaust air temperature |

All values are in °C.

---

## Configuration

All configuration is via environment variables. Copy `.env.example` to `.env` and fill in your values — never commit `.env`.

| Variable | Required | Default | Description |
|---|---|---|---|
| `INFLUX_URL` | yes | — | InfluxDB base URL |
| `INFLUX_TOKEN` | yes | — | InfluxDB API token |
| `INFLUX_ORG` | yes | — | InfluxDB organisation |
| `INFLUX_BUCKET` | yes | — | InfluxDB bucket |
| `INFLUX_MEASUREMENT` | no | `heatpump` | Measurement name |
| `DEVICE_TAG` | no | `comfortzone` | Tag applied to all points |
| `FLUSH_SECONDS` | no | `60` | How often to write a snapshot |
| `LISTEN_PORT` | no | `4001` | UDP port to listen on |
| `MULTICAST_GROUP` | no | _(empty)_ | Multicast group IP (e.g. `239.1.2.3`). Leave empty for unicast. |
| `MULTICAST_IFACE` | no | `0.0.0.0` | Local NIC IP on the Moxa VLAN |

---

## Running with Docker Compose

```bash
# 1. Create your local config
cp .env.example .env
# edit .env with your InfluxDB credentials and multicast address

# 2. Build and start
docker compose up --build -d

# 3. Watch logs
docker compose logs -f
```

> **Important:** The container uses `network_mode: host`. This is required for multicast — Docker bridge networking does not forward multicast traffic, so the container must share the host's network stack to join the same VLAN as the Moxa box.

---

## Running tests

```bash
pip install -r requirements.txt
pytest test_czbridge.py -v
```

---

## Hardware setup

- **Heat pump:** Carrier / Viessmann ComfortZone RX50
- **Serial gateway:** Moxa NPort — converts the RS-485 bus to UDP multicast
- The container host must be on the same L2 network (VLAN) as the Moxa device
