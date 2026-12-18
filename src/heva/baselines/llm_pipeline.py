"""An extract-then-verify LLM pipeline, after the workflows of Zhao et al. (2026, 2027).

Those studies measure the eight CVF values in online reviews with LLM agents: one agent
extracts each value's evidence from a text, a second checks it, and a value counts only
if some evidence survives. Here the same design runs on HEVA's gold data:

1. **Extraction agent**: the model first writes a short chain-of-thought reasoning about
   which values the text expresses, then lists them, each with evidence passages copied
   from the text. Three fixed training sentences with gold spans are the examples, as in
   Zhao et al. (2027).
2. **Verbatim check** (code): evidence that does not occur in the text, ignoring
   whitespace and case, is removed ("hallucination filtering").
3. **Verification agent**: given the text and the remaining evidence, the model keeps or
   drops each passage against its value's definition ("relevance validation").

Every stage is scored, so one run shows what the verbatim check and the verification
agent each add. T2 scores the evidence as spans, and T1 the values with surviving evidence.
The reasoning is written into the answer (a ``reasoning`` field before the evidence), not
produced by the model's native reasoning mode, which took minutes per sentence for a 9B
model on one GPU. Both agents decode greedily, as the plain LLM baselines do.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import asdict
from pathlib import Path

from .labels import VALUES, encode_values, normalize_value
from .llm import (
    FRAMEWORK,
    AnswerCache,
    LLMConfig,
    align_span,
    bio_spans_text,
    chat_ollama,
    detokenize,
    place_spans,
    score_predictions,
    write_run,
)
from .training_io import new_run_dir

STAGES = ("extract", "verbatim", "verified")
PIPELINE_SHOTS = 3
EXTRACT_OPTIONS = {"temperature": 0.0, "num_predict": 1024}
VERIFY_OPTIONS = {"temperature": 0.0, "num_predict": 1024}

EXTRACT_TASK = (
    "\n\nTask: read a text about a heritage place. Decide which of the eight values it "
    "expresses and, for each, extract the evidence: passages copied exactly from the text, "
    "in its original language, that show what is valued and why it matters. A text may "
    "express several values, or none. First reason briefly, in at most 100 words, about "
    "which values the text expresses, checking each against its definition. Answer in "
    'JSON as {"reasoning": "...", "evidence": [{"value": "...", "text": "..."}]}, using '
    "only the eight value names above, with an empty evidence list if the text expresses "
    "no value. In the reasoning, mark passages with single quotes (‘...’), never with "
    "double quotes."
)

VERIFY_TASK = (
    "\n\nTask: you are given a text about a heritage place and numbered candidate evidence "
    "passages from it, each with a value. For each candidate, decide whether the passage "
    "really expresses that value according to the value's definition, in the context of "
    'the text. Answer in JSON as {"decisions": [{"id": 1, "keep": true}, ...]}, with one '
    "decision per candidate."
)

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "evidence": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "value": {"type": "string", "enum": list(VALUES)},
                    "text": {"type": "string"},
                },
                "required": ["value", "text"],
            },
        }
    },
    "required": ["reasoning", "evidence"],
}

VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "keep": {"type": "boolean"}},
                "required": ["id", "keep"],
            },
        }
    },
    "required": ["decisions"],
}


# --- Examples and prompts -----------------------------------------------------------------


def choose_pipeline_shots(t2_train: list, excluded_texts: set[str], seed: int) -> list:
    """Three T2 training sentences with gold spans, one each for social, economic and
    historic value, the three most frequent in T2.

    Sentences whose text is in ``excluded_texts`` (the validation and test texts) are
    skipped, since T1 and T2 are split separately and share the highlighted sentences.
    """
    rng = random.Random(seed)
    shots = []
    for value in ("social", "economic", "historic"):
        candidates = sorted(
            (e for e in t2_train
             if e.values == (value,) and 8 <= len(e.tokens) <= 35
             and _key(detokenize(e.tokens)) not in excluded_texts
             and e not in shots),
            key=lambda e: e.example_id,
        )
        if candidates:
            shots.append(rng.choice(candidates))
    return shots


def _key(text: str) -> str:
    return "".join(text.split()).lower()


def example_text(task: str, example) -> str:
    return example.text if task == "t1" else detokenize(example.tokens)


def shot_reasoning(evidence: list[dict]) -> str:
    """A brief reasoning for an example, built from its gold spans only.

    Passages are marked with typographic single quotes, which need no escaping in JSON,
    since a double quote the model forgets to escape would end the answer early.
    """
    parts = [f'\u2018{item["text"]}\u2019 shows {item["value"]} value' for item in evidence]
    values = sorted({item["value"] for item in evidence})
    return (" and ".join(parts) + ", which matches its definition. "
            f"No value other than {' and '.join(values)} is expressed.")


def extract_messages(text: str, shots: list) -> list[dict]:
    chat = [{"role": "system", "content": FRAMEWORK + EXTRACT_TASK}]
    for shot in shots:
        evidence = [{"value": span["value"], "text": span["text"]} for span in bio_spans_text(shot)]
        answer = {"reasoning": shot_reasoning(evidence), "evidence": evidence}
        chat.append({"role": "user", "content": f"Text: {detokenize(shot.tokens)}"})
        chat.append({"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)})
    chat.append({"role": "user", "content": f"Text: {text}"})
    return chat


def verify_messages(text: str, candidates: list[dict]) -> list[dict]:
    listed = "\n".join(
        f'{index}. [{candidate["value"]}] "{candidate["text"]}"'
        for index, candidate in enumerate(candidates, 1)
    )
    return [
        {"role": "system", "content": FRAMEWORK + VERIFY_TASK},
        {"role": "user", "content": f"Text: {text}\n\nCandidates:\n{listed}"},
    ]


# --- Stages ---------------------------------------------------------------------------------


def parse_evidence(answer: str) -> tuple[list[dict], bool]:
    """Evidence items with a known value and non-empty text, and whether the JSON was valid."""
    try:
        items = json.loads(answer).get("evidence", [])
    except (json.JSONDecodeError, AttributeError):
        return [], False
    evidence = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        value = normalize_value(str(item.get("value", "")))
        text = str(item.get("text", "")).strip()
        if value is not None and text:
            evidence.append({"value": value, "text": text})
    return evidence, True


def verbatim(task: str, example, evidence: list[dict]) -> list[dict]:
    """The evidence that occurs in the text, ignoring whitespace and case."""
    if task == "t2":
        return [item for item in evidence if align_span(example.tokens, item["text"]) is not None]
    text = _key(example.text)
    return [item for item in evidence if _key(item["text"]) in text]


def apply_decisions(candidates: list[dict], answer: str) -> tuple[list[dict], dict[str, int]]:
    """Keep the candidates the verifier kept. A candidate it gave no decision for is kept,
    so a malformed answer cannot remove evidence by itself; such cases are counted."""
    counts = {"dropped": 0, "undecided": 0, "invalid_json": 0}
    try:
        decisions = json.loads(answer).get("decisions", [])
    except (json.JSONDecodeError, AttributeError):
        counts["invalid_json"] = 1
        counts["undecided"] = len(candidates)
        return list(candidates), counts
    keep = {}
    for decision in decisions if isinstance(decisions, list) else []:
        if isinstance(decision, dict) and isinstance(decision.get("id"), int):
            keep.setdefault(decision["id"], bool(decision.get("keep", True)))
    kept = []
    for index, candidate in enumerate(candidates, 1):
        if index not in keep:
            counts["undecided"] += 1
            kept.append(candidate)
        elif keep[index]:
            kept.append(candidate)
        else:
            counts["dropped"] += 1
    return kept, counts


def values_of(evidence: list[dict]) -> list[str]:
    present = {item["value"] for item in evidence}
    return [value for value in VALUES if value in present]


# --- Run ------------------------------------------------------------------------------------


def _cached(cache: AnswerCache, config: LLMConfig, chat, schema, think, options, ask) -> dict:
    key = AnswerCache.key(config, chat, think, options)
    stored = cache.get(key)
    if stored is not None:
        return json.loads(stored)
    reply = ask(config, chat, schema, think=think, options=options)
    cache.put(key, json.dumps(reply, ensure_ascii=False))
    return reply


def run_pipeline(
    task: str,
    parts: dict[str, list],
    t2_train: list,
    report,
    config: LLMConfig,
    output_dir: Path,
    cache_path: Path,
    ask=chat_ollama,
) -> Path:
    """Run the three stages on ``config.split``, score every stage and write a run folder."""
    examples = parts[config.split]
    # Skip the texts of both evaluation partitions, so that the test and validation runs
    # of a configuration see the same examples.
    excluded = {_key(example_text(task, example))
                for name in ("validation", "test") for example in parts[name]}
    shots = choose_pipeline_shots(t2_train, excluded, config.seed)
    cache = AnswerCache(cache_path)
    rows, started = [], time.time()
    for index, example in enumerate(examples, 1):
        text = example_text(task, example)
        extracted = _cached(cache, config, extract_messages(text, shots), EXTRACT_SCHEMA,
                            False, EXTRACT_OPTIONS, ask)
        evidence, valid = parse_evidence(extracted["content"])
        found = verbatim(task, example, evidence)
        verified, decisions = found, {"dropped": 0, "undecided": 0, "invalid_json": 0}
        verifier = None
        if found:
            verifier = _cached(cache, config, verify_messages(text, found), VERIFY_SCHEMA,
                               False, VERIFY_OPTIONS, ask)
            verified, decisions = apply_decisions(found, verifier["content"])
        rows.append({
            "example": example,
            "stages": {"extract": evidence, "verbatim": found, "verified": verified},
            "valid_json": valid,
            "decisions": decisions,
            "extract_answer": extracted["content"],
            "verify_answer": verifier["content"] if verifier else None,
        })
        if index % 10 == 0 or index == len(examples):
            print(f"[pipeline {task.upper()} {config.model}] {index}/{len(examples)} "
                  f"({time.time() - started:.0f}s)", flush=True)

    metrics: dict = {}
    if task == "t1":
        gold = [encode_values(row["example"].values) for row in rows]
    else:
        gold = [list(row["example"].tags) for row in rows]
    for stage in STAGES:
        if task == "t1":
            predicted = [encode_values(values_of(row["stages"][stage])) for row in rows]
        else:
            predicted = [place_spans(row["example"].tokens, row["stages"][stage])[0] for row in rows]
        metrics.update(score_predictions(task, examples, gold, predicted, stage))
    metrics["evidence_items"] = {stage: sum(len(row["stages"][stage]) for row in rows)
                                 for stage in STAGES}
    metrics["invalid_extract_answers"] = sum(not row["valid_json"] for row in rows)
    metrics["verifier"] = {name: sum(row["decisions"][name] for row in rows)
                           for name in ("dropped", "undecided", "invalid_json")}

    run_dir = new_run_dir(output_dir, task)
    config_json = {
        **asdict(config), "task": task, "kind": "llm-pipeline", "shots": PIPELINE_SHOTS,
        "extract_options": EXTRACT_OPTIONS, "verify_options": VERIFY_OPTIONS,
    }
    write_run(run_dir, config_json, report, parts, shots, metrics, config.split,
              (_prediction_row(task, row) for row in rows))
    return run_dir


def _prediction_row(task: str, row: dict) -> dict:
    """The verified stage as ``predicted``, in the encoder runs' format, plus every stage."""
    example = row["example"]
    stages = row["stages"]
    common = {
        "id": example.example_id, "collection": example.collection,
        "evidence": stages, "decisions": row["decisions"],
        "extract_answer": row["extract_answer"],
        "verify_answer": row["verify_answer"],
    }
    if task == "t1":
        values = values_of(stages["verified"])
        return {**common, "source": example.source, "text": example.text,
                "gold": list(example.values), "predicted": values,
                "probabilities": {value: float(value in values) for value in VALUES}}
    tags = place_spans(example.tokens, stages["verified"])[0]
    return {**common, "tokens": list(example.tokens), "gold": list(example.tags),
            "predicted": tags, "predicted_argmax": tags}
