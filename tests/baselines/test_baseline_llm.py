"""LLM baselines: prompts, answer parsing and span alignment, with a fake model."""

from __future__ import annotations

import json
from pathlib import Path

from heva.baselines.corpus import LoadReport, T1Example, T2Example
from heva.baselines.labels import VALUES
from heva.baselines.llm import (
    LLMConfig,
    align_span,
    bio_spans_text,
    choose_shots,
    detokenize,
    messages,
    parse_values,
    run_llm,
    spans_to_tags,
)

TOKENS = ("Het", "pand", "aan", "de", "Kalverstraat", "is", "een", "rijksmonument", ".")


def test_detokenize_attaches_punctuation() -> None:
    assert detokenize(("A", "(", "fine", ")", "hall", ",", "1912", ".")) == "A (fine) hall, 1912."


def test_align_span_ignores_spaces_and_case() -> None:
    assert align_span(TOKENS, "de Kalverstraat") == (3, 5)
    assert align_span(TOKENS, "rijksmonument.") == (7, 9)
    assert align_span(TOKENS, "HET PAND") == (0, 2)
    assert align_span(TOKENS, "Rokin") is None
    assert align_span(TOKENS, "  ") is None
    # Line-break tokens inside a sentence are skipped, and fall inside a span that spans them.
    broken = ("De", "glasgevel", "in", " \n ", "Rotterdam", ".")
    assert align_span(broken, "glasgevel in Rotterdam") == (1, 5)
    assert detokenize(broken) == "De glasgevel in Rotterdam."


def test_spans_to_tags_drops_overlaps_unaligned_and_invalid_values() -> None:
    answer = json.dumps({"spans": [
        {"text": "een rijksmonument", "value": "historic"},
        {"text": "rijksmonument", "value": "political"},
        {"text": "Rokin", "value": "social"},
        {"text": "Het pand", "value": "attribute"},
        {"text": "Kalverstraat", "value": "Aesthetic"},
    ]})

    tags, counts = spans_to_tags(TOKENS, answer)

    assert tags == ["O", "O", "O", "O", "B-aesthetical", "O", "B-historic", "I-historic", "O"]
    assert counts == {"spans": 5, "unaligned": 1, "overlapping": 1, "invalid_value": 1,
                      "invalid_json": 0}
    assert spans_to_tags(TOKENS, "not json")[1]["invalid_json"] == 1


def test_parse_values_keeps_known_values_in_framework_order() -> None:
    assert parse_values('{"values": ["historic", "Social", "beauty"]}') == (
        ["social", "historic"], True)
    assert parse_values("[") == ([], False)


def test_bio_spans_text_round_trips_through_alignment() -> None:
    example = T2Example("x", TOKENS, ("O", "O", "O", "B-social", "I-social", "O", "B-historic",
                                      "I-historic", "O"), "d", "c")

    spans = bio_spans_text(example)
    tags, _ = spans_to_tags(TOKENS, json.dumps({"spans": spans}))

    assert spans == [{"text": "de Kalverstraat", "value": "social"},
                     {"text": "een rijksmonument", "value": "historic"}]
    assert tuple(tags) == example.tags


def _t1_examples(count: int = 40) -> list[T1Example]:
    return [
        T1Example(f"t{index}", f"text number {index} about the old market hall",
                  () if index % 9 == 8 else (VALUES[index % len(VALUES)],), "s", "d", "c")
        for index in range(count)
    ]


def test_choose_shots_is_seeded_and_adds_an_empty_example_for_t1() -> None:
    train = _t1_examples()

    shots = choose_shots("t1", train, 8, seed=13)

    assert shots == choose_shots("t1", train, 8, seed=13)
    assert sorted(value for shot in shots for value in shot.values) == sorted(VALUES)
    assert sum(1 for shot in shots if not shot.values) == 1
    assert choose_shots("t1", train, 0, seed=13) == []
    chat = messages("t1", train[0], shots)
    assert [m["role"] for m in chat[:3]] == ["system", "user", "assistant"]
    assert len(chat) == 2 + 2 * len(shots)


def test_run_llm_scores_and_caches_answers(tmp_path: Path) -> None:
    examples = _t1_examples()
    parts = {"train": examples[:30], "validation": examples[30:33], "test": examples[33:]}
    calls = []

    def fake(config, chat, schema):
        calls.append(chat)
        return json.dumps({"values": ["social"]})

    config = LLMConfig(model="fake", shots=2)
    cache = tmp_path / "cache.jsonl"
    run_dir = run_llm("t1", parts, LoadReport(), config, tmp_path / "out", cache, ask=fake)

    metrics = json.loads((run_dir / "metrics.json").read_text())
    rows = [json.loads(line) for line in (run_dir / "test_predictions.jsonl").read_text().splitlines()]
    assert len(calls) == len(parts["test"])
    assert metrics["invalid_answers"] == 0
    assert all(row["predicted"] == ["social"] for row in rows)
    assert rows[0]["probabilities"]["social"] == 1.0

    run_llm("t1", parts, LoadReport(), config, tmp_path / "out2", cache, ask=fake)
    assert len(calls) == len(parts["test"])  # every answer came from the cache


def test_chat_ollama_retries_a_crashed_runner_but_not_a_bad_request(monkeypatch) -> None:
    import io
    import urllib.error

    from heva.baselines import llm

    calls: list[int] = []

    def failing_then_answering(codes):
        def urlopen(request, timeout):
            calls.append(1)
            if len(calls) <= len(codes):
                raise urllib.error.HTTPError(request.full_url, codes[len(calls) - 1], "x", {}, None)
            return io.BytesIO(json.dumps({"message": {"content": "{}"}}).encode())
        return urlopen

    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(llm, "_requests_since_unload", 0)
    config = LLMConfig(model="m", shots=0)

    monkeypatch.setattr(llm.urllib.request, "urlopen", failing_then_answering([500, 500]))
    assert llm.chat_ollama(config, [], {})["content"] == "{}"
    assert len(calls) == 3

    calls.clear()
    monkeypatch.setattr(llm.urllib.request, "urlopen", failing_then_answering([400]))
    try:
        llm.chat_ollama(config, [], {})
    except urllib.error.HTTPError as error:
        assert error.code == 400
    else:
        raise AssertionError("a bad request must not be retried")
    assert len(calls) == 1


def test_chat_ollama_unloads_the_model_every_few_requests(monkeypatch) -> None:
    import io

    from heva.baselines import llm

    urls: list[str] = []

    def urlopen(request, timeout):
        urls.append(request.full_url.rsplit("/", 1)[-1])
        return io.BytesIO(json.dumps({"message": {"content": "{}"}}).encode())

    monkeypatch.setattr(llm.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(llm, "UNLOAD_EVERY", 2)
    monkeypatch.setattr(llm, "_requests_since_unload", 0)
    for _ in range(5):
        llm.chat_ollama(LLMConfig(model="m", shots=0), [], {})
    assert urls == ["chat", "chat", "generate", "chat", "chat", "generate", "chat"]
