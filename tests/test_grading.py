import pytest

from experiments.analysis.grading import accuracy_summary, agreement, make_packet


def test_blind_packets_keep_provider_data_in_key_and_exclude_mock_outputs():
    offline = {"type": "rca", "status": "completed", "mode": "RCA_BASELINE", "scenario": "S3", "repetition": 2,
               "diagnosis": {"root_cause_summary": "Pool exhausted.", "model_used": "private"}}
    mock = {**offline, "mode": "RCA_AI", "is_mock": True, "repetition": 3}
    packet, answer = make_packet([offline, mock], seed=20261204)
    assert len(packet) == len(answer) == 1
    assert packet[0]["review_id"] == answer[0]["review_id"]
    assert "mode" not in packet[0] and "model_used" not in packet[0]["diagnosis"]
    assert answer[0]["mode"] == "RCA_BASELINE"


def test_kappa_uses_valid_pairs_from_the_same_packet():
    first = [
        {"review_id": identifier, "scores": {"actionability": value, "impact": None, "risk": 2}}
        for identifier, value in (("R1", 1), ("R2", 2), ("R3", 3))
    ]
    result = agreement(first, list(reversed(first)))
    assert result["actionability"] == {"paired": 3, "unscored": 0, "kappa": 1}
    assert result["impact"] == {"paired": 0, "unscored": 3, "kappa": None}
    assert result["risk"]["kappa"] is None


def test_accuracy_reporting_uses_the_key_and_keeps_missing_grades_out_of_denominators():
    raw = {"type": "rca", "status": "completed", "mode": "RCA_BASELINE", "scenario": "S3", "repetition": 1,
           "analysis_duration_ms": 120, "diagnosis": {"confidence": 0.8},
           "evidence_used": [{"kind": "Metric", "service": "postgresql"}]}
    packet, key = make_packet([raw, {**raw, "repetition": 2, "analysis_duration_ms": 200}], seed=20261204)
    packet[0].update(rca_correct=True, evidence_relevance_scores=[1])
    result = accuracy_summary(list(reversed(packet)), key)["RCA_BASELINE"]
    assert result["root_cause_identification_rate"] == 1 and result["root_cause_grades"] == 1
    assert result["affected_component_accuracy"] is None
    assert result["brier_score"] == pytest.approx(0.04)
    assert result["evidence_relevance_rate"] == 1 and result["evidence_items_graded"] == 1
    assert result["median_analysis_ms"] == 160 and result["p95_analysis_ms"] == 200
