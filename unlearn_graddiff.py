"""GradDiff / MaxEnt unlearning for GenomeOcean on the next-token objective.

--method graddiff (default):
    loss = -alpha_forget * min(CE(forget batch), cap) + alpha_retain * CE(retain batch)
--method maxent (no ascent; bounded below):
    loss =  alpha_forget * CE(forget logits, uniform over non-special vocab) + alpha_retain * CE(retain batch)
    The forget term is minimized at a uniform next-token distribution (value ln(4091) ~= 8.32);
    same idea as evo2_unlearn_pipeline/maxent_forward_step.py, with the BPE vocab in place of ACGT.

Forget = phage_fragments train; retain = every RETAIN_TASKS train set (each retain batch is
drawn from one task chosen uniformly). cap defaults to 8.3 ~= ln(4096), the uniform-prediction
loss, so ascent stops pushing once the model is at chance on forget tokens.

Logs dev next-token CE for every task before and after; saves the model with save_pretrained
to runs/<run-name>/model so extract_features.py --checkpoint can probe it.

Usage:
    python unlearn_graddiff.py --model 100M --run-name gd_100M_phage
"""
from __future__ import annotations

import argparse
import json
import random
import time

import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import FORGET_TASKS, HERE, MODELS, RETAIN_TASKS, load_task_split

RUNS_DIR = HERE / "runs"


def balanced_epoch_order(y: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """One epoch: every index exactly once, classes round-robin interleaved (each shuffled), so any
    contiguous batch whose size is a multiple of n_classes is class-balanced while classes last."""
    pools = [rng.permutation(np.flatnonzero(y == c)) for c in np.unique(y)]
    order, i = [], 0
    while any(i < len(p) for p in pools):
        order += [p[i] for p in pools if i < len(p)]
        i += 1
    return np.array(order)


class BalancedCycler:
    """Endless class-balanced sampler: each class cycles through its own reshuffled order."""

    def __init__(self, y: np.ndarray, seed: int):
        self.rng = np.random.default_rng(seed)
        self.classes = np.unique(y)
        self.idx = {c: np.flatnonzero(y == c) for c in self.classes}
        self.order = {c: self.rng.permutation(self.idx[c]) for c in self.classes}
        self.pos = {c: 0 for c in self.classes}
        self.passes = {c: 0 for c in self.classes}

    def _next(self, c):
        if self.pos[c] == len(self.order[c]):
            self.order[c], self.pos[c] = self.rng.permutation(self.idx[c]), 0
            self.passes[c] += 1
        self.pos[c] += 1
        return self.order[c][self.pos[c] - 1]

    def take(self, n: int) -> list[int]:
        k = len(self.classes)
        out = [self._next(self.classes[j % k]) for j in range(n)]
        return out


def ntp_loss(model, tok, seqs, max_length, device):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=max_length).to(device)
    ids, attn = enc["input_ids"], enc["attention_mask"]
    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        logits = model(input_ids=ids, attention_mask=attn).logits
    labels = ids[:, 1:].masked_fill(attn[:, 1:] == 0, -100)
    return F.cross_entropy(logits[:, :-1].float().reshape(-1, logits.shape[-1]), labels.reshape(-1),
                           ignore_index=-100)


def maxent_loss(model, tok, seqs, max_length, device, keep: torch.Tensor):
    """Mean over real next-token positions of -mean_{v in keep} log p(v)."""
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=max_length).to(device)
    ids, attn = enc["input_ids"], enc["attention_mask"]
    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        logits = model(input_ids=ids, attention_mask=attn).logits
    logp = torch.log_softmax(logits[:, :-1].float(), dim=-1)
    per_pos = -logp[..., keep].mean(-1)
    m = attn[:, 1:].float()
    return (per_pos * m).sum() / m.sum()


