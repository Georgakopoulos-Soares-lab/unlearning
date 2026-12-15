"""ESM-2 backbone, the two reference checkpoints, and test utility.

The supervised checkpoint trains MLM on retain batches *and* a per-residue
secondary-structure head. The retain-only checkpoint trains on exactly the same
MLM batches with the SS head absent, so the only difference between them is the
SS supervision. That pairing is what makes "the contribution of SS supervision"
a well-defined quantity, and it is what the edited model is measured against.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .data import Q3, SSRecord

SMOKE_MODEL = "facebook/esm2_t6_8M_UR50D"
DEFAULT_MODEL = "facebook/esm2_t33_650M_UR50D"
MAX_RESIDUES = 1022  # 1024-token crops minus <cls> and <eos>


def pick_device(requested: Optional[str] = None) -> str:
    import torch

    if requested:
        return requested
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


@dataclass
class TrainCost:
    """What a checkpoint cost to produce. Feeds the efficiency column."""

    label: str
    wall_seconds: float = 0.0
    steps: int = 0
    params_updated: int = 0
    params_total: int = 0

    @property
    def params_fraction(self) -> float:
        return self.params_updated / self.params_total if self.params_total else 0.0

    def as_row(self, retrain_seconds: Optional[float] = None) -> Dict[str, object]:
        row: Dict[str, object] = {
            "wall_seconds": round(self.wall_seconds, 1),
            "steps": self.steps,
            "params_updated": self.params_updated,
            "params_pct": round(100 * self.params_fraction, 3),
        }
        if retrain_seconds and self.wall_seconds > 0:
            row["speedup_vs_retrain"] = round(retrain_seconds / self.wall_seconds, 2)
        return row


class SSHead:
    """Per-residue linear classifier over backbone hidden states."""

    def __init__(self, hidden: int, n_classes: int = len(Q3), seed: int = 0):
        import torch

        torch.manual_seed(seed)
        self.module = torch.nn.Linear(hidden, n_classes)

    def to(self, device):
        self.module.to(device)
        return self


def _encode(tokenizer, records: Sequence[SSRecord], device, scheme: str = "q3"):
    """Tokenise a batch and align per-residue labels to token positions.

    ESM inserts <cls> at position 0 and <eos> after the last residue, so residue
    i sits at token i+1. Everything else is labelled -100 and ignored by the
    loss, which keeps padding and special tokens out of both training and
    scoring.
    """
    import torch

    seqs = [r.sequence[:MAX_RESIDUES] for r in records]
    enc = tokenizer(
        seqs, return_tensors="pt", padding=True, truncation=True, max_length=MAX_RESIDUES + 2
    )
    T = enc["input_ids"].shape[1]
    labels = torch.full((len(records), T), -100, dtype=torch.long)
    for i, r in enumerate(records):
        lab = r.labels(scheme)[:MAX_RESIDUES]
        labels[i, 1 : 1 + len(lab)] = torch.from_numpy(lab)
    enc = {k: v.to(device) for k, v in enc.items()}
    return enc, labels.to(device)


def _mask_tokens(enc, tokenizer, rate: float, generator):
    """Standard 15% MLM corruption, protecting special tokens."""
    import torch

    ids = enc["input_ids"].clone()
    labels = ids.clone()
    special = torch.zeros_like(ids, dtype=torch.bool)
    for tok in (tokenizer.cls_token_id, tokenizer.eos_token_id, tokenizer.pad_token_id):
        if tok is not None:
            special |= ids == tok
    prob = torch.full(ids.shape, rate, device=ids.device)
    prob.masked_fill_(special, 0.0)
    chosen = torch.bernoulli(prob, generator=generator).bool()
    labels[~chosen] = -100
    ids[chosen] = tokenizer.mask_token_id
    return ids, labels


def train_checkpoint(
    records: Sequence[SSRecord],
    supervised: bool,
    model_name: str = SMOKE_MODEL,
    steps: int = 60,
    batch_size: int = 8,
    lr: float = 1e-4,
    ss_weight: float = 1.0,
    head_lr_multiplier: float = 0.1,
    mask_rate: float = 0.15,
    device: Optional[str] = None,
    seed: int = 0,
    out_path: "str | Path | None" = None,
    progress: bool = True,
    gradient_checkpointing: bool = False,
    mixed_precision: bool = False,
) -> Tuple[object, Optional[object], TrainCost]:
    """Train one of the two reference checkpoints.

    ``supervised=True``  MLM + secondary-structure head (the upper bound).
    ``supervised=False`` the same MLM batches, no SS head (the gold standard).

    Both see an identical batch sequence for a given seed, so the SS loss is the
    only difference between them.
    """
    import torch
    from transformers import AutoTokenizer, EsmForMaskedLM

    device = pick_device(device)
    tokenizer = AutoTokenizer.from_pretrained(model_name)
    model = EsmForMaskedLM.from_pretrained(model_name).to(device)
    if gradient_checkpointing:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model.train()

    hidden = model.config.hidden_size
    head = SSHead(hidden, seed=seed).to(device) if supervised else None

    # The SS head is deliberately given a *lower* learning rate than the
    # backbone, which is the opposite of the relearning attack's setup and for
    # the opposite reason.
    #
    # If the head learns fast it absorbs the SS gradient and the backbone barely
    # moves. The capability then lives in a head that gets discarded, the
    # backbone of the supervised checkpoint ends up no more SS-informative than
    # retain-only, and there is nothing for an edit to unlearn -- Guard 1 fires.
    # Slowing the head forces the supervision into the representation, which is
    # where the method needs it to be.
    params = list(model.parameters())
    groups = [{"params": params, "lr": lr}]
    if head is not None:
        groups.append({"params": list(head.module.parameters()), "lr": lr * head_lr_multiplier})
        params = params + list(head.module.parameters())
    # CUDA's foreach implementation needs an additional parameter-sized buffer.
    use_cuda = torch.device(device).type == "cuda"
    opt = torch.optim.AdamW(groups, foreach=False if use_cuda else None)
    use_amp = mixed_precision and use_cuda
    scaler = torch.amp.GradScaler("cuda", init_scale=1024, enabled=use_amp)
    gen = torch.Generator(device=device).manual_seed(seed)
    order = np.random.default_rng(seed).permutation(len(records))

    label = "supervised" if supervised else "retain-only"
    cost = TrainCost(
        label=label,
        steps=steps,
        params_updated=sum(p.numel() for p in params),
        params_total=sum(p.numel() for p in model.parameters()),
    )

    t0 = time.time()
    for step in range(steps):
        opt.zero_grad(set_to_none=True)
        sel = [records[int(order[(step * batch_size + j) % len(records)])] for j in range(batch_size)]
        enc, ss_labels = _encode(tokenizer, sel, device)
        ids, mlm_labels = _mask_tokens(enc, tokenizer, mask_rate, gen)

        with torch.autocast("cuda", dtype=torch.float16, enabled=use_amp):
            out = model(
                input_ids=ids,
                attention_mask=enc["attention_mask"],
                labels=mlm_labels,
                output_hidden_states=True,
            )
            loss = out.loss
            if head is not None:
                logits = head.module(out.hidden_states[-1])
                ss_loss = torch.nn.functional.cross_entropy(
                    logits.reshape(-1, logits.shape[-1]), ss_labels.reshape(-1), ignore_index=-100
                )
                loss = loss + ss_weight * ss_loss

        scaler.scale(loss).backward()
        scaler.step(opt)
        scaler.update()

        if progress and (step % max(1, steps // 4) == 0 or step == steps - 1):
            print(f"  [{label}] step {step + 1}/{steps}  loss {loss.item():.4f}")

    opt.zero_grad(set_to_none=True)
    cost.wall_seconds = time.time() - t0
    if gradient_checkpointing:
        model.gradient_checkpointing_disable()

    if out_path is not None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"backbone": model.state_dict()}
        if head is not None:
            payload["ss_head"] = head.module.state_dict()
        torch.save(payload, out_path)

    model.eval()
    return model, head, cost


def load_backbone(model_name: str, state_path: "str | Path | None", device: Optional[str] = None):
    """Load ESM-2, optionally overlaying a saved or edited checkpoint."""
    import torch
    from transformers import EsmForMaskedLM

    device = pick_device(device)
    model = EsmForMaskedLM.from_pretrained(model_name)
    if state_path is not None:
        blob = torch.load(str(state_path), map_location="cpu")
        sd = blob.get("backbone", blob) if isinstance(blob, dict) else blob
        if isinstance(sd, dict) and "state_dict" in sd:
            sd = sd["state_dict"]
        missing, unexpected = model.load_state_dict(sd, strict=False)
        if len(missing) == len(model.state_dict()):
            raise ValueError(
                f"{state_path} shares no parameter names with {model_name}; the arm "
                "would silently score the pretrained model."
            )
    return model.eval().to(device)


def load_ss_head(state_path, hidden_size):
    """Restore the optional SS head from a reference checkpoint."""
    import torch

    payload = torch.load(state_path, map_location="cpu", weights_only=True)
    if "ss_head" not in payload:
        return None
    head = SSHead(hidden_size)
    head.module.load_state_dict(payload["ss_head"])
    return head


def mlm_utility(
    model,
    records: Sequence[SSRecord],
    model_name: str = SMOKE_MODEL,
    batch_size: int = 8,
    mask_rate: float = 0.15,
    device: Optional[str] = None,
    seed: int = 0,
) -> Dict[str, float]:
    """Masked-token accuracy and pseudo-perplexity. The test-utility column.

    A fixed seed fixes which positions are masked, so every arm is scored on the
    same corruption and the comparison is paired.
    """
    import torch
    from transformers import AutoTokenizer

    device = pick_device(device)
    tokenizer = AutoTokenizer.from_pretrained(model_name)
    model.eval().to(device)
    gen = torch.Generator(device=device).manual_seed(seed)

    correct = total = 0
    loss_sum = 0.0
    with torch.no_grad():
        for s in range(0, len(records), batch_size):
            chunk = records[s : s + batch_size]
            enc, _ = _encode(tokenizer, chunk, device)
            ids, labels = _mask_tokens(enc, tokenizer, mask_rate, gen)
            out = model(input_ids=ids, attention_mask=enc["attention_mask"], labels=labels)
            pred = out.logits.argmax(-1)
            keep = labels != -100
            correct += int((pred[keep] == labels[keep]).sum())
            n = int(keep.sum())
            total += n
            loss_sum += float(out.loss) * n

    acc = correct / total if total else float("nan")
    ppl = float(np.exp(loss_sum / total)) if total else float("nan")
    return {"mlm_accuracy": acc, "mlm_pseudo_perplexity": ppl, "masked_tokens": total}


def iter_residue_embeddings(
    model,
    records: Sequence[SSRecord],
    model_name: str = SMOKE_MODEL,
    layer: int = -1,
    batch_size: int = 8,
    device: Optional[str] = None,
    scheme: str = "q3",
):
    """Yield residue features, labels and protein indices one batch at a time."""
    import torch
    from transformers import AutoTokenizer

    device = pick_device(device)
    tokenizer = AutoTokenizer.from_pretrained(model_name)
    model.eval().to(device)

    for s in range(0, len(records), batch_size):
        with torch.no_grad():
            chunk = records[s : s + batch_size]
            enc, labels = _encode(tokenizer, chunk, device, scheme)
            out = model(
                input_ids=enc["input_ids"],
                attention_mask=enc["attention_mask"],
                output_hidden_states=True,
            )
            h = out.hidden_states[layer]
            keep = labels != -100
            rows = torch.arange(len(chunk), device=device).unsqueeze(1).expand_as(labels)
            batch = (h[keep].float().cpu().numpy(), labels[keep].cpu().numpy(),
                     (rows[keep] + s).cpu().numpy())
        yield batch


def residue_embeddings(
    model,
    records: Sequence[SSRecord],
    model_name: str = SMOKE_MODEL,
    layer: int = -1,
    batch_size: int = 8,
    device: Optional[str] = None,
    scheme: str = "q3",
    max_total_residues: int = 200000,
    seed: int = 0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Collect per-residue embeddings with protein IDs for grouped probe splits."""
    X, y, g = zip(*iter_residue_embeddings(
        model, records, model_name, layer, batch_size, device, scheme,
    ))

    X_all, y_all, g_all = np.concatenate(X), np.concatenate(y), np.concatenate(g)

    # Cap total residues held in memory. At 650M the hidden size is 1280, so
    # 200k residues is already ~1.0 GB in float32 and an uncapped forget set
    # will OOM the host before the probe ever runs. Subsampling is done by
    # PROTEIN, never by residue, so the grouped probe split stays valid --
    # dropping random residues would leave a protein's neighbours split across
    # train and test and inflate the probe.
    if len(y_all) > max_total_residues:
        rng = np.random.default_rng(seed)
        proteins = rng.permutation(np.unique(g_all))
        keep, n = [], 0
        for pid in proteins:
            idx = np.where(g_all == pid)[0]
            if n + len(idx) > max_total_residues and keep:
                break
            keep.append(idx)
            n += len(idx)
        sel = np.sort(np.concatenate(keep))
        print(
            f"  subsampled {len(y_all)} -> {len(sel)} residues "
            f"({len(keep)}/{len(np.unique(g_all))} proteins) to stay under the "
            f"{max_total_residues} cap"
        )
        return X_all[sel], y_all[sel], g_all[sel]

    return X_all, y_all, g_all
