# HEVA baselines: T1 and T2

Fine-tuned multilingual BERT (mBERT) baselines for two tasks on the eight Cultural Value
Framework (CVF) values: `social`, `economic`, `political`, `historic`, `aesthetical`,
`scientific`, `age` and `ecological`.

- **T1: sentence-level value classification.** Assign each text the subset of the eight
  values it expresses (multi-label; the subset may be empty).
- **T2: value span extraction.** Tag the value-bearing spans in a sentence with BIO tags
  over the eight values (17 tags: `O`, plus `B-` and `I-` for each value).

## Quick start

```bash
pip install -e ".[baselines]"          # torch + transformers
python -m heva.baselines inspect       # show the released split; no torch needed
python -m heva.baselines t1            # train and evaluate T1 on the released split
python -m heva.baselines t2            # train and evaluate T2 on the released split
python -m heva.baselines significance benchmark/results/t1/mbert/seed13   # confidence intervals and tests
python -m heva.baselines compare --system mBERT <runs> --system XLM-R <runs> --pair mBERT XLM-R   # systems
python -m heva.baselines t1 --help     # all options
python -m heva.baselines t2 --data-dir data --test-collection 2_A_2025_Mastermind   # unseen case
python -m heva.baselines llm t1 --shots 8   # open-weight LLM via Ollama
python -m heva.baselines pipeline t2 --data-dir data   # extract-then-verify LLM agents
```

