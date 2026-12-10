# ReliAI evaluation records

The archived matrix and the later reduced run represent separate study configurations. The filenames below refer to saved output from prior runs.

| Run | Files | Recorded coverage |
| --- | --- | --- |
| Archived detection matrix | `formal-matrix-280.jsonl`, `formal-matrix-280-detection-summary.csv` | 80 completed windows, covering eight scenarios, two detector policies and five repetitions per condition. No measured misses were recorded in these windows. |
| Archived diagnosis matrix | `formal-matrix-280-rca-{offline,mock,live}.jsonl` | Offline completed 40 deterministic conditions. Mock completed 200 conditions, including 40 deterministic conditions. Live completed 40 deterministic and 11 of 160 model-dependent conditions. |
| Reduced run, 8 December 2026 | `formal-lite-1rep-b.jsonl`, `formal-lite-1rep-b-rca-live.jsonl` | Eight completed threshold-only windows and eight failed attempts. All eight deterministic diagnoses and 29 of 32 live Gemini conditions completed. |
| Earlier reduced run and pilots | `formal-lite-1rep.jsonl`, `pilot-*.jsonl` | Retained as earlier attempts and pilots. Excluded from the archived and later reduced samples. |

The `formal-matrix-280*` analysis files above come from the supplied `ReliAI_Formal_Results.zip` archive. The later reduced records use a separate one-repetition configuration. Both detection records use a 65-second baseline, a 150-second observation window and a 10-second collection interval.

Completion describes whether a condition produced an output. Diagnosis accuracy, independent grading, Cohen’s kappa, token cost and a reproducible false-alarm rate remain unreported. The grading key is kept outside the repository so grading can remain blind.

See the [evaluation plan](../../docs/research/evaluation-plan.md) for the protocol.
