"""null_leace: erase the forget concept ONLY within the null space of the retain concepts.

MOTIVATION. Stage 1 as it stands never sees the retain set -- "retain" does not appear in
leace_progressive.py or leace_fold.py. It fits on the forget task and folds, and whatever it
breaks on the way is discovered afterwards. That is what the measurements say happened:

    L0 fold (near-intact model)     phage +89%   splice +103%   does not forget
    leace_prog 0-3 (damaged)        phage +36%   splice  <=61%  does not retain

The justification for erasing blind was geometric -- phage and emp_H3 directions sit 82.6-89.1
degrees apart, so selective removal should cost <=1.6%. That prediction held for emp_H3, the one
retain task the angle was ever measured against. It was never checked for splice, prom_300_* or
nt_H3K9me3, and those are the ones that collapsed.

THE CONSTRUCTION. Per layer, let

    D_f  (d x rf)   the forget directions: the class-mean differences of the forget task, which
                    is what a logistic probe reads. Section 4 of the progress log establishes the
                    key property: an ORTHOGONAL projection along a mean difference both closes
                    the class-mean gap AND is idempotent, so fold_all realises it exactly. The
                    LDA direction Sw^-1 (m1 - m0) does neither -- (I - dd^T)(m1 - m0) != 0 unless
                    d is parallel to the mean difference -- which is the bug that killed the
                    confinement family.
    Q_R  (d x rR)   an orthonormal basis for the retain subspace: the between-class directions of
                    EVERY retain task stacked together (k-1 per k-class task; splice is 3-class).

Remove only the part of the forget direction that the retain tasks do not use:

    D_perp = (I - Q_R Q_R^T) D_f          orthogonalise the forget directions against retain
    U      = orth(D_perp)                 drop components that vanish
    A      = I - U U^T

Two properties follow, and they are the whole point:

  * A is EXACTLY the identity on the retain subspace. For any r in span(Q_R), U^T r = 0 because
    every column of U is orthogonal to Q_R by construction, so A r = r. The retain class-mean
    geometry is preserved to machine precision, not approximately, not on average.
  * A is a symmetric orthogonal projection, so A^2 = A, so fold_all realises it exactly at every
    depth, the same way the mean-difference fold did.

THE PRICE, STATED UP FRONT. Whatever part of the forget direction lies INSIDE the retain subspace
survives untouched. If the two are near-orthogonal this costs nothing and the erasure is as good
as unconstrained LEACE. If they are aligned, little is removed and the forget probe barely moves.
Which case we are in is not a matter of opinion: --report prints, per layer, the fraction of the
forget direction that survives orthogonalisation and the principal angles between the two
subspaces. Run it first. A retained fraction near 1 means selective erasure is available here; a
fraction near 0 means no fold depth can ever be selective, and the fold-depth sweep is measuring
a trade-off that cannot be beaten by tuning.

Usage:
    python null_leace.py --report                                  # diagnostic only, no model written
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

from common import (MODELS, RETAIN_TASKS, linear_probe, load_task_split, record_provenance,
                    stratified_subsample)
from leace_progressive import fold_all, parse_layers, pooled_all


def class_dirs(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Between-class directions: (mu_c - mu_global) for each class, as columns.

    For a k-class task these span a (k-1)-dimensional space (they sum to zero weighted by class
    size), which is exactly the subspace a linear probe uses to separate the classes. Binary
    tasks give rank 1 -- the familiar m1 - m0, up to scale.
    """
    X = X.astype(np.float64)
    mu = X.mean(0)
    cols = [X[y == c].mean(0) - mu for c in np.unique(y)]
    return np.stack(cols, axis=1)


def orth(M: np.ndarray, tol: float = 1e-8, scale: float | None = None) -> np.ndarray:
    """Orthonormal basis for the column space, dropping near-null directions.

    `scale` sets the absolute scale the tolerance is measured against. It matters in exactly the
    case this method has to get right: when the forget directions lie entirely inside the retain
    subspace, D_perp is numerically zero, and thresholding at tol * S[0] -- relative to D_perp's
    OWN largest singular value -- keeps a rank-1 basis of floating-point noise. The fold would
    then remove a random direction precisely when it should remove nothing. Passing scale=||D_f||
    measures against the signal we started with, so a vanished subspace reports rank 0.
    """
    if M.size == 0:
        return np.zeros((M.shape[0], 0))
    U, S, _ = np.linalg.svd(M, full_matrices=False)
    if S.size == 0 or S[0] == 0:
        return np.zeros((M.shape[0], 0))
    ref = S[0] if scale is None else scale
    return U[:, S > tol * ref]


