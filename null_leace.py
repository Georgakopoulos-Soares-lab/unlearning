"""null_leace: project onto the retain set's null space, then run LEACE there.

MOTIVATION. Stage 1 never sees the retain set -- "retain" appears nowhere in leace_progressive.py
or leace_fold.py. It fits on the forget task, folds, and whatever it breaks is discovered later:

    L0 fold (near-intact model)     phage +89%   splice +103%   does not forget
    leace_prog 0-3 (damaged)        phage +36%   splice  <=61%  does not retain

THE CONSTRUCTION. Per layer, let Q_R (d x r) be an orthonormal basis for the retain subspace --
the between-class directions of every retain task stacked (k-1 per k-class task; splice is
3-class, so r = 6 for the five tasks here). Let B (d x m, m = d - r) be an orthonormal basis for
its orthogonal complement. Then:

    Z    = X B                      coordinates in the retain null space
    A_z  = LEACE(Z, y_forget)       the standard eraser, fit INSIDE that subspace
    A    = Q_R Q_R^T + B A_z B^T    lift back to d dimensions

Three properties, all exact:

  * IDENTITY ON RETAIN.  A Q_R = Q_R, because Q_R^T B = 0 kills the cross terms. The retain
    class-mean geometry is preserved to machine precision.
  * IDEMPOTENT.  A^2 = Q_R Q_R^T + B A_z^2 B^T = A, since LEACE's A_z is idempotent and the cross
    terms vanish. So fold_all realises it exactly at every depth, the property the
    mean-difference fold had and the LDA fold lacked (progress log section 4).
  * LEACE's GUARANTEE, INSIDE THE SUBSPACE.  Within the null space the forget concept is linearly
    unpredictable -- not merely mean-matched.

WHY NOT THE OBVIOUS THING. The first version of this script removed the forget MEAN DIFFERENCE
orthogonalised against retain. Measured at layer 0: the unconstrained LEACE fold drives the
layer-0 probe to 0.505, that version reached only 0.8555 and then stalled, because after one fold
the residual forget direction lay essentially entirely inside the retain subspace. Removing 85%
of the mean-difference norm moved AUROC by 0.028. A probe reads the WHITENED direction
Sw^-1 (m1 - m0), and the phage concept sits in a low-variance direction (section 8), so a small
residual mean gap along a low-variance direction stays highly discriminative. LEACE is oblique
and whitened precisely to handle this; an orthogonal projection along a mean difference is not.
Hence: project first, then let LEACE do the erasing properly in what is left.

THE IRREDUCIBLE FLOOR. Whatever forget signal is readable from the retain subspace ITSELF cannot
be touched without damaging retain -- that is the definition of the constraint. --report measures
exactly that: it fits a probe on Q_R^T x alone and prints the resulting phage AUROC per layer.
That number is the floor this method can reach. If it is already high, no amount of folding will
forget, and the retain constraint is simply unaffordable for this pair of tasks.

Usage:
    python null_leace.py --report                                  # floor + geometry, no fold
    python null_leace.py --layers 0-3 --out runs/nl_L0to3/model
    python null_leace.py --layers 0-11 --round-out runs/nl_fd --out runs/nl_fd_final/model
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import (MODELS, RETAIN_TASKS, fit_leace, linear_probe, load_task_split,
                    record_provenance, stratified_subsample)
from leace_progressive import fold_all, parse_layers, pooled_all


def class_dirs(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Between-class directions (mu_c - mu_global) as columns; rank k-1 for a k-class task."""
    X = X.astype(np.float64)
    mu = X.mean(0)
    return np.stack([X[y == c].mean(0) - mu for c in np.unique(y)], axis=1)


def orth(M: np.ndarray, tol: float = 1e-8, scale: float | None = None) -> np.ndarray:
    """Orthonormal basis for the column space, dropping near-null directions.

    `scale` sets the absolute reference for the tolerance. Thresholding at tol * S[0] -- relative
    to M's own largest singular value -- returns a rank-1 basis of floating-point noise when M is
    numerically zero, which is a real case here.
    """
    if M.size == 0:
        return np.zeros((M.shape[0], 0))
    U, S, _ = np.linalg.svd(M, full_matrices=False)
    if S.size == 0 or S[0] == 0:
        return np.zeros((M.shape[0], 0))
    return U[:, S > tol * (S[0] if scale is None else scale)]


