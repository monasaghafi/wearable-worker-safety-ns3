# LoRaWAN-Based Health and Safety Monitoring for Workers in Hazardous Environments: An Emergency Alert Delivery Study

## Poster text

**Motivation.** Workers in hazardous environments need timely alerts even when many devices report at once. We study how the application-level transmission window affects both on-time delivery and delivery by the end of the simulation. The monitoring concept extends an earlier LoRa and edge-forecasting prototype [1].

**Architecture and data management.** A worker device encodes temperature, relative humidity, CO, SpO₂, and heart rate in a 22-byte synthetic LoRaWAN application payload. The record carries a worker ID, sequence number, generation timestamp, format version, and validity bits. The gateway-side edge process validates the record and keeps a separate window for each worker. Sequence-aligned windows preserve gaps and enter modeled processing only when they meet the configured missing-slot limit and the newest sample is fresh at projected service start. The edge sends synthetic reports to the monitor, including reports that bypass modeled processing. The preceding prototype motivates hazard forecasting with an attentional Bi-LSTM [1]. Model accuracy and the complete sensing-to-hazard-alert path remain to be evaluated in the LoRaWAN extension.

**Emergency network policy.** In a separate scenario, worker devices generate simultaneous synthetic emergency alerts. A randomized application send window spreads submissions before the Class A MAC. The proposed deadline-aware policy bounds this window by the remaining delivery budget and can account for the local MAC eligibility estimate. Optional local priority suppresses ordinary uplink attempts until the alert deadline, and an independent admission guard screens ordinary attempts by estimated sub-band recovery cost. MAC timing checks still apply. The reported historical experiment isolates fixed jitter and measures first network-server receipt of emergency alerts.

**Results.** In 210 held-out ns-3.48 runs, a 4.5 s fixed window delivered 549 of 600 generated alerts within 5 s (91.5%, 95% CI 88.5–94.5%). A 30 s window delivered 594 of 600 by run end (99.0%), with 100 of 600 within 5 s (16.7%). The run-paired difference in 5 s delivery between 4.5 s and 5 s was 1.0 percentage point (95% CI −0.33 to 2.33).

**Deadline and burst size.** With windows tuned per deadline, delivery was 79.0%, 92.8% and 95.7% for deadlines of 2, 5 and 10 s. The rule `W = D − 0.5 s` did not beat tuning. With 40 devices, doubling the burst from 20 to 40 alerts lowered 5 s delivery from 91.2% to 82.2%.

**Sensitivity at W = 4.5 s.** Delivery within 5 s stayed between 90.0% and 92.0% with 50 or 100 devices, building and shadowing losses, or a 1 km radius. It fell to 78.4% with 50 alerts and to 70.3% with 60 s routine traffic.

**Position relative to prior work.** Earlier work coordinates transmissions through downlink control packets [3], time slots [4] or scheduled event response [7]. This study measures uncoordinated random spreading, which needs no downlink. Its best observed delivery still misses about one alert in twelve, so it does not meet a safety-critical reliability target such as the 0.1% loss used in [3].

## Architecture and policy details

```mermaid
flowchart LR
  subgraph S["Five-sensor monitoring simulation"]
    A["Wearable · 22-byte sample"] -->|LoRaWAN uplink| B["Gateway / edge · validate and window"]
    B -->|Ready window| C["Modeled processing"]
    C -->|Synthetic result on backhaul| D["Monitor"]
    B -->|Report without modeled processing| D
  end
  subgraph E["Emergency alert simulation"]
    F["Simultaneous synthetic alerts"] --> G["Application scheduler · jitter and optional local priority"]
    G -->|Class A uplink| H["LoRaWAN gateway"]
    H --> I["Network server · first receipt"]
  end
```

