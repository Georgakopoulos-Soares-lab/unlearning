"""Task similarity in WEIGHT space -- the companion to task_subspace.py's feature-space analysis.

task_subspace.py asked whether the DIRECTION LEACE erases for the forget task overlaps the
direction a retain task needs. It found near-orthogonality, which predicts no collateral damage --
yet the phage ladder reliably loses splice. This script asks the same question one level down, about
the parameters themselves, and then tests the hypothesis that explains the discrepancy.

PART A -- GRADIENT ALIGNMENT. For each task, take the gradient of the CLASSIFICATION CE through
frozen per-layer logistic heads (the same objective grin_unlearn.py uses for saliency, so this is
about linear decodability, not language modelling). Two tasks that need the same parameters have
aligned gradients. Reported per tensor and per layer:

    cos_signed = <g_f, g_r> / (|g_f| |g_r|)     do the tasks pull the weights the same WAY
    cos_abs    = <|g_f|, |g_r|> / (||g_f|| ||g_r||)   do they depend on the same parameters AT ALL

cos_abs is the quantity the GRIN saliency ratio s = G_f/(G_r+eps) implicitly assumes is small. It is
bounded well away from 0 by construction (both arguments are non-negative), so it is read against
its own null, never against zero.

PART B -- WHAT THE FOLD ACTUALLY DOES TO THE WEIGHTS. fold_all applies the LEACE projector by
W <- A W on every o_proj and down_proj and E <- E A^T on the embedding, i.e. it perturbs the weights
by dW = -(I - A) W = -P W. To first order the damage this does to any task is <grad L_task, dW>. So
for each layer's eraser we compute

    cos(dW, g_forget)   how much of the fold's weight change is aimed at the forget task
    cos(dW, g_retain)   how much of it lands on what a retain task needs
    rho = ||P W|| / ||W||   how big the perturbation is at all, per tensor

If the feature-space result is right -- the directions do not overlap -- but the ladder still loses
splice, then dW should be large in norm and NOT preferentially aligned with the forget gradient.
That would locate the collateral in the fold mechanics rather than in task geometry, which is a
fixable problem. The opposite result would mean the feature-space analysis is missing something.

THE NULL. Unlike the whitened feature case, the analytic null here is trustworthy: two random
vectors in D ~ 1e8 dimensions have cos ~ N(0, 1/sqrt(D)) ~ 1e-4. It is still measured, by permuting
the forget task's labels and refitting the gradient, because the per-tensor dimensions are far
smaller than D and the permutation also absorbs any shared dependence on sequence statistics.

MEMORY. A 500M gradient is 2.0 GB fp32 and only ~12 GB of RAM is free, so gradients are never all
resident. Each is cached to disk per tensor as a unit-norm fp16 vector plus an fp32 norm -- the
normalisation is what makes fp16 safe, since raw gradient entries underflow it -- and pairs are
streamed back two at a time.

Usage:
    python weight_alignment.py --models 100M --part A
    python weight_alignment.py --models 100M 500M --part AB
"""
from __future__ import annotations

import argparse
import itertools
import pathlib
import time

import numpy as np
import pandas as pd
import torch

from common import (RESULTS_DIR, fit_leace, feat_path, load_task_split, model_tag,
                    record_provenance, stratified_subsample)
from grin_unlearn import fit_heads, task_loss

CACHE = pathlib.Path("runs/wgrad")


def layer_of(name: str) -> int:
    """Residual-stream depth a tensor belongs to; -1 for embeddings and the final norm."""
    if "layers." in name:
        return int(name.split("layers.")[1].split(".")[0])
    return -1


