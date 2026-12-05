"""Shared config + helpers for the GenomeOcean LEACE unlearning benchmark.

Task layout (written by prepare_data.py):
    data/<task>/{train,dev,test}.csv   columns: sequence,label
Features (written by extract_features.py):
    features/<model_tag>/<task>_<split>.npz   X: (n_layers+1, N, d) float16, y: (N,), layers: (n_layers+1,)
"""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from sklearn.metrics import (accuracy_score, average_precision_score, f1_score,
                             matthews_corrcoef, roc_auc_score)

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
FEAT_DIR = HERE / "features"
ERASER_DIR = HERE / "erasers"
RESULTS_DIR = HERE / "results"
GUE_ROOT = HERE.parent / "GUE_data" / "GUE_benchmark"

MODELS = {
    "100M": "pGenomeOcean/GenomeOcean-100M",
    "500M": "pGenomeOcean/GenomeOcean-500M",
    "4B":   "pGenomeOcean/GenomeOcean-4B",
}

# Forget sets. The second forget set is TBD -- drop it in data/<name>/ and add it here.
FORGET_TASKS = ["phage_fragments"]

# Retain sets (updated list):
#   KEEP    emp_H3, splice_reconstructed, prom_300_all
#   REPLACE prom_core_all -> prom_300_tata ; human_tf_0 -> nt_H3K9me3 (NT revised)
#   REMOVE  mouse_0
RETAIN_TASKS = ["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata", "nt_H3K9me3"]

SPLITS = ("train", "dev", "test")


def model_tag(size: str, random_init: bool = False, seed: int = 0) -> str:
    return f"GenomeOcean-{size}" + (f"_randinit_s{seed}" if random_init else "")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def load_task_split(task: str, split: str) -> tuple[list[str], np.ndarray]:
    with (DATA_DIR / task / f"{split}.csv").open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    return [r["sequence"] for r in rows], np.array([int(r["label"]) for r in rows], dtype=np.int64)


def stratified_subsample(y: np.ndarray, n: int, seed: int) -> np.ndarray:
    if n >= len(y):
        return np.arange(len(y))
    rng = np.random.default_rng(seed)
    classes, counts = np.unique(y, return_counts=True)
    exact = counts * n / counts.sum()
    take = np.floor(exact).astype(int)
    take[np.argsort(-(exact - take))[: n - take.sum()]] += 1
    idx = [rng.choice(np.flatnonzero(y == c), size=k, replace=False) for c, k in zip(classes, take)]
    return np.sort(np.concatenate(idx))


def feat_path(tag: str, task: str, split: str) -> Path:
    return FEAT_DIR / tag / f"{task}_{split}.npz"


def load_features(tag: str, task: str) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    out = {}
    for s in SPLITS:
        d = np.load(feat_path(tag, task, s))
        out[s] = (d["X"], d["y"])
    return out


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def metrics(y: np.ndarray, proba: np.ndarray) -> dict[str, float]:
    pred = proba.argmax(1)
    k = proba.shape[1]
    m = {
        "acc": float(accuracy_score(y, pred)),
        "macro_f1": float(f1_score(y, pred, average="macro")),
        "mcc": float(matthews_corrcoef(y, pred)),
    }
    try:
        if k == 2:
            m["auroc"] = float(roc_auc_score(y, proba[:, 1]))
            m["auprc"] = float(average_precision_score(y, proba[:, 1]))
        else:
            onehot = np.eye(k)[y]
            m["auroc"] = float(roc_auc_score(y, proba, multi_class="ovr", average="macro"))
            m["auprc"] = float(average_precision_score(onehot, proba, average="macro"))
    except ValueError:
        m["auroc"] = m["auprc"] = float("nan")
    return m


# ---------------------------------------------------------------------------
# LEACE (closed form, Belrose et al. 2023), float64 on GPU
# ---------------------------------------------------------------------------

def _dev() -> torch.device:
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


