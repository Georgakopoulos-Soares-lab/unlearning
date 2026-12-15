"""Select sparse features by probe contrast or activation."""
import numpy as np
from .sae import SAEFit

SELECTORS = ("contrast", "activation")


# --------------------------------------------------------------------------
# feature selection
# --------------------------------------------------------------------------


def score_latents(
    sae: SAEFit,
    selector: str,
    w_sup: np.ndarray,
    w_gold: np.ndarray,
    Z_forget: np.ndarray,
    Z_retain: np.ndarray,
) -> np.ndarray:
    """Per-latent importance. Higher = more implicated in the forget set.

    ``contrast``   |(w_sup - w_gold) . d_j| * mean_forget(a_j). This is the
                   per-latent decomposition of the logit gap between the two
                   probes on the forget set: how much of "what the probe
                   learned from these examples" is routed through feature j.
    ``activation`` mean_forget(a_j) - mean_retain(a_j), clipped at zero. Only
                   needs the forget set's identity.
    """
    if selector not in SELECTORS:
        raise ValueError(f"unknown selector {selector!r}; expected one of {', '.join(SELECTORS)}")

    from .probe import _quiet_accelerate_blas

    A_f = sae.encode(Z_forget)
    if selector == "contrast":
        dw = np.asarray(w_sup, dtype=float) - np.asarray(w_gold, dtype=float)
        # d_j are unit norm, so this is a genuine per-feature logit weight.
        with _quiet_accelerate_blas():
            align = np.abs(dw @ sae.decoder)  # (m,)
        return align * A_f.mean(axis=0)

    A_r = sae.encode(Z_retain)
    return np.maximum(A_f.mean(axis=0) - A_r.mean(axis=0), 0.0)


def pick_latents(scores: np.ndarray, n: int) -> np.ndarray:
    """Top-n latents by score, ignoring anything that scored exactly zero."""
    live = np.flatnonzero(scores > 0)
    if live.size == 0:
        return np.zeros(0, dtype=int)
    order = live[np.argsort(-scores[live])]
    return np.sort(order[:n])
