"""Can SUBSPACE REMOVAL alone explain the stage-1 damage? Recover the composite eraser and test it.

eraser_collateral.py / task_subspace.py modelled ONE rank-1 eraser at ONE layer. Stage 1 is not
that: leace_prog_L0to3_inner made 22 fold rounds (rank ~25 in total), and fold_all applies the
product of all of them to the embedding table and to every writer, i.e. to the stream at every
depth. Because the canonical fold only ever does E <- E A^T on the embedding,

    E_stage1 = E_base M^T,     M = A_k ... A_2 A_1      (exact up to bf16 storage)

so M is recoverable by least squares from the two embedding tables, with no access to the fit
history. Given M this script separates two hypotheses for each task:

  LINEAR-SUBSPACE   apply M to the BASE model's features at every layer (x -> M x: no blocks
                    re-run, so no nonlinear propagation) and refit the same probes. Also the
                    closed-form geometric prediction: fraction of the task's target-whitened
                    label signal lying in W_t ker(M).
  ACTUAL            the stage-1 model's own probes (results/probe_<run>.csv), where every block
                    computes on the erased stream.

If LINEAR reproduces ACTUAL's per-task retention (in particular splice and H3K9me3 low, emp_H3 and
the promoter tasks high), subspace overlap explains the observation. If LINEAR is near base for
all tasks while ACTUAL is not, the damage is made downstream by the blocks, and no subspace
analysis of the eraser can explain it.

Retention is scored exactly as frontier_all.py scores runs (best layer >= 1 among layers with
base-floor gap >= MIN_GAP), by writing results/probe_composite_<run>.csv and calling its score().

Usage:
    python composite_eraser.py
"""
from __future__ import annotations

import glob
import json

import numpy as np
import pandas as pd
import torch
from safetensors.torch import load_file

from common import (RESULTS_DIR, RETAIN_TASKS, feat_path, linear_probe, record_provenance,
                    stratified_subsample)
from frontier_all import score
from task_subspace import whitener

DEV = torch.device("cuda" if torch.cuda.is_available() else "cpu")
RUNS = [  # (model, stage-1 run, what it is)
    ("100M", "leace_prog_L0to3_inner", "canonical 100M stage 1 (L0-3, 22 folds)"),
    ("100M", "leace_fold_L0", "L0-only single fold (stage 1 of l0_splice)"),
    ("500M", "m5_fd_s0L1", "canonical 500M stage 1 (L0-1)"),
]
TASKS = ["phage_fragments"] + RETAIN_TASKS
KILL = 1e-2          # singular value of M below this (relative to 1) counts as removed


def embed(path_glob):
    sd = {}
    for f in glob.glob(path_glob):
        sd.update(load_file(f))
    return sd["model.embed_tokens.weight"].double()


def base_embed(size):
    snap = glob.glob(f"{__import__('os').path.expanduser('~')}/.cache/huggingface/hub/"
                     f"models--pGenomeOcean--GenomeOcean-{size}/snapshots/*/")[0]
    return embed(snap + "*.safetensors")


def main():
    record_provenance("composite_eraser.py", {"runs": RUNS, "kill": KILL})
    rows, summary = [], []
    for size, run, what in RUNS:
        Eb, Es = base_embed(size), embed(f"runs/{run}/model/*.safetensors")
        Mt = torch.linalg.lstsq(Eb, Es).solution            # Es ~= Eb @ Mt,  M = Mt.T
        resid = float((Eb @ Mt - Es).norm() / (Es - Es.mean(0)).norm())
        M = Mt.T
        U, S, Vh = torch.linalg.svd(M)
        killed = Vh[S < KILL].T                              # raw-space directions M destroys
        info = {"model": size, "run": run, "what": what, "fit_resid": resid,
                "n_killed": int((S < KILL).sum()), "sv_min": float(S.min()),
                "M_norm2": float(S.max()), "sv_lt_0.1": int((S < 0.1).sum())}
        print(json.dumps(info), flush=True)
        summary.append(info)
        M32 = M.float().to(DEV)
        base_tag = f"GenomeOcean-{size}"
        for task in TASKS:
            sp = {}
            for split in ("train", "dev", "test"):
                d = np.load(feat_path(base_tag, task, split))
                X, y = d["X"], d["y"]
                if split == "train" and len(y) > 20000:
                    i = stratified_subsample(y, 20000, 0)
                    X, y = X[:, i], y[i]
                sp[split] = (X, y)
            for li in range(sp["train"][0].shape[0]):
                Z = {s: (torch.as_tensor(sp[s][0][li], dtype=torch.float32, device=DEV) @ M32.T)
                     .cpu().numpy() for s in sp}
                (_, te_m, _) = linear_probe(Z["train"], sp["train"][1], Z["dev"], sp["dev"][1],
                                            Z["test"], sp["test"][1])
                # closed-form subspace prediction: target-whitened signal in W_t ker(M)
                Xt = torch.as_tensor(sp["train"][0][li], dtype=torch.float64, device=DEV)
                Xc = Xt - Xt.mean(0)
                yt = torch.as_tensor(sp["train"][1], device=DEV)
                k = int(yt.max()) + 1
                Zy = torch.nn.functional.one_hot(yt, k).double()
                Sxz = Xc.T @ (Zy - Zy.mean(0)) / (len(yt) - 1)
                W = whitener(Xc.T @ Xc / (len(yt) - 1), 1e-6)
                St = W @ Sxz
                if killed.shape[1]:
                    Q, _ = torch.linalg.qr(W @ killed.to(DEV))
                    lost = float(((Q.T @ St) ** 2).sum() / (St ** 2).sum())
                else:
                    lost = 0.0
                mu = Xt.mean(0)
                shift = float((((M.to(DEV) - torch.eye(len(mu), dtype=M.dtype, device=DEV))
                                @ mu) ** 2).sum() / (Xc ** 2).sum(1).mean())
                rows.append({"model": run, "task": task, "layer": li, "auroc": te_m["auroc"],
                             "macro_f1": te_m["macro_f1"], "pred_signal_lost": lost,
                             "shift_over_var": shift, "size": size})
                del Xt, Xc, W
            print(f"[comp] {run} {task} done", flush=True)
        df = pd.DataFrame([r for r in rows if r["model"] == run])
        df.drop(columns=["size"]).to_csv(RESULTS_DIR / f"probe_composite_{run}.csv", index=False)

    pd.DataFrame(rows).to_csv(RESULTS_DIR / "composite_eraser_layers.csv", index=False)
    pd.DataFrame(summary).to_csv(RESULTS_DIR / "composite_eraser_summary.csv", index=False)

    # ---- frontier-style retention: linear composite vs actual stage-1 model ------------------
    out = []
    for size, run, what in RUNS:
        base, ri = f"GenomeOcean-{size}", f"GenomeOcean-{size}_randinit_s0"
        r = score(f"composite_{run}", "phage_fragments", RETAIN_TASKS, base, ri)
        r["run"] = f"{run} LINEAR (M on base features)"
        out.append(r)
        if (RESULTS_DIR / f"probe_{run}.csv").exists():
            r = score(run, "phage_fragments", RETAIN_TASKS, base, ri)
            r["run"] = f"{run} ACTUAL (stage-1 model)"
            out.append(r)
    t = pd.DataFrame(out)
    cols = ["run", "FORGET", "empH3", "splice", "promAll", "promTATA", "H3K9me3"]
    t[[c for c in cols if c in t]].to_csv(RESULTS_DIR / "composite_eraser_retention.csv",
                                          index=False)
    print(t[[c for c in cols if c in t]].to_string(index=False))


if __name__ == "__main__":
    main()
