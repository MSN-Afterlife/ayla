import asyncio
from argparse import Namespace


from evals.chatbot import DIMENSIONS, blind_review, is_acceptable, load_cases, run, summarize_turns


def test_offline_benchmark_runs_all_synthetic_cases():
    report = asyncio.run(run(Namespace(group=None, limit=100, live=False)))
    assert report["summary"] == {
        "mode": "offline-gate", "cases": 100,
        "v1_gate_mismatch": 8, "v2_gate_mismatch": 0,
    }
    cases = load_cases()
    assert len({case[0] for case in cases}) == 100
    assert len({case[1] for case in cases}) == 10


def test_action_metric_distinguishes_short_acknowledgement_from_spam():
    assert is_acceptable("react", "reply", "boa, aí sim")
    assert not is_acceptable("react", "reply", "")
    assert not is_acceptable("ignore", "reply", "oi")
    assert not is_acceptable("react", "reply", "uma resposta que passa bem do limite de palavras")
    rows = [{"target": "reply", "action": "reply", "text": "Oi", "ms": 10},
            {"target": "reply", "action": "reply", "text": "oi", "ms": 20},
            {"target": "ignore", "error_class": "TimeoutError", "ms": 30}]
    result = summarize_turns(rows)
    assert result["p95_ms"] == 30
    assert result["failures"] == 1
    assert result["duplicate_replies_exact"] == 1


def test_blind_review_excludes_model_timing_and_variant_labels():
    row = {"case": "001", "group": "casual", "event": "mention", "text": "oi",
           "previous": "", "target": "reply", "a": {"action": "reply", "text": "oi"},
           "b": {"action": "reply", "text": "fala"}, "a_ms": 50, "b_ms": 75}
    review, key = blind_review({"results": [row]}, 17)
    case = review["casos"][0]
    assert [row[label] for label in key["001"]] == case["alternativas"]
    assert case["notas"] == [dict.fromkeys(DIMENSIONS), dict.fromkeys(DIMENSIONS)]
    assert "a_ms" not in case