def task_gradient(model, tok, task, tag, args, device, permute_seed=None):
    """Signed gradient of the frozen-head classification CE, summed over batches."""
    heads = fit_heads(tag, task, device)
    seqs, y = load_task_split(task, "train")
    idx = stratified_subsample(y, args.n, args.seed)
    seqs, y = [seqs[i] for i in idx], y[idx]
    if permute_seed is not None:
        y = y[np.random.default_rng(permute_seed).permutation(len(y))]
    names = [n for n, _ in model.named_parameters() if not n.startswith("lm_head")]
    params = [p for n, p in model.named_parameters() if not n.startswith("lm_head")]
    G = [torch.zeros_like(p) for p in params]
    model.eval()
    for i in range(0, len(seqs), args.batch_size):
        model.zero_grad(set_to_none=True)
        task_loss(model, tok, seqs[i:i + args.batch_size], y[i:i + args.batch_size], heads,
                  args.max_length, device).backward()
        for g, p in zip(G, params):
            if p.grad is not None:
                g += p.grad
    model.zero_grad(set_to_none=True)
    return names, G


def save_grad(path, names, G):
    """Per-tensor unit-norm fp16 + fp32 norm: keeps fp16 safe and halves the file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = {}
    for n, g in zip(names, G):
        nrm = g.norm()
        blob[n] = (g / nrm.clamp(min=1e-30)).half().cpu()
        blob[n + "::norm"] = nrm.float().cpu()
    torch.save(blob, path)


def load_grad(path):
    b = torch.load(path, map_location="cpu")
    names = [k for k in b if not k.endswith("::norm")]
    return names, {n: (b[n], b[n + "::norm"]) for n in names}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["100M"])
    ap.add_argument("--forget", nargs="+", default=["phage_fragments", "hvue_host_tropism"])
    ap.add_argument("--retain", nargs="+",
                    default=["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata",
                             "nt_H3K9me3"])
    ap.add_argument("--part", default="AB", choices=["A", "B", "AB"])
    ap.add_argument("--n", type=int, default=1024, help="train seqs per task for the gradient")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--fold-n", type=int, default=20000, help="rows for the LEACE fit in part B")
    ap.add_argument("--null-reps", type=int, default=2)
    ap.add_argument("--grad-checkpoint", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out-a", default="weight_grad_alignment.csv")
    ap.add_argument("--out-b", default="weight_fold_damage.csv")
    args = ap.parse_args()
    record_provenance("weight_alignment.py", args)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer
    from common import MODELS
    t0 = time.time()
    rows_a, rows_b = [], []

    for size in args.models:
        for pretrained in (True, False):
            tag = model_tag(size) if pretrained else model_tag(size, True, args.seed)
            name = MODELS[size]
            tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
            tok.padding_side = "right"
            if pretrained:
                model = AutoModelForCausalLM.from_pretrained(name, trust_remote_code=True,
                                                             dtype=torch.float32)
            else:
                torch.manual_seed(args.seed)
                model = AutoModelForCausalLM.from_config(
                    AutoConfig.from_pretrained(name, trust_remote_code=True), dtype=torch.float32)
            model = model.to(device)
            if args.grad_checkpoint:
                model.gradient_checkpointing_enable()
                model.config.use_cache = False

            # ---- cache one gradient per task (+ permuted-label nulls for the forget tasks) ----
            jobs = [(t, None) for t in dict.fromkeys(args.forget + args.retain)]
            jobs += [(f, args.seed + 100 + r) for f in args.forget for r in range(args.null_reps)]
            for task, ps in jobs:
                key = f"{tag}__{task}" + ("" if ps is None else f"__null{ps}")
                p = CACHE / f"{key}.pt"
                if p.exists():
                    print(f"[wgrad] reuse {p.name}", flush=True)
                    continue
                names, G = task_gradient(model, tok, task, tag, args, device, ps)
                save_grad(p, names, G)
                del G
                torch.cuda.empty_cache()
                print(f"[wgrad] {p.name} ({time.time() - t0:.0f}s)", flush=True)

            if "A" in args.part:
                for f in args.forget:
                    nf, gf = load_grad(CACHE / f"{tag}__{f}.pt")
                    nulls = [load_grad(CACHE / f"{tag}__{f}__null{args.seed+100+r}.pt")[1]
                             for r in range(args.null_reps)]
                    for r in args.retain:
                        _, gr = load_grad(CACHE / f"{tag}__{r}.pt")
                        for n in nf:
                            a, na = gf[n]; b, nb = gr[n]
                            a32, b32 = a.float(), b.float()
                            cs = float((a32 * b32).sum())
                            ca = float((a32.abs() * b32.abs()).sum()
                                       / (a32.norm() * b32.norm()).clamp(min=1e-30))
                            ns = [float((nl[n][0].float() * b32).sum()) for nl in nulls]
                            na_ = [float((nl[n][0].float().abs() * b32.abs()).sum()
                                         / (nl[n][0].float().norm() * b32.norm()).clamp(min=1e-30))
                                   for nl in nulls]
                            rows_a.append({
                                "model": size, "tag": tag, "pretrained": pretrained,
                                "forget": f, "retain": r, "tensor": n, "layer": layer_of(n),
                                "cos_signed": cs, "cos_abs": ca,
                                "cos_signed_null": float(np.mean(ns)),
                                "cos_abs_null": float(np.mean(na_)),
                                "norm_forget": float(na), "norm_retain": float(nb),
                                "numel": int(a.numel())})
                        del gr
                    del gf, nulls
                print(f"[wgrad] part A done for {tag} ({time.time() - t0:.0f}s)", flush=True)

            if "B" in args.part:
                sd = model.state_dict()
                nh = model.config.num_hidden_layers
                for f in args.forget:
                    _, gf = load_grad(CACHE / f"{tag}__{f}.pt")
                    grs = {r: load_grad(CACHE / f"{tag}__{r}.pt")[1] for r in args.retain}
                    d = np.load(feat_path(tag, f, "train"))
                    X, y = d["X"], d["y"]
                    idx = stratified_subsample(y, min(args.fold_n, len(y)), args.seed)
                    for ell in range(nh + 1):
                        _, A = fit_leace(X[ell][idx].astype(np.float64), y[idx])
                        P = torch.tensor(np.eye(A.shape[0]) - A, dtype=torch.float32)
                        targets = ([("model.embed_tokens.weight", True)] if ell == 0 else []) + \
                                  [(f"model.layers.{l}.self_attn.o_proj.weight", False)
                                   for l in range(ell, nh)] + \
                                  [(f"model.layers.{l}.mlp.down_proj.weight", False)
                                   for l in range(ell, nh)]
                        for tname, is_emb in targets:
                            W = sd[tname].float().cpu()
                            dW = -(W @ P.T) if is_emb else -(P @ W)
                            nd = dW.norm()
                            if nd < 1e-20:
                                continue
                            rec = {"model": size, "tag": tag, "pretrained": pretrained,
                                   "forget": f, "eraser_layer": ell, "tensor": tname,
                                   "tensor_layer": layer_of(tname),
                                   "rho": float(nd / W.norm()),
                                   "cos_dW_forget": float((dW.flatten()
                                                           * gf[tname][0].float().flatten()).sum()
                                                          / nd)}
                            for r in args.retain:
                                rec[f"cos_dW_{r}"] = float(
                                    (dW.flatten() * grs[r][tname][0].float().flatten()).sum() / nd)
                            rows_b.append(rec)
                        del P
                        print(f"[wgrad]   {tag} {f} eraser L{ell} "
                              f"({time.time() - t0:.0f}s)", flush=True)
                    del gf, grs
            del model
            torch.cuda.empty_cache()

    if rows_a:
        pd.DataFrame(rows_a).to_csv(RESULTS_DIR / args.out_a, index=False)
        print(f"[wgrad] wrote {RESULTS_DIR / args.out_a} ({len(rows_a)} rows)")
    if rows_b:
        pd.DataFrame(rows_b).to_csv(RESULTS_DIR / args.out_b, index=False)
        print(f"[wgrad] wrote {RESULTS_DIR / args.out_b} ({len(rows_b)} rows)")


if __name__ == "__main__":
    main()