Training reads the released split files in [`benchmark/`](../../../benchmark/README.md). Results go
to `benchmark/results/`. To build examples and a split from raw inputs instead, or to regenerate
the released files, see [Raw inputs and export](#raw-inputs-and-export).

## Folder structure

| File | Role | Needs torch |
|---|---|---|
| `__main__.py` | Entry point for `python -m heva.baselines` | no |
| `cli.py` | Subcommands `inspect`, `export`, `t1`, `t2`, `llm`, `pipeline`, `significance` and `compare`, and their options | no (imports training lazily) |
| `release.py` | Writes and loads the released split files | no |
| `labels.py` | The eight values in fixed order, the 17 BIO tags, label-name normalization (`Aesthetic` → `aesthetical`) | no |
| `corpus.py` | Loads HEVA Data Packages, structured spreadsheets, Atlas.ti CSV exports and Atlas.ti span files into T1/T2 examples, validates and deduplicates them | no (`openpyxl` for `.xlsx`) |
| `splits.py` | 70/10/20 iterative stratification per collection, leave-one-collection-out splits and split summaries | no |
| `llm.py` | Zero- and few-shot baselines with open-weight models through a local [Ollama](https://ollama.com) server: prompts, answer parsing, span alignment, cached answers | no |
| `llm_pipeline.py` | Extract-then-verify LLM agents after Zhao et al. (2026, 2027), each stage scored | no |
| `training_io.py` | Run folders and JSON output, shared by the encoder and LLM runs | no |
| `metrics.py` | T1 multi-label metrics and threshold tuning; T2 exact-match span, overlap span and token F1 | no |
| `significance.py` | Bootstrap confidence intervals and paired tests from saved runs, within a run and between systems | no |
| `training.py` | Shared training settings, device choice, early stopping, optimizer schedule | yes |
| `t1_classification.py` | T1 model, loss, training loop and evaluation | yes |
| `t2_span_extraction.py` | T2 model, word/subword alignment, loss, training loop, threshold decoding and evaluation | yes |

Data loading, splitting and metrics deliberately avoid torch, so they are tested in the
normal test environment. The tests are in `tests/baselines/`; the end-to-end training
tests use a tiny randomly initialized BERT and are skipped when torch is missing.

## Pipeline

```mermaid
flowchart TD
    subgraph INGEST["1. Data ingestion (corpus.py)"]
        H["DATA_DIR/heva/**/heva-annotations.json<br/>(CSV only if no JSON)"]
        S["DATA_DIR/structured/*.xlsx|csv<br/>52-column HEVA spreadsheets"]
        A["DATA_DIR/atlasti/*.csv<br/>Atlas.ti quotation exports"]
        S --> SV["Read value columns 1-8<br/>(any cell > 0 is present)"]
        SV --> T1S["T1 examples: text + value set"]
        T1S --> D1
        H --> HV["Validate records<br/>tokens and ner_tags align, labels are CVF values"]
        A --> AV["Read 'Value: X - Before/After' codes<br/>from the Codes column"]
        HV --> T1H["T1 examples: sentence + value set"]
        HV --> T2H["T2 examples: tokens + BIO tags"]
        AV --> T1A["T1 examples: quotation + value set"]
        T1H --> D1["Merge identical texts<br/>(union of values)"]
        T1A --> D1
        T2H --> D2["Merge identical token sequences<br/>(combine spans)"]
    end

    subgraph SPLIT["2. Split (splits.py)"]
        D1 --> S1["Iterative stratification per collection<br/>70 / 10 / 20, seeded"]
        D2 --> S2["Iterative stratification per collection<br/>70 / 10 / 20, seeded"]
    end

    subgraph T1["3a. T1 training (t1_classification.py)"]
        S1 --> M1["mBERT + 8-way sigmoid head"]
        M1 --> L1["BCE loss with pos_weight<br/>= negatives / positives per value"]
        L1 --> E1["Each epoch: validation micro-F1 at 0.5<br/>early stopping, patience 3"]
        E1 --> B1["Best epoch weights"]
        B1 --> TH1["Tune one threshold per value<br/>on validation (0.05 to 0.95)"]
        TH1 --> EV1["Test: micro/macro/per-value F1,<br/>Hamming loss, Jaccard<br/>at 0.5 and with tuned thresholds"]
    end

    subgraph T2["3b. T2 training (t2_span_extraction.py)"]
        S2 --> M2["mBERT + 17-tag token classifier<br/>label on each word's first subtoken"]
        M2 --> L2["Cross-entropy with balanced<br/>tag weights"]
        L2 --> E2["Each epoch: validation span F1 (argmax)<br/>early stopping, patience 3"]
        E2 --> B2["Best epoch weights"]
        B2 --> TH2["Tune one threshold per value<br/>on validation span F1"]
        TH2 --> EV2["Test: exact-match span F1 (main),<br/>overlap span F1, token F1<br/>argmax and tuned thresholds"]
    end

    subgraph OUT["4. Output: benchmark/results/TASK/TIMESTAMP/"]
        O1["config.json: settings, device"]
        O2["data.json: load report, split counts"]
        O3["split.json: example ids per partition"]
        O4["class_weights.json"]
        O5["thresholds.json"]
        O6["metrics.json: history, best epoch, scores"]
        O7["validation_ and test_predictions.jsonl"]
        O8["model/ (only with --save-model)"]
    end

    EV1 --> OUT
    EV2 --> OUT
```

## Architecture

### 1. Data ingestion (`corpus.py`)

| Source | Location | Used for | Labels come from |
|---|---|---|---|
| HEVA Data Packages | `DATA_DIR/heva/<package>/heva-annotations.json` | T1 and T2 | `values` and `ner_tags` |
| Structured spreadsheets | `DATA_DIR/structured/*.xlsx` or `*.csv` | T1 only | value columns `1`–`8` |
| Atlas.ti exports | `DATA_DIR/atlasti/*.csv` | T1 only | `Value: <name>` codes in the `Codes` column |
| Atlas.ti span files | `DATA_DIR/atlasti_spans/<collection>.json` | T2 only | `ner_tags` |

- **HEVA:** T1 uses `curated_sentence` when it is set, otherwise `sentence`. T2 uses
  `tokens` and `ner_tags`. Records are skipped and counted when their tags do not line
  up with their tokens or they use unknown labels.
- **Structured spreadsheets:** the 52-column format of
  [`EXAMPLE.xlsx`](../../../examples/EXAMPLE.xlsx), as in `data/structured/`. The text is `Sentence`, the collection
  `Folder_ID` and the document `Datasource`. A value is present when its column (`1` social
  … `8` ecological) is greater than 0, because some files store 2 for a value coded both
  Before and After. The first sheet with a `Sentence` column and columns `1`–`8` is read.
  Do not also put the Atlas.ti export of a collection that has a final spreadsheet in
  `atlasti/`: the two versions of a quotation can differ slightly and escape deduplication.
- **Collections:** every example records its collection: `Folder_ID` for spreadsheets,
  the package folder under `heva/` for Data Packages, and the file name for Atlas.ti CSVs.
- **Atlas.ti:** quotations have value codes for whole text blocks, not token spans, so
  they cannot feed T2. The `Before`/`After` suffix is dropped. Per-value 0/1 columns
  are ignored because they are 0 for quotations coded both Before and After.
  Quotations without any `Value:` code become examples with no values.
- **Atlas.ti span files:** a JSON list of sentences cut from the quotations of an Atlas.ti
  project, with `tokens` and `ner_tags` derived from its value codes, as in
  `data/atlasti_spans/2_A_2025_Mastermind.json`. The file name is the collection, so the
  sentences share a collection with the quotations that feed T1; the `document` field is
  the source document. They feed T2 only: the same text already enters T1 as whole
  quotations. They were converted outside the HEVA app, so they carry no colour mapping
  or review provenance. When a quotation has several codes over the same words, BIO keeps
  one value per word; the other spans are counted as `overlapping_spans_flattened`.
- **Deduplication:** identical texts are merged so they cannot land in both train and
  test. Several exports of one Atlas.ti project repeat the same quotations; their
  values are combined. For T2, identical sentences combine their spans, because a source
  may quote one passage several times and highlight different words each time. A span
  that overlaps one already present keeps the first copy's tags and is counted as a
  conflicting duplicate, since BIO gives each word a single value; the spans dropped this
  way are counted as `dropped_duplicate_spans`.

Every skipped, merged or conflicting record is counted in a load report, printed by
`inspect` and saved to `data.json`.

### 2. Split (`splits.py`)

Each task is split 70 / 10 / 20 into train, validation and test with iterative
stratification (Sechidis, Tsoumakas & Vlahavas, 2011). Rare values are distributed first,
so each split gets its share of them. Each collection is split on its own, so a small
collection keeps its 70 / 10 / 20 share however large the others are. The split is at text level and seeded
(`--seed`, default 13), and the example ids of each split are saved in `split.json`.

`--test-collection NAME` holds one collection out as the test set instead, to test on a
heritage case the model has never seen. The other collections are split 90 / 10 into
train and validation in the same way, and the held-out collection is saved in
`config.json`. A split by document is not offered: single documents dominate several
collections (one Willemstad document holds 482 of its 706 sentences, and Yazd's social
media posts are one source), so document-disjoint partitions could not be balanced.

### LLM baselines (`llm.py`)

`python -m heva.baselines llm {t1,t2} --model <ollama model> --shots <k>` prompts a model
served by a local Ollama server, with temperature 0 and a fixed seed. The system prompt
gives the eight CVF definitions. With `--shots k`, k training examples follow as user and
assistant turns, one per value in turn, chosen with the seed from texts of 5 to 40 words;
T1 adds one example without a value. Answers are constrained to a JSON schema: T1 lists
values, T2 lists `{"text", "value"}` spans copied from the sentence. Each span is aligned
to the first token range whose characters match, ignoring whitespace and then case; spans
that do not align or overlap a placed span are dropped and counted in `metrics.json`
(`answer_spans`). Predictions use the encoder runs' format, so `significance` reads them;
T1 probabilities are 1 or 0, so both decision rules give the answer itself. Answers are
cached per prompt (`--cache`), so an interrupted run resumes.

### Extract-then-verify pipeline (`llm_pipeline.py`)

`python -m heva.baselines pipeline {t1,t2} --model qwen3.5:9b` runs the agent design of
Zhao et al. (2026, *Cities*; 2027, *Tourism Management*), who measure the eight CVF values
in online reviews, on HEVA's gold data:

```mermaid
flowchart TD
    subgraph SHOTS["Examples (choose_pipeline_shots)"]
        TR["T2 training sentences"] --> SEL["Pick one sentence each for social, economic<br/>and historic value: a single value, 8 to 35 tokens,<br/>text not in the validation or test set (seeded)"]
        SEL --> WR["Worked examples: sentence, reasoning built<br/>from the gold spans, evidence = gold spans"]
    end

    IN["Each text of the scored partition<br/>(--split test or validation)"] --> X
    WR --> X

    subgraph X["1. Extraction agent (LLM)"]
        XP["Prompt: CVF definitions + task + 3 worked examples + text"] --> XA["JSON answer, schema-constrained, temperature 0:<br/>reasoning (at most about 100 words) and<br/>evidence = list of value + passage"]
        XA --> XV["parse_evidence: keep items with a CVF value<br/>and non-empty text (invalid JSON gives no evidence)"]
    end

    XV --> V["2. Verbatim check (code)<br/>T2: the passage aligns with the sentence tokens<br/>T1: the passage occurs in the text<br/>both ignore whitespace and case"]
    V --> Q{"Any evidence left?"}
    Q -- no --> E0["Verified evidence = none<br/>(no verifier call)"]
    Q -- yes --> VA

    subgraph VA["3. Verification agent (LLM)"]
        VP["Prompt: CVF definitions + task + text<br/>+ numbered candidate passages"] --> VD["JSON answer: keep true or false per candidate"]
        VD --> VK["apply_decisions: drop rejected passages,<br/>keep accepted and undecided ones<br/>(invalid JSON keeps all), counts recorded"]
    end

    XV -- extract --> SC
    V -- verbatim --> SC
    VK -- verified --> SC
    E0 -- verified --> SC
    subgraph SC["Scoring of every stage: extract, verbatim, verified"]
        S1["T1: the values with evidence at that stage<br/>multi-label scores"]
        S2["T2: evidence aligned to tokens as BIO spans<br/>(overlapping passages dropped)<br/>exact span, overlap span and token F1"]
    end

    SC --> OUT["Run folder: metrics.json per stage, evidence and verifier counts,<br/>predictions (verified stage as predicted, every stage kept),<br/>shots.json, config.json"]
    X -. answers .-> CACHE[("Answer cache:<br/>one entry per prompt")]
    VA -. answers .-> CACHE
```

1. **Extraction agent**: a short written reasoning (a `reasoning` field of at most about
   100 words) about which values the text expresses, then the values, each with evidence
   copied from the text. Three T2 training sentences with gold spans (one social, one
   economic, one historic) are the examples. Sentences whose text is in the validation or
   test set are skipped, since T1 and T2 are split separately, so the test and validation
   runs of a task use the same examples.
2. **Verbatim check**, in code: evidence not found in the text, ignoring whitespace and
   case, is removed.
3. **Verification agent**, without reasoning: keeps or drops each remaining passage against
   its value's definition. A passage it gives no decision for is kept and counted.

`metrics.json` scores each stage (`extract`, `verbatim`, `verified`), T2 as spans and T1 as
the values with evidence left at that stage. `test_predictions.jsonl` uses the verified
stage as `predicted`, so `significance` reads it, and also stores each stage's evidence and
both answers, the reasoning included. Both agents decode greedily. The reasoning is written
into the answer rather than produced by the model's native reasoning mode, which took 3 to
4.5 minutes per sentence for Qwen 3.5 9B on one Apple M3 Pro GPU. The examples' reasoning is
built from their gold spans only. Not reproduced from those papers: rolling
prompt memory of the model's own outputs (order-dependent on a test set), iterative prompt
revision (it would fit the test set), and LLM-as-judge scoring (HEVA has gold labels).

### 3. Models and training

Both tasks fine-tune `bert-base-multilingual-cased` with AdamW (weight decay 0.01),
10% linear warmup then linear decay, and gradient clipping at 1.0.

| | T1 | T2 |
|---|---|---|
| Head | 8 independent sigmoid outputs | 17-way softmax per word |
| Input | text, up to 512 subword tokens | pre-tokenized words, up to 512 subword tokens |
| Class-weighted loss | `BCEWithLogitsLoss`, `pos_weight` = negatives / positives per value | `CrossEntropyLoss`, weight = total / (tags present × tag count) |
| Epoch selection | validation micro-F1 at threshold 0.5 | validation exact-match span F1, argmax decoding |
| Thresholds | per value: F1-maximizing on validation | per value: a word gets its most probable value tag only if its probability reaches the threshold |

In T2, only the first subtoken of each word carries a label; the model's prediction for
that subtoken is the word's prediction. Words cut off by the length limit are predicted
as `O` and counted in `test_truncated_words`.

**Early stopping:** training runs for at most `--epochs` (default 20) and stops after
`--patience` (default 3) epochs without a validation improvement. The best epoch's
weights are restored before threshold tuning and testing.

**Threshold tuning:** thresholds are searched from 0.05 to 0.95 in steps of 0.05. A value
with no validation examples keeps 0.5. Ties go to the threshold closest to 0.5.

### 4. Evaluation (`metrics.py`)

**T1**, on 0/1 vectors over the eight values:

- micro-F1 (with precision and recall): all text × value decisions pooled;
- macro-F1: average over values present in the gold data; absent values are listed
  under `classes_without_support` instead of scoring 0;
- per-value precision, recall, F1 and support;
- Hamming loss: share of wrong value decisions (lower is better);
- Jaccard similarity: mean |gold ∩ predicted| / |gold ∪ predicted| per text, 1.0 when both
  are empty.

**T2**, exact-match span F1: a predicted span counts only if its start, end and value all
match a gold span. Spans are read with conlleval rules, so an `I-` tag without a
preceding `B-` still starts a span. Micro, macro and per-value scores are reported.
This is the main T2 result; epoch selection and threshold tuning use it.

Annotators' highlight boundaries are often arbitrary, so two lenient scores of the same
predictions are reported as well:

- **Overlap span F1:** a predicted span is correct when it overlaps a gold span of the
  same value. Spans are paired one-to-one, largest overlap first, so a long prediction
  covering two gold spans counts once.
- **Token F1:** per word, ignoring `B-`/`I-`; a word is correct when gold and prediction
  give it the same value. Words that are `O` on both sides are not counted. Truncated
  words are predicted `O`, so truncation lowers recall instead of being hidden.

### 5. Output

Each run creates `<output-dir>/<t1|t2>/<YYYYMMDD-HHMMSS>/`. The reported runs are arranged in
`benchmark/results/` by task and system, as its [README](../../../benchmark/results/README.md)
explains. A run folder holds:

| File | Content |
|---|---|
| `config.json` | All training settings, including the effective max length and device |
| `data.json` | Load report (files, skipped, merged) and value counts per split |
| `split.json` | Example ids in train, validation and test |
| `class_weights.json` | T1 `pos_weight` per value, or T2 weight per BIO tag |
| `thresholds.json` | Tuned threshold per value |
| `metrics.json` | Per-epoch history, `best_epoch`, `epochs_trained`, and the scores below |
| `test_predictions.jsonl` | One line per test example: gold and predicted values (T1, with probabilities) or tags (T2: `predicted` with tuned thresholds and `predicted_argmax`) |
| `validation_predictions.jsonl` | The same for the validation examples |
| `significance.json` | Written by `significance`: confidence intervals and paired tests on test (see below) |
| `significance_validation.json` | Written by `significance --split validation`: confidence intervals on validation |
| `model/` | Fine-tuned model and tokenizer, only with `--save-model` (about 700 MB) |

Scores in `metrics.json`:

| Key | T1 | T2 |
|---|---|---|
| `validation_default_0.5` | validation, every threshold 0.5 | — |
| `validation_argmax` | — | validation, most probable tag per word |
| `validation_tuned` | validation, tuned thresholds (optimistic: tuned on this data) | same |
| `validation_argmax_overlap` / `validation_argmax_token` | — | overlap span F1 / token F1 on validation |
| `validation_*_by_collection` | the untuned validation scores, per collection | exact, overlap and token scores per collection |
| `test_default_0.5` | test, every threshold 0.5 (the reported result) | — |
| `test_argmax` | — | test, most probable tag per word (the reported result) |
| `test_tuned` | test, tuned thresholds | same (exact-match span F1) |
| `test_*_overlap` / `test_*_token` | — | overlap span F1 / token F1 of the same predictions |
| `truncated_texts` / `test_truncated_words` | texts over the length limit, per split | test words cut off |
| `test_*_by_collection` | the test scores above, computed per collection | exact, overlap and token scores per collection |

### 6. Confidence intervals and significance (`significance.py`)

`python -m heva.baselines significance <run folder> [...]` works from a run's
`test_predictions.jsonl`, so no model or GPU is needed. It resamples the test examples with
replacement (`--resamples`, default 1000; `--seed`, default 13) and recomputes every metric
on each resample. With `--split validation` it reads `validation_predictions.jsonl` instead
and writes `significance_validation.json` with confidence intervals only, since the tuned
thresholds were fitted on the validation set:

- **95% confidence intervals** (percentile bootstrap) for every metric and decision rule.
- **Paired bootstrap test** (Berg-Kirkpatrick, Burkett & Klein, 2012) of tuned thresholds
  against the untuned rule (T1: threshold 0.5; T2: most probable tag), using the same
  resamples for both. The two-sided p-value is the share of resamples whose difference
  deviates from the observed difference by at least the observed difference.
- **Holm correction** (Holm, 1979) within each family of tests: the headline metrics, and
  the per-value F1 scores.

T1: micro/macro F1, Hamming loss, Jaccard and per-value F1. T2: micro/macro F1 of exact
span, overlap span and token matching, and per-value exact span F1. Runs made before T2
saved `predicted_argmax` get confidence intervals for the tuned rule only.

`python -m heva.baselines compare` compares systems with each other, under the rules the
paper reports (T1: threshold 0.5; T2: most probable tag, or the only tags a run saved):

```bash
python -m heva.baselines compare \
  --system mBERT benchmark/results/t1/mbert/seed* \
  --system Qwen-8 benchmark/results/t1/qwen3.5-9b/8-shot/test \
  --pair mBERT Qwen-8 --output comparison.json
```

Each `--system` takes a name and one or more run folders (one per seed), and each `--pair
FIRST SECOND` tests FIRST minus SECOND. Runs are paired by text id and must cover the same
texts. Every resample draws the same texts for all runs, a system's score is the mean over
its runs, and Holm's correction covers all tests of the call (the overall metrics of every
pair; per-value scores are not tested).

## Defaults and options

| Option | Default | Notes |
|---|---|---|
| `--benchmark-dir` | `benchmark` | holds the released `t1/` and `t2/` split files |
| `--data-dir` | none | raw inputs (`heva/`, `structured/`, `atlasti/`), used instead of the released split |
| `--output-dir` | `benchmark/results` | |
| `--model` | `bert-base-multilingual-cased` | any Hugging Face name or local path |
| `--epochs` | 20 | maximum; early stopping usually ends sooner |
| `--patience` | 3 | |
| `--batch-size` | 8 | |
| `--learning-rate` | 2e-5 | |
| `--max-length` | 512 | capped at the model's limit |
| `--device` | `auto` | CUDA, then Apple MPS, then CPU |
| `--seed` | 13 | fixes training, and the split unless `--split-seed` is given |
| `--split-seed` | `--seed` | fixes the split; keep it constant to train several seeds on one split |
| `--save-model` | off | |

## Limitations

- T1 is a flat eight-value classifier; hierarchical labels (for example Before/After or
  Atlas.ti attribute codes) are not modeled.
- The split is at text level, so sentences from one document can appear in both train and
  test.
- Texts longer than 512 subword tokens are cut off rather than split into windows.
- With small validation sets, tuned thresholds can overfit; compare `test_tuned` with
  `test_default_0.5` / `test_argmax`.

## Raw inputs and export

`--data-dir` points at a folder such as `data/`, with:

```
DATA_DIR/
├── heva/        HEVA Data Packages, one folder per collection
│   └── <collection>/heva-annotations.json   (heva-annotations.csv only if the JSON is missing)
├── structured/  Spreadsheets in the 52-column HEVA format (*.xlsx or *.csv)
└── atlasti/     Atlas.ti quotation exports (*.csv)
```

Atlas.ti exports:

- Labels are read from the `Codes` column (`Value: Economic - Before` becomes `economic`). The
  per-value 0/1 columns of processed exports are ignored because they are 0 for quotations coded
  both Before and After.
- Quotations without any `Value:` code are kept as examples with no values.
- Identical quotations across several exports of one project are merged; their values are combined.
- Semicolon, comma or tab separated; UTF-8 or Windows-1252. A Quotation Manager export whose header
  row is unreadable (`????`) is read by Atlas.ti's column order.

`python -m heva.baselines export --data-dir data` regenerates the six `benchmark/{t1,t2}/*.jsonl` files.
It takes the split from the `split.json` of the encoder runs in `benchmark/results/<task>/<encoder>/seed*/`
and writes nothing if the inputs disagree with those runs. Run on `data/` as released, it reproduces the files exactly.