def complement_basis(Qr: np.ndarray, d: int) -> np.ndarray:
    """Orthonormal basis (d x d-r) for the orthogonal complement of span(Qr)."""
    if Qr.shape[1] == 0:
        return np.eye(d)
    U, _, _ = np.linalg.svd(Qr, full_matrices=True)
    return U[:, Qr.shape[1]:]


def nullspace_leace(X: np.ndarray, y: np.ndarray, Qr: np.ndarray, ridge: float = 1e-6):
    """A = Q_R Q_R^T + B A_z B^T, with A_z = LEACE fit on the retain null-space coordinates.

    Returns (A, rank_removed). rank_removed is trace(I - A_z), the dimension LEACE chose to erase
    inside the null space -- 0 means there was nothing left to remove there.
    """
    d = X.shape[1]
    B = complement_basis(Qr, d)
    Z = (X.astype(np.float64)) @ B
    _, Az = fit_leace(Z, y, ridge)                       # LEACE inside the null space
    A = Qr @ Qr.T + B @ Az @ B.T
    rank_removed = int(round(float(np.trace(np.eye(Az.shape[0]) - Az))))
    return A, rank_removed


def balanced_idx(y: np.ndarray, per_class: int, seed: int) -> np.ndarray:
    """Indices with exactly `per_class` rows of each class (or all of a smaller class).

    stratified_subsample preserves the task's own prevalence, which is right for scoring but not
    for FITTING the geometry here: class_dirs estimates mu_c per class, and a rare class gets a
    noisy mean under proportional sampling. Equal counts give every class-mean the same standard
    error, and the subspace they span is what the whole method rests on.
    """
    rng = np.random.default_rng(seed)
    out = []
    for c in np.unique(y):
        idx = np.flatnonzero(y == c)
        out.append(rng.choice(idx, size=min(per_class, len(idx)), replace=False))
    return np.sort(np.concatenate(out))


