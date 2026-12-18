"""Command line for the T1/T2 baselines.

    python -m heva.baselines inspect            # show the released split, no training
    python -m heva.baselines t1 [options]       # sentence-level value classification
    python -m heva.baselines t2 [options]       # value span extraction (BIO)
    python -m heva.baselines export --data-dir DIR   # write the benchmark split files
    python -m heva.baselines significance RUN   # confidence intervals and paired tests
    python -m heva.baselines significance RUN --split validation   # intervals on validation
    python -m heva.baselines compare --system A RUN... --system B RUN... --pair A B   # systems
    python -m heva.baselines llm t1 --shots 8   # LLM baseline via Ollama (qwen3.5:9b)
    python -m heva.baselines pipeline t2 --model qwen3.5:9b   # extract-then-verify agents
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .corpus import load_t1_dataset, load_t2_dataset
from .release import (
    RELEASED_SPLIT_SEED,
    export_release,
    has_released_split,
    load_released_split,
)
from .splits import leave_collection_out, split_examples, split_summary

DEFAULT_BENCHMARK_DIR = Path("benchmark")
DEFAULT_OUTPUT_DIR = Path("benchmark/results")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m heva.baselines", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--benchmark-dir", type=Path, default=DEFAULT_BENCHMARK_DIR,
                        help="Folder with the released t1/ and t2/ split files, used unless "
                             f"--data-dir is given. Default: {DEFAULT_BENCHMARK_DIR}")
    common.add_argument("--data-dir", type=Path, default=None,
                        help="Build the examples and split from raw inputs instead: a folder with "
                             "heva/ (Data Packages), structured/ (52-column spreadsheets) "
                             "and atlasti/ (CSV exports).")
    common.add_argument("--seed", type=int, default=13, help="Seed for training (and the split, unless --split-seed is given).")
    common.add_argument("--split-seed", type=int, default=None,
                        help="Seed for the train/validation/test split. Default: --seed. "
                             "Fix it to repeat training with several --seed values on one split.")
    common.add_argument("--test-collection", default=None,
                        help="Hold this collection out as the test set (e.g. 2_A_2025_Mastermind) "
                             "and split the others 90/10 into training and validation, to test "
                             "on an unseen heritage case.")

    commands.add_parser("inspect", parents=[common], help="Load both datasets and print the split.")

    export = commands.add_parser(
        "export", help="Write the released benchmark split files from raw inputs."
    )
    export.add_argument("--data-dir", type=Path, required=True,
                        help="Folder with heva/ and structured/ inputs.")
    export.add_argument("--results-dir", type=Path, default=DEFAULT_OUTPUT_DIR,
                        help="Published runs, whose split.json gives the split. "
                             f"Default: {DEFAULT_OUTPUT_DIR}")
    export.add_argument("--benchmark-dir", type=Path, default=DEFAULT_BENCHMARK_DIR,
                        help=f"Receives the split files. Default: {DEFAULT_BENCHMARK_DIR}")

    significance = commands.add_parser(
        "significance",
        help="Bootstrap confidence intervals and paired tests for saved runs.",
    )
    significance.add_argument("run_dirs", nargs="+", type=Path,
                              help="Run folders containing <split>_predictions.jsonl.")
    significance.add_argument("--split", choices=("test", "validation"), default="test",
                              help="Split to analyse; validation gets intervals only. Default: test")
    significance.add_argument("--resamples", type=int, default=1000,
                              help="Bootstrap resamples. Default: 1000")
    significance.add_argument("--seed", type=int, default=13, help="Seed for resampling.")

    compare = commands.add_parser(
        "compare",
        help="Paired bootstrap tests between systems, with Holm's correction over all tests.",
    )
    compare.add_argument("--system", nargs="+", action="append", required=True,
                         metavar=("NAME", "RUN"),
                         help="A system name and its run folders (one per seed); repeatable.")
    compare.add_argument("--pair", nargs=2, action="append", required=True, metavar=("FIRST", "SECOND"),
                         help="Test FIRST minus SECOND; repeatable.")
    compare.add_argument("--split", choices=("test", "validation"), default="test")
    compare.add_argument("--resamples", type=int, default=1000,
                         help="Bootstrap resamples. Default: 1000")
    compare.add_argument("--seed", type=int, default=13, help="Seed for resampling.")
    compare.add_argument("--output", type=Path, help="Write the full result as JSON.")

    llm = commands.add_parser("llm", parents=[common],
                              help="Prompt an open-weight model through a local Ollama server.")
    llm.add_argument("task", choices=("t1", "t2"))
    llm.add_argument("--model", default="qwen3.5:9b", help="Ollama model name. Default: qwen3.5:9b")
    llm.add_argument("--shots", type=int, default=0,
                     help="Training examples in the prompt, one per value in turn "
                          "(T1 adds one without a value). Default: 0 (zero-shot)")
    llm.add_argument("--split", choices=("test", "validation"), default="test",
                     help="Partition to predict and score. Default: test")
    llm.add_argument("--host", default="http://localhost:11434", help="Ollama server.")
    llm.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    llm.add_argument("--cache", type=Path, default=None,
                     help="Answer cache, so interrupted runs resume. "
                          "Default: <output-dir>/llm-cache.jsonl")

    pipeline = commands.add_parser(
        "pipeline", parents=[common],
        help="Extract-then-verify LLM agents (after Zhao et al. 2026, 2027) via Ollama.")
    pipeline.add_argument("task", choices=("t1", "t2"))
    pipeline.add_argument("--model", default="qwen3.5:9b",
                          help="Ollama model name; it must support reasoning. Default: qwen3.5:9b")
    pipeline.add_argument("--split", choices=("test", "validation"), default="test",
                          help="Partition to predict and score. Default: test")
    pipeline.add_argument("--host", default="http://localhost:11434", help="Ollama server.")
    pipeline.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    pipeline.add_argument("--cache", type=Path, default=None,
                          help="Answer cache, so interrupted runs resume. "
                               "Default: <output-dir>/pipeline-cache.jsonl")

    for task, help_text in (("t1", "Sentence-level value classification."),
                            ("t2", "Value span extraction with BIO tags.")):
        sub = commands.add_parser(task, parents=[common], help=help_text)
        sub.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
        sub.add_argument("--model", default="bert-base-multilingual-cased",
                         help="Hugging Face model name or local path.")
        sub.add_argument("--epochs", type=int, default=20,
                         help="Maximum epochs; early stopping usually ends sooner. Default: 20")
        sub.add_argument("--patience", type=int, default=3,
                         help="Stop after this many epochs without validation improvement. Default: 3")
        sub.add_argument("--batch-size", type=int, default=8)
        sub.add_argument("--learning-rate", type=float, default=2e-5)
        sub.add_argument("--max-length", type=int, default=512,
                         help="Subword tokens per text, capped at the model's limit (512 for mBERT).")
        sub.add_argument("--device", default="auto", help="auto, cpu, cuda or mps.")
        sub.add_argument("--save-model", action="store_true",
                         help="Also save the fine-tuned model (about 700 MB for mBERT).")
    return parser


def _split(examples: list, seed: int, test_collection: str | None) -> dict[str, list]:
    if test_collection:
        return leave_collection_out(examples, test_collection, seed)
    return split_examples(examples, seed)


def _inspect(
    data_dir: Path | None, benchmark_dir: Path, seed: int, test_collection: str | None
) -> None:
    for name, loader in (("T1", load_t1_dataset), ("T2", load_t2_dataset)):
        if data_dir is None:
            task = name.lower()
            if not has_released_split(benchmark_dir, task):
                print(f"== {name}: no released split under {benchmark_dir}")
                continue
            parts, report = load_released_split(benchmark_dir, task)
            print(f"== {name}: {sum(len(part) for part in parts.values())} examples")
            print(json.dumps(report.as_dict(), indent=2, ensure_ascii=False))
            if test_collection:
                examples = [example for part in parts.values() for example in part]
                try:
                    parts = leave_collection_out(examples, test_collection, seed)
                except ValueError as error:
                    print(f"split: {error}")
                    continue
            print(json.dumps(split_summary(parts), indent=2))
            continue
        examples, report = loader(data_dir)
        print(f"== {name}: {len(examples)} examples")
        print(json.dumps(report.as_dict(), indent=2, ensure_ascii=False))
        if not examples:
            continue
        try:
            print(json.dumps(split_summary(_split(examples, seed, test_collection)), indent=2))
        except ValueError as error:
            print(f"split: {error}")


def _significance(run_dirs: list[Path], resamples: int, seed: int, split: str) -> int:
    from .significance import analyse_run, significance_path

    for run_dir in run_dirs:
        try:
            result = analyse_run(run_dir, resamples, seed, split)
        except (OSError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
        print(f"== {run_dir} ({result['task'].upper()}, {result['examples']} {split} examples)")
        for rule, metrics in result["rules"].items():
            for metric, scores in metrics.items():
                if "f1/" in metric.replace("/micro_f1", "").replace("/macro_f1", ""):
                    continue
                low, high = scores["ci95"]
                print(f"  {rule:<12} {metric:<18} {scores['value']:.3f}  [{low:.3f}, {high:.3f}]")
        if "comparison" in result:
            print(f"  paired test, {result['comparison']['rules']}:")
            for metric, test in result["comparison"]["tests"].items():
                if "f1/" in metric.replace("/micro_f1", "").replace("/macro_f1", ""):
                    continue
                print(f"    {metric:<18} difference {test['difference']:+.3f}  "
                      f"p={test['p_value']:.3f}  p_holm={test['p_holm']:.3f}")
        if "note" in result:
            print(f"  note: {result['note']}")
        print(f"  saved {significance_path(run_dir, split)}")
    return 0


def _compare(args) -> int:
    from .significance import compare_systems

    systems = {}
    for name, *run_dirs in args.system:
        if not run_dirs:
            print(f"--system {name}: give at least one run folder.", file=sys.stderr)
            return 2
        systems[name] = [Path(run_dir) for run_dir in run_dirs]
    unknown = {name for pair in args.pair for name in pair} - set(systems)
    if unknown:
        print(f"--pair names unknown systems: {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    try:
        result = compare_systems(systems, [tuple(pair) for pair in args.pair],
                                 args.resamples, args.seed, args.split)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"== {result['task'].upper()}, {result['examples']} {args.split} examples, "
          f"{result['resamples']} resamples")
    for name, metrics in result["systems"].items():
        scores = "  ".join(f"{m} {s['value']:.3f}" for m, s in metrics.items())
        print(f"  {name:<16} ({len(systems[name])} runs)  {scores}")
    for pair, tests in result["tests"].items():
        print(f"  {pair}:")
        for metric, test in tests.items():
            print(f"    {metric:<18} difference {test['difference']:+.3f}  "
                  f"p={test['p_value']:.3f}  p_holm={test['p_holm']:.3f}")
    if args.output:
        args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                               encoding="utf-8")
        print(f"  saved {args.output}")
    return 0


def _prompt_model(args, task: str, examples: list, parts, report, split_seed) -> int:
    """The ``llm`` and ``pipeline`` commands: prompt a model through Ollama and score it."""
    from .llm import LLMConfig, run_llm
    from .llm_pipeline import run_pipeline

    seed = args.seed if split_seed is None else split_seed
    parts = parts or split_examples(examples, seed)
    config = LLMConfig(model=args.model, shots=getattr(args, "shots", 0), seed=args.seed,
                       host=args.host, split=args.split, test_collection=args.test_collection)
    cache = args.cache or args.output_dir / f"{args.command}-cache.jsonl"
    if args.command == "pipeline":
        # The extraction agent's examples are T2 training sentences, with their gold spans.
        if task == "t2":
            t2_train = parts["train"]
        elif args.data_dir is None:
            t2_train = load_released_split(args.benchmark_dir, "t2")[0]["train"]
        else:
            t2_train = split_examples(load_t2_dataset(args.data_dir)[0], seed)["train"]
    try:
        if args.command == "llm":
            run_dir = run_llm(task, parts, report, config, args.output_dir, cache)
        else:
            run_dir = run_pipeline(task, parts, t2_train, report, config, args.output_dir, cache)
    except OSError as error:
        print(f"Cannot reach Ollama at {args.host}: {error}", file=sys.stderr)
        return 1
    print(f"Results written to {run_dir}")
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "inspect":
        _inspect(
            args.data_dir, args.benchmark_dir,
            args.seed if args.split_seed is None else args.split_seed,
            args.test_collection,
        )
        return 0
    if args.command == "export":
        try:
            written = export_release(args.data_dir, args.results_dir, args.benchmark_dir)
        except (OSError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
        print(json.dumps(written, indent=2))
        return 0
    if args.command == "significance":
        return _significance(args.run_dirs, args.resamples, args.seed, args.split)

    if args.command == "compare":
        return _compare(args)

    task = args.task if args.command in ("llm", "pipeline") else args.command
    parts = None
    split_seed = args.split_seed
    if args.data_dir is None:
        if not has_released_split(args.benchmark_dir, task):
            print(f"No released {task.upper()} split under {args.benchmark_dir}. "
                  "Give --data-dir to build one from raw inputs.", file=sys.stderr)
            return 1
        if args.split_seed not in (None, RELEASED_SPLIT_SEED):
            print(f"The released split uses split seed {RELEASED_SPLIT_SEED}. "
                  "Give --data-dir to make another split.", file=sys.stderr)
            return 1
        split_seed = RELEASED_SPLIT_SEED
        parts, report = load_released_split(args.benchmark_dir, task)
        examples = [example for part in parts.values() for example in part]
    else:
        loader = load_t1_dataset if task == "t1" else load_t2_dataset
        examples, report = loader(args.data_dir)
        if not examples:
            print(f"No {task.upper()} examples found under {args.data_dir}. "
                  "Put HEVA Data Packages in heva/, structured spreadsheets in structured/, "
                  "Atlas.ti CSVs in atlasti/ and Atlas.ti span files in atlasti_spans/.",
                  file=sys.stderr)
            return 1

    if args.test_collection:
        try:
            parts = leave_collection_out(
                examples, args.test_collection, args.seed if split_seed is None else split_seed
            )
        except ValueError as error:
            print(error, file=sys.stderr)
            return 1

    if args.command in ("llm", "pipeline"):
        return _prompt_model(args, task, examples, parts, report, split_seed)

    # Imported here so `inspect` works without torch/transformers installed.
    from .training import TrainingConfig

    config = TrainingConfig(
        model_name=args.model,
        epochs=args.epochs,
        patience=args.patience,
        batch_size=args.batch_size,
        learning_rate=args.learning_rate,
        max_length=args.max_length,
        seed=args.seed,
        split_seed=split_seed,
        device=args.device,
        test_collection=args.test_collection,
    )
    if args.command == "t1":
        from .t1_classification import run_t1 as run
    else:
        from .t2_span_extraction import run_t2 as run
    try:
        run_dir = run(
            examples, report, config, args.output_dir, save_model=args.save_model, parts=parts
        )
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Results written to {run_dir}")
    return 0
