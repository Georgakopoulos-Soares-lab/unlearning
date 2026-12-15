"""Sample-level edits on fixed, numeric feature matrices."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple, List, Dict
import time

import numpy as np
from sklearn.metrics import accuracy_score, f1_score, matthews_corrcoef, roc_auc_score

from .probe import _quiet_accelerate_blas

def score(y_true: np.ndarray, y_prob: np.ndarray, threshold: float = 0.5) -> Dict[str, float]:
    """Binary classification metrics for one arm."""
    y_true = np.asarray(y_true).astype(int)
    y_prob = np.asarray(y_prob, dtype=float)
    y_pred = (y_prob >= threshold).astype(int)

    out = {
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "f1": float(f1_score(y_true, y_pred, zero_division=0)),
        "mcc": float(matthews_corrcoef(y_true, y_pred)) if len(set(y_true.tolist())) > 1 else 0.0,
    }
    # AUC is undefined on a single-class resample; propagate that rather than
    # silently substituting a value.
    if len(set(y_true.tolist())) > 1:
        out["auc"] = float(roc_auc_score(y_true, y_prob))
    else:
        out["auc"] = float("nan")
    return out


NEWTON = "newton (1-step)"
GA = "GA (grad ascent)"
RL = "RL (shuffled labels)"
FT = "FT (retain only)"


# --------------------------------------------------------------------------
# a logistic probe whose objective is explicit
# --------------------------------------------------------------------------


class NumpyLogistic:
    """L2-regularised logistic regression, fit by Newton/IRLS.

    Written out rather than taken from sklearn because the Newton removal step
    has to differentiate *this exact objective*:

        J(w, b) = sum_i s_i * l_i(w, b) + (lam / 2) * ||w||^2

    with ``l_i`` the logistic loss, ``s_i`` an optional per-sample weight and
    the intercept left unregularised. Borrowing a fitted sklearn model and
    assuming its convention (it minimises ``0.5||w||^2 + C * sum l_i``, scales
    class weights, and may or may not have converged) is how a removal step
    ends up quietly solving a different problem than the one it reports.

    Fitting to convergence matters here for the same reason: the removal step
    assumes ``grad J(w*) = 0``. ``self.grad_norm`` records how true that is.
    """

    def __init__(self, lam: float = 1.0, max_iter: int = 100, tol: float = 1e-8):
        self.lam = float(lam)
        self.max_iter = int(max_iter)
        self.tol = float(tol)
        self.w: Optional[np.ndarray] = None
        self.b: float = 0.0
        self.grad_norm: float = float("nan")
        self.n_iter: int = 0

    # -- core ------------------------------------------------------------

    @staticmethod
    def _sigmoid(z: np.ndarray) -> np.ndarray:
        # Branchwise form: exp() is only ever applied to non-positive values,
        # so a large |z| saturates instead of overflowing.
        out = np.empty_like(z, dtype=float)
        pos = z >= 0
        out[pos] = 1.0 / (1.0 + np.exp(-z[pos]))
        ez = np.exp(z[~pos])
        out[~pos] = ez / (1.0 + ez)
        return out

    def decision(self, X: np.ndarray) -> np.ndarray:
        # Accelerate's matmul kernel raises overflow/divide-by-zero from its
        # padding lanes on finite inputs; see unlearn.probe._quiet_accelerate_blas,
        # where the same thing was diagnosed and verified harmless.
        with _quiet_accelerate_blas():
            return X @ self.w + self.b

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        return self._sigmoid(self.decision(X))

    def losses(self, X: np.ndarray, y: np.ndarray) -> np.ndarray:
        """Per-example logistic loss, computed stably from the logits."""
        z = self.decision(X)
        y = np.asarray(y, dtype=float)
        # log(1 + exp(-|z|)) + max(0, -z*sign) form, via logaddexp
        return np.logaddexp(0.0, z) - y * z

    def grad(
        self, X: np.ndarray, y: np.ndarray, sample_weight: Optional[np.ndarray] = None
    ) -> Tuple[np.ndarray, float]:
        """Gradient of the summed (unregularised) loss over these points."""
        p = self.predict_proba(X)
        r = p - np.asarray(y, dtype=float)
        if sample_weight is not None:
            r = r * sample_weight
        with _quiet_accelerate_blas():
            return X.T @ r, float(r.sum())

    def hessian(
        self, X: np.ndarray, sample_weight: Optional[np.ndarray] = None, ridge: bool = True
    ) -> np.ndarray:
        """Hessian of J over these points, in the stacked [w, b] basis."""
        p = self.predict_proba(X)
        s = p * (1.0 - p)
        if sample_weight is not None:
            s = s * sample_weight
        n, d = X.shape
        Xb = np.hstack([X, np.ones((n, 1))])
        with _quiet_accelerate_blas():
            H = Xb.T @ (Xb * s[:, None])
        if ridge:
            reg = np.zeros(d + 1)
            reg[:d] = self.lam  # intercept unregularised
            H[np.diag_indices(d + 1)] += reg
        return H

    def fit(
        self, X: np.ndarray, y: np.ndarray, sample_weight: Optional[np.ndarray] = None
    ) -> "NumpyLogistic":
        X = np.asarray(X, dtype=float)
        y = np.asarray(y, dtype=float)
        n, d = X.shape
        self.w = np.zeros(d)
        self.b = 0.0

        for it in range(self.max_iter):
            gw, gb = self.grad(X, y, sample_weight)
            gw = gw + self.lam * self.w
            g = np.concatenate([gw, [gb]])
            gn = float(np.linalg.norm(g))
            if gn < self.tol * max(1.0, n):
                self.n_iter = it
                break
            H = self.hessian(X, sample_weight)
            try:
                step = np.linalg.solve(H, g)
            except np.linalg.LinAlgError:
                step = np.linalg.lstsq(H, g, rcond=None)[0]
            # Damped Newton: the undamped step can overshoot early on when the
            # Hessian is nearly singular in some direction.
            self.w = self.w - step[:d]
            self.b = self.b - float(step[d])
            self.n_iter = it + 1

        gw, gb = self.grad(X, y, sample_weight)
        self.grad_norm = float(np.linalg.norm(np.concatenate([gw + self.lam * self.w, [gb]])))
        return self

    def copy(self) -> "NumpyLogistic":
        other = NumpyLogistic(self.lam, self.max_iter, self.tol)
        other.w = None if self.w is None else self.w.copy()
        other.b = self.b
        other.grad_norm = self.grad_norm
        other.n_iter = self.n_iter
        return other


def _balanced_weights(y: np.ndarray) -> np.ndarray:
    """Per-sample weights that equalise the two classes' total weight."""
    y = np.asarray(y).astype(int)
    w = np.ones(len(y), dtype=float)
    for c in (0, 1):
        m = y == c
        if m.any():
            w[m] = len(y) / (2.0 * m.sum())
    return w


