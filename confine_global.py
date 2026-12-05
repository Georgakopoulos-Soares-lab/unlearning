"""Confine the whole residual stream to one subspace, removing the concept at EVERY depth.

WHY THIS AND NOT A PER-LAYER FOLD. The measured ceiling (phage 0.513 / emp_H3 0.943) comes from a
per-layer feature hook, which no weight edit reproduces: the residual skip is an identity path with
no weight on it, so `h_l <- A h_l` for l > 0 is not weight-realizable. `fold_all` IS: it puts A on
every writer (embed_tokens, every o_proj, every down_proj), after which the stream lies in range(A)
at every depth and stays there -- verified to <= 6e-06. The price is that ONE A must serve all 13
depths.

WHY ONE DIRECTION IS NOT ENOUGH. Measured |cos| between the phage LDA direction at layer i and at
layer j falls off fast with |i-j|: 0.63 at best for adjacent deep layers, 0.06 between L1 and L12.
The concept is carried by a DIFFERENT direction at each depth. That is why `leace_fold --layer 0`
scores +98% retention -- it removes a direction no deeper layer uses. So the subspace to remove is
the SPAN of the per-layer directions: rank <= 13 out of 768, which costs the retain task only
whatever emp_H3 signal happens to lie inside it (their directions are 82.6-89.1 deg apart).

ITERATION. Removing the subspace moves the features, so a new discriminative direction can appear
in the 755-dim survivor. Unlike leace_progressive's per-layer fixed point, which oscillates because
erasing at layer l moves layer l+1, here the subspace only GROWS: each round re-fits directions on
the current model's features, adds them to U, and re-folds from the base weights. Monotone, so it
converges rather than cycling.

NOTE this writes embed_tokens. That is a closed-form fold, not training -- the standing constraint
is that embeddings are never trained, and fold_all needs the embedding row space confined too or
the stream leaves range(A) at layer 0.

Usage:
    python confine_global.py --rounds 1 --out runs/confine_r1/model
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, feat_path
from leace_progressive import fold_all


def dirs(X: np.ndarray, y: np.ndarray, layers: list[int], ridge: float,
         kind: str = "mean") -> np.ndarray:
    """Per-layer direction to remove, unit norm. (len(layers), d)

    kind="mean": the raw class-mean difference m1 - m0. THIS IS THE ONE TO USE. An orthogonal
      projection along it zeroes the class-mean gap, which is what a logistic probe reads.
      Measured: removing the rank-12 span from base features drops phage to 0.5206 (chance) while
      emp_H3 goes 0.9426 -> 0.9422.

    kind="lda": the whitened direction Sw^-1 (m1 - m0). Do NOT use this for a confinement. It is
      what the probe's WEIGHTS look like, but (I - dd^T)(m1 - m0) != 0 unless d is parallel to
      m1 - m0, so projecting orthogonally along it leaves the mean gap open. LEACE's map is OBLIQUE
      precisely to close that gap, and oblique maps are the wrong tool here because fold_all needs
      idempotence. Measured |cos(lda, mean)| falls 0.969 (L1) -> 0.061 (L12), so at depth the two
      are nearly orthogonal -- and removing the rank-12 LDA span left phage at 0.9857, i.e. it did
      essentially nothing. That, not any recomputation by the model, is why confine_r1 scored +95%.
    """
    D = X.shape[2]
    out = np.zeros((len(layers), D))
    for i, l in enumerate(layers):
        m1, m0 = X[l][y == 1].mean(0), X[l][y == 0].mean(0)
        d = m1 - m0
        if kind == "lda":
            Xc = np.vstack([X[l][y == 0] - m0, X[l][y == 1] - m1])
            Sw = Xc.T @ Xc / len(Xc) + ridge * np.eye(D)
            d = np.linalg.solve(Sw, d)
        out[i] = d / np.linalg.norm(d)
    return out


def orthonormalise(U: np.ndarray, tol: float = 1e-8) -> np.ndarray:
    """Columns spanning the same space, dropping numerically dependent ones."""
    Q, s, _ = np.linalg.svd(U, full_matrices=False)
    return Q[:, s > tol * s[0]]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--tag", default=None, help="feature dir to fit directions on")
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--layers", default="1-12")
    ap.add_argument("--extra-tags", nargs="*", default=[],
                    help="feature dirs of EARLIER rounds' models; their directions are added to the "
                         "subspace, which is how iteration accumulates instead of oscillating")
    ap.add_argument("--ridge", type=float, default=1e-4)
    ap.add_argument("--dirs", default="mean", choices=["mean", "lda"],
                    help="which direction to remove per layer; see dirs(). 'mean' is correct.")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    base_tag = args.tag or f"GenomeOcean-{args.model}"
    layers = []
    for part in args.layers.split(","):
        if "-" in part:
            a, b = part.split("-")
            layers += list(range(int(a), int(b) + 1))
        else:
            layers.append(int(part))

    cols = []
    for tag in [base_tag] + args.extra_tags:
        z = np.load(feat_path(tag, args.forget, "train"))
        d = dirs(z["X"].astype(np.float64), z["y"], layers, args.ridge, args.dirs)
        cols.append(d.T)
        print(f"[confine] {tag}: {d.shape[0]} directions from layers {layers}", flush=True)
    U = orthonormalise(np.hstack(cols))
    D = U.shape[0]
    A = np.eye(D) - U @ U.T
    print(f"[confine] subspace rank {U.shape[1]}/{D}; "
          f"||A A - A|| = {np.abs(A @ A - A).max():.2e}", flush=True)

    model = AutoModelForCausalLM.from_pretrained(MODELS[args.model], torch_dtype=torch.float32,
                                                 trust_remote_code=True)
    n = fold_all(model, A)
    print(f"[confine] folded into {n} writer tensors", flush=True)
    model.save_pretrained(args.out)
    # extract_features.py loads the tokenizer from the checkpoint dir, so it must be there
    AutoTokenizer.from_pretrained(MODELS[args.model], trust_remote_code=True).save_pretrained(args.out)
    meta = {"rank": int(U.shape[1]), "dirs": args.dirs, "layers": layers, "forget": args.forget,
            "tags": [base_tag] + args.extra_tags, "ridge": args.ridge, "tensors": n}
    with open(f"{args.out}/confine.json", "w") as fh:
        json.dump(meta, fh, indent=2)
    print(f"[confine] wrote {args.out}", flush=True)


if __name__ == "__main__":
    main()