def maxent_lens_loss(model, tok, seqs, max_length, device, keep: torch.Tensor,
                     layers: list[int], n_pos: int, rng: np.random.Generator):
    """MaxEnt through a LOGIT LENS at every layer: mean_l maxent(lm_head(norm(h_l))).

    Output-only MaxEnt leaves the intermediate representations untouched -- the probe just reads
    an earlier layer (measured: best-layer retention 98%). Decoding every layer through the final
    norm + lm_head and pushing each to uniform applies the objective at depth.

    Positions are subsampled (`n_pos` per sequence) because the vocab projection is the memory
    cost: a full 8x2048 batch over 12 layers is ~3.2 GB of logits in fp32.
    """
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=max_length).to(device)
    ids, attn = enc["input_ids"], enc["attention_mask"]
    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        hs = model.model(input_ids=ids, attention_mask=attn, output_hidden_states=True).hidden_states
    B, T = ids.shape
    valid = attn[:, 1:].bool()                      # position t is usable if token t+1 is real
    total = torch.zeros((), device=device)
    for b in range(B):
        idx_b = torch.nonzero(valid[b], as_tuple=False).squeeze(-1)
        if idx_b.numel() > n_pos:
            pick = torch.as_tensor(rng.choice(idx_b.numel(), n_pos, replace=False), device=device)
            idx_b = idx_b[pick]
        for l in layers:
            h = hs[l][b, idx_b]                     # (P, d)
            # hidden_states[last] ALREADY has the final RMSNorm applied (verified: its per-token
            # RMS is 1.20 vs 0.01-0.19 for the raw stream), so norming it again is wrong.
            with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
                logits = model.lm_head(h if l == len(hs) - 1 else model.model.norm(h))
            logp = torch.log_softmax(logits.float(), dim=-1)
            total = total + (-logp[..., keep].mean(-1)).mean()
    return total / (B * len(layers))