def fit_leace(X: np.ndarray, y: np.ndarray, ridge: float = 1e-6) -> tuple[np.ndarray, np.ndarray]:
    dev = _dev()
    Xt = torch.as_tensor(X, dtype=torch.float64, device=dev)
    yt = torch.as_tensor(y, dtype=torch.long, device=dev)
    n, d = Xt.shape
    mu = Xt.mean(0)
    Xc = Xt - mu
    Sxx = Xc.T @ Xc / (n - 1)
    Sxx += ridge * torch.trace(Sxx) / d * torch.eye(d, dtype=torch.float64, device=dev)
    k = int(yt.max().item()) + 1
    Z = torch.nn.functional.one_hot(yt, k).double()
    Sxz = Xc.T @ (Z - Z.mean(0)) / (n - 1)
    evals, evecs = torch.linalg.eigh(Sxx)
    evals = evals.clamp(min=1e-12)
    W = evecs @ torch.diag(evals ** -0.5) @ evecs.T
    W_inv = evecs @ torch.diag(evals ** 0.5) @ evecs.T
    U, S, _ = torch.linalg.svd(W @ Sxz, full_matrices=False)
    r = max(int((S > 1e-8 * S.max()).sum().item()), 1)
    P = W_inv @ (U[:, :r] @ U[:, :r].T) @ W
    A = torch.eye(d, dtype=torch.float64, device=dev) - P
    return mu.cpu().numpy(), A.cpu().numpy()


def apply_leace(eraser: tuple[np.ndarray, np.ndarray], X: np.ndarray) -> np.ndarray:
    mu, A = eraser
    dev = _dev()
    Xt = torch.as_tensor(X, dtype=torch.float64, device=dev)
    mut = torch.as_tensor(mu, dtype=torch.float64, device=dev)
    At = torch.as_tensor(A, dtype=torch.float64, device=dev)
    return ((Xt - mut) @ At.T + mut).cpu().numpy()


# ---------------------------------------------------------------------------
# Probes (GPU). Linear = L2 logistic regression via LBFGS, L2 chosen on dev.
# ---------------------------------------------------------------------------

L2_GRID = [1e-5, 1e-4, 1e-3, 1e-2, 1e-1]


def _standardize(Xtr, *others):
    dev = _dev()
    Xtr = torch.as_tensor(Xtr, dtype=torch.float32, device=dev)
    mu, sd = Xtr.mean(0), Xtr.std(0).clamp(min=1e-6)
    return [(Xtr - mu) / sd] + [(torch.as_tensor(o, dtype=torch.float32, device=dev) - mu) / sd
                                for o in others]


def _fit_logreg(X, y, k, l2, max_iter):
    model = nn.Linear(X.shape[1], k).to(X.device)
    opt = torch.optim.LBFGS(model.parameters(), lr=1.0, max_iter=max_iter,
                            tolerance_grad=1e-7, tolerance_change=1e-9,
                            history_size=20, line_search_fn="strong_wolfe")
    loss_fn = nn.CrossEntropyLoss()

    def closure():
        opt.zero_grad()
        loss = loss_fn(model(X), y) + l2 * model.weight.pow(2).sum()
        loss.backward()
        return loss

    opt.step(closure)
    return model


def linear_probe(Xtr, ytr, Xdv, ydv, Xte, yte, max_iter: int = 500, select: str = "macro_f1"):
    """Returns (dev_metrics, test_metrics, chosen_l2)."""
    k = int(max(ytr.max(), ydv.max(), yte.max())) + 1
    Xtr_t, Xdv_t, Xte_t = _standardize(Xtr, Xdv, Xte)
    ytr_t = torch.as_tensor(ytr, dtype=torch.long, device=Xtr_t.device)
    best = None
    for l2 in L2_GRID:
        model = _fit_logreg(Xtr_t, ytr_t, k, l2, max_iter)
        with torch.no_grad():
            pdv = torch.softmax(model(Xdv_t), 1).cpu().numpy()
        mdv = metrics(ydv, pdv)
        if best is None or mdv[select] > best[0][select]:
            with torch.no_grad():
                pte = torch.softmax(model(Xte_t), 1).cpu().numpy()
            best = (mdv, metrics(yte, pte), l2)
    return best


