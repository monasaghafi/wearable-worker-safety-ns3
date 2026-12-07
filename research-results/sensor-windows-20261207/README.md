# Per-worker sensor windows at the gateway (7 December 2026)

How many of each worker's sensor windows are usable as forecasting input after
LoRaWAN delivery? No model, threshold rule or imputation is run.

Reproduce (build `worker-five-sensor-monitoring` first, ns-3.48):

    python3 utils/study-sensor-windows.py --run --output results/sensor-windows

## Setup

22-byte synthetic five-sensor record, one per worker every 10 s, 60 samples,
SF7, one gateway, all devices on a 10 m ring (equal received power, so no
capture advantage). Each device sends with its own fixed delay of 0-10 s after
a common sampling instant. Window = 10 readings. Seed 6, runs 501-530.

- delivery: readings received at the gateway, % of generated
- usable windows: accepted windows, % of readings from the tenth onwards
- with gaps: accepted windows that skip at least one reading, % of accepted

## Results (means; intervals in summary.json)

| Devices | Delivery % | Last 10 received % (with gaps %) | No gap % | At most 1 gap % |
|---|---|---|---|---|
| 20 | 93.2 | 91.9 (12.5) | 80.8 | 82.8 |
| 50 | 84.2 | 81.4 (26.6) | 59.9 | 62.5 |
| 100 | 70.1 | 64.9 (46.9) | 34.6 | 37.8 |
| 20, zero send delay | 0.04 | 0 | 0 | 0 |

## Read with care

- Send delays are fixed and clocks do not drift, so the same devices collide
  every period. In the `last_received` runs, the share of workers with at least
  99% of readings delivered was 80.5 / 59.4 / 33.7% (20 / 50 / 100 devices);
  the share with under half delivered was 1.5 / 7.4 / 24.1%.
- The age limit of the gap-aware policies was changed after a first run. With a
  2 s limit and send delays of up to 10 s, the limit mostly rejected windows
  because of the send delay itself. The limit is now 11 s (one period plus 1 s)
  and the whole study was run again. Delivery and `last_received` do not depend
  on this limit.
- This is separate from the alert-delivery experiment (different geometry,
  traffic and packet).

`trials.csv` holds every trial with the SHA-256 of its log. `run-logs.zip` holds
the logs of run 501 only (the full set is about 1 GB).
