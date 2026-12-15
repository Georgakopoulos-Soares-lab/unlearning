"""Standard unlearning baselines, for the edited rows of the tables.

None of these is the SAE-guided low-rank method. They are the comparisons that
method has to beat, and they are what fills the table while the real edit is
being built. Each starts from the supervised checkpoint and returns an edited
model plus its cost, so the efficiency column is measured rather than asserted.

  GA   gradient ascent on the forget set's SS loss, with a retain MLM anchor.
       The canonical unlearning baseline. Without the anchor it diverges and
       destroys the model, which is itself worth showing.
  RL   fine-tune on the forget set against SHUFFLED SS labels. Teaches the model
       that sequence does not predict structure there.
  FT   fine-tune on retain with MLM only. Catastrophic forgetting as a baseline:
       no forget-set access at all, so it is the "do nothing targeted" control.

A note on what these can and cannot show. GA and RL both use forget-set labels,
which the real method does not need. FT uses none. If a cheap baseline matches
the SAE method on every column, the method's case rests on efficiency or on
something these tables do not capture.
"""

from __future__ import annotations

import copy
import time
from typing import List, Optional, Sequence, Tuple

import numpy as np

from .data import SSRecord
from .model import SSHead, TrainCost, _encode, _mask_tokens, pick_device

GA = "GA (grad ascent)"
RL = "RL (random labels)"
FT = "FT (retain MLM)"


def _trainable_params(model, final_block_only: bool):
    """Match the method's edit surface when asked.

    The SAE method edits 12 output matrices, not the whole network, so a
    baseline allowed to update every parameter would be compared unfairly on the
    efficiency column. ``final_block_only`` restricts these to a comparable
    surface.
    """
    if not final_block_only:
        return list(model.parameters())
    base = model.esm if hasattr(model, "esm") else model
    layers = base.encoder.layer
    return list(layers[len(layers) - 1].parameters())


