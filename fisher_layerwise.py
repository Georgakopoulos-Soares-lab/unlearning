"""Layer-by-layer discriminant-subspace unlearning (gradient LEACE with a Fisher objective).

Goal: remove the forget task's *linearly decodable class structure* at every depth, and nothing
else. MaxEnt on the LM head destroys generation across the whole forget domain (measured: phage
predictive entropy 8.28 against a 8.32-nat uniform ceiling); this never touches the LM objective.

Bottom-up, for l = 1 .. n_layers (l = residual stream after block l-1), training block l-1 only.
Editing block k changes only layers > k, so one pass is self-consistent and a finished layer is
never disturbed again.

OBJECTIVE, per step:

    loss =        J_f(U)                                  Fisher ratio of the forget classes inside
                                                          U = span{mu_c - mu}, the RAW class-mean
                                                          differences (dim k = C_f - 1)
         + lam_fp * ||(I - U U^T)(z_f - z_f_orig)||^2/s_f forget features pinned OUTSIDE U
         + lam_r  * ||z_r - z_r_orig||^2 / s_r            retain features pinned to the ORIGINAL

The second term is what makes the edit surgical: the only subspace allowed to move is the one
carrying class information. Everything else about the forget representation -- the part that
supports generation -- is held at its original value.

TWO MEASURED BUGS THIS DESIGN EXISTS TO AVOID (both found by instrumenting an earlier version):

1. Minibatch Fisher in d=768 is almost pure noise. Estimating tr(M^-1 S_b) from a batch of 48 with
   M = S_w + shrinkage gives J = 33.6 for phage at L1 against 0.91 at n=3072, decaying as ~1/n:
   with n < d the regularized inverse finds apparent separation in random directions. (Sanity
   check: probe AUROC 0.923 implies Delta^2 ~ 8.1, so J ~ 0.25 Delta^2 ~ 2.0 -- the large-n end is
   the real one.) FIX: every high-dimensional estimate (S_w, the discriminant directions) comes
   from a LARGE no-grad pass; the differentiable quantity lives in k <= 2 dimensions, where a
   48-sequence batch is 24+ samples per dimension. J stays scale-invariant because both S_b and
   S_w inside U are differentiated through -- with either detached, the optimiser can deflate J
   for every task at once by inflating the representation scale, which was also measured.

2. Anchoring the retain baseline to the CURRENT model lets damage ratchet. Measured: layer 1 cut
   splice J from 10.128 to 1.564, then layer 2 re-measured its "baseline" on the wrecked model
   (0.062) and faithfully preserved that, all the way up. FIX: every anchor -- retain features,
   retain AUROC, the forget complement -- refers to the ORIGINAL model, computed once before any
   editing.

STOPPING: a held-out linear probe, not J. Per layer the forget probe is driven to the RANDOM-INIT
floor for that layer (--floor-csv), not to chance: forgetting means reaching what an untrained
network gives, and going below it only buys extra damage. Retain probes are watched against the
original model and the layer stops early if one falls more than --retain-tol.

Usage:
    python fisher_layerwise.py --model 100M --retain splice_reconstructed \
        --run-name fish_100M_phage_splice
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import (HERE, MODELS, linear_probe, load_task_split, record_provenance,
                    stratified_subsample)

RUNS_DIR = HERE / "runs"
DEV = "cuda" if torch.cuda.is_available() else "cpu"


class _Stop(Exception):
    """Raised by the block hook once the target block has run: nothing above it is needed."""


def pool(h, mask):
    m = mask.unsqueeze(-1).to(h.dtype)
    return (h * m).sum(1) / m.sum(1)


def pooled_at(model, tok, seqs, blk, max_len, grad: bool):
    """Mean-pooled residual stream after block `blk`, cutting the forward right there."""
    cache = {}

    def grab(m, i, o):
        cache["h"] = o[0] if isinstance(o, tuple) else o
        raise _Stop

    hook = model.model.layers[blk].register_forward_hook(grab)
    try:
        enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
                  max_length=max_len).to(DEV)
        with (torch.enable_grad() if grad else torch.no_grad()):
            try:
                model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"])
            except _Stop:
                pass
        return pool(cache["h"], enc["attention_mask"])
    finally:
        hook.remove()


@torch.no_grad()
def big_pass(model, tok, seqs, blk, micro, max_len):
    out = [pooled_at(model, tok, seqs[i:i + micro], blk, max_len, grad=False).float().cpu()
           for i in range(0, len(seqs), micro)]
    return torch.cat(out)


@torch.no_grad()
def all_layer_pass(model, tok, seqs, micro, max_len):
    """Pooled features at EVERY layer in one forward (used once, on the original model)."""
    chunks = []
    for i in range(0, len(seqs), micro):
        enc = tok(seqs[i:i + micro], return_tensors="pt", padding=True, truncation=True,
                  max_length=max_len).to(DEV)
        hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                         output_hidden_states=True).hidden_states
        chunks.append(torch.stack([pool(h, enc["attention_mask"]).float() for h in hs]).cpu())
    return torch.cat(chunks, dim=1)                      # (n_layers+1, N, d)


def discriminant_dirs(Z, y, n_classes, gamma=None):
    """Orthonormal basis of span{mu_c - mu} from a LARGE sample -- the RAW class-mean differences.

    Not the LDA directions M^-1 (mu_c - mu). Measured, at the base model: projecting out the
    whitened LDA direction leaves the probe untouched (AUROC 0.859 -> 0.858 at L1), because
    M^-1 dmu is not parallel to dmu and the orthogonal complement still carries most of the mean
    gap. Projecting out span(dmu) instead reproduces true LEACE: 0.859 -> 0.557 vs LEACE's 0.551
    at L1, and 0.972 -> 0.579 vs 0.547 at L6. Making the class means coincide is what defeats a
    linear probe, so span(dmu) is the subspace to erase.

    gamma is accepted and ignored (no covariance inverse is needed here)."""
    Z = Z.to(DEV).double()
    y = torch.as_tensor(np.asarray(y), device=DEV)
    mu = Z.mean(0)
    D = torch.stack([Z[y == c].mean(0) - mu for c in range(n_classes)], 1)   # (d, C)
    U, _ = torch.linalg.qr(D[:, : max(n_classes - 1, 1)])
    return U.float()                                     # (d, k), orthonormal


def sep_terms(z, y, U, n_classes, sd_orig):
    """Class-mean gaps and within-class spread inside U, each in units of the ORIGINAL spread.

    Returns (gap2, var_pen):
        gap2    = sum_c sum_j ((mu_c - mu).u_j / sd_orig_j)^2     -> 0 when the classes coincide
        var_pen = sum_j (sd_j / sd_orig_j - 1)^2                  -> 0 when the spread is unchanged

    Why both. Driving a Fisher RATIO down is gameable by inflating the within-class variance along
    u; driving the RAW mean gap down is gameable by scaling the whole subspace, signal and noise
    together (measured: ||dmu|| fell 3.7x and within_sd 1.7x, leaving AUROC at 0.854 from 0.859,
    because AUROC depends on dmu^T Sigma^-1 dmu and that ratio was preserved). Pinning the spread
    to its original value removes both escapes: the only way left to shrink the gap is to actually
    make the class means coincide, which is the LEACE transformation.

    Everything here is k-dimensional (k = C-1 = 1 for a binary forget set), so a 48-sequence batch
    gives 24+ samples per estimate -- unlike the d=768 covariance inverse, which at n=48 is noise.
    """
    p = z @ U                                            # (n, k)
    mu = p.mean(0)
    gap2 = torch.zeros((), device=p.device)
    within = []
    for c in range(n_classes):
        m = y == c
        if int(m.sum()) == 0:
            continue
        pc = p[m]
        gap2 = gap2 + (((pc.mean(0) - mu) / sd_orig) ** 2).sum()
        if int(m.sum()) > 1:
            within.append(pc - pc.mean(0))
    sd = torch.cat(within).pow(2).mean(0).sqrt()         # (k,) pooled within-class sd
    var_pen = ((sd / sd_orig - 1) ** 2).sum()
    return gap2, var_pen


@torch.no_grad()
def orig_sd_in(U, Z_orig, y, n_classes):
    """Pooled within-class sd of the ORIGINAL features inside U (the fixed scale for sep_terms)."""
    p = Z_orig @ U
    y = torch.as_tensor(np.asarray(y), device=p.device)
    within = [p[y == c] - p[y == c].mean(0) for c in range(n_classes) if int((y == c).sum()) > 1]
    return torch.cat(within).pow(2).mean(0).sqrt().clamp_min(1e-8)


class TaskPool:
    """Fixed train/dev pools, plus a class-balanced sampler that returns pool indices (so the
    anchor features of exactly those rows can be looked up)."""

    def __init__(self, task, n_fit, n_dev, seed):
        s_tr, y_tr = load_task_split(task, "train")
        idx = stratified_subsample(y_tr, n_fit, seed)
        self.seqs = [s_tr[i] for i in idx]
        self.y = y_tr[idx]
        s_dv, y_dv = load_task_split(task, "dev")
        jdx = stratified_subsample(y_dv, n_dev, seed)
        self.dev_seqs = [s_dv[j] for j in jdx]
        self.dev_y = y_dv[jdx]
        self.n_classes = int(max(self.y.max(), self.dev_y.max())) + 1
        self.task = task
        self.rng = np.random.default_rng(seed)
        self.pools = [np.flatnonzero(self.y == c) for c in range(self.n_classes)]

    def batch(self, bs):
        per = max(bs // self.n_classes, 1)
        idx = np.concatenate([self.rng.choice(p, per, replace=False) for p in self.pools])
        return [self.seqs[i] for i in idx], torch.tensor(self.y[idx], device=DEV), idx


def probe_auroc(Ztr, ytr, Zdv, ydv):
    dev, _, _ = linear_probe(Ztr.numpy(), ytr, Zdv.numpy(), ydv, Zdv.numpy(), ydv)
    return float(dev["auroc"])


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", nargs="*", default=["splice_reconstructed"])
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--layers", default=None, help="e.g. '1-12'; default every block")
    ap.add_argument("--max-steps", type=int, default=200, help="optimiser steps per layer")
    ap.add_argument("--recompute", type=int, default=25,
                    help="steps between refits of the erased direction (forget train pass only)")
    ap.add_argument("--eval-every", type=int, default=75,
                    help="steps between full stopping probes (train+dev, every task) -- several "
                         "times costlier than a direction refit, so it runs less often")
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--lam-retain", type=float, default=10.0)
    ap.add_argument("--lam-fperp", type=float, default=10.0)
    ap.add_argument("--lam-var", type=float, default=10.0,
                    help="weight pinning the within-class spread inside U to the ORIGINAL; without "
                         "it the gap can be shrunk by scaling the subspace instead of merging the "
                         "class means")
    ap.add_argument("--floor-csv", default="results/probe_GenomeOcean-100M_randinit_s0.csv")
    ap.add_argument("--floor-margin", type=float, default=0.01)
    ap.add_argument("--retain-tol", type=float, default=0.02,
                    help="stop a layer if a retain dev AUROC falls this far below the ORIGINAL")
    ap.add_argument("--batch", type=int, default=48)
    ap.add_argument("--micro", type=int, default=8)
    ap.add_argument("--micro-eval", type=int, default=32)
    ap.add_argument("--max-length", type=int, default=512)
    ap.add_argument("--gamma", type=float, default=0.1)
    ap.add_argument("--n-fit", type=int, default=2048, help="train seqs for directions + probe fit")
    ap.add_argument("--n-dev", type=int, default=1024, help="dev seqs for the stopping probe")
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    record_provenance("fisher_layerwise.py", args)

    torch.manual_seed(args.seed)
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(DEV)
    model.train()
    for p in model.parameters():
        p.requires_grad_(False)

    n_layers = model.config.num_hidden_layers
    layers = (list(range(int(args.layers.split("-")[0]), int(args.layers.split("-")[1]) + 1))
              if args.layers else list(range(1, n_layers + 1)))

    floor = pd.read_csv(HERE / args.floor_csv).pivot_table(
        index="layer", columns="task", values="dev_auroc")

    pools = {t: TaskPool(t, args.n_fit, args.n_dev, args.seed + i)
             for i, t in enumerate([args.forget] + args.retain)}

    # ---- ORIGINAL-model reference: features at every layer + probe AUROC. Computed once, before
    # any editing, so no anchor can drift with the damage (bug 2).
    print("[FI] original-model reference pass ...", flush=True)
    orig_tr, orig_auroc = {}, {}
    for t, p in pools.items():
        orig_tr[t] = all_layer_pass(model, tok, p.seqs, args.micro_eval, args.max_length)
        odv = all_layer_pass(model, tok, p.dev_seqs, args.micro_eval, args.max_length)
        orig_auroc[t] = {l: probe_auroc(orig_tr[t][l], p.y, odv[l], p.dev_y) for l in layers}
        print(f"[FI]   {t}: orig dev AUROC " +
              " ".join(f"L{l}={orig_auroc[t][l]:.3f}" for l in layers), flush=True)
        del odv

    history = []
    t0 = time.time()
    for l in layers:
        blk = l - 1
        ft = args.forget
        fp = pools[ft]
        target = float(floor.loc[l, ft]) + args.floor_margin
        o_tr = {t: orig_tr[t][l].to(DEV) for t in pools}
        o_scale = {t: float((o_tr[t] ** 2).sum(1).mean()) for t in pools}

        def probes():
            cur = {}
            for t, p in pools.items():
                Ztr = big_pass(model, tok, p.seqs, blk, args.micro_eval, args.max_length)
                Zdv = big_pass(model, tok, p.dev_seqs, blk, args.micro_eval, args.max_length)
                cur[t] = (probe_auroc(Ztr, p.y, Zdv, p.dev_y), Ztr)
            return cur

        cur = probes()
        start = {t: cur[t][0] for t in pools}
        print(f"[FI] layer {l}: target(forget)={target:.3f} start " +
              " ".join(f"{t}={start[t]:.3f}(orig {orig_auroc[t][l]:.3f})" for t in pools),
              flush=True)
        if start[ft] <= target:
            print(f"[FI] layer {l}: already at the floor, no edit", flush=True)
            history.append({"layer": l, "target": target, "start": start, "final": start,
                            "orig": {t: orig_auroc[t][l] for t in pools},
                            "steps": 0, "stop_reason": "already_at_floor", "log": []})
            del o_tr
            continue

        for q in model.model.layers[blk].parameters():
            q.requires_grad_(True)
        trainable = list(model.model.layers[blk].parameters())
        opt = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.0)

        U = discriminant_dirs(cur[ft][1], fp.y, fp.n_classes).to(DEV)
        sd_orig = orig_sd_in(U, o_tr[ft], fp.y, fp.n_classes)
        log, stop_reason, done = [], "max_steps", 0
        for step in range(1, args.max_steps + 1):
            opt.zero_grad(set_to_none=True)
            s, y, idx = fp.batch(args.batch)
            z = pooled_at(model, tok, s, blk, args.max_length, grad=True).float()
            gap2, var_pen = sep_terms(z, y, U, fp.n_classes, sd_orig)
            J = gap2
            dz = z - o_tr[ft][idx]
            perp = dz - (dz @ U) @ U.T
            loss = (gap2 + args.lam_var * var_pen
                    + args.lam_fperp * (perp ** 2).sum(1).mean() / o_scale[ft])
            r_terms = {}
            for t in args.retain:
                rs, _, ridx = pools[t].batch(args.batch)
                rz = pooled_at(model, tok, rs, blk, args.max_length, grad=True).float()
                v = ((rz - o_tr[t][ridx]) ** 2).sum(1).mean() / o_scale[t]
                r_terms[t] = float(v)
                loss = loss + args.lam_retain * v / len(args.retain)
            loss.backward()
            if args.grad_clip > 0:
                torch.nn.utils.clip_grad_norm_(trainable, args.grad_clip)
            opt.step()
            done = step

            if step % args.eval_every == 0 or step == args.max_steps:
                cur = probes()
                now = {t: cur[t][0] for t in pools}
                log.append({"layer": l, "step": step, "loss": float(loss), "gap2": float(gap2),
                            "var_pen": float(var_pen),
                            "auroc": now, "retain_l2": r_terms})
                print(f"[FI] L{l} step {step}: gap2={float(gap2):.4f} var={float(var_pen):.4f} "
                      f"loss={float(loss):.3f} " +
                      " ".join(f"{t}={now[t]:.3f}" for t in pools), flush=True)
                if now[ft] <= target:
                    stop_reason = "floor"
                    break
                bad = [t for t in args.retain if now[t] < orig_auroc[t][l] - args.retain_tol]
                if bad:
                    stop_reason = "retain_tol:" + ",".join(bad)
                    break
                U = discriminant_dirs(cur[ft][1], fp.y, fp.n_classes).to(DEV)
                sd_orig = orig_sd_in(U, o_tr[ft], fp.y, fp.n_classes)
            elif step % args.recompute == 0:
                Zf = big_pass(model, tok, fp.seqs, blk, args.micro_eval, args.max_length)
                U = discriminant_dirs(Zf, fp.y, fp.n_classes).to(DEV)
                sd_orig = orig_sd_in(U, o_tr[ft], fp.y, fp.n_classes)

        for q in model.model.layers[blk].parameters():
            q.requires_grad_(False)
        final = {t: cur[t][0] for t in pools}
        print(f"[FI] layer {l} done ({stop_reason}, {done} steps): " +
              " ".join(f"{t}: {start[t]:.3f}->{final[t]:.3f}" for t in pools), flush=True)
        history.append({"layer": l, "target": target, "start": start, "final": final,
                        "orig": {t: orig_auroc[t][l] for t in pools},
                        "steps": done, "stop_reason": stop_reason, "log": log})
        del o_tr
        torch.cuda.empty_cache()

    elapsed = time.time() - t0
    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    model.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps(
        {"args": vars(args), "elapsed_sec": elapsed,
         "orig_auroc": {t: {str(k): v for k, v in d.items()} for t, d in orig_auroc.items()},
         "history": history}, indent=2) + "\n")
    print(f"[FI] done in {elapsed:.0f}s; saved {run_dir}", flush=True)


if __name__ == "__main__":
    main()
