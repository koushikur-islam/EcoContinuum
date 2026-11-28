from __future__ import annotations

import json

import pytest

from ecocontinuum import escalation
from ecocontinuum.llm import InvalidLLMResponse, ScriptedLLM, build_prompt, validate
from ecocontinuum.rca import CAType, Replica, ViolationState, Worker


def _uncovered() -> ViolationState:
    """Violating, but no profile fires: nothing is observed to explain it."""
    return ViolationState(
        service_id="svc",
        threshold_seconds=1.0,
        observed_p95_seconds=4.0,
        request_rate=None,
        replicas=(Replica("w1", "c", cpu_utilization_ratio=None),),
        workers=(Worker("w1", available=True),),
    )


def _covered() -> ViolationState:
    return ViolationState(
        service_id="svc",
        threshold_seconds=1.0,
        observed_p95_seconds=4.0,
        request_rate=10.0,
        replicas=(Replica("w1", "c", cpu_utilization_ratio=0.5),),
        workers=(Worker("w1", available=True),),
        serving_capacity={("w1", "c"): 2.0},
    )


GOOD = json.dumps({
    "root_cause": "ingress contention on the shared gateway",
    "evidence": "p95 rose while replica CPU stayed below 50%",
    "ca_types": ["scale_out"],
})


def test_a_covered_violation_never_calls_the_llm():
    client = ScriptedLLM([GOOD])
    decision = escalation.select_ca_types(_covered(), client)
    assert decision.path is escalation.Path.PROFILE
    assert client.calls == 0
    assert CAType.SCALE_OUT in decision.ca_types


def test_an_uncovered_violation_calls_the_llm():
    client = ScriptedLLM([GOOD])
    decision = escalation.select_ca_types(_uncovered(), client)
    assert decision.path is escalation.Path.LLM
    assert client.calls == 1
    assert decision.ca_types == (CAType.SCALE_OUT,)


def test_an_uncovered_violation_without_a_client_is_not_guessed():
    decision = escalation.select_ca_types(_uncovered(), None)
    assert decision.path is escalation.Path.REJECTED
    assert decision.ca_types == ()


@pytest.mark.parametrize("raw", [
    "not json",
    json.dumps({"evidence": "e", "ca_types": ["scale_out"]}),
    json.dumps({"root_cause": "r", "evidence": "e", "ca_types": []}),
    json.dumps({"root_cause": "r", "evidence": "e", "ca_types": ["reboot_the_rack"]}),
    json.dumps({"root_cause": "  ", "evidence": "e", "ca_types": ["scale_out"]}),
])
def test_malformed_responses_are_rejected_not_repaired(raw):
    with pytest.raises(InvalidLLMResponse):
        validate(raw)


def test_a_rejected_response_still_counts_as_a_call():
    """The inference ran, so the ledger must be able to charge it."""
    client = ScriptedLLM(['{"root_cause": "x"}'])
    decision = escalation.select_ca_types(_uncovered(), client)
    assert decision.path is escalation.Path.REJECTED
    assert decision.called_llm is True
    assert decision.rejection_reason


def test_the_prompt_carries_only_the_hosting_workers():
    """Bounded context is the lever on escalation cost (Finding 1)."""
    state = ViolationState(
        service_id="svc", threshold_seconds=1.0, observed_p95_seconds=4.0,
        request_rate=None,
        replicas=(Replica("w1", "c"),),
        workers=(Worker("w1"), Worker("w2"), Worker("w3")),
    )
    client = ScriptedLLM([GOOD])
    escalation.select_ca_types(state, client)
    prompt = build_prompt(threshold_seconds=1.0, evidence="e",
                          service_metrics={}, worker_metrics={"w1": {}})
    assert "w2" not in prompt and "w3" not in prompt


def test_an_unreachable_model_ends_one_recovery_not_the_run():
    """A long unattended run must survive a model that stops answering."""

    class Broken:
        def complete(self, prompt):
            raise ConnectionRefusedError("ollama is down")

    decision = escalation.select_ca_types(_uncovered(), Broken())
    assert decision.path is escalation.Path.REJECTED
    assert decision.called_llm is True
    assert "ConnectionRefusedError" in decision.rejection_reason


def test_a_truncated_response_is_named_as_truncated():
    """A budget that is too small must not read as a model that cannot answer.

    One evaluation rejected every escalation and recorded the always-LLM
    baseline as recovering nothing, because generation stopped at a 256-token
    budget and the JSON never closed. The cause and the remedy are different
    from a well-formed answer that says the wrong thing, so the failure is
    reported separately.
    """
    import pytest

    from ecocontinuum.llm import (
        InvalidLLMResponse, TruncatedLLMResponse, validate,
    )

    truncated = '{"root_cause": "replica shortfall", "evidence": "rate exceeds'
    with pytest.raises(TruncatedLLMResponse) as exc:
        validate(truncated, {"done_reason": "length", "eval_count": 256,
                             "num_predict": 256})
    assert "budget" in str(exc.value)
    # Still an InvalidLLMResponse, so existing handling keeps working.
    assert isinstance(exc.value, InvalidLLMResponse)


def test_a_complete_answer_is_accepted_when_generation_stopped_normally():
    import json

    from ecocontinuum.llm import validate

    good = json.dumps({"root_cause": "replica shortfall",
                       "evidence": "rate exceeds profiled capacity",
                       "ca_types": ["scale_out"]})
    response = validate(good, {"done_reason": "stop", "eval_count": 40,
                               "num_predict": 512})
    assert response.ca_types