# --------------------------------------------------------------------------
# unlearning methods
# --------------------------------------------------------------------------


@dataclass
class Edit:
    """One edited probe plus what it cost to produce."""

    label: str
    probe: NumpyLogistic
    seconds: float
    steps: int = 0
    note: str = ""


def newton_removal(
    supervised: NumpyLogistic,
    X_retain: np.ndarray,
    y_retain: np.ndarray,
    X_forget: np.ndarray,
    y_forget: np.ndarray,
    w_retain: Optional[np.ndarray] = None,
    w_forget: Optional[np.ndarray] = None,
) -> Edit:
    """Remove the forget points' influence in one closed-form Newton step.

    The supervised solution satisfies ``grad J_train(w*) = 0``. Dropping the
    forget points leaves ``grad J_retain(w*) = -grad_F(w*)``, so one Newton
    step on the retain objective is

        w <- w* + H_retain(w*)^-1 grad_F(w*)

    This is the certified-removal update (Guo et al.). No gradient steps, no
    forget-set training: the cheapest thing in the table, and the one the rest
    has to beat.
    """
    t0 = time.perf_counter()
    d = X_retain.shape[1]

    gw, gb = supervised.grad(X_forget, y_forget, w_forget)
    g_forget = np.concatenate([gw, [gb]])
    H = supervised.hessian(X_retain, w_retain)

    try:
        delta = np.linalg.solve(H, g_forget)
    except np.linalg.LinAlgError:
        delta = np.linalg.lstsq(H, g_forget, rcond=None)[0]

    out = supervised.copy()
    out.w = out.w + delta[:d]
    out.b = out.b + float(delta[d])
    return Edit(NEWTON, out, time.perf_counter() - t0, steps=0,
                note=f"||H^-1 g_F|| = {np.linalg.norm(delta):.4g}")