@torch.no_grad()
def eval_ntp(model, tok, tasks, args, device) -> dict[str, float]:
    model.eval()
    out = {}
    for task in tasks:
        seqs, _ = load_task_split(task, "dev")
        seqs = seqs[: args.eval_n]
        losses = [ntp_loss(model, tok, seqs[i:i + args.eval_batch_size], args.max_length, device).item()
                  for i in range(0, len(seqs), args.eval_batch_size)]
        out[task] = float(np.mean(losses))
    model.train()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default=FORGET_TASKS[0])
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--method", choices=["graddiff", "maxent", "maxent_lens"], default="graddiff")
    ap.add_argument("--lens-layers", default="1-12",
                    help="maxent_lens: hidden_state indices to decode, e.g. '1-12' or '4,8,12'. "
                         "Layer 0 is the frozen embedding readout and is excluded by default.")
    ap.add_argument("--lens-pos", type=int, default=256,
                    help="maxent_lens: token positions sampled per sequence (vocab projection is "
                         "the memory cost)")
    ap.add_argument("--steps", type=int, default=500, help="ignored when --forget-epochs > 0")
    ap.add_argument("--max-steps", type=int, default=0,
                    help="truncate an epoch-mode run after this many steps (keeps the balanced "
                         "batch order; 0 = run the full schedule)")
    ap.add_argument("--forget-epochs", type=int, default=0,
                    help="if > 0: every forget train seq is seen exactly this many times, in class-balanced "
                         "batches; retain batches are class-balanced cyclic draws of the same size")
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--alpha-forget", type=float, default=1.0)
    ap.add_argument("--alpha-retain", type=float, default=1.0)
    ap.add_argument("--forget-loss-cap", type=float, default=8.3, help="graddiff only; 0 disables the cap")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--eval-batch-size", type=int, default=16)
    ap.add_argument("--eval-n", type=int, default=256, help="dev seqs per task for CE eval")
    ap.add_argument("--eval-every", type=int, default=100)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--train-embeddings", action="store_true",
                    help="also update the token-embedding table (default: frozen)")
    ap.add_argument("--train-lm-head", action="store_true", default=True,
                    help="update lm_head (default: yes -- the LM objective acts through it)")
    args = ap.parse_args()
    from common import record_provenance      # every invocation, every hyperparameter
    record_provenance("unlearn_graddiff.py", args)

    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(device)
    model.train()
    special = set(tok.all_special_ids)
    keep = torch.tensor([v for v in range(model.config.vocab_size) if v not in special], device=device)

    def _parse(spec, n):
        out = []
        for part in spec.split(","):
            a, b = (part.split("-") + [part])[:2] if "-" in part else (part, part)
            out += list(range(int(a), int(b) + 1))
        bad = [l for l in out if not 0 <= l < n]
        if bad:
            raise SystemExit(f"--lens-layers {bad} outside 0..{n - 1}")
        return out

    lens_layers = _parse(args.lens_layers, model.config.num_hidden_layers + 1)
    if args.method == "maxent_lens":
        print(f"[GD] logit-lens layers {lens_layers}, {args.lens_pos} positions/seq", flush=True)

    forget, yf = load_task_split(args.forget, "train")
    retain = {t: load_task_split(t, "train") for t in args.retain}
    tasks = [args.forget] + args.retain
    np_rng = np.random.default_rng(args.seed)
    if args.forget_epochs > 0:
        f_order = np.concatenate([balanced_epoch_order(yf, np_rng) for _ in range(args.forget_epochs)])
        args.steps = int(np.ceil(len(f_order) / args.batch_size))
        if args.max_steps:
            args.steps = min(args.steps, args.max_steps)
            print(f"[GD] truncating to {args.steps} steps "
                  f"({args.steps * args.batch_size / len(forget):.2f} forget epochs)", flush=True)
    else:
        f_order = None
    cyclers = {t: BalancedCycler(y, args.seed + 1 + i) for i, (t, (_, y)) in enumerate(retain.items())}
    print(f"[GD] method={args.method} {name} forget={args.forget} ({len(forget)}) retain={list(retain)} steps={args.steps} "
          f"lr={args.lr} af={args.alpha_forget} ar={args.alpha_retain} cap={args.forget_loss_cap}", flush=True)

    before = eval_ntp(model, tok, tasks, args, device)
    print("[GD] before dev CE: " + " ".join(f"{k}={v:.4f}" for k, v in before.items()), flush=True)

    model.model.embed_tokens.weight.requires_grad_(args.train_embeddings)
    trainable = [q for q in model.parameters() if q.requires_grad]
    print(f"[GD] embeddings {'trainable' if args.train_embeddings else 'FROZEN'}; "
          f"{sum(q.numel() for q in trainable):,} trainable params", flush=True)
    opt = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.0)
    log, evals = [], [{"step": 0, **before}]
    t0 = time.time()
    for step in range(1, args.steps + 1):
        opt.zero_grad(set_to_none=True)
        rt = rng.choice(args.retain)
        if f_order is not None:
            fb = f_order[(step - 1) * args.batch_size: step * args.batch_size]
        else:
            fb = np_rng.choice(len(forget), args.batch_size, replace=False)
        rb = cyclers[rt].take(len(fb))
        L_r = ntp_loss(model, tok, [retain[rt][0][i] for i in rb], args.max_length, device)
        if args.method == "maxent_lens":
            L_f = maxent_lens_loss(model, tok, [forget[i] for i in fb], args.max_length, device,
                                   keep, lens_layers, args.lens_pos, np_rng)
            loss = args.alpha_forget * L_f + args.alpha_retain * L_r
        elif args.method == "maxent":
            L_f = maxent_loss(model, tok, [forget[i] for i in fb], args.max_length, device, keep)
            loss = args.alpha_forget * L_f + args.alpha_retain * L_r
        else:
            L_f = ntp_loss(model, tok, [forget[i] for i in fb], args.max_length, device)
            L_f_eff = torch.clamp(L_f, max=args.forget_loss_cap) if args.forget_loss_cap > 0 else L_f
            loss = -args.alpha_forget * L_f_eff + args.alpha_retain * L_r
        loss.backward()
        if args.grad_clip > 0:
            torch.nn.utils.clip_grad_norm_(trainable, args.grad_clip)
        opt.step()
        if step == 1 or step % 25 == 0:
            log.append({"step": step, "retain_task": rt, "L_forget": L_f.item(), "L_retain": L_r.item()})
            print(f"[GD] step {step}: L_forget={L_f.item():.4f} L_retain({rt})={L_r.item():.4f}", flush=True)
        if step % args.eval_every == 0 or step == args.steps:
            e = eval_ntp(model, tok, tasks, args, device)
            evals.append({"step": step, **e})
            print(f"[GD] eval step {step}: " + " ".join(f"{k}={v:.4f}" for k, v in e.items()), flush=True)
    elapsed = time.time() - t0
    retain_passes = {t: c.passes[c.classes[0]] for t, c in cyclers.items()}
    print(f"[GD] steps={args.steps} forget seqs seen={args.steps * args.batch_size if f_order is None else len(f_order)} "
          f"retain full passes (class 0)={retain_passes}", flush=True)

    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    model.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps(
        {"args": vars(args), "elapsed_sec": elapsed, "retain_passes": retain_passes, "before": before, "after": evals[-1],
         "evals": evals, "train_log": log}, indent=2) + "\n")
    print(f"[GD] done in {elapsed:.0f}s; saved {run_dir}", flush=True)


if __name__ == "__main__":
    main()
