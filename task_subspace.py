"""Task similarity by subspace alignment, per layer, forget vs retain.

WHY. The ladder keeps hitting the same wall: phage erasure costs splice, and hvue erasure costs
nothing because nothing moves at all. Both outcomes are predicted by one quantity -- how much the
direction LEACE removes for the forget task overlaps the direction a retain task needs. This script
measures that overlap directly in feature space, with no model surgery and no training, so it can
say in advance which (forget, retain) pairs are on a collision course and which are independent.

THE DIRECTION THAT MATTERS IS THE WHITENED ONE. LEACE (common.fit_leace) erases the column space of
W @ Sxz, where W = Sxx^-1/2 is the whitening transform and Sxz is the feature/one-hot cross
covariance. That subspace lives in the WHITENED basis, not the raw one; comparing raw mean
differences would answer a different question than the one the eraser asks. Both are reported.

RANK IS NOT ALWAYS 1. A k-class task's centred one-hot has rank k-1, so the erasure subspace has
dimension k-1. The two forget tasks are binary (rank 1), but splice_reconstructed is 3-class and
therefore RANK 2. Comparing a line to a plane needs principal angles, not a cosine, so the headline
metric is asymmetric and dimension-aware:

    captured_leace = || U_f^T U_r ||_F^2 / r_r

the fraction of the retain task's erasure subspace that lies inside the forget task's. 1.0 means
erasing forget necessarily destroys everything retain needs; 0.0 means the eraser is invisible to
it. For two binary tasks this reduces exactly to cos^2, so the scale is comparable throughout.

THE WHITENING IS SHARED. Each task has its own Sxx, but a per-task W would put the two directions
in two different bases and their cosine would be meaningless. All tasks at a layer are therefore
whitened by one pooled covariance, estimated from every task's features at that layer. This is also
the honest model of the situation: there is a single network, and the eraser folded into it has to
act on whatever distribution passes through.

THREE METRICS, ANSWERING THREE DIFFERENT QUESTIONS.
  captured_leace  fraction of the retain erasure subspace captured by the forget one, in the
                  whitened basis. This is the quantity that predicts collateral damage.
  captured_mdiff  the same fraction computed from raw class-mean differences, no whitening --
                  the quantity most people picture when they say "similar".
  pa_mean_sq_cos  mean squared cosine of the principal angles between the two tasks' top-k PCA
                  subspaces. This ignores labels entirely and asks whether the two datasets even
                  occupy the same region of activation space. A pair can be high here and low on
                  cos_leace -- same neighbourhood, different discriminative axis.

THE RANDOM-INIT ARM IS THE CONTROL, NOT A CURIOSITY. An untrained network with the same tokenizer
and architecture already induces nonzero alignment, because mean-pooled embeddings of any injective
token embedding carry composition. Alignment in the pretrained model is only evidence of a learned
relationship insofar as it EXCEEDS the random-init floor at the same layer. Every metric is
therefore reported for both, and the delta is what should be read.

Usage:
    python task_subspace.py --models 100M 500M --forget phage_fragments hvue_host_tropism
"""
from __future__ import annotations

import argparse
import itertools
import time

import numpy as np
import pandas as pd
import torch

from common import (FEAT_DIR, RESULTS_DIR, RETAIN_TASKS, model_tag, record_provenance,
                    stratified_subsample)


def load_layer_stack(tag: str, task: str, n: int, seed: int):
    """Return (X, y) with X as float16 (n, n_layers, d) -- all layers, subsampled rows."""
    p = FEAT_DIR / tag / f"{task}_train.npz"
    if not p.exists():
        raise SystemExit(f"missing features: {p}")
    d = np.load(p)
    X, y, layers = d["X"], d["y"], d["layers"]
    idx = stratified_subsample(y, min(n, len(y)), seed)
    # X is (n_layers, N, d) -> (n_sub, n_layers, d)
    return np.ascontiguousarray(X[:, idx, :].transpose(1, 0, 2)), y[idx], [int(l) for l in layers]


