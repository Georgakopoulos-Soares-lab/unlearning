"""Fresh-attacker check: train a new 256-unit MLP on a FROZEN feature set and score it on the test split.

Recipe (same as the earlier attacker control): standardize with train stats, sample a balanced bank
of 2048 per class, 5000 full-batch Adam steps (lr 1e-3), then report bank accuracy, test accuracy and
test AUROC. The attacker is trained after the representation is fixed, so this is the
attacker-lag-free number.

Usage:  python attacker_fresh.py --tags adv_100M_L234 dirs_cov_100M_L234 --layers 2,3,4
Writes: results/ATTACKER_FRESH.csv (one row per tag and layer).
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.metrics import roc_auc_score

HERE = Path(__file__).resolve().parent


def load(tag, split, l):
    d = np.load(HERE / "features" / tag / f"phage_fragments_{split}.npz")
    return d["X"][l].astype(np.float32), d["y"]


def fresh_attacker(Xtr, ytr, Xte, yte, bank=2048, steps=5000, seed=0):
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    rng = np.random.default_rng(seed)
    idx = np.concatenate([rng.choice(np.flatnonzero(ytr == c), bank, replace=False) for c in (0, 1)])
    mu, sd = Xtr.mean(0), Xtr.std(0) + 1e-6
    X = torch.tensor((Xtr[idx] - mu) / sd, device=dev)
    y = torch.tensor(ytr[idx], device=dev).long()
    torch.manual_seed(seed)
    net = nn.Sequential(nn.Linear(X.shape[1], 256), nn.GELU(), nn.Linear(256, 2)).to(dev)
    opt = torch.optim.Adam(net.parameters(), lr=1e-3)
    for _ in range(steps):
        opt.zero_grad()
        F.cross_entropy(net(X), y).backward()
        opt.step()
    with torch.no_grad():
        bank_acc = (net(X).argmax(-1) == y).float().mean().item()
        p = torch.softmax(net(torch.tensor((Xte - mu) / sd, device=dev)), -1)[:, 1].cpu().numpy()
    test_acc = float(((p > 0.5).astype(int) == yte).mean())
    return bank_acc, test_acc, float(roc_auc_score(yte, p))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", nargs="+", required=True)
    ap.add_argument("--layers", default="2,3,4")
    ap.add_argument("--out", default=str(HERE / "results" / "ATTACKER_FRESH.csv"))
    args = ap.parse_args()
    rows = []
    for tag in args.tags:
        for l in [int(s) for s in args.layers.split(",")]:
            Xtr, ytr = load(tag, "train", l)
            Xte, yte = load(tag, "test", l)
            bacc, tacc, auc = fresh_attacker(Xtr, ytr, Xte, yte)
            rows.append({"tag": tag, "layer": l, "bank_acc": round(bacc, 4),
                         "test_acc": round(tacc, 4), "test_auroc": round(auc, 4)})
            print(f"{tag:24s} L{l}: bank-acc={bacc:.3f} test-acc={tacc:.3f} test-AUROC={auc:.3f}", flush=True)
    new = pd.DataFrame(rows)
    out = Path(args.out)
    if out.exists():
        old = pd.read_csv(out)
        new = pd.concat([old[~old.set_index(["tag", "layer"]).index.isin(new.set_index(["tag", "layer"]).index)],
                         new], ignore_index=True)
    new.to_csv(out, index=False)
    print("wrote", out, flush=True)


if __name__ == "__main__":
    main()
