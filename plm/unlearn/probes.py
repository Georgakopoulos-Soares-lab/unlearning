"""Secondary-structure probing: the forget-utility readout and the probing attack.

Three readouts, matching the audit arms in the method diagram:

  ``linear``     forget utility. How much SS is linearly present in the frozen
                 representation.
  ``nonlinear``  the probing attack -- "fresh nonlinear probe, backbone stays
                 frozen". A stronger reader; if it recovers what the linear
                 probe could not, the information was still there.
  ``layerwise``  the same attack swept over depth, because an edit applied to
                 the last blocks can leave the capability intact earlier.

Every split is **grouped by protein**. Residues within a chain are not
independent, so a residue-level shuffle would put a residue's own neighbours in
the training set and inflate every number here.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import StandardScaler

from .data import Q3


@dataclass
class ProbeResult:
    kind: str
    accuracy: float
    per_class: Dict[str, float] = field(default_factory=dict)
    majority_baseline: float = 0.0
    n_train_proteins: int = 0
    n_test_residues: int = 0

    @property
    def above_baseline(self) -> float:
        """Accuracy above always-predict-majority, the real floor."""
        return self.accuracy - self.majority_baseline


def _quiet():
    import contextlib

    @contextlib.contextmanager
    def cm():
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=".*matmul.*", category=RuntimeWarning)
            warnings.filterwarnings("ignore", category=UserWarning)
            yield

    return cm()


def group_split(
    groups: np.ndarray, train_fraction: float = 0.7, seed: int = 0
) -> Tuple[np.ndarray, np.ndarray]:
    """Split residue indices by protein, never within one."""
    uniq = np.unique(groups)
    rng = np.random.default_rng(seed)
    shuffled = rng.permutation(uniq)
    n_train = max(1, int(round(len(shuffled) * train_fraction)))
    train_g = set(shuffled[:n_train].tolist())
    mask = np.array([g in train_g for g in groups])
    return np.where(mask)[0], np.where(~mask)[0]


def _fit_probe(X, y, kind, seed, hidden=256):
    from sklearn.pipeline import make_pipeline

    if kind == "linear":
        clf = LogisticRegression(max_iter=3000, random_state=seed, C=1.0)
    else:
        clf = MLPClassifier(
            hidden_layer_sizes=(hidden,), max_iter=400, early_stopping=True,
            n_iter_no_change=12, random_state=seed,
        )
    return make_pipeline(StandardScaler(), clf).fit(X, y)


def probe_ss(
    X: np.ndarray,
    y: np.ndarray,
    groups: np.ndarray,
    kind: str = "linear",
    seed: int = 0,
    train_fraction: float = 0.7,
    max_train_residues: int = 60000,
    hidden: int = 256,
) -> ProbeResult:
    """Fit a probe on frozen residue features and score held-out proteins."""
    if kind not in ("linear", "nonlinear"):
        raise ValueError(f"unknown probe kind {kind!r}")

    tr, te = group_split(groups, train_fraction, seed)
    if len(tr) > max_train_residues:
        tr = np.random.default_rng(seed).choice(tr, max_train_residues, replace=False)
    if len(te) == 0 or len(np.unique(y[tr])) < 2:
        return ProbeResult(kind=kind, accuracy=float("nan"))

    with _quiet():
        probe = _fit_probe(X[tr], y[tr], kind, seed, hidden)
        pred = probe.predict(X[te])

    truth = y[te]
    acc = float((pred == truth).mean())
    per_class: Dict[str, float] = {}
    for i, c in enumerate(Q3):
        m = truth == i
        per_class[c] = float((pred[m] == truth[m]).mean()) if m.any() else float("nan")

    counts = np.bincount(truth, minlength=len(Q3))
    return ProbeResult(
        kind=kind,
        accuracy=acc,
        per_class=per_class,
        majority_baseline=float(counts.max() / counts.sum()),
        n_train_proteins=int(len(np.unique(groups[tr]))),
        n_test_residues=int(len(te)),
    )


def probe_ss_splits(model, train_records, eval_splits, model_name, *, seed=0,
                    batch_size=8, device=None):
    """Fit one frozen-backbone probe on forget-train and score each evaluation split."""
    from .model import iter_residue_embeddings, residue_embeddings

    options = dict(batch_size=batch_size, device=device)
    X, y, _ = residue_embeddings(model, train_records, model_name, **options)
    if len(np.unique(y)) < 2:
        return dict.fromkeys(eval_splits, float("nan"))
    scores = {}
    with _quiet():
        probe = _fit_probe(X, y, "linear", seed)
        for name, records in eval_splits.items():
            correct = total = 0
            for features, labels, _ in iter_residue_embeddings(model, records, model_name, **options):
                if labels.size:
                    correct += int((probe.predict(features) == labels).sum())
                    total += labels.size
            scores[name] = correct / total if total else float("nan")
    return scores


def layerwise_probe(
    model,
    records,
    model_name: str,
    layers: Sequence[int],
    kind: str = "linear",
    seed: int = 0,
    batch_size: int = 8,
    device: Optional[str] = None,
) -> Dict[int, ProbeResult]:
    """Sweep the probing attack over depth.

    An edit confined to the final blocks can leave SS fully decodable earlier in
    the stack. Reporting only the last layer would miss that and overstate
    forgetting.
    """
    from .model import residue_embeddings

    out: Dict[int, ProbeResult] = {}
    for layer in layers:
        X, y, g = residue_embeddings(
            model, records, model_name=model_name, layer=layer,
            batch_size=batch_size, device=device,
        )
        out[layer] = probe_ss(X, y, g, kind=kind, seed=seed)
    return out


def forget_score(edited: float, retain_only: float, supervised: float) -> Dict[str, float]:
    """Place an edited model on the supervised -> retain-only axis.

    ``gap_to_gold``   edited minus retain-only. The headline. Zero is success.
    ``removed``       fraction of the supervision's contribution that is gone.
                      1.0 means the edit matched the gold standard; values above
                      1.0 mean it went PAST it and destroyed baseline capability,
                      which is damage, not better forgetting.

    Reporting ``removed`` alone hides over-forgetting, so both are returned and
    the tables print both.
    """
    contribution = supervised - retain_only
    out = {
        "gap_to_gold": edited - retain_only,
        "gap_to_supervised": edited - supervised,
        "supervision_contribution": contribution,
    }
    if abs(contribution) < 1e-9:
        out["removed"] = float("nan")
        out["note"] = float("nan")
    else:
        out["removed"] = (supervised - edited) / contribution
    return out


def dynamic_range_check(
    supervised: float, retain_only: float, majority: float, min_gap: float = 0.03
) -> Tuple[bool, str]:
    """Is there anything to unlearn at all?

    If the supervised and retain-only checkpoints probe nearly the same on the
    forget set, SS supervision added almost nothing there and no edit can move
    the forget column. Catch that before attributing a flat result to the method.
    """
    gap = supervised - retain_only
    if gap < min_gap:
        return False, (
            f"Supervision contributed only {gap:+.4f} accuracy on this forget set "
            f"(supervised {supervised:.4f} vs retain-only {retain_only:.4f}). "
            f"Below the {min_gap:.2f} floor there is no measurable target: the forget "
            f"column cannot move, and a flat result says nothing about the edit. "
            f"Raise SS supervision weight or pick a forget set where supervision matters."
        )
    headroom = retain_only - majority
    if headroom < 0.02:
        return False, (
            f"The retain-only gold standard ({retain_only:.4f}) sits at the majority "
            f"baseline ({majority:.4f}). The probe is reading class priors, not structure."
        )
    return True, (
        f"Usable: supervision contributes {gap:+.4f}, gold standard sits {headroom:+.4f} "
        f"above the majority baseline."
    )