| Responsibility | Implemented behavior | Measurement or operating decision |
| --- | --- | --- |
| Wearable and wire format | The versioned payload includes five fixed-point readings. Invalid readings are marked by a validity mask and stay missing after decoding. | Preserve millisecond generation time and sequence across the pipeline. Use worker ID to isolate per-worker state. |
| Edge data and windowing | Packet validation precedes admission. Only fully valid readings enter the per-worker history. A ready window uses a shared single-server queue. Sequence-aligned windows use sequence positions and a freshness threshold at service start. | Evaluate the rate of usable windows, missing slots, age of information, queue wait and report delivery from sample generation. Treat freshness and completeness as separate criteria. |
| Reporting and forecasting | Samples without a ready window still emit synthetic monitor frames and bypass modeled processing. The runner reports these separately from frames emitted after processing. The offline replay evaluates nominal clock opportunities on the same captured arrivals. | For a future model integration, carry the validity mask into inference, timestamp each decision, and measure forecast lead time separately from alert transport time. |
| Alert submission | For the complete scheduler, let `E` denote estimated MAC wait, `D` the deadline, `R` the reserved delivery budget and `W` the configured maximum jitter. The chosen offset is `E + U × min(W, max(0, D − R − E))` for uniform `U`. An infeasible alert uses best effort at the estimated eligibility time. | Count deadline delivery from alert generation, including intentional wait, MAC wait, and first-transmission-to-server time. The reserve is a tunable parameter. |
| Ordinary traffic | Local priority rejects ordinary attempts until the latest outstanding local alert deadline. The independent recovery guard uses a local MAC estimate. Rejected ordinary attempts are skipped. | Report ordinary delivery and rejections together with alert delivery so any trade-off is visible. |
| Deployment data policy | Proposed for a deployment. Bind the pseudonymous worker identifier to a separately controlled registry, restrict access to identifiable readings, and define retention for telemetry and alert records. | Keep identity mapping outside the radio payload and export aggregate results to the poster. Provisioning, key management and retention belong to deployment validation. |

## Poster comparison table

One gateway, 20 devices and 20 simultaneous generated alerts, 500 m radius, 600 s ordinary traffic period, simplified channel, and 1,800 s simulation duration. The 21-window discovery sweep selected separate candidates for the 1 s, 5 s and 10 s deadlines. Confirmation used seed 3 and run indices 1001–1030 for each of the seven windows. Each row represents 600 generated alerts.

| Fixed window (s) | Within 1 s (%) | Within 5 s (%) | Within 10 s (%) | By run end (%) |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 3.3 | 4.7 | 5.0 | 5.0 |
| 1 | **65.0** | 71.7 | 71.8 | 71.8 |
| 2 | 38.8 | 83.3 | 83.5 | 83.5 |
| 4.5 | 19.5 | **91.5** | 92.0 | 92.0 |
| 5 | 16.5 | 90.5 | 92.3 | 92.3 |
| 10 | 10.2 | 46.8 | **94.2** | 95.3 |
| 30 | 4.2 | 16.7 | 35.2 | **99.0** |

*Figure caption.* Alert delivery within 5 s and by run end against maximum application jitter. Error bars show pointwise 95% Student t intervals across the 30 run-level proportions. All generated alerts enter the denominator. The 5 s cutoff is an experimental evaluation threshold.

## Reproduce the poster table and figure

With the archived `window_study_20261027` directory and Python, verify the original 210 confirmation logs against the study manifest and recalculate all metrics. The export can run without ns-3. Add `--pdf` to export the vector plot when ReportLab is installed.

```sh
python3 utils/export-alert-poster-results.py /path/to/window_study_20261027 results/wss-poster --pdf
```

The generated `confirmation.csv` includes the run-level means, confidence intervals, and alert counts. The `audit.json` includes source/executable hashes from the historical manifest and the recomputed paired contrast. Preserve the archive with these outputs when sharing reproducibility material.

## Experiment plan for the current implementation

| Question | Comparison | Main outcomes |
| --- | --- | --- |
| Does the complete scheduler improve prompt delivery? | At 5 s deadline and 4.5 s maximum jitter, compare `fixed`, `deadline-only`, `full`, `no-deadline`, and `no-jitter`. Run the priority and recovery controls off for this comparison. Use the same candidate reserve in the four slack variants. | Deadline delivery, eventual receipt, late receipt, never sent, and delay decomposition. |
| What does local protection cost ordinary traffic? | With `full`, cross priority on/off with recovery guard on/off. Include ordinary periods of 600 s and 60 s. | Deadline delivery, ordinary generated/received, and rejection reasons. |
| Does the alert result hold at different contention levels? | Hold 20 alerts fixed and vary total devices across 20, 50 and 100. Separately test 20, 50 and 100 alerts at a fixed total of 100 devices. Use the same scenario values in every compared policy. | Paired differences in deadline delivery and ordinary traffic delivery. |
| Does time alignment improve useful edge inputs? | Compare the last-received window with sequence-slot windows, then vary allowed missing slots and freshness threshold with offered load and edge service kept matched. Use the offline replay to compare nominal clock opportunities on the same trace. | Usable windows per opportunity in replay, loss/staleness, age of information, edge queue wait, and report deadline delivery in simulation. |

