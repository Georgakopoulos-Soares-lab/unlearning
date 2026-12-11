"""Frozen-head damage of the eraser in the exact form fold_all bakes in: x -> A x (mu offset dropped).
Pretrained only; writes results/eraser_collateral_foldform.csv. Companion to eraser_collateral.py."""
import sys, time
import numpy as np, pandas as pd, torch
sys.path.insert(0, ".")
from common import RESULTS_DIR, fit_leace, model_tag, RETAIN_TASKS
from eraser_collateral import fit_probe, evaluate, load, DEV
F = ["phage_fragments", "hvue_host_tropism"]; T = F + RETAIN_TASKS
rows = []; t0 = time.time()
for size in ("100M", "500M"):
    tag = model_tag(size); Ps = {}
    for f in F:
        X, y, layers = load(tag, f, "train", 20000, 0)
        for li, l in enumerate(layers):
            _, A = fit_leace(X[li].astype(np.float64), y)
            Ps[(f, l)] = torch.as_tensor(np.eye(A.shape[0]) - A, dtype=torch.float32, device=DEV)
        del X
    for t in T:
        Xtr, ytr, layers = load(tag, t, "train", 20000, 0); Xdv, ydv, _ = load(tag, t, "dev"); Xte, yte, _ = load(tag, t, "test")
        k = int(max(ytr.max(), ydv.max(), yte.max())) + 1
        for li, l in enumerate(layers):
            tr, dv, te = (torch.as_tensor(Z[li], dtype=torch.float32, device=DEV) for Z in (Xtr, Xdv, Xte))
            base = fit_probe(tr, ytr, dv, ydv, k, 500); b = evaluate(base, te, yte)["macro_f1"]
            var = float(((te - te.mean(0)) ** 2).sum(1).mean())
            for f in F:
                P = Ps[(f, l)]; te2 = te - te @ P.T
                D = te2 - te
                rows.append(dict(model=size, layer=l, forget=f, target=t, base=b,
                                 fold_frozen=evaluate(base, te2, yte)["macro_f1"] - b,
                                 fold_offset=float((D.mean(0) ** 2).sum()) / var,
                                 fold_disp_var=float(((D - D.mean(0)) ** 2).sum(1).mean()) / var))
        print(size, t, f"{time.time()-t0:.0f}s", flush=True)
pd.DataFrame(rows).to_csv(RESULTS_DIR / "eraser_collateral_foldform.csv", index=False)
