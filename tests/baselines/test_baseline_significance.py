"""Bootstrap confidence intervals and paired tests for saved baseline runs (no torch needed)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from heva.baselines.labels import VALUES
from heva.baselines.significance import analyse_run, compare_systems, holm


def write_predictions(run_dir: Path, rows: list[dict]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "test_predictions.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )


def t1_row(gold: list[str], tuned: list[str], above_half: list[str]) -> dict:
    probabilities = {value: (0.9 if value in above_half else 0.1) for value in VALUES}
    return {"id": "x", "text": "t", "gold": gold, "predicted": tuned, "probabilities": probabilities}


def test_holm_adjusts_in_order_and_stays_monotone() -> None:
    adjusted = holm({"a": 0.01, "b": 0.04, "c": 0.03})

    assert adjusted == {"a": 0.03, "c": 0.06, "b": 0.06}


def test_identical_rules_are_not_significantly_different(tmp_path: Path) -> None:
    rows = [t1_row(["social"], ["social"], ["social"]), t1_row(["age"], [], [])] * 20
    write_predictions(tmp_path, rows)

    result = analyse_run(tmp_path, resamples=200)

    test = result["comparison"]["tests"]["micro_f1"]
    assert test["difference"] == 0.0
    assert test["p_value"] == 1.0
    low, high = result["rules"]["tuned"]["micro_f1"]["ci95"]
    assert low <= result["rules"]["tuned"]["micro_f1"]["value"] <= high
    assert (tmp_path / "significance.json").exists()


def test_a_clearly_better_rule_is_significant(tmp_path: Path) -> None:
    rows = [t1_row(["social"], ["social"], []) for _ in range(40)]
    write_predictions(tmp_path, rows)

    result = analyse_run(tmp_path, resamples=200)

    test = result["comparison"]["tests"]["micro_f1"]
    assert result["comparison"]["rules"] == "tuned minus default_0.5"
    assert test["difference"] == 1.0
    assert test["p_value"] < 0.01
    assert "p_holm" in result["comparison"]["tests"]["f1/social"]


def test_validation_split_gets_intervals_without_paired_tests(tmp_path: Path) -> None:
    rows = [t1_row(["social"], ["social"], []) for _ in range(40)]
    (tmp_path / "validation_predictions.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )

    result = analyse_run(tmp_path, resamples=100, split="validation")

    assert result["split"] == "validation"
    assert result["examples"] == 40
    assert result["rules"]["default_0.5"]["micro_f1"]["value"] == 0.0
    assert "comparison" not in result
    assert (tmp_path / "significance_validation.json").exists()
    assert not (tmp_path / "significance.json").exists()


def test_runs_without_validation_predictions_ask_for_a_rerun(tmp_path: Path) -> None:
    write_predictions(tmp_path, [t1_row(["social"], ["social"], ["social"])] * 5)

    with pytest.raises(ValueError, match="re-run"):
        analyse_run(tmp_path, split="validation")


def test_t2_runs_without_argmax_predictions_get_intervals_only(tmp_path: Path) -> None:
    row = {"id": "x", "tokens": ["a", "b"], "gold": ["B-age", "O"], "predicted": ["B-age", "O"]}
    write_predictions(tmp_path, [row] * 10)

    result = analyse_run(tmp_path, resamples=50)

    assert result["task"] == "t2"
    assert result["rules"]["tuned"]["exact/micro_f1"]["value"] == 1.0
    assert "comparison" not in result
    assert "re-run T2" in result["note"]


def test_t2_compares_tuned_with_argmax(tmp_path: Path) -> None:
    good = {"gold": ["B-age", "I-age", "O"], "predicted": ["B-age", "I-age", "O"],
            "predicted_argmax": ["B-age", "O", "O"]}
    write_predictions(tmp_path, [{"id": "x", "tokens": ["a", "b", "c"], **good}] * 30)

    result = analyse_run(tmp_path, resamples=100)

    tests = result["comparison"]["tests"]
    assert tests["exact/micro_f1"]["difference"] == 1.0
    assert 0 < tests["overlap/micro_f1"]["p_value"] <= 1
    assert tests["token/micro_f1"]["difference"] > 0


# --- Paired comparisons between systems ------------------------------------------------


def t1_run(run_dir: Path, above_half: list[list[str]], gold: list[str] | None = None) -> Path:
    """A T1 run whose text i has the values above_half[i] at probability 0.9."""
    rows = []
    for index, values in enumerate(above_half):
        row = t1_row(gold or ["social"], [], values)
        rows.append({**row, "id": f"text-{index}"})
    write_predictions(run_dir, rows)
    return run_dir


def test_a_better_system_is_significant_at_the_reported_threshold(tmp_path: Path) -> None:
    right = t1_run(tmp_path / "right", [["social"]] * 40)
    wrong = t1_run(tmp_path / "wrong", [["age"]] * 40)

    result = compare_systems({"A": [right], "B": [wrong]}, [("A", "B")], resamples=200)

    test = result["tests"]["A minus B"]["micro_f1"]
    assert result["task"] == "t1"
    assert result["systems"]["A"]["micro_f1"]["value"] == 1.0
    assert test["difference"] == 1.0
    assert test["p_value"] < 0.01


def test_runs_are_recorded_relative_to_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    right = t1_run(tmp_path / "results" / "right", [["social"]] * 20)
    wrong = t1_run(tmp_path / "results" / "wrong", [["age"]] * 20)
    monkeypatch.chdir(tmp_path)

    result = compare_systems({"A": [right], "B": [wrong]}, [("A", "B")], resamples=10)

    assert result["runs"] == {"A": ["results/right"], "B": ["results/wrong"]}


def test_a_system_with_several_seeds_is_scored_by_their_mean(tmp_path: Path) -> None:
    right = t1_run(tmp_path / "right", [["social"]] * 20)
    empty = t1_run(tmp_path / "empty", [[]] * 20)

    result = compare_systems({"seeds": [right, empty], "one": [right]}, [("seeds", "one")],
                             resamples=50)

    assert result["systems"]["seeds"]["micro_f1"]["value"] == 0.5
    assert result["systems"]["seeds"]["micro_f1"]["runs"] == 2
    assert result["tests"]["seeds minus one"]["micro_f1"]["difference"] == -0.5


def test_runs_are_paired_by_text_id_not_by_order(tmp_path: Path) -> None:
    values = [["social"], ["age"], []] * 10
    first = t1_run(tmp_path / "first", values)
    second = tmp_path / "second"
    rows = (first / "test_predictions.jsonl").read_text(encoding="utf-8").splitlines()
    second.mkdir()
    (second / "test_predictions.jsonl").write_text("\n".join(reversed(rows)) + "\n", encoding="utf-8")

    result = compare_systems({"A": [first], "B": [second]}, [("A", "B")], resamples=50)

    test = result["tests"]["A minus B"]["micro_f1"]
    assert test["difference"] == 0.0
    assert test["p_value"] == 1.0


def test_runs_on_different_texts_cannot_be_compared(tmp_path: Path) -> None:
    first = t1_run(tmp_path / "first", [["social"]] * 10)
    second = t1_run(tmp_path / "second", [["social"]] * 9)

    with pytest.raises(ValueError, match="same texts"):
        compare_systems({"A": [first], "B": [second]}, [("A", "B")], resamples=10)


def test_holm_covers_every_comparison_and_overall_metric(tmp_path: Path) -> None:
    a = t1_run(tmp_path / "a", [["social"]] * 30)
    b = t1_run(tmp_path / "b", [["age"]] * 30)
    c = t1_run(tmp_path / "c", [["social", "age"]] * 30)

    result = compare_systems({"A": [a], "B": [b], "C": [c]}, [("A", "B"), ("A", "C")],
                             resamples=100)

    tests = [test for pair in result["tests"].values() for test in pair.values()]
    assert set(result["tests"]["A minus C"]) == {"micro_f1", "macro_f1", "hamming_loss", "jaccard"}
    assert len(tests) == 8
    assert all(test["p_holm"] >= test["p_value"] for test in tests)
    assert min(test["p_holm"] for test in tests) == pytest.approx(
        min(1.0, 8 * min(test["p_value"] for test in tests))
    )


def test_t2_systems_are_compared_on_the_most_probable_tags(tmp_path: Path) -> None:
    rows = [{"id": f"s{index}", "tokens": ["a", "b"], "gold": ["B-age", "I-age"],
             "predicted": ["O", "O"], "predicted_argmax": ["B-age", "I-age"]} for index in range(20)]
    write_predictions(tmp_path / "argmax", rows)
    write_predictions(tmp_path / "none", [{**row, "predicted_argmax": ["O", "O"]} for row in rows])

    result = compare_systems({"A": [tmp_path / "argmax"], "B": [tmp_path / "none"]}, [("A", "B")],
                             resamples=50)

    assert result["task"] == "t2"
    assert result["tests"]["A minus B"]["exact/micro_f1"]["difference"] == 1.0
