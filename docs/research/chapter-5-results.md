# Chapter 5 · Results

## Live scenario verification

The checkpoint verified all eight threshold-mode fault smokes and a live S1
hybrid smoke. Each threshold row below is a standalone observation on the
verification stack. It measures time from fault activation to the detector’s
incident timestamp.

| Scenario | Detection | Observed outcome |
| --- | ---: | --- |
| S3 PostgreSQL pool exhaustion | 7.332 s | One alert; both citations recorded zero available slots; all 15 slots recovered. |
| S4 slow PostgreSQL queries, joint order and user paths | 16.985 s order; 16.968 s user | One alert per service; both cited SQL latency and recovered. |
| S5 Redis outage | 5.048 s | One alert; linked error rate reached 40% and later returned to 0%. |
| S6 User-service outage | 41.602 s | One alert retained three failed health polls; both gateway routes recovered. |
| S7 Cascading failure | 23.096 s | One alert contained user-service, order-service, and gateway evidence; checkout recovered. |
| S8 Memory pressure | 9.630 s | One alert cited 593,842,176 bytes RSS and 984.45 ms request p99; RSS returned to 90,673,152 bytes. |

See [the measured results and raw links](../../README.md#measured-evaluation-results)
for the S1 and S2 measurements, incident IDs, and citations.

## Paired pilot

The S1 pilot used seed `20261204`, one fresh Compose project per mode,
a 110-second healthy baseline, and a 10-second collection interval. The
operational threshold profile detected after 19,467 ms. Hybrid detected
after 19,478 ms with a score of 0.6533. The pilot has one observation per mode
and supports a check of the measurement path. The formal threshold protocol
evaluates independent alerts, and the pilot used operational deduplication.
[Raw pilot](../../experiments/results/2026-12-04-s1-paired-pilot.jsonl)
[Pilot CSV](../../experiments/results/2026-12-04-s1-paired-pilot-summary.csv)

## Outstanding evidence

The formal matrix specifies 80 detection trials across eight scenarios, two
modes, and five repetitions. It also specifies 200 comparative RCA evaluations.
The first formal S1 hybrid attempt reached fault injection but did not complete
the observation window after Docker container health checks timed out.
The formal sample counts are zero completed detection windows, zero measured
misses, and zero completed comparative RCA evaluations.
[Raw formal S1 attempt](../../experiments/results/2026-12-04-formal-s1-first-pair.jsonl)
[Formal attempt summary](../../experiments/results/2026-12-04-formal-s1-first-pair-summary.csv)
The offline RCA runner recorded all five conditions for this pair as blocked
because the threshold evidence package was unavailable.
[Raw RCA statuses](../../experiments/results/2026-12-04-formal-s1-rca-blocked.jsonl)

RCA correctness, component accuracy, citation relevance, and remediation
quality require completed outputs and independent reviews. Cohen’s kappa
remains pending paired grades. Provider timing and quality require a real
Gemini configuration. Cold-start portability requires a clean machine.
The [evaluation plan](evaluation-plan.md) defines the formal conditions and
records the limitations of the prior pilot.