def whitener(Sxx: torch.Tensor, ridge: float):
    d = Sxx.shape[0]
    Sxx = Sxx + ridge * torch.trace(Sxx) / d * torch.eye(d, dtype=Sxx.dtype, device=Sxx.device)
    evals, evecs = torch.linalg.eigh(Sxx)
    evals = evals.clamp(min=1e-12)
    return evecs @ torch.diag(evals ** -0.5) @ evecs.T


def erasure_basis(Xc: torch.Tensor, y: torch.Tensor, W: torch.Tensor):
    """Orthonormal basis (d, k-1) of the whitened subspace LEACE erases, + its singular values.

    Mirrors common.fit_leace exactly: SVD of W @ Sxz, keeping the numerically nonzero columns.
    A k-class centred one-hot has rank k-1, so binary tasks give a line and splice gives a plane.
    """
    n, k = Xc.shape[0], int(y.max().item()) + 1
    Z = torch.nn.functional.one_hot(y, k).to(Xc.dtype)
    Sxz = Xc.T @ (Z - Z.mean(0)) / (n - 1)
    U, S, _ = torch.linalg.svd(W @ Sxz, full_matrices=False)
    r = max(int((S > 1e-8 * S.max()).sum().item()), 1)
    return U[:, :r], S[:r]


def meandiff_basis(Xc: torch.Tensor, y: torch.Tensor):
    """Orthonormal basis (d, k-1) spanned by the class means, in the RAW (unwhitened) space."""
    k = int(y.max().item()) + 1
    M = torch.stack([Xc[y == c].mean(0) for c in range(k)])      # (k, d), already globally centred
    M = M - M.mean(0)
    Q, _ = torch.linalg.qr(M.T)                                   # (d, k)
    return Q[:, :max(k - 1, 1)]


def pca_basis(S: torch.Tensor, k: int):
    """Top-k principal directions (d, k) from the d x d scatter matrix -- no n x d SVD needed."""
    evals, evecs = torch.linalg.eigh(S)
    return evecs[:, -k:]