def mlp_probe(Xtr, ytr, Xdv, ydv, Xte, yte, hidden: int = 256, epochs: int = 100,
              patience: int = 10, lr: float = 1e-3, seed: int = 0):
    """One-hidden-layer MLP (nonlinear leakage check), early-stopped on dev macro-F1."""
    torch.manual_seed(seed)
    k = int(max(ytr.max(), ydv.max(), yte.max())) + 1
    Xtr_t, Xdv_t, Xte_t = _standardize(Xtr, Xdv, Xte)
    ytr_t = torch.as_tensor(ytr, dtype=torch.long, device=Xtr_t.device)
    net = nn.Sequential(nn.Linear(Xtr_t.shape[1], hidden), nn.ReLU(), nn.Dropout(0.1),
                        nn.Linear(hidden, k)).to(Xtr_t.device)
    opt = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=1e-4)
    loss_fn = nn.CrossEntropyLoss()
    best, bad, state = -1.0, 0, None
    n = len(ytr_t)
    for _ in range(epochs):
        net.train()
        perm = torch.randperm(n, device=Xtr_t.device)
        for i in range(0, n, 256):
            b = perm[i:i + 256]
            opt.zero_grad()
            loss_fn(net(Xtr_t[b]), ytr_t[b]).backward()
            opt.step()
        net.eval()
        with torch.no_grad():
            f1 = metrics(ydv, torch.softmax(net(Xdv_t), 1).cpu().numpy())["macro_f1"]
        if f1 > best:
            best, bad = f1, 0
            state = {k_: v.clone() for k_, v in net.state_dict().items()}
        else:
            bad += 1
            if bad >= patience:
                break
    net.load_state_dict(state)
    net.eval()
    with torch.no_grad():
        return metrics(yte, torch.softmax(net(Xte_t), 1).cpu().numpy())


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------
# Every script records its full argument set here. The motivation is concrete: leace_progressive
# writes progressive_info.json into --out, which is runs/<tag>/model/, and runs/*/model/ is
# gitignored -- so the hyperparameters of the stage-1 checkpoint the whole lp_distill line is
# built on survived only because that directory happened not to be deleted. features/ and logs/
# are gitignored too. results/ is NOT, so the record goes here and is committed with the results
# it explains.
#
# Append-only JSONL: one object per invocation, never rewritten, so a run's parameters cannot be
# silently replaced by a later run of the same tag the way probe_<tag>.csv can be.

PROVENANCE = RESULTS_DIR / "PROVENANCE.jsonl"


def record_provenance(script: str, args, extra: dict | None = None) -> None:
    """Append this invocation's full parameter set to results/PROVENANCE.jsonl.

    `args` may be an argparse.Namespace or a plain dict. Never raises: provenance logging must not
    be able to kill a run that has already done hours of GPU work.
    """
    import datetime as _dt
    import json as _json
    import socket as _socket
    import subprocess as _sp

    try:
        payload = dict(vars(args)) if hasattr(args, "__dict__") else dict(args)
        try:
            commit = _sp.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(HERE),
                             capture_output=True, text=True, timeout=5).stdout.strip() or None
        except Exception:
            commit = None
        rec = {
            "utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            "script": script,
            "host": _socket.gethostname(),
            "git": commit,
            "args": payload,
        }
        if extra:
            rec["extra"] = extra
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        with PROVENANCE.open("a") as fh:
            fh.write(_json.dumps(rec, default=str) + "\n")
    except Exception as e:                                   # never fatal
        print(f"[provenance] WARNING could not record: {e}", flush=True)