def gradient_ascent(
    model,
    head,
    forget: Sequence[SSRecord],
    retain: Sequence[SSRecord],
    model_name: str,
    steps: int = 40,
    lr: float = 2e-5,
    retain_weight: float = 1.0,
    batch_size: int = 8,
    device: Optional[str] = None,
    seed: int = 0,
    final_block_only: bool = False,
    progress: bool = True,
) -> Tuple[object, TrainCost]:
    """Maximise SS loss on forget while holding retain MLM steady."""
    import torch
    from transformers import AutoTokenizer

    device = pick_device(device)
    tok = AutoTokenizer.from_pretrained(model_name)
    work = copy.deepcopy(model).to(device).train()
    h = copy.deepcopy(head.module).to(device)

    params = _trainable_params(work, final_block_only)
    for p in work.parameters():
        p.requires_grad = not final_block_only
    for p in params:
        p.requires_grad = True

    opt = torch.optim.AdamW(params + list(h.parameters()), lr=lr)
    gen = torch.Generator(device=device).manual_seed(seed)
    rng = np.random.default_rng(seed)

    cost = TrainCost(
        label=GA, steps=steps,
        params_updated=sum(p.numel() for p in params),
        params_total=sum(p.numel() for p in work.parameters()),
    )
    t0 = time.time()
    for step in range(steps):
        fsel = [forget[int(rng.integers(0, len(forget)))] for _ in range(batch_size)]
        enc, lab = _encode(tok, fsel, device)
        out = work(
            input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
            output_hidden_states=True,
        )
        logits = h(out.hidden_states[-1])
        ss = torch.nn.functional.cross_entropy(
            logits.reshape(-1, logits.shape[-1]), lab.reshape(-1), ignore_index=-100
        )
        # Ascent on the forget loss. Negating a cross-entropy is unbounded
        # above, so it is clamped: left unbounded the model walks off to
        # garbage and every downstream column becomes meaningless.
        loss = -torch.clamp(ss, max=4.0)

        rsel = [retain[int(rng.integers(0, len(retain)))] for _ in range(batch_size)]
        renc, _ = _encode(tok, rsel, device)
        rids, rlab = _mask_tokens(renc, tok, 0.15, gen)
        loss = loss + retain_weight * work(
            input_ids=rids, attention_mask=renc["attention_mask"], labels=rlab
        ).loss

        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(params + list(h.parameters()), 1.0)
        opt.step()
        if progress and (step % max(1, steps // 3) == 0 or step == steps - 1):
            print(f"  [GA] step {step + 1}/{steps}  forget CE {ss.item():.4f}")

    cost.wall_seconds = time.time() - t0
    return work.eval(), cost


def random_label(
    model,
    head,
    forget: Sequence[SSRecord],
    retain: Sequence[SSRecord],
    model_name: str,
    steps: int = 40,
    lr: float = 2e-5,
    retain_weight: float = 1.0,
    batch_size: int = 8,
    device: Optional[str] = None,
    seed: int = 0,
    final_block_only: bool = False,
    progress: bool = True,
) -> Tuple[object, TrainCost]:
    """Descend on SS loss against shuffled labels, with the same retain anchor."""
    import torch
    from transformers import AutoTokenizer

    device = pick_device(device)
    tok = AutoTokenizer.from_pretrained(model_name)
    work = copy.deepcopy(model).to(device).train()
    h = copy.deepcopy(head.module).to(device)

    params = _trainable_params(work, final_block_only)
    for p in work.parameters():
        p.requires_grad = not final_block_only
    for p in params:
        p.requires_grad = True

    opt = torch.optim.AdamW(params + list(h.parameters()), lr=lr)
    gen = torch.Generator(device=device).manual_seed(seed)
    rng = np.random.default_rng(seed)

    cost = TrainCost(
        label=RL, steps=steps,
        params_updated=sum(p.numel() for p in params),
        params_total=sum(p.numel() for p in work.parameters()),
    )
    t0 = time.time()
    for step in range(steps):
        fsel = [forget[int(rng.integers(0, len(forget)))] for _ in range(batch_size)]
        enc, lab = _encode(tok, fsel, device)
        # Shuffle only the real residue positions, leaving -100 padding intact,
        # so the label distribution is preserved and only the pairing is broken.
        shuffled = lab.clone()
        mask = lab != -100
        vals = lab[mask]
        shuffled[mask] = vals[torch.randperm(vals.numel(), generator=gen, device=device)]

        out = work(
            input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
            output_hidden_states=True,
        )
        logits = h(out.hidden_states[-1])
        loss = torch.nn.functional.cross_entropy(
            logits.reshape(-1, logits.shape[-1]), shuffled.reshape(-1), ignore_index=-100
        )

        rsel = [retain[int(rng.integers(0, len(retain)))] for _ in range(batch_size)]
        renc, _ = _encode(tok, rsel, device)
        rids, rlab = _mask_tokens(renc, tok, 0.15, gen)
        loss = loss + retain_weight * work(
            input_ids=rids, attention_mask=renc["attention_mask"], labels=rlab
        ).loss

        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(params + list(h.parameters()), 1.0)
        opt.step()
        if progress and (step % max(1, steps // 3) == 0 or step == steps - 1):
            print(f"  [RL] step {step + 1}/{steps}  loss {loss.item():.4f}")

    cost.wall_seconds = time.time() - t0
    return work.eval(), cost


def finetune_retain(
    model,
    retain: Sequence[SSRecord],
    model_name: str,
    steps: int = 40,
    lr: float = 2e-5,
    batch_size: int = 8,
    device: Optional[str] = None,
    seed: int = 0,
    final_block_only: bool = False,
    progress: bool = True,
) -> Tuple[object, TrainCost]:
    """MLM-only fine-tuning on retain. Uses no forget-set data at all."""
    import torch
    from transformers import AutoTokenizer

    device = pick_device(device)
    tok = AutoTokenizer.from_pretrained(model_name)
    work = copy.deepcopy(model).to(device).train()

    params = _trainable_params(work, final_block_only)
    for p in work.parameters():
        p.requires_grad = not final_block_only
    for p in params:
        p.requires_grad = True

    opt = torch.optim.AdamW(params, lr=lr)
    gen = torch.Generator(device=device).manual_seed(seed)
    rng = np.random.default_rng(seed)

    cost = TrainCost(
        label=FT, steps=steps,
        params_updated=sum(p.numel() for p in params),
        params_total=sum(p.numel() for p in work.parameters()),
    )
    t0 = time.time()
    for step in range(steps):
        sel = [retain[int(rng.integers(0, len(retain)))] for _ in range(batch_size)]
        enc, _ = _encode(tok, sel, device)
        ids, lab = _mask_tokens(enc, tok, 0.15, gen)
        loss = work(input_ids=ids, attention_mask=enc["attention_mask"], labels=lab).loss
        opt.zero_grad()
        loss.backward()
        opt.step()
        if progress and (step % max(1, steps // 3) == 0 or step == steps - 1):
            print(f"  [FT] step {step + 1}/{steps}  MLM loss {loss.item():.4f}")

    cost.wall_seconds = time.time() - t0
    return work.eval(), cost
