# Weighted application scheduling: exploratory result, 3 December 2026

The tested modification does not improve the tuned fixed-jitter baseline in the two tested loads. It is an experimental parameterization of the existing scheduler, not a demonstrated new or optimal protocol. Do not attribute the poster's historical fixed-jitter results to this variant.

## Decision and assumptions

At local alert generation, let E be the read-only MAC eligibility estimate, D the experimental receipt deadline, R a configured delivery reserve, W the maximum application spread, and U the pre-drawn uniform random number. For weight b in [0,1], choose:

```
A = b * E
J = min(W, max(0, D - R - A))
application_offset = A + U * J
estimated_infeasible = (E + R > D)
```

This controls application submission only. The unchanged MAC still enforces legal send timing. A local estimate can change after the decision. R is not a guarantee of airtime or end-to-end delay. b=0 recovers deadline-only offsets; b=1 recovers the full previous scheduler. Best effort retains infeasible alerts in the denominator.

## Locked design

All scenarios: 20 devices, 20 simultaneous synthetic alerts at simulation second 1200, one gateway, 500 m radius, simplified channel, duration 1800 s, 5 s experimental deadline. Priority and ordinary admission guard are off. Alert payload is the industrial scenario's existing 10 bytes, not the separate five-sensor 22-byte telemetry scenario. No actual Bi-LSTM executes.

Use seed 5. Tune on run indices 801-810, separately for ordinary periods of 600 and 60 s. Fixed-window candidates are 0,1,2,3,4.5 s. Weighted candidates are 0,0.25,0.5,0.75,1, using W=10 s and R=0.5 s. Select maximum mean 5 s delivery; ties choose the smaller parameter. Freeze each load's selection before its validation. Evaluate the selected fixed, selected weighted and previous full policy on disjoint runs 811-840. Total: 200 tuning and 180 validation simulations. These are 30 validation runs per method and load, not 380 independent replications of one method.

Same seed/run and initial application draws are used. Policy-dependent MAC random calls may diverge; this is not a claim that every stochastic channel outcome remains identical. Report exploratory paired bootstrap intervals over whole runs, not independent messages. No multiple-comparison-adjusted superiority claim is made.

## Findings

Both tuning scenarios select fixed W=4.5 s and weighted b=0. With D=5 and R=0.5, that selected weighted policy reduces to the same submission offsets as fixed W=4.5.

| Ordinary period | Tuned fixed: within 5 s | Selected weighted: within 5 s | Full b=1: within 5 s |
| --- | ---: | ---: | ---: |
| 600 s | 91.33% | 91.33% | 91.67% |
| 60 s | 71.67% | 71.67% | 70.33% |

For full b=1 minus fixed, exploratory run-paired bootstrap 95% intervals are [0,1.00] percentage points at 600 s and [-2.50,-0.17] at 60 s. These results concern this topology and chosen parameter grids. They neither prove that every eligibility-aware approach is inferior nor identify a global optimum.

In the 60 s validation load, 79 of 600 alert decisions have positive initial MAC wait. Among those decisions, full scheduling adds on average 1.86 s of application submission delay relative to fixed. Of all 600 alerts, 11 arrive on time under fixed but not full; 3 show the reverse. This supports investigating redundant application delay. It does not prove a collision-clustering mechanism, since MAC random histories can change.

Ordinary delivery averages are 99.944% for all three at 600 s; at 60 s they are 98.628% for fixed and selected weighted and 98.622% for full. No protection control is enabled, so this is not a priority/guard cost ablation.

## Verification and reproduction

The final experiment was rerun after integrating main commit 5ef6b58. All 380 log hashes, executable hash, consistent source fingerprints and LoRaWAN library fingerprints were checked. The earlier pre-integration experiment gave identical aggregate delivery metrics but is a separate archive. Neither study is pooled with the historical poster confirmation.

Install into an ns-3.48 tree as described in the main README, including the bundled LoRaWAN module. Then:

```sh
./ns3 build industrial-worker-safety
python3 utils/study-weighted-alerts.py --output results/weighted-new --run
python3 utils/analyze-weighted-alerts.py results/weighted-new
```

Without `--run`, the study previews its plan and creates no files. The output must be a new directory. Plan, source snapshots, per-run metadata, logs and trial metrics are retained locally. `research-results/weighted-slack-20261203` contains aggregate results, per-run metrics and the exact executed research source snapshots in `executed-source.zip`; raw logs and per-trial manifests remain in the local archive `results/weighted_slack_currentmain_20261203` and are not uploaded. The analyzer needs the complete archive and Matplotlib.

## Review of the updated poster

The poster source at `docs/wss-architecture-and-results.md` and the exporter were reviewed at main commit 5ef6b58. All 210 historical confirmation logs were independently rechecked against their manifest, and the published counts and intervals were reproduced. Small review outputs are in `research-results/poster-confirmation-review-20261203`.

The 91.5% poster number uses historical seed 3, 30 runs per window, and is distinct from this study's 91.33% at seed 5. The 210 total runs cover seven windows. The paired 4.5-minus-5 s interval includes zero; describe 4.5 as the best observed candidate, not a proven optimum. The five-sensor architecture and alert-burst experiment are separate scenarios. ns-3 models service time; it does not execute or validate the actual forecasting model. No final PDF/PPTX was present in the reviewed Git tree, so this review checks content and evidence rather than final layout.