def overlap(Uf: torch.Tensor, Ur: torch.Tensor):
    """(fraction of span(Ur) captured by span(Uf), largest principal cosine)."""
    M = Uf.T @ Ur
    cos = torch.linalg.svdvals(M).clamp(max=1.0)
    return float((M ** 2).sum() / Ur.shape[1]), float(cos[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["100M", "500M"])
    ap.add_argument("--tags", nargs="+", default=None,
                    help="feature-cache tags to measure instead of the base/random-init pair, "
                         "e.g. rel_ho. Lets the alignment be re-measured on an EDITED checkpoint: "
                         "the published table is base-model only, which predicts the first layer's "
                         "collateral, not what the geometry looks like after the ladder has run.")
    ap.add_argument("--forget", nargs="+", default=["phage_fragments", "hvue_host_tropism"])
    ap.add_argument("--retain", nargs="+", default=RETAIN_TASKS)
    ap.add_argument("--n", type=int, default=10000, help="stratified rows per task")
    ap.add_argument("--pca-k", type=int, default=10)
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--null-reps", type=int, default=20,
                    help="label permutations of the FORGET task, for the empirical chance level. "
                         "The analytic null (1/d for random subspaces) is not trustworthy here: "
                         "whitening concentrates directions, so the real chance level must be "
                         "measured under the data's own covariance.")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="results/subspace_alignment.csv")
    args = ap.parse_args()
    record_provenance("task_subspace.py", args)

    dev = "cuda" if torch.cuda.is_available() else "cpu"
    rows, t0 = [], time.time()

    combos = ([(args.models[0], t, None) for t in args.tags] if args.tags
              else [(sz, None, pt) for sz in args.models for pt in (True, False)])
    for size, tag_override, pretrained in combos:
        if True:
            tag = tag_override or (model_tag(size) if pretrained
                                   else model_tag(size, True, args.seed))
            tasks = list(dict.fromkeys(args.forget + args.retain))
            data, layers = {}, None
            for t in tasks:
                X, y, layers = load_layer_stack(tag, t, args.n, args.seed)
                data[t] = (X, y)
            print(f"[subspace] {tag}: {len(tasks)} tasks, {len(layers)} layers, "
                  f"n={data[tasks[0]][0].shape[0]} ({time.time() - t0:.0f}s)", flush=True)

            for li, layer in enumerate(layers):
                # ---- centre every task at this layer, build the shared whitener -----------
                Xc, ys, scat, Sxx_sum, n_sum = {}, {}, {}, None, 0
                for t in tasks:
                    A = torch.as_tensor(data[t][0][:, li, :], dtype=torch.float64, device=dev)
                    A = A - A.mean(0)
                    Xc[t] = A
                    ys[t] = torch.as_tensor(data[t][1], dtype=torch.long, device=dev)
                    scat[t] = A.T @ A
                    Sxx_sum = scat[t] if Sxx_sum is None else Sxx_sum + scat[t]
                    n_sum += A.shape[0]
                W = whitener(Sxx_sum / (n_sum - len(tasks)), args.ridge)

                er = {t: erasure_basis(Xc[t], ys[t], W) for t in tasks}
                md = {t: meandiff_basis(Xc[t], ys[t]) for t in tasks}
                pc = {t: pca_basis(scat[t], args.pca_k) for t in tasks}

                # empirical null: permute the forget labels, refit, remeasure
                g = torch.Generator(device="cpu").manual_seed(args.seed + layer)
                null = {}
                for f in args.forget:
                    perm_bases = []
                    for _ in range(args.null_reps):
                        yp = ys[f][torch.randperm(ys[f].shape[0], generator=g).to(ys[f].device)]
                        perm_bases.append(erasure_basis(Xc[f], yp, W)[0])
                    null[f] = perm_bases

                for f, r in itertools.product(args.forget, args.retain):
                    cap_l, max_l = overlap(er[f][0], er[r][0])
                    nulls = [overlap(U, er[r][0])[0] for U in null[f]]
                    cap_null, cap_null_sd = float(np.mean(nulls)), float(np.std(nulls))
                    cap_m, max_m = overlap(md[f], md[r])
                    cap_p, max_p = overlap(pc[f], pc[r])
                    rows.append({
                        "model": size, "tag": tag, "pretrained": pretrained, "layer": layer,
                        "forget": f, "retain": r,
                        "captured_leace": cap_l, "cos_leace_max": max_l,
                        "captured_null": cap_null, "captured_null_sd": cap_null_sd,
                        "z_vs_null": (cap_l - cap_null) / cap_null_sd if cap_null_sd > 0 else np.nan,
                        "captured_mdiff": cap_m, "cos_mdiff_max": max_m,
                        "pa_mean_sq_cos": cap_p, "pa_max_cos": max_p,
                        "rank_forget": er[f][0].shape[1], "rank_retain": er[r][0].shape[1],
                        "sigma_forget": float(er[f][1][0]), "sigma_retain": float(er[r][1][0]),
                    })
                del Xc, ys, scat, Sxx_sum, W, er, md, pc, null
                if dev == "cuda":
                    torch.cuda.empty_cache()
                print(f"[subspace]   {tag} L{layer:<2} done ({time.time() - t0:.0f}s)", flush=True)
            del data

    df = pd.DataFrame(rows)
    out = RESULTS_DIR / args.out.split("/")[-1] if "/" in args.out else RESULTS_DIR / args.out
    df.to_csv(out, index=False)
    print(f"[subspace] wrote {out}  ({len(df)} rows, {time.time() - t0:.0f}s)")

    # ---- compact console summary: pretrained vs floor, averaged over layers >= 1 ---------
    sub = df[df.layer >= 1]
    piv = sub.pivot_table(index=["model", "forget", "retain"], columns="pretrained",
                          values="captured_leace", aggfunc="mean")
    if piv.shape[1] != 2:   # --tags runs have no randinit/pretrained pair to pivot
        print(piv); return
    piv.columns = ["randinit", "pretrained"]
    piv["delta"] = piv["pretrained"] - piv["randinit"]
    nullpiv = sub[sub.pretrained].pivot_table(index=["model", "forget", "retain"],
                                              values="captured_null", aggfunc="mean")
    piv["null"] = nullpiv["captured_null"]
    print("\nmean fraction of the retain erasure subspace captured by forget, layers >= 1\n")
    print(piv.round(4).to_string())


if __name__ == "__main__":
    main()