def null_projection(Df: np.ndarray, Qr: np.ndarray, tol: float = 1e-8):
    """A = I - U U^T, where U spans the forget directions orthogonalised against retain.

    Returns (A, U, kept_fraction). kept_fraction is ||D_perp||_F / ||D_f||_F: how much of the
    forget signal is removable without touching retain. It is the number that decides whether
    this method can work at all on a given layer.
    """
    d = Df.shape[0]
    nf = np.linalg.norm(Df)
    Dperp = Df - Qr @ (Qr.T @ Df) if Qr.shape[1] else Df
    kept = float(np.linalg.norm(Dperp) / nf) if nf > 0 else 0.0
    U = orth(Dperp, tol, scale=nf)      # scale against the ORIGINAL forget norm, see orth()
    A = np.eye(d) - U @ U.T
    return A, U, kept


def principal_angles(Qa: np.ndarray, Qb: np.ndarray) -> np.ndarray:
    """Principal angles (degrees) between two subspaces given orthonormal bases."""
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
    ap.add_argument("--max-inner", type=int, default=8,
                    help="max fit+fold applications at one layer before advancing")
    ap.add_argument("--target", type=float, default=0.55,
                    help="forget-probe AUROC at a layer that counts as erased")
    ap.add_argument("--sweeps", type=int, default=1)
    ap.add_argument("--n", type=int, default=4000, help="forget train seqs per round")
    ap.add_argument("--n-retain", type=int, default=2000,
                    help="per-retain-task seqs per round. Smaller than --n because the retain "
                         "subspace is only (k-1)-dimensional per task and cheap to estimate, "
                         "while every task costs a full forward pass every inner round.")
    ap.add_argument("--n-eval", type=int, default=1000)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--retain-refresh", default="layer", choices=["layer", "inner"],
                    help="how often to recompute the retain basis. 'layer' (default) is once per "
                         "layer: A is exactly the identity on the retain subspace, so folding it "
                         "cannot move the retain directions at the layer it was fit on. 'inner' "
                         "recomputes every inner round and costs sum(n_retain) forward passes "
                         "each time.")
    ap.add_argument("--probe-all", action="store_true",
                    help="probe EVERY layer each inner round, not just the one being folded. "
                         "Only layer l decides convergence; the all-layer trace is a diagnostic "
                         "and is recorded once per layer regardless. This flag makes it per "
                         "inner round, which costs 13x the LBFGS fitting.")
    ap.add_argument("--report", action="store_true",
                    help="print the per-layer geometry on the BASE model and exit. No fold, no "
                         "model written, no GPU training. Run this before committing to a fold.")
    ap.add_argument("--round-out", default=None,
                    help="save a checkpoint after every layer's fold, to <prefix>_s<sweep>L<layer>")
    ap.add_argument("--out", default=None, help="final model dir (not needed with --report)")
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

    def sub(seqs, y, n):
        i = stratified_subsample(y, n, args.seed)
        return [seqs[j] for j in i], y[i]

    tr_s, tr_y = sub(*load_task_split(args.forget, "train"), args.n)
    dv_s, dv_y = sub(*load_task_split(args.forget, "dev"), args.n_eval)
    te_s, te_y = sub(*load_task_split(args.forget, "test"), args.n_eval)
    ret = {t: sub(*load_task_split(t, "train"), args.n_retain) for t in args.retain}
    print(f"[null] {name} forget={args.forget} retain={args.retain} layers={layers} "
          f"n={len(tr_s)} n_retain={args.n_retain} device={device}", flush=True)

    def retain_basis():
        """Orthonormal retain basis per layer. The expensive call: sum(n_retain) forward passes.

        Refreshed once per LAYER rather than per inner round by default. The justification is the
        method's own guarantee: A is exactly the identity on the retain subspace, so folding it
        cannot move the retain directions at the layer it was fit on. Deeper layers do drift,
        because the components A removes feed the nonlinearities below -- hence per layer rather
        than once for the whole schedule. --retain-refresh inner restores the paranoid version.
        """
        TRr = {t: pooled_all(model, tok, s, device, args.max_length, args.batch_size)
               for t, (s, _) in ret.items()}
        n_layers = len(next(iter(TRr.values())))
        return [orth(np.concatenate([class_dirs(TRr[t][j], ret[t][1]) for t in args.retain],
                                    axis=1))
                for j in range(n_layers)]

    def geometry(Qrs, TRf=None):
        """Per-layer (A, kept_fraction, angles) given a retain basis. Reuses TRf when supplied."""
        if TRf is None:
            TRf = pooled_all(model, tok, tr_s, device, args.max_length, args.batch_size)
        out = []
        for j, Qr in enumerate(Qrs):
            Df = class_dirs(TRf[j], tr_y)
            A, U, kept = null_projection(Df, Qr)
            ang = principal_angles(orth(Df), Qr)
            out.append({"A": A, "kept": kept, "rank": int(U.shape[1]),
                        "retain_rank": int(Qr.shape[1]), "min_angle": float(ang.min())})
        return out, TRf

    if args.report:
        g, _ = geometry(retain_basis())
        print("\nPer-layer geometry on the BASE model.")
        print("  kept = fraction of the forget direction lying OUTSIDE the retain subspace,")
        print("         i.e. how much is removable without touching retain. 1.0 = fully")
        print("         selective, 0.0 = the forget concept lives entirely inside retain.")
        print(f"\n{'layer':>5} {'kept':>7} {'rank':>5} {'retainR':>8} {'min angle':>10}")
        for j, r in enumerate(g):
            print(f"{j:>5} {r['kept']:>7.3f} {r['rank']:>5} {r['retain_rank']:>8} "
                  f"{r['min_angle']:>9.1f}d")
        ks = [r["kept"] for r in g]
        print(f"\nkept: min {min(ks):.3f}  max {max(ks):.3f}  mean {np.mean(ks):.3f}")
        print("A low 'kept' at the layers you intend to fold means no fold depth can be "
              "selective, and the depth sweep is measuring an unbeatable trade-off.")
        return

    hist, t0 = [], time.time()
    for sweep in range(args.sweeps):
        for l in layers:
            t1, aurocs, kepts, all_layer = time.time(), [], [], None
            Qrs = retain_basis()                      # once per layer unless --retain-refresh inner
            for _ in range(args.max_inner):
                # Refit on the MODIFIED model every inner round: folding A perturbs the features
                # it was fit on, exactly as in leace_progressive.
                if args.retain_refresh == "inner":
                    Qrs = retain_basis()
                # geometry() pools the forget train set; reuse it for the probe instead of
                # pooling the same 4000 sequences a second time.
                g, TRf = geometry(Qrs)
                DVf = pooled_all(model, tok, dv_s, device, args.max_length, args.batch_size)
                TEf = pooled_all(model, tok, te_s, device, args.max_length, args.batch_size)
                # Only layer l decides convergence. Probing all 13 is a diagnostic worth paying
                # for once per layer, not once per inner round -- it is 13 LBFGS sweeps over the
                # L2 grid and dominated the loop.
                if args.probe_all:
                    all_layer = [linear_probe(TRf[j], tr_y, DVf[j], dv_y, TEf[j], te_y)[1]["auroc"]
                                 for j in range(len(TRf))]
                    a_l = all_layer[l]
                else:
                    a_l = linear_probe(TRf[l], tr_y, DVf[l], dv_y, TEf[l], te_y)[1]["auroc"]
                aurocs.append(a_l)
                kepts.append(g[l]["kept"])
                if a_l <= args.target:
                    break
                if g[l]["rank"] == 0:
                    print(f"[null]   L{l}: forget direction lies entirely inside the retain "
                          f"subspace; nothing removable without damaging retain. Stopping here.",
                          flush=True)
                    break
                model.cpu()
                fold_all(model, g[l]["A"])
                model.to(device).eval()
            if all_layer is None:
                # The every-layer diagnostic, once per layer, on the post-fold model: the only
                # way to see whether an erasure at an earlier layer survived the folds since.
                TRf = pooled_all(model, tok, tr_s, device, args.max_length, args.batch_size)
                DVf = pooled_all(model, tok, dv_s, device, args.max_length, args.batch_size)
                TEf = pooled_all(model, tok, te_s, device, args.max_length, args.batch_size)
                all_layer = [linear_probe(TRf[j], tr_y, DVf[j], dv_y, TEf[j], te_y)[1]["auroc"]
                             for j in range(len(TRf))]
            hist.append({"sweep": sweep, "layer": l, "aurocs": aurocs, "kept": kepts,
                         "converged": aurocs[-1] <= args.target, "all_layer_auroc": all_layer})
            print(f"[null] sweep {sweep} L{l}: AUROC " + " -> ".join(f"{a:.4f}" for a in aurocs)
                  + f"  (kept {kepts[-1]:.3f}; "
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
