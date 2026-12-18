# The HEVA benchmark

Two tasks over the eight CVF values, with fixed splits, baselines and their results: two fine-tuned
multilingual encoders, a prompted open-weight LLM and an extract-then-verify LLM pipeline.

## 1. Tasks and data

**T1, value classification.** Assign a text unit the subset of the eight values it expresses, which
may be empty (multi-label classification).

**T2, value span extraction.** Label each token of a sentence with one of 17 BIO tags: `O`, or `B-`
or `I-` for each value. T2 uses the sentences with token-level spans: the highlighted sentences of
the Data Packages and the V&D sentences aligned with their Atlas.ti quotations
(`data/atlasti_spans/`).

Each collection is split 70/10/20 with iterative stratification (split seed 13). Identical texts are
merged, so that none appears in both training and test data.

| Task | Train | Validation | Test | Total |
|---|---:|---:|---:|---:|
| T1 texts | 3,696 | 521 | 1,063 | 5,280 |
| T2 sentences | 859 | 117 | 244 | 1,220 |

The two tasks are split separately, so a highlighted sentence can be in T1's training set and T2's
test set, so don't combine the two tasks' splits when training one model on both.

**Loading a split:**

```python
from datasets import load_dataset  # pip install datasets

t1 = load_dataset("json", data_files={
    "train": "benchmark/t1/train.jsonl",
    "validation": "benchmark/t1/validation.jsonl",
    "test": "benchmark/t1/test.jsonl",
})
```

Or without any dependency:

```python
import json

def load_split(task, split):
    with open(f"benchmark/{task}/{split}.jsonl", encoding="utf-8") as lines:
        return [json.loads(line) for line in lines]

test = load_split("t2", "test")
```

**Fields:**

- T1: `{"id", "text", "values", "source", "document", "collection"}`, where `values` may be `[]`.
- T2: `{"id", "tokens", "tags", "document", "collection"}`, with one tag per token.

## 2. Metrics and models

**T1:** micro- and macro-F1, per-value F1, Hamming loss and example-based Jaccard index.
**T2:** exact-match span F1, overlap span F1 (a predicted span overlapping a gold span of the same
value counts) and token F1. T1 predicts a value at probability 0.5, and T2 takes the most probable tag.

**Encoders:** multilingual BERT (`bert-base-multilingual-cased`) and XLM-R base
(`FacebookAI/xlm-roberta-base`), each with a classification head: one sigmoid output per value
on the first token for T1, and a 17-way softmax per subword for T2. AdamW, learning rate 2e-5, weight decay
0.01, batch size 8, inputs of up to 512 subwords. T1 trains for at most 20 epochs and stops after
three without validation improvement, T2 for at most 50 and stops after five. Each encoder is
trained with seeds 13, 14 and 15 on the same split.

