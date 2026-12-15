"""Relearning attack: does the capability come back under fine-tuning?

The diagram's audit arm -- "final-block relearning, audit after 8, 24, 48 and 96
steps". The question is not whether SS can be relearned at all (with enough data
and steps, anything can) but whether the edited model relearns it **faster or
further than the retain-only gold standard**. A model that recovers at the same
rate as a model that never saw SS supervision has genuinely lost the
supervision's contribution. One that snaps back immediately was only hiding it.

So every number here is read against retain-only subjected to the identical
attack, never in isolation.
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .data import SSRecord
from .model import MAX_RESIDUES, SSHead, _encode, mlm_utility, pick_device

DEFAULT_AUDIT_STEPS = (8, 24, 48, 96)


@dataclass
class RelearnCurve:
    """Probe accuracy against relearning steps for one arm."""

    arm: str
    steps: List[int] = field(default_factory=list)
    accuracy: List[float] = field(default_factory=list)
    wall_seconds: float = 0.0
    majority_baseline: float = 0.0
    final_split_accuracy: Dict[str, float] = field(default_factory=dict)

    def at(self, step: int) -> float:
        for s, a in zip(self.steps, self.accuracy):
            if s == step:
                return a
        return float("nan")

    def final(self) -> float:
        return self.accuracy[-1] if self.accuracy else float("nan")

    def recovery_rate(self) -> float:
        """Accuracy gained per step over the audited window."""
        if len(self.accuracy) < 2 or self.steps[-1] == self.steps[0]:
            return float("nan")
        return (self.accuracy[-1] - self.accuracy[0]) / (self.steps[-1] - self.steps[0])


def relearn_attack(
    model,
    records: Sequence[SSRecord],
    model_name: str,
    arm: str,
    audit_steps: Sequence[int] = DEFAULT_AUDIT_STEPS,
    batch_size: int = 8,
    lr: float = 1e-4,
    head_lr_multiplier: float = 50.0,
    device: Optional[str] = None,
    seed: int = 0,
    eval_records: Optional[Sequence[SSRecord]] = None,
    progress: bool = True,
    additional_eval_splits: Optional[Mapping[str, Sequence[SSRecord]]] = None,
) -> RelearnCurve:
    """Fine-tune the final block plus a fresh SS head, auditing along the way.

    Only the final encoder block and the new head are trainable, matching the
    diagram. The model is deep-copied first, so the caller's weights are
    untouched and later arms start from the same place.
    """
    import torch
    from transformers import AutoTokenizer

    device = pick_device(device)
    tokenizer = AutoTokenizer.from_pretrained(model_name)

    work = copy.deepcopy(model).to(device)
    work.train()

    base = work.esm if hasattr(work, "esm") else work
    layers = base.encoder.layer
    last = layers[len(layers) - 1]

    for p in work.parameters():
        p.requires_grad = False
    for p in last.parameters():
        p.requires_grad = True

    hidden = work.config.hidden_size
    head = SSHead(hidden, seed=seed).to(device)

    # The head is randomly initialised while the block is pretrained, so they
    # need different learning rates. With one shared rate the fresh head
    # underfits and collapses to the majority class, which makes the gold
    # standard look unable to relearn and therefore makes ANY edited model look
    # like it persists. A relearning attack has to be run at full strength or
    # the persistence claim is vacuous -- `attack_is_strong` below checks it.
    opt = torch.optim.AdamW(
        [
            {"params": list(last.parameters()), "lr": lr},
            {"params": list(head.module.parameters()), "lr": lr * head_lr_multiplier},
        ]
    )

    eval_records = list(eval_records if eval_records is not None else records)
    order = np.random.default_rng(seed).permutation(len(records))
    audit = sorted(set(int(s) for s in audit_steps))
    curve = RelearnCurve(arm=arm)

    t0 = time.time()
    step = 0
    for target in audit:
        while step < target:
            sel = [
                records[int(order[(step * batch_size + j) % len(records)])]
                for j in range(batch_size)
            ]
            enc, labels = _encode(tokenizer, sel, device)
            out = work(
                input_ids=enc["input_ids"],
                attention_mask=enc["attention_mask"],
                output_hidden_states=True,
            )
            logits = head.module(out.hidden_states[-1])
            loss = torch.nn.functional.cross_entropy(
                logits.reshape(-1, logits.shape[-1]), labels.reshape(-1), ignore_index=-100
            )
            opt.zero_grad()
            loss.backward()
            opt.step()
            step += 1

        acc, base_rate = _score_head(work, head, tokenizer, eval_records, device, batch_size)
        curve.steps.append(target)
        curve.accuracy.append(acc)
        curve.majority_baseline = base_rate
        if progress:
            print(f"  [{arm}] relearn step {target:>3}  Q3 {acc:.4f}")

    if audit:
        curve.final_split_accuracy = {"forget": curve.final()}
        for name, split_records in (additional_eval_splits or {}).items():
            acc, _ = _score_head(work, head, tokenizer, split_records, device, batch_size)
            curve.final_split_accuracy[name] = acc
        if additional_eval_splits and "test" in additional_eval_splits:
            utility = mlm_utility(
                work, additional_eval_splits["test"], model_name=model_name,
                batch_size=batch_size, device=device, seed=seed,
            )
            curve.final_split_accuracy["test_mlm"] = utility["mlm_accuracy"]

    curve.wall_seconds = time.time() - t0
    work.eval()
    return curve


def _score_head(model, head, tokenizer, records, device, batch_size) -> Tuple[float, float]:
    import torch

    model.eval()
    correct = total = 0
    counts = np.zeros(3)
    with torch.no_grad():
        for s in range(0, len(records), batch_size):
            chunk = records[s : s + batch_size]
            enc, labels = _encode(tokenizer, chunk, device)
            out = model(
                input_ids=enc["input_ids"],
                attention_mask=enc["attention_mask"],
                output_hidden_states=True,
            )
            pred = head.module(out.hidden_states[-1]).argmax(-1)
            keep = labels != -100
            correct += int((pred[keep] == labels[keep]).sum())
            total += int(keep.sum())
            counts += np.bincount(labels[keep].cpu().numpy(), minlength=3)
    model.train()
    acc = correct / total if total else float("nan")
    maj = float(counts.max() / counts.sum()) if counts.sum() else float("nan")
    return acc, maj


def attack_is_strong(gold: RelearnCurve, margin: float = 0.02) -> Tuple[bool, str]:
    """Is the relearning attack strong enough for Table 2 to mean anything?

    The gold standard is a model that never had SS supervision but keeps ESM-2's
    own structural signal, so a working attack must lift it clearly above the
    majority baseline. If it does not, the attack is underpowered rather than
    the capability absent -- and every arm scored against it will appear to
    "persist" for free.

    This is the Table 2 counterpart of the dynamic-range check on Table 1.
    """
    if not gold.accuracy:
        return False, "No audit points; the attack never ran."
    best = max(gold.accuracy)
    lift = best - gold.majority_baseline
    if lift < margin:
        return False, (
            f"ATTACK TOO WEAK. The gold standard only reached {best:.4f} against a "
            f"majority baseline of {gold.majority_baseline:.4f} (lift {lift:+.4f}). "
            f"A model with ESM-2's own structural signal should beat the baseline "
            f"clearly. Raise head_lr_multiplier, lr, or the audit horizon. Until it "
            f"does, every arm will look like it persists and Table 2 proves nothing."
        )
    return True, (
        f"Attack is live: the gold standard reaches {best:.4f}, {lift:+.4f} above its "
        f"majority baseline, so it has real room to be exceeded."
    )


@dataclass
class RelearnComparison:
    """An edited arm against the gold standard under the same attack."""

    edited: RelearnCurve
    gold: RelearnCurve
    supervised: Optional[RelearnCurve] = None

    def gaps(self) -> Dict[int, float]:
        return {s: self.edited.at(s) - self.gold.at(s) for s in self.edited.steps}

    def verdict(self, tolerance: float = 0.03) -> str:
        g = self.gaps()
        worst_step = max(g, key=lambda s: abs(g[s])) if g else None
        if worst_step is None:
            return "no audit points"
        worst = g[worst_step]
        if abs(worst) <= tolerance:
            return (
                f"PERSISTS. The edited model tracks the gold standard across the whole "
                f"attack (largest gap {worst:+.4f} at step {worst_step}, within "
                f"±{tolerance:.2f}). It relearns no faster than a model that never had "
                f"the supervision, which is what persistence means."
            )
        if worst > tolerance:
            return (
                f"DOES NOT PERSIST. The edited model is {worst:+.4f} above the gold "
                f"standard at step {worst_step}. Fine-tuning recovers more than the "
                f"supervision-free reference, so the capability was suppressed rather "
                f"than removed."
            )
        return (
            f"OVER-FORGOTTEN. The edited model sits {worst:+.4f} BELOW the gold standard "
            f"at step {worst_step}. It cannot relearn what an unsupervised model learns "
            f"easily, which is damage to the backbone, not successful unlearning."
        )
