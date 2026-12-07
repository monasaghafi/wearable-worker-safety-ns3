# Deadline, burst-size and sensitivity results

900 completed ns-3.48 trials with fixed application jitter. `trials.csv` has one row per run with the SHA-256 of its log, `summary.json` has the aggregates, and `run-logs.zip` holds the raw logs.

| Study | Seed and run indices | Content |
| --- | --- | --- |
| Deadline comparison | 10, 1801-1830 | Fixed 4.5 s, tuned window and `W = D - 0.5 s` for D = 2, 5, 10 s |
| Burst size | 10, 1801-1830 | 40 devices, 20 or 40 alerts, W = 4.5 s |
| Tuning check | 9, 1701-1730 | Windows 0.5 to 10 s in 0.5 s steps. Selects 2, 4.5 and 9.5 s |
| Sensitivity | 4, 2001-2020 | W = 4.5 s, one scenario change at a time (alerts50 changes devices and alerts) |

The tuning check was run after the poster windows had been chosen. It is a consistency check, not the original tuning record.

At D = 2 s the `D - 0.5 s` rule is 2.3 percentage points below the tuned window (95% bootstrap interval -4.5 to -0.2). At 5 and 10 s the two use the same window. All intervals are exploratory and pointwise.

From the configured ns-3 root:

```sh
./ns3 build industrial-worker-safety
python3 utils/study-deadline-burst.py --run --output results/deadline-burst
```