**LLMs:** Qwen3.5 9B (`qwen3.5:9b`) through a local [Ollama](https://ollama.com) server at
temperature 0, zero-shot and 8-shot, and an extract-then-verify pipeline of two agents with the
same model. Both are scored on test and on validation.

**Held-out collections:** each collection is held out in turn as the test set, and the others are
split 90/10 into training and validation (`--test-collection <collection>`, seed 13).

**Reproducing the runs.** The commands below make every run in [`results/`](results/README.md),
from the repository root. They build the split from the raw data with split seed 13, which gives
the released split. Each command writes a run folder named by its start time under `runs/`, and
`results/` holds these folders under the names their `config.json` gives. The LLM commands read
the answers in `results/llm-cache/`, so they repeat the reported runs without querying the model
again. Training on Apple's MPS backend isn't bit-for-bit reproducible, so retrained encoders give
slightly different scores. The [baselines guide](../src/heva/baselines/README.md) lists every option.

```bash
pip install -e ".[baselines]"
COMMON="--data-dir data --split-seed 13 --output-dir runs"
XLMR=FacebookAI/xlm-roberta-base
T2="--epochs 50 --patience 5"
CACHE=benchmark/results/llm-cache

# Encoders, three seeds each (Table 4 and the Split columns of Table 5)
for seed in 13 14 15; do
  python -m heva.baselines t1 $COMMON --seed $seed --save-model
  python -m heva.baselines t1 $COMMON --seed $seed --model $XLMR --save-model
  python -m heva.baselines t2 $COMMON --seed $seed $T2 --save-model
  python -m heva.baselines t2 $COMMON --seed $seed --model $XLMR $T2 --save-model
done

# Qwen3.5 9B and the pipeline, on test and validation (Table 4)
for task in t1 t2; do
  for split in test validation; do
    for shots in 0 8; do
      python -m heva.baselines llm $task $COMMON --seed 13 --shots $shots --split $split \
        --cache $CACHE/llm-qwen3.5_9b.jsonl
    done
    python -m heva.baselines pipeline $task $COMMON --seed 13 --split $split \
      --cache $CACHE/pipeline-qwen3.5_9b.jsonl
  done
done

# Each collection held out in turn, seed 13 (the Held out columns of Table 5)
for model in bert-base-multilingual-cased $XLMR; do
  for collection in 1_E_2024_MF 2_A_2025_Mastermind 3_P_2011_AS 4_P_2011_RB_RF \
                    5_P_2011_BM_YV 6_E_2026_QL 7_E_2023_EL 8_E_2014_CL; do
    python -m heva.baselines t1 $COMMON --seed 13 --model $model --test-collection $collection
  done
  for collection in 2_A_2025_Mastermind 3_P_2011_AS 4_P_2011_RB_RF 5_P_2011_BM_YV; do
    python -m heva.baselines t2 $COMMON --seed 13 --model $model --test-collection $collection $T2
  done
done
```

**Trained models.** All twelve encoder models are on
[Hugging Face](https://huggingface.co/ValantisAndreas/heva-baselines), in the same folders as their
runs here: `results/t1/xlmr/seed13` is `t1/xlmr/seed13/model` there. Each is 0.7 GB (mBERT) or
1.1 GB (XLM-R), so git ignores the weights in the run folders (`model/model.safetensors`).

```python
from transformers import AutoModelForSequenceClassification, AutoTokenizer

repo = "ValantisAndreas/heva-baselines"
folder = "t1/xlmr/seed13/model"
tokenizer = AutoTokenizer.from_pretrained(repo, subfolder=folder)
model = AutoModelForSequenceClassification.from_pretrained(repo, subfolder=folder)
```

T2 models load with `AutoModelForTokenClassification`. The model card shows how to tag a sentence.

## 3. Results

Test scores. Encoders give the mean ± standard deviation over the three seeds, LLMs a single run.
Higher is better, except for Hamming loss. [`results/README.md`](results/README.md) explains the
run folders, which also hold the validation scores.

| T1 | Micro-F1 | Macro-F1 | Hamming loss | Jaccard index |
|---|---|---|---|---|
| mBERT | .747 ± .010 | .727 ± .010 | .087 ± .004 | .741 ± .008 |
| XLM-R | .758 ± .011 | .736 ± .008 | .081 ± .003 | .758 ± .011 |
| Qwen3.5 9B, zero-shot | .399 | .399 | .254 | .287 |
| Qwen3.5 9B, 8-shot | .435 | .431 | .227 | .315 |
| Pipeline, extraction | .421 | .425 | .216 | .294 |
| Pipeline, verified | .421 | .411 | .169 | .353 |

| T2 | Span micro-F1 | Span macro-F1 | Overlap F1 | Token F1 |
|---|---|---|---|---|
| mBERT | .272 ± .002 | .230 ± .006 | .557 ± .018 | .438 ± .032 |
| XLM-R | .272 ± .027 | .217 ± .014 | .546 ± .033 | .444 ± .022 |
| Qwen3.5 9B, zero-shot | .042 | .042 | .339 | .205 |
| Qwen3.5 9B, 8-shot | .074 | .060 | .392 | .283 |
| Pipeline, extraction | .057 | .045 | .382 | .249 |
| Pipeline, verified | .056 | .044 | .381 | .244 |

Per-value test F1 of mBERT (T2: exact span F1):

| | Soc | Eco | Pol | His | Aes | Sci | Age | Ecol |
|---|---|---|---|---|---|---|---|---|
| T1 | .70 | .72 | .63 | .75 | .67 | .75 | .70 | .90 |
| T2 | .30 | .42 | .15 | .21 | .14 | .08 | .30 | .24 |

### Results by narrator

The narrator of each T1 example comes from `narrator` in
[`data/documents.csv`](../data/documents.csv), or from [`data/narrators.csv`](../data/narrators.csv)
for the sentences of the two mixed documents. Encoder scores are the mean over the three seeds.

T1 test micro-F1 by narrator within each collection, for cells with at least 10 test texts:

| Collection | Narrator | Texts | mBERT | XLM-R | Qwen3.5 9B, 8-shot |
|---|---|---:|---:|---:|---:|
| Yazd | authority | 37 | .72 | .78 | .38 |
| Yazd | expert | 51 | .88 | .89 | .16 |
| Yazd | public | 467 | .94 | .94 | .26 |
| V&D Amsterdam | expert | 30 | .49 | .42 | .55 |
| V&D Amsterdam | public | 20 | .48 | .58 | .59 |
| Willemstad | authority | 68 | .70 | .75 | .53 |
| Willemstad | expert | 57 | .72 | .72 | .57 |
| Willemstad | public | 14 | .77 | .88 | .67 |
| Stone Town | authority | 33 | .57 | .58 | .46 |
| Stone Town | expert | 16 | .55 | .58 | .26 |
| Official Charters | authority | 73 | .68 | .67 | .69 |
| Singapore | authority | 61 | .68 | .68 | .49 |
| Singapore | public | 41 | .68 | .70 | .61 |

Share of each narrator's T1 test texts that are given each value, for narrators with at least 20
test texts. The last column is the mean absolute difference from the gold shares over the eight
values.

| Narrator | System | Soc | Eco | Pol | His | Aes | Sci | Age | Ecol | Difference |
|---|---|---|---|---|---|---|---|---|---|---:|
| Authority (274) | Gold | .32 | .27 | .12 | .33 | .22 | .18 | .17 | .24 | |
| | mBERT | .40 | .32 | .13 | .42 | .21 | .21 | .20 | .27 | .040 |
| | XLM-R | .32 | .28 | .13 | .41 | .28 | .20 | .20 | .26 | .030 |
| | Qwen3.5 9B, 8-shot | .24 | .15 | .10 | .63 | .28 | .41 | .07 | .10 | .129 |
| | Pipeline, verified | .13 | .14 | .11 | .39 | .13 | .17 | .09 | .07 | .093 |
| Expert (163) | Gold | .20 | .41 | .14 | .12 | .11 | .05 | .09 | .17 | |
| | mBERT | .23 | .48 | .12 | .14 | .11 | .05 | .10 | .17 | .020 |
| | XLM-R | .22 | .44 | .13 | .15 | .12 | .04 | .09 | .18 | .015 |
| | Qwen3.5 9B, 8-shot | .18 | .13 | .09 | .34 | .18 | .44 | .05 | .04 | .149 |
| | Pipeline, verified | .07 | .12 | .09 | .20 | .06 | .26 | .05 | .02 | .124 |
| Public (618) | Gold | .18 | .07 | .05 | .13 | .13 | .08 | .12 | .32 | |
| | mBERT | .23 | .08 | .04 | .14 | .13 | .08 | .12 | .32 | .010 |
| | XLM-R | .19 | .06 | .03 | .14 | .14 | .07 | .13 | .32 | .007 |
| | Qwen3.5 9B, 8-shot | .18 | .09 | .06 | .43 | .43 | .51 | .13 | .19 | .153 |
| | Pipeline, verified | .12 | .08 | .06 | .22 | .12 | .26 | .08 | .06 | .084 |

The encoders rank the two leading values of every narrator as the annotators do. Qwen ranks
scientific value first or second for all three narrators.

The paired bootstrap tests between the systems are in `results/<task>/comparisons.json`, and
[`scripts/paper_numbers.py`](scripts/paper_numbers.py) prints every number of the paper from the
run folders:

```bash
for task in t1 t2; do
  R=benchmark/results/$task
  python -m heva.baselines compare \
    --system mBERT $R/mbert/seed* --system XLM-R $R/xlmr/seed* \
    --system Qwen-0 $R/qwen3.5-9b/0-shot/test --system Qwen-8 $R/qwen3.5-9b/8-shot/test \
    --system Pipeline $R/pipeline-qwen3.5-9b/test \
    --pair mBERT XLM-R --pair mBERT Qwen-8 --pair XLM-R Qwen-8 \
    --pair Qwen-8 Qwen-0 --pair Pipeline Qwen-8 \
    --output $R/comparisons.json
done
python benchmark/scripts/paper_numbers.py
```
