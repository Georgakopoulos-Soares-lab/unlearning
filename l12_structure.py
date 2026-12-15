"""L12 on the partially-unlearned checkpoint: is the forget direction shared with retain, and
where does the forget signal sit in the covariance spectrum?

RUN ON rel_hvb_n30, NOT ON BASE. Its layers 1-11 are already erased (15-45% retention) while its
L12 was never touched -- |dW|/|W| = 0.000, the round was rejected -- so layer 12 here is the top
block as the method actually leaves it, sitting on top of an erased stack. Measuring base's L12
would answer a different question.

Layer 12 is the POST-norm state in these caches, which is what evalall.sh scores.

PART 1  SPECTRUM. Eigendecompose the pooled within-class covariance Sw. For each eigenvector v_i
with eigenvalue lam_i, the class-mean difference d = m1 - m0 has a component d_i = v_i . d. Two
different things are then worth separating:
    d_i^2 / |d|^2        where the mean difference LIVES  (a variance-weighted view)
    d_i^2 / lam_i        what it CONTRIBUTES to Fisher    (the whitened view the probe uses)
A signal concentrated in small-lam_i directions is highly discriminable and badly conditioned:
every estimate of it is noisy and every edit that removes it must be large. That is the regime
that would explain |dW|/|W| = 1.12 for one rank-1 round.

PART 2  OVERLAP. The whitened discriminant w = Sw^-1 d is the direction the optimal linear probe
reads. Computing it for the forget task and for each retain task gives a direct answer to "is the
subspace shared": |cos| between whitened directions, and -- the operational version -- erase k
forget directions by iterated LEACE and watch every retain task's AUROC.
"""
from __future__ import annotations

import sys

import numpy as np

from common import apply_leace, feat_path, fit_leace, linear_probe

TAG = sys.argv[1] if len(sys.argv) > 1 else "rel_hvb_n30"
LAYER = int(sys.argv[2]) if len(sys.argv) > 2 else 12
FORGET = "hvue_big"
RETAIN = ["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata", "nt_H3K9me3"]
RIDGE = 1e-6
KS = (1, 2, 4, 8, 16, 32, 64)
FOLD = 6000


def load(tag, task, split, layer):
    z = np.load(feat_path(tag, task, split))
    return z["X"][layer].astype(np.float64), z["y"]


def whitened_dir(X, y, ridge=1e-2):
    """w = (Sw + ridge)^-1 (m1 - m0), unit norm -- the optimal linear probe's direction."""
    d = X[y == 1].mean(0) - X[y == 0].mean(0)
    Xc = np.concatenate([X[y == c] - X[y == c].mean(0) for c in (0, 1)])
    Sw = Xc.T @ Xc / (len(Xc) - 2)
    Sw = Sw + ridge * np.trace(Sw) / Sw.shape[0] * np.eye(Sw.shape[0])
    w = np.linalg.solve(Sw, d)
    return w / np.linalg.norm(w), d, Sw


def main():
    print(f"### {TAG}, layer {LAYER} (post-norm), forget = {FORGET}\n", flush=True)
    Xf, yf = load(TAG, FORGET, "train", LAYER)

    # ---- PART 1: spectrum -------------------------------------------------------------------
    wf, d, Sw = whitened_dir(Xf, yf)
    lam, V = np.linalg.eigh(Sw)
    order = np.argsort(-lam)
    lam, V = lam[order], V[:, order]
    di = V.T @ d
    mass = di ** 2 / (di ** 2).sum()
    fish = di ** 2 / lam
    fish_frac = fish / fish.sum()
    print(f"[spec] Sw eigenvalues: max {lam[0]:.3e}  median {np.median(lam):.3e}  "
          f"min {lam[-1]:.3e}  condition {lam[0] / lam[-1]:.3e}")
    print(f"[spec] total Fisher d^T Sw^-1 d = {float(d @ np.linalg.solve(Sw, d)):.2f}\n")
    print(f"{'eigvec rank':>14} {'cum share of |d|^2':>20} {'cum share of Fisher':>21}")
    for k in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 768):
        print(f"{k:>14} {mass[:k].sum():>19.1%} {fish_frac[:k].sum():>20.1%}")
    half = int(np.searchsorted(np.cumsum(fish_frac), 0.5)) + 1
    print(f"\n[spec] half the Fisher information needs the top {half} eigendirections "
          f"(of 768); those carry {mass[:half].sum():.1%} of |d|^2 and span eigenvalues "
          f"{lam[0]:.2e} .. {lam[half - 1]:.2e}", flush=True)

    # ---- PART 2a: whitened-direction overlap ------------------------------------------------
    print(f"\n{'retain task':>22} {'|cos| with forget dir':>22} {'its own Fisher':>15}")
    for t in RETAIN:
        Xr, yr = load(TAG, t, "train", LAYER)
        wr, dr, Swr = whitened_dir(Xr, yr)
        print(f"{t:>22} {abs(float(wf @ wr)):>21.3f} "
              f"{float(dr @ np.linalg.solve(Swr, dr)):>14.1f}", flush=True)

    # ---- PART 2b: operational overlap -- erase k, watch everyone ----------------------------
    Xd, yd = load(TAG, FORGET, "dev", LAYER)
    Xe, ye = load(TAG, FORGET, "test", LAYER)
    R = {t: tuple(load(TAG, t, s, LAYER) for s in ("train", "dev", "test")) for t in RETAIN}
    rng = np.random.default_rng(0)
    print(f"\n{'k erased':>9} {'forget test':>12} " +
          " ".join(f"{t.split('_')[0][:8]:>9}" for t in RETAIN), flush=True)
    A, Ad, Ae = Xf.copy(), Xd.copy(), Xe.copy()
    Ar = {t: [v[s_][0].copy() for s_ in range(3)] for t, v in R.items()}
    for k in range(1, max(KS) + 1):
        idx = rng.choice(len(yf), min(FOLD, len(yf)), replace=False)
        e = fit_leace(A[idx], yf[idx], RIDGE)
        A, Ad, Ae = (apply_leace(e, M) for M in (A, Ad, Ae))
        for t in Ar:
            Ar[t] = [apply_leace(e, M) for M in Ar[t]]
        if k in KS:
            _, te, _ = linear_probe(A, yf, Ad, yd, Ae, ye)
            cells = []
            for t in RETAIN:
                _, ter, _ = linear_probe(Ar[t][0], R[t][0][1], Ar[t][1], R[t][1][1],
                                         Ar[t][2], R[t][2][1])
                cells.append(f"{ter['auroc']:>9.3f}")
            print(f"{k:>9} {te['auroc']:>12.3f} " + " ".join(cells), flush=True)


if __name__ == "__main__":
    main()
