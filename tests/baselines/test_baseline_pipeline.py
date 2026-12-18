"""The extract-then-verify pipeline, with a fake model playing both agents."""

from __future__ import annotations

import json
from pathlib import Path

from heva.baselines.corpus import LoadReport, T1Example, T2Example
from heva.baselines.llm import LLMConfig
from heva.baselines.llm_pipeline import (
    VERIFY_TASK,
    apply_decisions,
    choose_pipeline_shots,
    parse_evidence,
    run_pipeline,
    verbatim,
)

TOKENS = ("Het", "warenhuis", "is", "een", "geliefd", "monument", "in", "de", "stad", ".")


def _t2(example_id: str, value: str, tokens=TOKENS) -> T2Example:
    tags = ["O"] * len(tokens)
    tags[1:3] = [f"B-{value}", f"I-{value}"]
    return T2Example(example_id, tuple(tokens), tuple(tags), "doc", "c")


def test_parse_evidence_keeps_known_values_with_text() -> None:
    answer = json.dumps({"evidence": [
        {"value": "Aesthetic", "text": "geliefd monument"},
        {"value": "beauty", "text": "stad"},
        {"value": "social", "text": "  "},
    ]})

    assert parse_evidence(answer) == ([{"value": "aesthetical", "text": "geliefd monument"}], True)
    assert parse_evidence("{") == ([], False)


def test_verbatim_check_works_on_tokens_and_on_raw_text() -> None:
    evidence = [{"value": "social", "text": "Geliefd  monument"},
                {"value": "economic", "text": "winkelstraat"}]
    t1 = T1Example("a", "Het warenhuis is een geliefd monument.", (), "s", "d", "c")

    assert verbatim("t2", _t2("x", "social"), evidence) == evidence[:1]
    assert verbatim("t1", t1, evidence) == evidence[:1]


def test_apply_decisions_keeps_undecided_and_invalid() -> None:
    candidates = [{"value": "social", "text": "a"}, {"value": "age", "text": "b"},
                  {"value": "economic", "text": "c"}]

    kept, counts = apply_decisions(
        candidates, json.dumps({"decisions": [{"id": 1, "keep": True}, {"id": 2, "keep": False}]}))

    assert kept == [candidates[0], candidates[2]]
    assert counts == {"dropped": 1, "undecided": 1, "invalid_json": 0}
    assert apply_decisions(candidates, "nope") == (
        candidates, {"dropped": 0, "undecided": 3, "invalid_json": 1})


def test_shots_skip_sentences_of_the_scored_partition() -> None:
    train = [_t2(f"s{i}", value, TOKENS + (str(i),))
             for i, value in enumerate(["social", "economic", "historic", "social"])]
    excluded = {"hetwarenhuisiseengeliefdmonumentindestad.0"}

    shots = choose_pipeline_shots(train, excluded, seed=13)

    assert [shot.values for shot in shots] == [("social",), ("economic",), ("historic",)]
    assert shots[0].example_id == "s3"


def test_test_and_validation_runs_share_their_shots(tmp_path: Path) -> None:
    # T1 and T2 are split separately, so a T2 training sentence can be a T1 validation text.
    # It is skipped in every run, so both runs use the same examples.
    train = [_t2(f"s{i}", value, TOKENS + (str(i),))
             for i, value in enumerate(["social", "economic", "historic"])]
    validation = T1Example("v", "Het warenhuis is een geliefd monument in de stad. 0",
                           ("social",), "s", "d", "c")
    test = T1Example("t", "Een andere tekst.", (), "s", "d", "c")
    parts = {"train": [test], "validation": [validation], "test": [test]}

    def fake(config, chat, schema, think=False, options=None):
        return {"content": json.dumps({"reasoning": "", "evidence": []}), "thinking": ""}

    shots = {}
    for split in ("test", "validation"):
        run_dir = run_pipeline("t1", parts, train, LoadReport(),
                               LLMConfig(model="fake", split=split), tmp_path / split,
                               tmp_path / "cache.jsonl", ask=fake)
        shots[split] = json.loads((run_dir / "shots.json").read_text())

    assert shots["test"] == shots["validation"] == ["s1", "s2"]


def test_run_pipeline_scores_every_stage(tmp_path: Path) -> None:
    train = [_t2(f"s{i}", value, TOKENS + (str(i),))
             for i, value in enumerate(["social", "economic", "historic"])]
    test = [_t2("t1", "social"), _t2("t2", "age")]
    parts = {"train": train, "validation": test[:1], "test": test}
    calls = []

    def fake(config, chat, schema, think=False, options=None):
        calls.append(think)
        if chat[0]["content"].endswith(VERIFY_TASK):
            # Keep the first candidate, drop the rest.
            count = chat[-1]["content"].count("\n") - 2
            decisions = [{"id": 1, "keep": True}] + [
                {"id": i, "keep": False} for i in range(2, count + 2)]
            return {"content": json.dumps({"decisions": decisions}), "thinking": ""}
        return {"content": json.dumps({"reasoning": "brief", "evidence": [
            {"value": "social", "text": "warenhuis is"},      # right
            {"value": "age", "text": "monument"},             # verified away
            {"value": "economic", "text": "Kalverstraat"},    # not in the text
        ]}), "thinking": ""}

    run_dir = run_pipeline("t2", parts, train, LoadReport(), LLMConfig(model="fake"),
                           tmp_path / "out", tmp_path / "cache.jsonl", ask=fake)

    metrics = json.loads((run_dir / "metrics.json").read_text())
    assert metrics["evidence_items"] == {"extract": 6, "verbatim": 4, "verified": 2}
    assert metrics["verifier"]["dropped"] == 2
    # Each sentence keeps one social span; only the first sentence's gold value is social.
    assert metrics["verified"]["micro"]["f1"] == 0.5
    # The two sentences share their text, so the second is answered from the cache.
    # Neither agent uses the model's native reasoning mode.
    assert calls == [False, False]
    rows = [json.loads(line) for line in (run_dir / "test_predictions.jsonl").read_text().splitlines()]
    assert rows[0]["predicted"][1:3] == ["B-social", "I-social"]
    assert json.loads(rows[0]["extract_answer"])["reasoning"] == "brief"

    run_pipeline("t2", parts, train, LoadReport(), LLMConfig(model="fake"),
                 tmp_path / "out2", tmp_path / "cache.jsonl", ask=fake)
    assert len(calls) == 2  # all answers came from the cache


def test_example_reasoning_comes_from_gold_spans_only() -> None:
    from heva.baselines.llm_pipeline import shot_reasoning

    reasoning = shot_reasoning([{"value": "social", "text": "a meeting place"}])

    assert reasoning == ("\u2018a meeting place\u2019 shows social value, which matches its "
                         "definition. No value other than social is expressed.")
