# Two-second alert delivery

Eight fixed windows from 0 to 2 s were tuned on ten runs each. The highest tuning mean selected 2 s, the upper limit of the tested grid. Thirty fresh matched run indices evaluated the selected fixed window, the deadline-aware policy with zero MAC-wait weight, and the same policy with full weight. Ordinary traffic period was 600 s.

Delivery within 2 s was 80.67% for tuned fixed jitter and 78.83% for either weight. The paired difference between full weight and tuned fixed was −1.83 percentage points (exploratory 95% bootstrap interval −4.00 to +0.33). Eventual delivery was 84.00% for tuned fixed and 80.00% for either weight. The data support no superiority claim for either weighted policy.

The archive contains 170 logs. Each log's SHA-256 is recorded in trials.csv. Policy settings, selection, and analysis fingerprints are recorded in the accompanying JSON files.

From the configured ns-3 root:

```sh
./ns3 build industrial-worker-safety
python3 utils/study-two-second-alerts.py --run --output results/wss-deadline2
```
