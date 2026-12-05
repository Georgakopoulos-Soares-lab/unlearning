"""Bake a LEACE eraser into GenomeOcean's weights instead of applying it as a feature-space wrapper.

The eraser is affine, x -> A(x - mu) + mu, and the residual stream at layer L is a SUM of
bias-free linear writes:

    h_L = embed(ids) + sum_{i<L} [ o_proj_i(...) + down_proj_i(...) ]

so A h_L appears to distribute over the writers and fold into their weights:

    embed_tokens.weight   <- embed_tokens.weight @ A.T
    o_proj_i.weight       <- A @ o_proj_i.weight      for every block i < L
    down_proj_i.weight    <- A @ down_proj_i.weight   for every block i < L

The (I - A) mu offset is dropped on purpose: it is a constant added to every example, which a
linear probe absorbs into its intercept, so it cannot change AUROC.

*** THIS FOLD IS EXACT ONLY AT L = 0. ***  The writers' INPUTS are themselves the residual
stream, so once embed_tokens is transformed, block 0 reads A*embed rather than embed and its
output is not A*(original output) -- attention and the MLP do not commute with A. Measured
relative error vs the wrapper on GenomeOcean-100M: 1.6e-07 at L0, then 0.20 (L1), 0.82 (L2),
0.44 (L5), 0.56 (L9). The distribution argument needs every writer's output to be unchanged,
which holds only when no blocks sit below the target.

What the modes mean:
  L = 0            exact weight-level erasure of the concept from the TOKEN EMBEDDING TABLE.
                   This is the only mathematically clean single-shot fold, and it is the one
                   that attacks the token-composition signal (the layer-0 probe floor).
  L > 0, --iterate fold, re-extract at L from the folded model, re-fit, fold again. No single
                   step reproduces the wrapper, but the fixed point is a real weight-level
                   erasure at L. Converges when the probe at L reaches chance.
  L > 0, one shot  a perturbation in the right direction, NOT equivalent to the wrapper.
                   Reported for reference; read the probe, not the fold error.

Unlike the wrapper, this changes the forward pass -- every layer ABOVE L computes on erased
input and may reconstruct the concept. That is the point of doing it this way.

The LAST hidden state additionally has the final RMSNorm applied, and RMSNorm(A h) != A
RMSNorm(h), so --layer must be < n_layers regardless.

Usage:
    python leace_fold.py --layer 0 --out runs/leace_fold_L0/model --verify
    python leace_fold.py --layer 9 --iterate 5 --out runs/leace_fold_L9/model
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, apply_leace, feat_path, fit_leace, load_task_split

HERE_RUNS = "runs"


def fit_eraser(tag: str, task: str, layer: int, rounds: int, ridge: float):
    """Fit (possibly iterated) LEACE on cached base TRAIN features at `layer`.

    Iterating composes: round 2 is fit on features already erased by round 1, so the net map is
    the product of the per-round A matrices (the mu offsets drop out, see module docstring).
    """
    z = np.load(feat_path(tag, task, "train"))
    li = int(np.where(z["layers"] == layer)[0][0])
    X = z["X"][li].astype(np.float64)
    y = z["y"]
    d = X.shape[1]
    A_net = np.eye(d)
    for r in range(rounds):
        mu, A = fit_leace(X, y, ridge)
        X = apply_leace((mu, A), X)
        A_net = A @ A_net
        print(f"[fold] round {r + 1}: rank(A)={np.linalg.matrix_rank(A, tol=1e-8)}/{d}", flush=True)
    return A_net


def fold(model, A: np.ndarray, layer: int, touch_embeddings: bool = True) -> dict:
    """Fold A into every writer that feeds the residual stream at `layer`. In-place."""
    At = torch.as_tensor(A, dtype=torch.float32)
    touched = []
    with torch.no_grad():
        if touch_embeddings:
            E = model.model.embed_tokens.weight
            E.copy_((E.float() @ At.T).to(E.dtype))
            touched.append("model.embed_tokens.weight")
        for i in range(layer):  # blocks 0..layer-1 write into h_layer
            for name, W in [(f"model.layers.{i}.self_attn.o_proj.weight",
                             model.model.layers[i].self_attn.o_proj.weight),
                            (f"model.layers.{i}.mlp.down_proj.weight",
                             model.model.layers[i].mlp.down_proj.weight)]:
                W.copy_((At.to(W.device) @ W.float()).to(W.dtype))
                touched.append(name)
    return {"touched": touched, "n_touched": len(touched)}


@torch.no_grad()
def pooled(model, tok, seqs, layer, device, max_length=2048, batch_size=4) -> np.ndarray:
    out = []
    for i in range(0, len(seqs), batch_size):
        enc = tok(seqs[i:i + batch_size], return_tensors="pt", padding=True,
                  truncation=True, max_length=max_length).to(device)
        hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                         output_hidden_states=True).hidden_states[layer]
        m = enc["attention_mask"].unsqueeze(-1).float()
        out.append(((hs.float() * m).sum(1) / m.sum(1).clamp(min=1.0)).cpu().numpy())
    return np.concatenate(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--tag", default=None, help="feature dir to fit the eraser on (default GenomeOcean-<model>)")
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--layer", type=int, required=True, help="residual-stream index to erase at; must be < n_layers")
    ap.add_argument("--rounds", type=int, default=1, help="iterated LEACE rounds")
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--freeze-embeddings", action="store_true",
                    help="do NOT fold A into embed_tokens. The fold is then INEXACT: the embedding "
                         "contribution to the residual stream is left un-erased.")
    ap.add_argument("--out", required=True, help="save_pretrained dir")
    ap.add_argument("--iterate", type=int, default=0,
                    help="fixed-point rounds at L>0: fold, re-extract from the folded model, "
                         "re-fit, fold again. 0 = single shot.")
    ap.add_argument("--iter-n", type=int, default=4000, help="train seqs per fixed-point round")
    ap.add_argument("--iter-batch", type=int, default=8)
    ap.add_argument("--iter-target", type=float, default=0.55, help="stop when probe AUROC <= this")
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--verify", action="store_true", help="check the folded forward pass matches the wrapper")
    ap.add_argument("--verify-n", type=int, default=16)
    args = ap.parse_args()
    from common import record_provenance      # every invocation, every hyperparameter
    record_provenance("leace_fold.py", args)

    name = MODELS[args.model]
    tag = args.tag or f"GenomeOcean-{args.model}"
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa")
    n_layers = model.config.num_hidden_layers
    if not 0 <= args.layer < n_layers:
        raise SystemExit(f"--layer must be in 0..{n_layers - 1} (got {args.layer}); the final "
                         f"hidden state has RMSNorm applied and cannot be folded")
    if args.layer > 0 and not args.iterate:
        print("[fold] WARNING: a one-shot fold at L>0 does NOT reproduce the wrapper "
              "(see module docstring). Use --iterate, or read the probe rather than the fold error.",
              flush=True)

    t0 = time.time()
    A = fit_eraser(tag, args.forget, args.layer, args.rounds, args.ridge)
    print(f"[fold] eraser fit in {time.time() - t0:.0f}s; rank(A_net)="
          f"{np.linalg.matrix_rank(A, tol=1e-8)}/{A.shape[0]}", flush=True)

    ref = None
    if args.verify:
        seqs, _ = load_task_split(args.forget, "dev")
        seqs = seqs[: args.verify_n]
        model.to(device).eval()
        base_pool = pooled(model, tok, seqs, args.layer, device)
        ref = base_pool @ A.T  # wrapper result, offset dropped
        model.cpu()

    info = fold(model, A, args.layer, touch_embeddings=not args.freeze_embeddings)
    print(f"[fold] folded into {info['n_touched']} tensors up to layer {args.layer}", flush=True)

    if args.verify:
        model.to(device).eval()
        got = pooled(model, tok, seqs, args.layer, device)
        err = np.abs(got - ref).max()
        scale = np.abs(ref).max()
        print(f"[fold] VERIFY max|folded - wrapper| = {err:.3e} (feature scale {scale:.3e}, "
              f"relative {err / scale:.2e})", flush=True)
        info["verify_max_abs_err"] = float(err)
        info["verify_rel_err"] = float(err / scale)
        model.cpu()

    # --- fixed-point iteration (L > 0) ----------------------------------------
    # One fold at L>0 does not reproduce the wrapper, because the blocks below L now read an
    # erased stream. So re-measure ON THE FOLDED MODEL, re-fit, and fold again until the probe
    # at L is at chance. The fixed point is a genuine weight-level erasure.
    if args.iterate:
        from common import linear_probe, stratified_subsample
        tr_s, tr_y = load_task_split(args.forget, "train")
        dv_s, dv_y = load_task_split(args.forget, "dev")
        te_s, te_y = load_task_split(args.forget, "test")
        sub = lambda s, y, n: (lambda i: ([s[j] for j in i], y[i]))(
            stratified_subsample(y, n, args.seed))
        tr_s, tr_y = sub(tr_s, tr_y, args.iter_n)
        dv_s, dv_y = sub(dv_s, dv_y, args.iter_n // 4)
        te_s, te_y = sub(te_s, te_y, args.iter_n // 4)
        hist = []
        model.to(device).eval()
        for r in range(args.iterate):
            t1 = time.time()
            Xtr = pooled(model, tok, tr_s, args.layer, device, args.max_length, args.iter_batch)
            Xdv = pooled(model, tok, dv_s, args.layer, device, args.max_length, args.iter_batch)
            Xte = pooled(model, tok, te_s, args.layer, device, args.max_length, args.iter_batch)
            _, te_m, _ = linear_probe(Xtr, tr_y, Xdv, dv_y, Xte, te_y)
            hist.append({"round": r, "auroc": te_m["auroc"], "acc": te_m["acc"]})
            print(f"[fold] iterate round {r}: probe AUROC at L{args.layer} = {te_m['auroc']:.4f} "
                  f"acc {te_m['acc']:.4f} ({time.time() - t1:.0f}s)", flush=True)
            if te_m["auroc"] <= args.iter_target:
                print(f"[fold] reached target AUROC <= {args.iter_target}", flush=True)
                break
            mu_r, A_r = fit_leace(Xtr.astype(np.float64), tr_y, args.ridge)
            model.cpu()
            fold(model, A_r, args.layer, touch_embeddings=not args.freeze_embeddings)
            model.to(device).eval()
        Xte = pooled(model, tok, te_s, args.layer, device, args.max_length, args.iter_batch)
        Xtr = pooled(model, tok, tr_s, args.layer, device, args.max_length, args.iter_batch)
        Xdv = pooled(model, tok, dv_s, args.layer, device, args.max_length, args.iter_batch)
        _, te_m, _ = linear_probe(Xtr, tr_y, Xdv, dv_y, Xte, te_y)
        hist.append({"round": "final", "auroc": te_m["auroc"], "acc": te_m["acc"]})
        print(f"[fold] final probe AUROC at L{args.layer} = {te_m['auroc']:.4f}", flush=True)
        info["iterate_history"] = hist
        model.cpu()

    model.to(torch.bfloat16).save_pretrained(args.out)
    tok.save_pretrained(args.out)
    meta = {"args": vars(args), "rank_A": int(np.linalg.matrix_rank(A, tol=1e-8)), **info}
    with open(f"{args.out}/fold_info.json", "w") as fh:
        json.dump(meta, fh, indent=2, default=str)
    print(f"[fold] saved {args.out}", flush=True)


if __name__ == "__main__":
    main()