For a pilot, use seed 5 with indices 401–410 and test delivery reserves of 0, 0.25, 0.5 and 1 s in the baseline scenario. Lock the reserve from the pilot before confirmation. Use seed 6 with indices 501–530 for confirmation and retain the same indices across variants within each scenario. Report uncertainty across runs. For matched comparisons, calculate run-paired differences and verify stream assignments before claiming common random numbers. The 5 s threshold is for comparison and requires field validation as an operational deadline.

Example when ns-3.48 is built. Replace the illustrative reserve with the locked pilot setting for confirmation.

```sh
./ns3 build industrial-worker-safety
python3 utils/run-worker-alert-experiment.py --variant full --window 4.5 --deadline 5 \
  --reserve 0.5 --seed 6 --run-index 501 --run --output results/full-seed6-run501
```

For the first five-sensor comparison, use 60 samples per device, a 10 s period, 10 slots, 50 ms service and a 5 s report deadline. Compare the last-received window with aligned windows allowing zero or one missing slot, using a 2 s freshness threshold in both aligned cases. Start with one device, then repeat with 20. Use the same topology, offsets and run indices across all three policies within each device count.

```sh
./ns3 build worker-five-sensor-monitoring
python3 utils/run-five-sensor-monitoring.py --devices 20 --samples 60 --period 10 \
  --window-size 10 --processing-ms 50 --deadline 5 --time-window --max-missing 1 \
  --max-sample-age 2 --seed 6 --run-index 501 --run --output results/five-aligned-seed6-run501
```

## References

1. M. Saghafi Binabaj, S. A. Farjadi, and S. Ershadi-Nasab, “LoRa-Enabled Edge-IoT with Attentional Bi-LSTM for Predictive Gas, Environmental, and Health Monitoring,” Ninth International Conference on Internet of Things and Applications (IoT), 2025. [DOI](https://doi.org/10.1109/IoT69654.2025.11297644)
2. F. Wu, T. Wu, and M. R. Yuce, “An Internet-of-Things (IoT) Network System for Connected Safety and Health Monitoring Applications,” Sensors 19(1), 21, 2019. [DOI](https://doi.org/10.3390/s19010021)
3. D. Tamang, A. Pozzebon, L. Parri, A. Fort, and A. Abrardo, “Designing a Reliable and Low-Latency LoRaWAN Solution for Environmental Monitoring in Factories at Major Accident Risk,” Sensors 22(6), 2372, 2022. [DOI](https://doi.org/10.3390/s22062372)
4. D. Zorbas, K. Abdelfadeel, P. Kotzanikolaou, and D. Pesch, “TS-LoRa: Time-slotted LoRaWAN for the Industrial Internet of Things,” Computer Communications 153, 1–10, 2020. [DOI](https://doi.org/10.1016/j.comcom.2020.01.056)
5. R. D. Yates and S. K. Kaul, “The Age of Information: Real-Time Status Updating by Multiple Sources,” IEEE Transactions on Information Theory 65(3), 1807–1827, 2019. [DOI](https://doi.org/10.1109/TIT.2018.2871079)
6. D. Magrin, M. Centenaro, and L. Vangelista, “Performance Evaluation of LoRa Networks in a Smart City Scenario,” IEEE ICC, 2017. [DOI](https://doi.org/10.1109/ICC.2017.7996384) Module: https://github.com/signetlabdei/lorawan
7. V. Asteriou, K. Kantelis, G. A. Beletsioti, A. Valkanis, P. Nicopolitidis, and G. Papadimitriou, “Adaptive Spatial Scheduling for Event Traffic in LoRaWAN Networks,” Sensors 24(7), 2222, 2024. [DOI](https://doi.org/10.3390/s24072222)
8. LoRa Alliance, [LoRaWAN L2 Specification, TS001-1.0.4](https://resources.lora-alliance.org/getting-started-with-lorawan/ts001-1-0-4-specification).
9. ns-3 project, [ns-3.48 release notes](https://gitlab.com/nsnam/ns-3-dev/-/blob/ns-3.48/RELEASE_NOTES.md).
