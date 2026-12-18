"""Data loading, splitting and metrics for the T1/T2 baselines (no torch needed)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from heva.baselines.corpus import (
    LoadReport,
    load_t1_dataset,
    load_t2_dataset,
    read_atlasti_csv,
    read_structured_file,
)
from heva.baselines.labels import BIO_TAGS, VALUES, encode_values, normalize_value
from heva.baselines.metrics import bio_spans, span_scores, tune_thresholds
from heva.baselines.splits import iterative_stratification, split_examples
from tests.baselines.package_fixture import (
    PACKAGE_RECORDS,
    package_records,
    write_package_csv,
    write_package_json,
)

ATLASTI_HEADER = "ID;Quotation Name;Document;Document Groups;Quotation Content;Comment;Codes;Reference"


def write_atlasti(path: Path, header: str, rows: list[list[str]], encoding="cp1252") -> None:
    lines = [header] + [";".join(f'"{cell}"' for cell in row) for row in rows]
    path.write_bytes("\r\n".join(lines).encode(encoding))


def test_labels_cover_eight_values_and_seventeen_bio_tags() -> None:
    assert len(VALUES) == 8
    assert len(BIO_TAGS) == 17
    assert normalize_value("Aesthetic") == "aesthetical"
    assert normalize_value("Tangible Attribute") is None
    assert encode_values(["age", "social"]) == [1, 0, 0, 0, 0, 0, 1, 0]


def test_heva_package_feeds_both_tasks(tmp_path: Path) -> None:
    write_package_json(tmp_path / "heva" / "release-1")
    first = package_records()[0]

    t1, _ = load_t1_dataset(tmp_path)
    t2, report = load_t2_dataset(tmp_path)

    assert len(t1) == len(t2) == PACKAGE_RECORDS
    assert report.files[0].endswith("heva-annotations.json")
    assert [set(example.values) for example in t1 if example.text == first["sentence"]] == [
        set(first["values"])
    ]
    assert {example.tags for example in t2 if example.tokens == tuple(first["tokens"])} == {
        tuple(first["ner_tags"])
    }


def test_heva_csv_is_used_only_without_json(tmp_path: Path) -> None:
    package = tmp_path / "heva" / "csv-only"
    write_package_csv(package)

    t2, report = load_t2_dataset(tmp_path)

    assert report.files == [str(package / "heva-annotations.csv")]
    assert len(t2) == PACKAGE_RECORDS


def test_files_are_recorded_relative_to_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_package_json(tmp_path / "data" / "heva" / "release-1")
    monkeypatch.chdir(tmp_path)

    _, report = load_t2_dataset(tmp_path / "data")

    assert report.files == ["data/heva/release-1/heva-annotations.json"]


def test_heva_example_order_ignores_the_package_document_order(tmp_path: Path) -> None:
    records = package_records()
    for index, record in enumerate(records):
        record["document_id"] = f"HEVA-{index % 2}"
    write_package_json(tmp_path / "ascending" / "heva" / "package", records)
    write_package_json(
        tmp_path / "descending" / "heva" / "package",
        sorted(records, key=lambda record: record["document_id"], reverse=True),
    )

    for loader in (load_t1_dataset, load_t2_dataset):
        ascending, _ = loader(tmp_path / "ascending")
        descending, _ = loader(tmp_path / "descending")
        assert [e.example_id for e in ascending] == [e.example_id for e in descending]


def test_heva_records_with_misaligned_tags_are_skipped(tmp_path: Path) -> None:
    records = package_records()
    records[0]["ner_tags"].pop()
    write_package_json(tmp_path / "heva" / "broken", records)

    t2, report = load_t2_dataset(tmp_path)

    assert len(t2) == PACKAGE_RECORDS - 1
    assert report.skipped == {"tokens_tags_length_mismatch": 1}


def test_atlasti_labels_come_from_value_codes_not_value_columns(tmp_path: Path) -> None:
    """A quotation coded Before and After must keep its value even if a 0/1 column says 0."""
    source = tmp_path / "export.csv"
    write_atlasti(source, ATLASTI_HEADER + ";Historic", [
        ["1:1", "Oud pand", "Doc A", "Lit", "Een oud pand.", "", "Value: Historic - After\nValue: Historic - Before", "1", "0"],
        ["1:2", "Winkel", "Doc A", "Lit", "Een winkel met café.", "", "Positive (+)\nValue: Aesthetic - Before\nValue: Economic - After", "2", "0"],
        ["1:3", "Plek", "Doc B", "Lit", "Alleen een plek.", "", "Tangible Attribute: Area Before", "3", "0"],
    ])

    examples = read_atlasti_csv(source, LoadReport())

    assert [example.values for example in examples] == [
        ("historic",),
        ("aesthetical", "economic"),
        (),
    ]
    assert examples[1].text == "Een winkel met café."


def test_atlasti_quotation_manager_with_unreadable_header(tmp_path: Path) -> None:
    source = tmp_path / "quotation-manager.csv"
    write_atlasti(source, "ID;????;??;????;????;??;??;??", [
        ["1:1", "Gebouw", "Doc A", "Lit", "Een mooi gebouw.", "", "Value: Aesthetic - Before", "1"],
    ])

    examples = read_atlasti_csv(source, LoadReport())

    assert examples[0].values == ("aesthetical",)
    assert examples[0].document == "Doc A"


def test_atlasti_file_without_value_codes_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "not-atlasti.csv"
    write_atlasti(source, ATLASTI_HEADER, [["1", "x", "Doc", "", "Tekst.", "", "Other code", "1"]])

    with pytest.raises(ValueError, match="no 'Value: <name>' codes"):
        read_atlasti_csv(source, LoadReport())


def test_duplicate_quotations_across_exports_are_merged(tmp_path: Path) -> None:
    atlasti = tmp_path / "atlasti"
    atlasti.mkdir()
    row = ["1:1", "Plek", "Doc A", "Lit", "Het is een mooi punt.", "", "Value: Social - After", "1"]
    write_atlasti(atlasti / "a.csv", ATLASTI_HEADER, [row])
    write_atlasti(atlasti / "b.csv", ATLASTI_HEADER, [row[:6] + ["Value: Aesthetic - Before", "1"]])

    t1, report = load_t1_dataset(tmp_path)

    assert [example.values for example in t1] == [("aesthetical", "social")]
    assert report.merged_duplicates == 1
    assert report.conflicting_duplicates == 1


def test_iterative_stratification_is_seeded_and_keeps_rare_labels_in_each_split() -> None:
    items = [(f"id{i}", ["common"] + (["rare"] if i % 10 == 0 else [])) for i in range(100)]

    first = iterative_stratification(items, seed=1)
    again = iterative_stratification(items, seed=1)

    assert first == again
    sizes = {name: sum(1 for part in first.values() if part == name) for name in ("train", "validation", "test")}
    assert sizes == {"train": 70, "validation": 10, "test": 20}
    rare = {name: sum(1 for item_id, labels in items if "rare" in labels and first[item_id] == name)
            for name in sizes}
    assert rare == {"train": 7, "validation": 1, "test": 2}


def test_split_refuses_too_few_examples(tmp_path: Path) -> None:
    write_package_json(tmp_path / "heva" / "p")
    t2, _ = load_t2_dataset(tmp_path)

    with pytest.raises(ValueError, match="too few"):
        split_examples(t2[:3], seed=13)


def test_bio_spans_follow_conlleval_chunking() -> None:
    tags = ["B-social", "I-social", "O", "I-age", "I-age", "B-age", "I-social"]

    assert bio_spans(tags) == {(0, 2, "social"), (3, 5, "age"), (5, 6, "age"), (6, 7, "social")}


def test_span_f1_requires_exact_boundaries_and_value() -> None:
    gold = [["B-social", "I-social", "O", "B-age"]]
    predicted = [["B-social", "O", "O", "B-age"]]

    scores = span_scores(gold, predicted)

    assert scores["per_class"]["age"]["f1"] == 1.0
    assert scores["per_class"]["social"]["f1"] == 0.0
    assert scores["micro"]["f1"] == 0.5
    assert "historic" in scores["classes_without_support"]


def test_thresholds_are_tuned_per_class() -> None:
    gold = [encode_values(["social"]), encode_values(["age"]), encode_values([])]
    probabilities = [
        [0.3, 0, 0, 0, 0, 0, 0.1, 0],
        [0.1, 0, 0, 0, 0, 0, 0.8, 0],
        [0.2, 0, 0, 0, 0, 0, 0.7, 0],
    ]

    thresholds = tune_thresholds(gold, probabilities)

    assert 0.2 < thresholds[0] <= 0.3
    assert 0.7 < thresholds[6] <= 0.8
    assert thresholds[1] == 0.5


def test_hamming_loss_and_jaccard_similarity() -> None:
    from heva.baselines.metrics import multilabel_scores

    gold = [encode_values(["social", "age"]), encode_values([]), encode_values(["historic"])]
    predicted = [encode_values(["social"]), encode_values([]), encode_values(["economic"])]

    scores = multilabel_scores(gold, predicted)

    # Wrong decisions: age missed, historic missed, economic added = 3 of 3 x 8.
    assert scores["hamming_loss"] == 3 / 24
    # Per text: 1/2, 1.0 (both empty), 0/2.
    assert scores["jaccard_samples"] == (0.5 + 1.0 + 0.0) / 3


STRUCTURED_HEADER = (
    ["Folder_ID", "Sub_Folder_ID", "Datasource", "Source_type", "Format", "Case_study", "Language",
     "Sentence", "Page_number", "Date", "Data_collector", "Number_of_L1_labels",
     "Number_of _L2_labels", "Classification_hierarchy"]
    + [str(code) for code in range(1, 9)]
    + [f"{value}-{sub}" for value in range(1, 9) for sub in (1, 2, 3)]
)


def structured_row(folder: str, source: str, sentence: str, values: dict[int, int]) -> list[str]:
    row = [folder, folder[0] + "_2", source, "Policy", "Excel", "Case", "English", sentence,
           "1", "2024", "Annotator", str(sum(values.values())), "0", "1"]
    row += [str(values.get(code, 0)) for code in range(1, 9)]
    return row + ["0"] * 24


def write_structured_csv(path: Path, rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows([STRUCTURED_HEADER] + rows)


def test_structured_values_count_any_positive_cell(tmp_path: Path) -> None:
    """A value coded twice is stored as 2 in some files and must still count once."""
    source = tmp_path / "final.csv"
    write_structured_csv(source, [
        structured_row("2_A_2025_X", "Doc A", "Een oud pand.", {4: 2, 5: 1}),
        structured_row("2_A_2025_X", "Doc A", "Alleen tekst.", {}),
        structured_row("2_A_2025_X", "Doc B", "  ", {1: 1}),
    ])
    report = LoadReport()

    examples = read_structured_file(source, report)

    assert [example.values for example in examples] == [("historic", "aesthetical"), ()]
    assert examples[0].collection == "2_A_2025_X"
    assert examples[0].document == "Doc A"
    assert examples[0].source == "structured"
    assert report.skipped == {"structured_empty_sentence": 1}


def test_structured_file_without_value_columns_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "other.csv"
    source.write_text("Sentence,Label\nTekst.,social\n", encoding="utf-8")

    with pytest.raises(ValueError, match="value columns 1-8"):
        read_structured_file(source, LoadReport())


def test_structured_xlsx_is_read_from_the_matching_sheet(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    workbook.active.append(["Column_name", "Definition"])
    data = workbook.create_sheet("Data")
    header = [int(name) if name.isdigit() and name != "1" else name for name in STRUCTURED_HEADER]
    data.append(header)
    row = structured_row("8_E_2014_CL", "Doc", "Founded in 1859.", {1: 1, 8: 1})
    data.append([int(cell) if cell.isdigit() else cell for cell in row])
    workbook.save(tmp_path / "combined.xlsx")

    examples = read_structured_file(tmp_path / "combined.xlsx", LoadReport())

    assert examples[0].values == ("social", "ecological")
    assert examples[0].collection == "8_E_2014_CL"


def test_t1_combines_structured_spreadsheets_with_packages(tmp_path: Path) -> None:
    write_package_json(tmp_path / "heva" / "release-1")
    write_package_json(tmp_path / "heva-only" / "heva" / "release-1")
    (tmp_path / "structured").mkdir()
    write_structured_csv(tmp_path / "structured" / "combined.csv", [
        structured_row("1_E_2024_Y", "Posts", "the city of windcatchers", {8: 1}),
        structured_row("1_E_2024_Y", "Posts", "the city of windcatchers", {8: 1}),
    ])

    packages_only, _ = load_t1_dataset(tmp_path / "heva-only")
    t1, report = load_t1_dataset(tmp_path)

    assert len(t1) == len(packages_only) + 1
    assert report.merged_duplicates == 1
    assert {example.collection for example in t1} == {"release-1", "1_E_2024_Y"}


def test_split_keeps_each_collection_in_every_partition() -> None:
    from heva.baselines.corpus import T1Example

    big = [T1Example(f"big{i}", f"t{i}", ("social",), "structured", "", "big") for i in range(900)]
    small = [T1Example(f"small{i}", f"s{i}", ("age",), "structured", "", "small") for i in range(100)]

    parts = split_examples(big + small, seed=13)

    for name, expected in (("train", 70), ("validation", 10), ("test", 20)):
        assert sum(example.collection == "small" for example in parts[name]) == expected


def test_scores_by_collection_score_each_collection_separately() -> None:
    from heva.baselines.corpus import T1Example
    from heva.baselines.metrics import multilabel_scores, scores_by_collection

    examples = [T1Example("a", "a", (), "s", "", "one"), T1Example("b", "b", (), "s", "", "two")]
    gold = [encode_values(["social"]), encode_values(["age"])]
    predicted = [encode_values(["social"]), encode_values([])]

    scores = scores_by_collection(examples, gold, predicted, multilabel_scores)

    assert scores["one"]["micro"]["f1"] == 1.0
    assert scores["two"]["micro"]["f1"] == 0.0
    assert scores["two"]["examples"] == 1


def test_token_f1_ignores_bio_prefixes_and_shared_o() -> None:
    from heva.baselines.metrics import token_scores

    gold = [["B-economic", "I-economic", "I-economic", "O", "O"]]
    predicted = [["O", "B-economic", "I-economic", "I-economic", "O"]]

    scores = token_scores(gold, predicted)

    # Two words agree, one gold word is missed, one predicted word is extra.
    assert scores["per_class"]["economic"] == {
        "precision": 2 / 3, "recall": 2 / 3, "f1": 2 / 3, "support": 3,
    }


def test_overlap_span_f1_credits_shifted_boundaries_once() -> None:
    from heva.baselines.metrics import overlap_span_scores

    gold = [["B-economic", "I-economic", "I-economic", "O", "B-economic", "O", "B-age"]]
    predicted = [["O", "B-economic", "I-economic", "I-economic", "I-economic", "O", "B-social"]]

    scores = overlap_span_scores(gold, predicted)

    # The one predicted economic span overlaps both gold economic spans but matches only
    # one; the social prediction overlaps a gold span of another value and is wrong.
    assert scores["per_class"]["economic"]["precision"] == 1.0
    assert scores["per_class"]["economic"]["recall"] == 0.5
    assert scores["per_class"]["age"]["recall"] == 0.0
    assert scores["per_class"]["social"]["precision"] == 0.0
    assert span_scores(gold, predicted)["per_class"]["economic"]["f1"] == 0.0


def test_duplicate_t2_sentences_combine_their_spans() -> None:
    """One passage quoted twice with different words highlighted keeps both highlights."""
    from heva.baselines.corpus import T2Example, deduplicate_t2

    tokens = ("the", "carved", "door", "is", "rich", "in", "symbolism")
    first = T2Example("a", tokens, ("O", "O", "O", "O", "O", "O", "B-social"), "doc", "c")
    second = T2Example("b", tokens, ("O", "B-age", "I-age", "O", "O", "O", "O"), "doc", "c")
    report = LoadReport()

    merged = deduplicate_t2([first, second], report)

    assert [example.tags for example in merged] == [
        ("O", "B-age", "I-age", "O", "O", "O", "B-social")
    ]
    assert merged[0].example_id == "a"
    assert report.merged_duplicates == 1
    assert report.conflicting_duplicates == 0


def test_overlapping_duplicate_t2_spans_keep_the_first_copy() -> None:
    from heva.baselines.corpus import T2Example, deduplicate_t2

    tokens = ("the", "carved", "door", "today")
    first = T2Example("a", tokens, ("O", "B-age", "I-age", "O"), "doc", "c")
    second = T2Example("b", tokens, ("O", "O", "B-social", "B-economic"), "doc", "c")
    same = T2Example("c", tokens, ("O", "B-age", "I-age", "O"), "doc", "c")
    report = LoadReport()

    merged = deduplicate_t2([first, second, same], report)

    # "door" is already age, so social is dropped; the free word "today" gains economic.
    assert merged[0].tags == ("O", "B-age", "I-age", "B-economic")
    assert report.merged_duplicates == 2
    assert report.conflicting_duplicates == 1


def _atlasti_span_record(sentence_id: int, document: str, value: str, extra: str | None = None) -> dict:
    """One Atlas.ti span record; ``extra`` codes the same words with a second value."""
    tokens = ["Het", "warenhuis", "is", "geliefd", "."]
    entities = [{"start": 4, "end": 22, "text": "warenhuis is geliefd", "label": value}]
    if extra:
        entities.append({"start": 4, "end": 22, "text": "warenhuis is geliefd", "label": extra})
    return {
        "sentence_id": sentence_id,
        "document": document,
        "page": 1,
        "sentence": " ".join(tokens),
        "tokens": tokens,
        "values": [value] + ([extra] if extra else []),
        "entities": entities,
        "ner_tags": ["O", f"B-{value}", f"I-{value}", f"I-{value}", "O"],
    }


def test_atlasti_span_files_feed_t2_only(tmp_path: Path) -> None:
    import json

    folder = tmp_path / "atlasti_spans"
    folder.mkdir()
    records = [
        _atlasti_span_record(1, "Interview A.docx", "social", extra="historic"),
        {**_atlasti_span_record(2, "Krant 1934.pdf", "Aesthetic"),
         "tokens": ["Een", "fraai", "gebouw", "."],
         "ner_tags": ["O", "B-Aesthetic", "I-Aesthetic", "O"]},
    ]
    (folder / "2_A_2025_Test.json").write_text(json.dumps(records), encoding="utf-8")

    t1, _ = load_t1_dataset(tmp_path)
    t2, report = load_t2_dataset(tmp_path)

    assert t1 == []
    assert [example.example_id for example in t2] == [
        "atlasti_spans:2_A_2025_Test:1", "atlasti_spans:2_A_2025_Test:2"
    ]
    assert {example.collection for example in t2} == {"2_A_2025_Test"}
    assert t2[0].document == "Interview A.docx"
    assert t2[1].tags == ("O", "B-aesthetical", "I-aesthetical", "O")
    # The historic code covers the same words as the social one and has no BIO span.
    assert report.overlapping_spans_flattened == 1


def test_atlasti_span_file_must_be_a_list(tmp_path: Path) -> None:
    folder = tmp_path / "atlasti_spans"
    folder.mkdir()
    (folder / "bad.json").write_text('{"tokens": []}', encoding="utf-8")

    with pytest.raises(ValueError, match="JSON list"):
        load_t2_dataset(tmp_path)


def test_dropped_duplicate_spans_are_counted() -> None:
    from heva.baselines.corpus import T2Example, deduplicate_t2

    tokens = ("the", "carved", "door")
    first = T2Example("a", tokens, ("O", "B-age", "I-age"), "doc", "c")
    second = T2Example("b", tokens, ("O", "B-social", "B-economic"), "doc", "c")
    report = LoadReport()

    deduplicate_t2([first, second], report)

    assert report.conflicting_duplicates == 1
    assert report.dropped_duplicate_spans == 2


def test_leave_collection_out_tests_only_on_the_held_out_collection() -> None:
    from heva.baselines.corpus import T1Example
    from heva.baselines.splits import leave_collection_out

    examples = [
        T1Example(f"{collection}-{index}", f"text {collection} {index}",
                  (VALUES[index % len(VALUES)],), "test", "doc", collection)
        for collection in ("a", "b", "c")
        for index in range(40)
    ]

    parts = leave_collection_out(examples, "b", seed=13)

    assert {example.collection for example in parts["test"]} == {"b"}
    assert len(parts["test"]) == 40
    assert "b" not in {e.collection for e in parts["train"] + parts["validation"]}
    assert {e.collection for e in parts["validation"]} == {"a", "c"}
    assert 0 < len(parts["validation"]) < len(parts["train"])
    assert parts == leave_collection_out(examples, "b", seed=13)
    with pytest.raises(ValueError, match="No collection 'z'"):
        leave_collection_out(examples, "z", seed=13)


def test_atlasti_spillover_spans_are_removed(tmp_path: Path) -> None:
    import json

    folder = tmp_path / "atlasti_spans"
    folder.mkdir()
    spill = {**_atlasti_span_record(1, "Krant.pdf", "social"),
             "tokens": ["Een", "zin", ".", "'"], "ner_tags": ["O", "O", "O", "B-social"]}
    mixed = {**_atlasti_span_record(2, "Krant.pdf", "social"),
             "tokens": ["Een", "plek", ".", "'"],
             "ner_tags": ["O", "B-social", "O", "B-age"]}
    nothing = {**_atlasti_span_record(3, "Boek.pdf", "scientific"),
               "tokens": ["The", "alley", "."], "ner_tags": ["O", "O", "O"]}
    (folder / "2_A_2025_Test.json").write_text(json.dumps([spill, mixed, nothing]),
                                               encoding="utf-8")

    t2, report = load_t2_dataset(tmp_path)

    assert [example.example_id for example in t2] == ["atlasti_spans:2_A_2025_Test:2"]
    assert t2[0].tags == ("O", "B-social", "O", "O")
    assert report.skipped == {"atlasti_spans_punctuation_span": 2,
                              "atlasti_spans_sentence_without_span": 2}
