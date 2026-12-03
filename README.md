# Wearable worker safety simulation with ns-3 and LoRaWAN

Research project by Mona Saghafi Binabaj. This repository contains the current ns-3 simulation and analysis code for timely delivery of environmental and wearable sensor readings to an edge monitoring system. It is work in progress and does not establish guaranteed safety, optimal operation, or real-world prediction accuracy.

The five-sensor scenario encodes temperature, humidity, carbon monoxide, SpO2, and heart rate in a 22-byte application payload. Values are synthetic. Its edge processor models a service time and received-sample window; the real Bi-LSTM is not run by this network simulation. Location tracking is future work.

## Layout

- `scratch/`: research scenarios, packet format, and timing policies.
- `utils/`: execution and analysis scripts; each runner previews by default and requires `--run` to simulate.
- `lorawan/`: locally modified LoRaWAN module, based on SIGNET Lab's ns-3 LoRaWAN module. Its upstream copyright notices and GPL-2.0 license are retained.

## Setup

This code was developed with ns-3.48 and the LoRaWAN module at upstream revision `e45b4af428c92f30b2e6c201055809110758125f`, with local modifications included here. Install ns-3.48 and its dependencies, then copy `lorawan/` to the ns-3 source tree at `src/lorawan/` and copy `scratch/` and `utils/` files into their respective ns-3 directories. Preserve any existing files when integrating into a preexisting installation. ns-3 and LoRaWAN require their own upstream license notices; see `lorawan/LICENSE`.

From the ns-3 root:

```sh
./ns3 configure --enable-examples --enable-tests
./ns3 build worker-five-sensor-monitoring
python3 utils/run-five-sensor-monitoring.py --help
```

Choose an unused output directory when running experiments. Saved results, build outputs, and local environment files are not included in this repository.

See the [WSS architecture and experiment protocol](docs/wss-architecture-and-results.md) for the sensor data path, emergency network policy, poster tables, and archive verification command.

## Attribution

Research project author: Mona Saghafi Binabaj. The ns-3 framework and bundled LoRaWAN module are third-party open-source projects, with authors and licenses documented in their own source files and license notices.
