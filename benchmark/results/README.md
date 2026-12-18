# Benchmark results

Every run reported in the Text2Story 2027 paper, one folder per run, by task and system.

```
results/
  t1/, t2/                          one folder per task, with the same layout
    mbert/seed13, seed14, seed15    fine-tuned mBERT, three seeds on the released split
    xlmr/seed13, seed14, seed15     fine-tuned XLM-R base, the same
    qwen3.5-9b/0-shot/test          Qwen3.5 9B prompted zero-shot, scored on the test set
    qwen3.5-9b/0-shot/validation    the same run on the validation set
    qwen3.5-9b/8-shot/...           8-shot, test and validation
    pipeline-qwen3.5-9b/test        the extract-then-verify pipeline, test and validation
    pipeline-qwen3.5-9b/validation
    held-out/mbert/<collection>     a collection held out as the test set, seed 13
    held-out/xlmr/<collection>
    comparisons.json                paired bootstrap tests between the systems, on test
  llm-cache/                        the model's answers, so the LLM runs can be repeated exactly
```

T2 has held-out runs only for its four collections. The test and validation runs of an LLM or
the pipeline use the same model, prompts and examples, and differ only in the texts they score.

## Which folder backs which part of the paper

| Paper | Folders |
|---|---|
| Table 4, encoder rows | `<task>/mbert/seed*`, `<task>/xlmr/seed*` (mean and standard deviation over the seeds) |
| Table 4, LLM and pipeline rows | `<task>/qwen3.5-9b/*/{test,validation}`, `<task>/pipeline-qwen3.5-9b/{test,validation}` |
| p-values in Section 4.3 | `<task>/comparisons.json` |
| Table 5, Split columns | the encoder seeds, per collection |
| Table 5, Held out columns | `<task>/held-out/{mbert,xlmr}/<collection>` |
| Error analysis | the T2 test predictions of the encoders, the 8-shot run and the pipeline |
| Narrator comparison in Section 4.3 | the T1 test predictions of the encoder seeds, the 8-shot run and the pipeline, with the narrators in `data/documents.csv` and `data/narrators.csv` |

`python benchmark/scripts/paper_numbers.py` prints all of these numbers. The
[benchmark guide](../README.md) gives the command that writes the two `comparisons.json` files.

## What a run folder holds

| File | Content |
|---|---|
| `config.json` | The run's settings: model, seed, split seed, held-out collection, and for LLM runs the shots and the scored partition |
| `data.json` | The loading report (merged duplicates, skipped records) and the split sizes per value |
| `split.json` | The example ids of each partition |
| `metrics.json` | Scores overall, per value and per collection, see below |
| `test_predictions.jsonl`, `validation_predictions.jsonl` | One row per text with the gold and predicted labels |
| `thresholds.json`, `class_weights.json` | Encoders only: thresholds tuned on validation and the loss weights |
| `shots.json` | LLM runs only: the ids of the training examples in the prompt |
| `significance.json`, `significance_validation.json` | T1 mBERT only: confidence intervals and tests of the tuned thresholds |
| `model/` | Encoder runs: tokenizer and model configuration. The weights (`model.safetensors`) are ignored by git and published on [Hugging Face](https://huggingface.co/ValantisAndreas/heva-baselines) under the same folder name |

**Scores in `metrics.json`.** The paper reports T1 at probability 0.5 and T2 with the most
probable tag:

| Runs | T1 | T2 |
|---|---|---|
| Encoders | `test_default_0.5`, `validation_default_0.5` | `test_argmax`, `test_argmax_overlap`, `test_argmax_token`, and `validation_...` |
| LLM | `test` or `validation` | `test`, `test_overlap`, `test_token`, or `validation_...` |
| Pipeline | `extract`, `verbatim`, `verified` (one per stage) | the same, each with `_overlap` and `_token` |

Encoder runs also hold `*_tuned` scores, with thresholds tuned on validation, and the epoch
`history`. Every score has a `*_by_collection` version.

**Predictions.** In the encoders' T1 rows, `predicted` uses the tuned thresholds, so take the
values whose `probabilities` reach 0.5 for the reported scores. In T2 rows, `predicted_argmax`
holds the most probable tag. LLM rows keep the model's raw answer, and pipeline rows keep the
evidence of every stage and the verifier's decisions.

## How the runs were made

The [benchmark guide](../README.md) lists the command behind every run. A command writes its run to
a folder named by its start time, and the run is placed here under the name its `config.json`
gives: the encoder and seed, the shots and scored partition, or the held-out collection. Paths in
the run files are relative to the repository root.
