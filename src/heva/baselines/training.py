"""Shared fine-tuning utilities for the T1 and T2 encoder baselines (requires torch)."""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass

import torch
from transformers import get_linear_schedule_with_warmup

# Batches are padded to a multiple of this many subwords. Apple's MPS backend compiles and
# keeps a kernel for every input shape, so padding each batch to its own longest text
# exhausts memory on texts of very mixed length; a few fixed lengths avoid that.
PAD_TO_MULTIPLE_OF = 64


@dataclass
class TrainingConfig:
    model_name: str = "bert-base-multilingual-cased"
    epochs: int = 20  # upper bound; early stopping usually ends training sooner
    patience: int = 3  # stop after this many epochs without a validation improvement
    batch_size: int = 8
    learning_rate: float = 2e-5
    weight_decay: float = 0.01
    warmup_ratio: float = 0.1
    max_length: int = 512  # BERT's position-embedding limit
    seed: int = 13
    # Seed of the train/validation/test split; None reuses ``seed``. Fixing it while
    # varying ``seed`` repeats training on the same split.
    split_seed: int | None = None
    device: str = "auto"
    # Collection held out as the test set (leave-one-collection-out); None for the
    # usual 70/10/20 split of every collection.
    test_collection: str | None = None

    @property
    def effective_split_seed(self) -> int:
        return self.seed if self.split_seed is None else self.split_seed

    def as_dict(self) -> dict:
        return {**asdict(self), "split_seed": self.effective_split_seed}


class EarlyStopping:
    """Track the best validation score and keep that epoch's weights."""

    def __init__(self, patience: int) -> None:
        self.patience = patience
        self.best_score = float("-inf")
        self.best_epoch = 0
        self.best_state = None
        self.epochs_without_improvement = 0

    def update(self, epoch: int, score: float, model) -> bool:
        """Record an epoch; return True when training should stop."""
        if score > self.best_score:
            self.best_score, self.best_epoch = score, epoch
            self.best_state = snapshot(model)
            self.epochs_without_improvement = 0
        else:
            self.epochs_without_improvement += 1
        return self.epochs_without_improvement >= self.patience


def effective_max_length(tokenizer, requested: int) -> int:
    """Never exceed what the model's position embeddings support (512 for mBERT)."""
    return min(requested, tokenizer.model_max_length)


def resolve_device(name: str) -> torch.device:
    if name != "auto":
        return torch.device(name)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def set_seed(seed: int) -> None:
    random.seed(seed)
    torch.manual_seed(seed)


def batches(items: list, size: int, rng: random.Random | None = None):
    order = list(range(len(items)))
    if rng is not None:
        rng.shuffle(order)
    for start in range(0, len(order), size):
        yield [items[index] for index in order[start : start + size]]


def optimizer_and_scheduler(model, config: TrainingConfig, steps: int):
    no_decay = ("bias", "LayerNorm.weight")
    groups = [
        {
            "params": [p for n, p in model.named_parameters() if not any(k in n for k in no_decay)],
            "weight_decay": config.weight_decay,
        },
        {
            "params": [p for n, p in model.named_parameters() if any(k in n for k in no_decay)],
            "weight_decay": 0.0,
        },
    ]
    optimizer = torch.optim.AdamW(groups, lr=config.learning_rate)
    scheduler = get_linear_schedule_with_warmup(
        optimizer, int(steps * config.warmup_ratio), steps
    )
    return optimizer, scheduler


def snapshot(model) -> dict:
    """Copy weights to CPU so the best epoch survives later updates."""
    return {key: value.detach().to("cpu", copy=True) for key, value in model.state_dict().items()}
