"""LLM baselines for T1 and T2: open-weight models prompted through a local Ollama server.

The model gets the eight CVF definitions and, for few-shot runs, one training example per
value. T1 answers with the values a text expresses; T2 answers with spans copied from
the sentence, which are aligned back to its tokens and written as BIO tags. Predictions
are saved in the format of the encoder runs, so ``metrics`` and ``significance`` score
both alike. Answers are cached per prompt, so an interrupted run resumes where it stopped.

No torch is needed: Ollama runs the model, and the standard library talks to it.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

from .labels import VALUES, encode_values, normalize_value
from .metrics import (
    bio_spans,
    multilabel_scores,
    overlap_span_scores,
    scores_by_collection,
    span_scores,
    t2_all_scores,
    token_scores,
)
from .splits import split_summary
from .training_io import new_run_dir, write_json, write_jsonl

# The CVF values and their definitions, as in Section 3.1 of the paper.
DEFINITIONS = {
    "social": "Beliefs, memories, identity, place attachment and social status associated "
              "with the place.",
    "economic": "Its past, present or potential use, including tourism, and representation "
                "of wealth.",
    "political": "Its role in education, policy and management, spreading cultural "
                 "awareness, and as a symbol of power.",
    "historic": "Testimony of past events, styles, concepts and civilisations, and a source "
                "of knowledge about the past.",
    "aesthetical": "An original, creative or representative work of art or architecture.",
    "scientific": "The craftsmanship, techniques, materials and conceptual intentions it "
                  "embodies.",
    "age": "The passage of time, seen in period workmanship, the memory of past generations "
           "and patina.",
    "ecological": "Harmony with its environment, ecological design and reusable resources.",
}

FRAMEWORK = (
    "You are an expert in heritage conservation. Heritage values are the reasons why a "
    "place, object or practice is considered worth conserving. The Cultural Value "
    "Framework distinguishes eight values, which are not mutually exclusive:\n"
    + "\n".join(f"- {value}: {definition}" for value, definition in DEFINITIONS.items())
)

T1_TASK = (
    "\n\nTask: read a text about a heritage place and list every value it expresses. "
    "A text may express several values, or none. Answer in JSON as "
    '{"values": [...]}, using only the eight value names above.'
)

T2_TASK = (
    "\n\nTask: read a sentence about a heritage place and mark each passage that expresses "
    "a value, i.e. what is valued and why it matters. Copy each passage exactly as it "
    "appears in the sentence, in its original language, and give its value. Passages do "
    "not overlap. Answer in JSON as "
    '{"spans": [{"text": "...", "value": "..."}]}, using only the eight value names above.'
)

T1_SCHEMA = {
    "type": "object",
    "properties": {"values": {"type": "array", "items": {"type": "string", "enum": list(VALUES)}}},
    "required": ["values"],
}

T2_SCHEMA = {
    "type": "object",
    "properties": {
        "spans": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "value": {"type": "string", "enum": list(VALUES)},
                },
                "required": ["text", "value"],
            },
        }
    },
    "required": ["spans"],
}

NO_SPACE_BEFORE = {".", ",", ";", ":", "!", "?", ")", "]", "%", "'s"}
NO_SPACE_AFTER = {"(", "["}


@dataclass
class LLMConfig:
    model: str = "qwen3.5:9b"
    shots: int = 0  # 0 for zero-shot; otherwise one training example per value
    seed: int = 13
    temperature: float = 0.0
    context_length: int = 8192
    host: str = "http://localhost:11434"
    split: str = "test"  # the partition that is predicted and scored
    test_collection: str | None = None


# --- Prompts ------------------------------------------------------------------------------


def detokenize(tokens) -> str:
    """A readable sentence from tokens; spans are aligned without spaces, so any is fine."""
    words = [token for token in tokens if token.strip()]  # line breaks are tokens too
    text = ""
    for index, word in enumerate(words):
        if index and word not in NO_SPACE_BEFORE and words[index - 1] not in NO_SPACE_AFTER:
            text += " "
        text += word
    return text


def bio_spans_text(example) -> list[dict]:
    """The spans of a T2 example as ``{"text", "value"}``, in sentence order."""
    return [{"text": detokenize(example.tokens[start:end]), "value": value}
            for start, end, value in sorted(bio_spans(example.tags))]


def choose_shots(task: str, train: list, count: int, seed: int) -> list:
    """Up to ``count`` training examples, one per value in turn, preferring short ones.

    T1 also gets one example without a value, so the model sees that the answer may be
    empty. The choice is seeded, so every run of a configuration sees the same examples.
    """
    if count <= 0:
        return []
    rng = random.Random(seed)
    length = (lambda e: len(e.text.split())) if task == "t1" else (lambda e: len(e.tokens))
    pool = [e for e in train if 5 <= length(e) <= 40]
    shots, used = [], set()
    for value in (VALUES * count)[:count]:
        candidates = [e for e in pool if e.example_id not in used and value in e.values
                      and len(e.values) == 1]
        if not candidates:
            continue
        choice = rng.choice(sorted(candidates, key=lambda e: e.example_id))
        shots.append(choice)
        used.add(choice.example_id)
    if task == "t1":
        empty = sorted((e for e in pool if not e.values), key=lambda e: e.example_id)
        if empty:
            shots.append(rng.choice(empty))
    rng.shuffle(shots)
    return shots


def user_text(task: str, example) -> str:
    if task == "t1":
        return f"Text: {example.text}"
    return f"Sentence: {detokenize(example.tokens)}"


def answer_text(task: str, example) -> str:
    if task == "t1":
        return json.dumps({"values": list(example.values)}, ensure_ascii=False)
    return json.dumps({"spans": bio_spans_text(example)}, ensure_ascii=False)


def messages(task: str, example, shots: list) -> list[dict]:
    chat = [{"role": "system", "content": FRAMEWORK + (T1_TASK if task == "t1" else T2_TASK)}]
    for shot in shots:
        chat.append({"role": "user", "content": user_text(task, shot)})
        chat.append({"role": "assistant", "content": answer_text(task, shot)})
    chat.append({"role": "user", "content": user_text(task, example)})
    return chat


# --- Answers ------------------------------------------------------------------------------


def parse_values(answer: str) -> tuple[list[str], bool]:
    """The values named in a T1 answer, and whether the answer was valid JSON."""
    try:
        names = json.loads(answer).get("values", [])
    except (json.JSONDecodeError, AttributeError):
        return [], False
    values = {normalize_value(str(name)) for name in names if isinstance(name, str)}
    return [value for value in VALUES if value in values], True


def align_span(tokens, text: str) -> tuple[int, int] | None:
    """The token range ``(start, end)`` whose characters, ignoring spaces, match ``text``.

    The first match wins, and a case-insensitive match is tried after an exact one.
    Whitespace inside tokens, such as line-break tokens, is ignored too.
    """
    needle = "".join(text.split())
    if not needle:
        return None
    tokens = ["".join(token.split()) for token in tokens]
    joined = "".join(tokens)
    position = joined.find(needle)
    if position < 0:
        position = joined.lower().find(needle.lower())
    if position < 0:
        return None
    end, offset, start_token, end_token = position + len(needle), 0, None, None
    for index, token in enumerate(tokens):
        token_start, offset = offset, offset + len(token)
        if start_token is None and offset > position:
            start_token = index
        if token_start < end:
            end_token = index + 1
    return start_token, end_token


def spans_to_tags(tokens, answer: str) -> tuple[list[str], dict[str, int]]:
    """BIO tags from a T2 answer, with counts of spans that could not be used."""
    try:
        spans = json.loads(answer).get("spans", [])
    except (json.JSONDecodeError, AttributeError):
        tags, counts = place_spans(tokens, [])
        counts["invalid_json"] = 1
        return tags, counts
    return place_spans(tokens, spans if isinstance(spans, list) else [])


def place_spans(tokens, spans: list) -> tuple[list[str], dict[str, int]]:
    """BIO tags from ``{"text", "value"}`` spans, with counts of spans that could not be used.

    Spans are placed in order; one that overlaps a placed span is dropped, since BIO
    gives each word one value, as in the gold data.
    """
    tags = ["O"] * len(tokens)
    counts = {"spans": 0, "unaligned": 0, "overlapping": 0, "invalid_value": 0, "invalid_json": 0}
    for span in spans:
        if not isinstance(span, dict):
            continue
        counts["spans"] += 1
        value = normalize_value(str(span.get("value", "")))
        if value is None:
            counts["invalid_value"] += 1
            continue
        found = align_span(tokens, str(span.get("text", "")))
        if found is None:
            counts["unaligned"] += 1
            continue
        start, end = found
        if any(tag != "O" for tag in tags[start:end]):
            counts["overlapping"] += 1
            continue
        tags[start:end] = [f"B-{value}"] + [f"I-{value}"] * (end - start - 1)
    return tags, counts


# --- Ollama -------------------------------------------------------------------------------


def ask_ollama(config: LLMConfig, chat: list[dict], schema: dict) -> str:
    """The model's JSON answer, without reasoning, at the configured temperature."""
    return chat_ollama(config, chat, schema)["content"]