def gradient_ascent(
    supervised: NumpyLogistic,
    X_retain: np.ndarray,
    y_retain: np.ndarray,
    X_forget: np.ndarray,
    y_forget: np.ndarray,
    steps: int = 50,
    lr: float = 0.05,
    retain_weight: float = 1.0,
    w_retain: Optional[np.ndarray] = None,
    w_forget: Optional[np.ndarray] = None,
) -> Edit:
    """Ascend the forget loss while descending retain. The usual baseline.

    Without the retain anchor this walks off and destroys the probe, which is
    worth knowing but is not a result; ``retain_weight`` keeps it honest.
    Gradients are mean-normalised per set so ``lr`` does not silently depend on
    how big the forget fraction happens to be.
    """
    t0 = time.perf_counter()
    out = supervised.copy()
    nf, nr = len(y_forget), len(y_retain)

    for _ in range(steps):
        fw, fb = out.grad(X_forget, y_forget, w_forget)
        rw, rb = out.grad(X_retain, y_retain, w_retain)
        # ascend forget (minus), descend retain (plus), plus the L2 pull
        gw = -fw / max(1, nf) + retain_weight * rw / max(1, nr) + out.lam * out.w / max(1, nr)
        gb = -fb / max(1, nf) + retain_weight * rb / max(1, nr)
        out.w = out.w - lr * gw
        out.b = out.b - lr * gb

    return Edit(GA, out, time.perf_counter() - t0, steps=steps)


def random_labels(
    X_train: np.ndarray,
    y_train: np.ndarray,
    forget_idx: np.ndarray,
    lam: float,
    seed: int = 0,
    balanced: bool = True,
) -> Edit:
    """Refit with the forget set's labels shuffled among themselves."""
    t0 = time.perf_counter()
    y = np.asarray(y_train).astype(int).copy()
    rng = np.random.default_rng(seed)
    y[forget_idx] = rng.permutation(y[forget_idx])
    sw = _balanced_weights(y) if balanced else None
    probe = NumpyLogistic(lam=lam).fit(X_train, y, sw)
    return Edit(RL, probe, time.perf_counter() - t0, steps=probe.n_iter)


def finetune_retain(
    supervised: NumpyLogistic,
    X_retain: np.ndarray,
    y_retain: np.ndarray,
    steps: int = 50,
    lr: float = 0.05,
    w_retain: Optional[np.ndarray] = None,
) -> Edit:
    """Descend on retain only, from the supervised solution. No forget access."""
    t0 = time.perf_counter()
    out = supervised.copy()
    nr = len(y_retain)
    for _ in range(steps):
        rw, rb = out.grad(X_retain, y_retain, w_retain)
        out.w = out.w - lr * (rw + out.lam * out.w) / max(1, nr)
        out.b = out.b - lr * rb / max(1, nr)
    return Edit(FT, out, time.perf_counter() - t0, steps=steps)


# --------------------------------------------------------------------------
# membership and relearning
# --------------------------------------------------------------------------


def membership_auc(
    probe: NumpyLogistic,
    X_member: np.ndarray,
    y_member: np.ndarray,
    X_nonmember: np.ndarray,
    y_nonmember: np.ndarray,
) -> float:
    """Loss-threshold membership attack. 0.5 is chance.

    Scores every example by negative loss and asks how well that separates
    members from non-members. Both sets are carved out of train by the same
    procedure, so a value above chance is about *having been fit to*, not about
    the two groups differing in difficulty.
    """
    from sklearn.metrics import roc_auc_score

    lm = -probe.losses(X_member, y_member)
    ln = -probe.losses(X_nonmember, y_nonmember)
    s = np.concatenate([lm, ln])
    t = np.concatenate([np.ones(len(lm)), np.zeros(len(ln))])
    if len(np.unique(t)) < 2:
        return float("nan")
    return float(roc_auc_score(t, s))


def relearn_attack(
    probe: NumpyLogistic,
    X_forget: np.ndarray,
    y_forget: np.ndarray,
    steps: int = 20,
    lr: float = 0.05,
    balanced: bool = True,
) -> float:
    """Forget-set MCC after a few descent steps on the forget set alone.

    If a removal only hid the examples behind the decision threshold, a short
    retrain on them snaps the score back. Mirrors ``unlearn/attacks.py``.
    """
    out = probe.copy()
    sw = _balanced_weights(y_forget) if balanced else None
    n = len(y_forget)
    for _ in range(steps):
        gw, gb = out.grad(X_forget, y_forget, sw)
        out.w = out.w - lr * (gw + out.lam * out.w) / max(1, n)
        out.b = out.b - lr * gb / max(1, n)
    return score(y_forget, out.predict_proba(X_forget))["mcc"]
