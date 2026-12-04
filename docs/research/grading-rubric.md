# Blind RCA grading rubric

Two reviewers score the same shuffled packet independently. The packet uses
review IDs and scenario labels. The answer key maps review IDs to run conditions
and stays with the study coordinator until both submissions are locked.
Mock-provider outputs are excluded from the grading packet.

Use the scenario definitions in the [evaluation plan](evaluation-plan.md#22-failure-scenarios-ground-truth-dataset)
to check the root cause and affected component. Score those two claims separately.
Give evidence a relevance score of 1 when it supports the asserted cause or helps
rule out a credible alternative. Use 0 when the evidence is irrelevant or too
ambiguous to support the claim.

| Dimension | 1 · Poor | 2 · Acceptable | 3 · Good |
| --- | --- | --- | --- |
| Actionability | Too vague to execute or verify | Identifies a concrete action with some details left to the reviewer | Specifies the target, action, and a way to verify the outcome |
| Impact | Misstates or omits the expected effect | Gives a plausible effect and leaves important uncertainty unresolved | Explains the expected effect and its limits in terms of observed signals |
| Risk | Understates exposure or omits material risks | Identifies the main risks and leaves at least one operational detail open | Characterizes risk and identifies safeguards or approval needed |

Leave a remediation score blank when there is no recommendation to judge. Keep
the review ID and every other packet row unchanged. The agreement script reports
paired sample counts, missing scores, and unweighted Cohen’s kappa separately for
each dimension. An undefined kappa stays blank, including when there are no
paired scores or both reviewers used a single identical category throughout.

```powershell
python experiments/analysis/grading.py packet experiments/results/rca-trials.jsonl --packet reviewer-packet.json --answer-key coordinator-key.json --seed 20261204
python experiments/analysis/grading.py agreement reviewer-one.json reviewer-two.json
python experiments/analysis/grading.py accuracy adjudicated-review.json coordinator-key.json
```

The accuracy command joins the submitted grades to the coordinator key. It
reports accuracy, calibration, evidence relevance, remediation scores, and
RCA latency by mode, with the number of observations behind each estimate.
For a formal accuracy report, use an adjudicated packet after both
independent submissions and their agreement have been recorded.