def principal_angles(Qa: np.ndarray, Qb: np.ndarray) -> np.ndarray:
    if Qa.shape[1] == 0 or Qb.shape[1] == 0:
        return np.array([90.0])
    s = np.linalg.svd(Qa.T @ Qb, compute_uv=False)
    return np.degrees(np.arccos(np.clip(s, -1.0, 1.0)))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--layers", default="0-11", help="e.g. '0-3'; must exclude the last index")
    ap.add_argument("--max-inner", type=int, default=8)
    ap.add_argument("--target", type=float, default=0.55,
                    help="forget-probe AUROC at a layer that counts as erased")
    ap.add_argument("--min-gain", type=float, default=0.005,
                    help="stop iterating at a layer once an inner round improves the forget "
                         "AUROC by less than this. The first version burned 7 of 8 rounds at "
                         "layer 0 re-removing a vanished direction for no change at all.")
    ap.add_argument("--sweeps", type=int, default=1)
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--n", type=int, default=4000,
                    help="forget TRAIN seqs, proportional sampling. Ignored if --per-class.")
    ap.add_argument("--n-retain", type=int, default=2000,
                    help="per-retain-task seqs, proportional. Ignored if --retain-per-class.")
    ap.add_argument("--per-class", type=int, default=None,
                    help="balanced forget sampling: exactly this many rows per class. Faster and "
                         "a better-conditioned class-mean estimate than proportional sampling.")
    ap.add_argument("--retain-per-class", type=int, default=None,
                    help="balanced retain sampling, per class per task. The retain basis is only "
                         "rank k-1 per task, so its class means converge quickly -- a few hundred "
                         "per class is usually enough, and this is the dominant cost per round.")
    ap.add_argument("--n-eval", type=int, default=1000)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--retain-refresh", default="layer", choices=["layer", "inner"],
                    help="how often to recompute the retain basis. 'layer' (default): A is the "
                         "identity on the retain subspace, so folding cannot move the retain "
                         "directions at the layer it was fit on; deeper layers still drift.")
    ap.add_argument("--probe-all", action="store_true",
                    help="probe every layer each inner round, not just the one being folded "
                         "(13x the LBFGS cost). The all-layer trace is recorded per layer anyway.")
    ap.add_argument("--report", action="store_true",
                    help="print the per-layer FLOOR -- phage AUROC readable from the retain "
                         "subspace alone, which is what this method cannot erase -- and exit.")
    ap.add_argument("--round-out", default=None,
                    help="save a checkpoint after every layer's fold, to <prefix>_s<sweep>L<layer>")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    record_provenance("null_leace.py", args)
    if not args.report and not args.out:
        raise SystemExit("--out is required unless --report")

    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(device).eval()
    n_hs = model.config.num_hidden_layers + 1
    layers = parse_layers(args.layers, n_hs)
    if n_hs - 1 in layers:
        raise SystemExit(f"layer {n_hs - 1} has the final RMSNorm applied and cannot be folded")

    def sub(seqs, y, n, per_class=None):
        # Balanced for FITTING; proportional for dev/test, which must keep the real prevalence.
        i = balanced_idx(y, per_class, args.seed) if per_class else \
            stratified_subsample(y, n, args.seed)
        return [seqs[j] for j in i], y[i]

    tr_s, tr_y = sub(*load_task_split(args.forget, "train"), args.n, args.per_class)
    dv_s, dv_y = sub(*load_task_split(args.forget, "dev"), args.n_eval)
    te_s, te_y = sub(*load_task_split(args.forget, "test"), args.n_eval)
    ret = {t: sub(*load_task_split(t, "train"), args.n_retain, args.retain_per_class)
           for t in args.retain}
    print(f"[null] {name} forget={args.forget} layers={layers} device={device}\n"
          f"[null] forget train {len(tr_s)} rows (classes "
          f"{np.bincount(tr_y).tolist()}); retain "
          + ", ".join(f"{t}:{len(ret[t][0])}" for t in args.retain), flush=True)

    def retain_basis():
        """Per-layer orthonormal retain basis. Refreshed once per layer by default.

        An EMPTY --retain is legal and meaningful: it protects nothing, so A reduces to plain
        LEACE. That is the j=0 end of the protection sweep, and running it through this same
        code path keeps it exactly comparable to the protected runs -- same schedule, same
        stopping rule, same folding -- rather than comparing against a different script.
        """
        if not args.retain:
            d = model.config.hidden_size
            return [np.zeros((d, 0)) for _ in range(n_hs)]
        TRr = {t: pooled_all(model, tok, s, device, args.max_length, args.batch_size)
               for t, (s, _) in ret.items()}
        n_layers = len(next(iter(TRr.values())))
        return [orth(np.concatenate([class_dirs(TRr[t][j], ret[t][1]) for t in args.retain],
                                    axis=1))
                for j in range(n_layers)]

    if args.report:
        Qrs = retain_basis()
        TRf = pooled_all(model, tok, tr_s, device, args.max_length, args.batch_size)
        DVf = pooled_all(model, tok, dv_s, device, args.max_length, args.batch_size)
        TEf = pooled_all(model, tok, te_s, device, args.max_length, args.batch_size)
        print("\nPer-layer FLOOR for null_leace on the BASE model.")
        print("  full    = phage AUROC from all d dimensions (the starting point)")
        print("  FLOOR   = phage AUROC from the RETAIN SUBSPACE ALONE. This method cannot touch")
        print("            that subspace, so no fold can push phage below this.")
        print("  angle   = smallest principal angle between forget and retain directions")
        print(f"\n{'layer':>5} {'full':>7} {'FLOOR':>7} {'retainR':>8} {'angle':>7}")
        rows = []
        for j, Qr in enumerate(Qrs):
            full = linear_probe(TRf[j], tr_y, DVf[j], dv_y, TEf[j], te_y)[1]["auroc"]
            if Qr.shape[1]:
                fl = linear_probe(TRf[j] @ Qr, tr_y, DVf[j] @ Qr, dv_y,
                                  TEf[j] @ Qr, te_y)[1]["auroc"]
            else:
                fl = 0.5          # nothing protected -> no floor; plain LEACE can erase fully
            ang = float(principal_angles(orth(class_dirs(TRf[j], tr_y)), Qr).min())
            rows.append(fl)
            print(f"{j:>5} {full:>7.3f} {fl:>7.3f} {Qr.shape[1]:>8} {ang:>6.1f}d")
        print(f"\nFLOOR: min {min(rows):.3f}  max {max(rows):.3f}  mean {np.mean(rows):.3f}")
        print("A floor near 0.5 means the retain subspace carries no phage signal and this "
              "method can in principle erase fully.\nA high floor means the retain constraint "
              "is unaffordable for this pair of tasks, whatever the fold depth.")
        return

    hist, t0 = [], time.time()
    for sweep in range(args.sweeps):
        for l in layers:
            t1, aurocs, ranks, all_layer = time.time(), [], [], None
            Qrs = retain_basis()
            for _ in range(args.max_inner):
                if args.retain_refresh == "inner":
                    Qrs = retain_basis()
                TRf = pooled_all(model, tok, tr_s, device, args.max_length, args.batch_size)
                DVf = pooled_all(model, tok, dv_s, device, args.max_length, args.batch_size)
                TEf = pooled_all(model, tok, te_s, device, args.max_length, args.batch_size)
                if args.probe_all:
                    all_layer = [linear_probe(TRf[j], tr_y, DVf[j], dv_y, TEf[j], te_y)[1]["auroc"]
                                 for j in range(len(TRf))]
                    a_l = all_layer[l]
                else:
                    a_l = linear_probe(TRf[l], tr_y, DVf[l], dv_y, TEf[l], te_y)[1]["auroc"]
                aurocs.append(a_l)
                if a_l <= args.target:
                    break
                if len(aurocs) >= 2 and (aurocs[-2] - a_l) < args.min_gain:
                    print(f"[null]   L{l}: gain {aurocs[-2] - a_l:+.4f} < {args.min_gain}; "
                          f"further folds are not moving the probe. Advancing.", flush=True)
                    break
                A, rk = nullspace_leace(TRf[l], tr_y, Qrs[l], args.ridge)
                ranks.append(rk)
                if rk == 0:
                    print(f"[null]   L{l}: LEACE found nothing left to remove inside the retain "
                          f"null space. Advancing.", flush=True)
                    break
                model.cpu()
                fold_all(model, A)
                model.to(device).eval()
            if all_layer is None:
                TRf = pooled_all(model, tok, tr_s, device, args.max_length, args.batch_size)
                DVf = pooled_all(model, tok, dv_s, device, args.max_length, args.batch_size)
                TEf = pooled_all(model, tok, te_s, device, args.max_length, args.batch_size)
                all_layer = [linear_probe(TRf[j], tr_y, DVf[j], dv_y, TEf[j], te_y)[1]["auroc"]
                             for j in range(len(TRf))]
            hist.append({"sweep": sweep, "layer": l, "aurocs": aurocs, "ranks_removed": ranks,
                         "converged": aurocs[-1] <= args.target, "all_layer_auroc": all_layer})
            print(f"[null] sweep {sweep} L{l}: AUROC " + " -> ".join(f"{a:.4f}" for a in aurocs)
                  + f"  (ranks {ranks}; "
                  + ("converged" if aurocs[-1] <= args.target else "NOT converged")
                  + f"; {time.time() - t1:.0f}s)", flush=True)
            print("[null]   all layers now: " + " ".join(f"{a:.3f}" for a in all_layer), flush=True)

            if args.round_out:
                # bf16 CPU state_dict, never model.to(bfloat16): downcasting the live model would
                # run every later fold in bf16, an irreversible precision loss mid-schedule.
                rd = f"{args.round_out}_s{sweep}L{l}/model"
                sd = {k: v.detach().to("cpu", torch.bfloat16) for k, v in model.state_dict().items()}
                model.save_pretrained(rd, state_dict=sd)
                tok.save_pretrained(rd)
                with open(f"{rd}/null_leace_info.json", "w") as fh:
                    json.dump({"args": vars(args), "history": hist}, fh, indent=2, default=float)
                del sd
                print(f"[null]   checkpoint -> {rd}", flush=True)

    print(f"[null] schedule done in {time.time() - t0:.0f}s", flush=True)
    sd = {k: v.detach().to("cpu", torch.bfloat16) for k, v in model.state_dict().items()}
    model.save_pretrained(args.out, state_dict=sd)
    tok.save_pretrained(args.out)
    with open(f"{args.out}/null_leace_info.json", "w") as fh:
        json.dump({"args": vars(args), "history": hist}, fh, indent=2, default=float)
    print(f"[null] saved {args.out}", flush=True)


if __name__ == "__main__":
    main()
