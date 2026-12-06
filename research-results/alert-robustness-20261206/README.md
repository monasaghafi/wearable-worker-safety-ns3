# Alert robustness study

This archive contains 320 completed ns-3.48 trials. The plan describes the cases and prior policy settings, trials.csv provides one row per run, and summary.json contains means and exploratory paired differences. run-logs.zip and log-sha256.json preserve the raw logs and their fingerprints.

For reproduction, follow the repository setup and run the command below from the ns-3 tree with the study sources installed.

```sh
./ns3 build industrial-worker-safety
python3 utils/study-alert-robustness.py --run --output results/wss-alert-robustness
```

With a fixed 4.5 s window and 40 devices, 5 s delivery was 96%, 91.5%, and 80.25% for 10, 20, and 40 simultaneous alerts. Each case used ten runs. At the 2 s deadline, the fixed comparator still uses the setting previously selected for a 5 s deadline. The comparison measures first network-server receipt of synthetic alerts.
