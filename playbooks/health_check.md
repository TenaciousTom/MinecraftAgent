# Read-only health check

1. Read structured uptime, load average, memory, root disk usage, service state, Java process count, and port-listener state.
2. Read recent log lines only when needed to explain a reported symptom.
3. Distinguish observed facts from hypotheses; missing or malformed readings are incomplete evidence, not a healthy value.
4. The foreground watch can alert on configured memory, disk, and load thresholds. It does not verify remote client connectivity or notify outside the terminal.