# Seconds to wait before each retry of a failed Ollama request.
RETRY_WAITS = (15, 60, 120)
# Ollama's MLX runner (0.40.21) grows by about 1 GB a minute under steady requests until
# macOS runs out of memory and kills it. Unloading the model every UNLOAD_EVERY requests frees
# that memory; the next request reloads it in a few seconds.
UNLOAD_EVERY = 50
_requests_since_unload = 0


def unload_ollama(config: LLMConfig) -> None:
    """Ask Ollama to unload the model now. Best effort: a failure here is not an error."""
    request = urllib.request.Request(
        f"{config.host}/api/generate",
        data=json.dumps({"model": config.model, "keep_alive": 0}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            response.read()
    except OSError:
        pass


def chat_ollama(
    config: LLMConfig, chat: list[dict], schema: dict, think: bool = False,
    options: dict | None = None,
) -> dict:
    """``{"content", "thinking"}`` for one chat; ``options`` override the defaults."""
    body = {
        "model": config.model,
        "messages": chat,
        "stream": False,
        "format": schema,
        "think": think,
        "options": {
            "temperature": config.temperature,
            "seed": config.seed,
            "num_ctx": config.context_length,
            **(options or {}),
        },
    }
    request = urllib.request.Request(
        f"{config.host}/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    for wait in (*RETRY_WAITS, None):
        try:
            with urllib.request.urlopen(request, timeout=1800) as response:
                message = json.loads(response.read())["message"]
            break
        except OSError as error:
            # A 4xx is our request's fault and a retry would fail the same way. A 5xx or a
            # dropped connection is usually the model runner crashing, which Ollama restarts.
            client_error = isinstance(error, urllib.error.HTTPError) and error.code < 500
            if wait is None or client_error:
                raise
            time.sleep(wait)
    global _requests_since_unload
    _requests_since_unload += 1
    if _requests_since_unload >= UNLOAD_EVERY:
        unload_ollama(config)
        _requests_since_unload = 0
    return {"content": message.get("content", ""), "thinking": message.get("thinking", "")}


class AnswerCache:
    """Answers stored by prompt hash, one JSON line each, so a run can resume."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.answers: dict[str, str] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self.answers[row["key"]] = row["answer"]

    @staticmethod
    def key(config: LLMConfig, chat: list[dict], *extra) -> str:
        identity = [config.model, config.temperature, config.seed, config.context_length, chat]
        identity += list(extra)  # e.g. the pipeline stage and its decoding options
        return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()

    def get(self, key: str) -> str | None:
        return self.answers.get(key)

    def put(self, key: str, answer: str) -> None:
        self.answers[key] = answer
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"key": key, "answer": answer}, ensure_ascii=False) + "\n")


# --- Runs ---------------------------------------------------------------------------------


def score_predictions(task: str, examples: list, gold: list, predicted: list, name: str) -> dict:
    """Scores of one set of predictions, under ``name`` and ``name``-prefixed keys.

    T1 gets the multi-label scores, T2 the exact span (``name``), overlap span
    (``name_overlap``) and token scores (``name_token``), both also per collection.
    """
    if task == "t1":
        return {
            name: multilabel_scores(gold, predicted),
            f"{name}_by_collection": scores_by_collection(examples, gold, predicted, multilabel_scores),
        }
    return {
        name: span_scores(gold, predicted),
        f"{name}_overlap": overlap_span_scores(gold, predicted),
        f"{name}_token": token_scores(gold, predicted),
        f"{name}_by_collection": scores_by_collection(examples, gold, predicted, t2_all_scores),
    }


def write_run(run_dir: Path, config: dict, report, parts: dict[str, list], shots: list,
              metrics: dict, split: str, rows) -> None:
    """The files of an LLM run folder, in the layout of the encoder runs."""
    write_json(run_dir / "config.json", config)
    write_json(run_dir / "data.json", {"load_report": report.as_dict(), "split": split_summary(parts)})
    write_json(run_dir / "split.json", {n: [e.example_id for e in p] for n, p in parts.items()})
    write_json(run_dir / "shots.json", [e.example_id for e in shots])
    write_json(run_dir / "metrics.json", metrics)
    write_jsonl(run_dir / f"{split}_predictions.jsonl", rows)


def run_llm(
    task: str,
    parts: dict[str, list],
    report,
    config: LLMConfig,
    output_dir: Path,
    cache_path: Path,
    ask=ask_ollama,
) -> Path:
    """Predict ``config.split`` with the model, score it and write a run folder."""
    shots = choose_shots(task, parts["train"], config.shots, config.seed)
    schema = T1_SCHEMA if task == "t1" else T2_SCHEMA
    cache = AnswerCache(cache_path)
    examples = parts[config.split]
    answers, started = [], time.time()
    for index, example in enumerate(examples, 1):
        chat = messages(task, example, shots)
        key = AnswerCache.key(config, chat)
        answer = cache.get(key)
        if answer is None:
            answer = ask(config, chat, schema)
            cache.put(key, answer)
        answers.append(answer)
        if index % 25 == 0 or index == len(examples):
            print(f"[{task.upper()} {config.model}] {index}/{len(examples)} "
                  f"({time.time() - started:.0f}s)", flush=True)

    run_dir = new_run_dir(output_dir, task)
    if task == "t1":
        parsed = [parse_values(answer) for answer in answers]
        gold = [encode_values(example.values) for example in examples]
        predicted = [encode_values(values) for values, _ in parsed]
        metrics = {
            **score_predictions(task, examples, gold, predicted, config.split),
            "invalid_answers": sum(not valid for _, valid in parsed),
        }
        rows = (
            {"id": e.example_id, "source": e.source, "collection": e.collection, "text": e.text,
             "gold": list(e.values), "predicted": values,
             # No probabilities: 1 or 0, so both decision rules give the answer itself.
             "probabilities": {value: float(value in values) for value in VALUES},
             "answer": answer}
            for e, (values, _), answer in zip(examples, parsed, answers)
        )
    else:
        decoded = [spans_to_tags(e.tokens, answer) for e, answer in zip(examples, answers)]
        gold = [list(e.tags) for e in examples]
        predicted = [tags for tags, _ in decoded]
        totals: dict[str, int] = {}
        for _, counts in decoded:
            for name, count in counts.items():
                totals[name] = totals.get(name, 0) + count
        metrics = {
            **score_predictions(task, examples, gold, predicted, config.split),
            "answer_spans": totals,
        }
        rows = (
            {"id": e.example_id, "collection": e.collection, "tokens": list(e.tokens),
             "gold": g, "predicted": p, "predicted_argmax": p, "answer": answer}
            for e, g, p, answer in zip(examples, gold, predicted, answers)
        )
    write_run(run_dir, {**asdict(config), "task": task, "kind": "llm"}, report, parts, shots,
              metrics, config.split, rows)
    return run_dir
