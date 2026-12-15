"""Top-k sparse autoencoder for frozen feature matrices.

Design choices and why
----------------------
``top-k``        Sparsity is imposed by keeping the k largest latents per
                 example rather than by an L1 penalty. L1 shrinks the
                 surviving activations as well as killing the rest, which
                 biases exactly the quantity the feature-selection step reads
                 (how much latent j contributes to a logit). Top-k leaves the
                 kept activations unshrunk.
``unit decoder`` Decoder columns are renormalised to unit norm after every
                 step. Without it the scale of a feature direction and the
                 scale of its activation are interchangeable, and a
                 selection score built from either becomes arbitrary.
``pre-bias``     A learned offset subtracted before encoding and added back
                 after, the standard formulation. The features are mean-pooled
                 ESM-2 embeddings with a large shared component, and without
                 the offset the first latents are spent representing it.

Fitting on a few hundred proteins with an overcomplete dictionary is
underdetermined, and the honest response is to report it rather than to pick a
width that hides it: :class:`SAEFit` carries reconstruction R^2, the dead-latent
fraction and the realised L0, and the experiment prints them next to the
result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np


@dataclass
class SAEFit:
    """A fitted dictionary plus the diagnostics needed to distrust it."""

    #: (d, m) -- column j is feature direction d_j, unit norm.
    decoder: np.ndarray
    #: (m, d) encoder weights and (m,) encoder bias.
    encoder: np.ndarray
    enc_bias: np.ndarray
    #: (d,) pre-bias subtracted before encoding.
    pre_bias: np.ndarray
    k: int
    #: fraction of variance explained on the data it was fitted to
    r2: float
    #: latents that never fire on the fitting set
    dead_fraction: float
    #: mean number of active latents per example (should equal k)
    mean_l0: float
    n_fit: int = 0
    steps: int = 0
    final_loss: float = float("nan")

    @property
    def n_latents(self) -> int:
        return self.decoder.shape[1]

    def encode(self, Z: np.ndarray) -> np.ndarray:
        """Sparse codes for rows of ``Z``. Shape (n, m), exactly k non-zero."""
        from .probe import _quiet_accelerate_blas

        pre = np.asarray(Z, dtype=float) - self.pre_bias
        # Accelerate's matmul raises spurious overflow/divide warnings from its
        # padding lanes on finite inputs; diagnosed in unlearn.probe.
        with _quiet_accelerate_blas():
            a = pre @ self.encoder.T + self.enc_bias
        np.maximum(a, 0.0, out=a)
        if self.k < a.shape[1]:
            # Zero everything outside the per-row top-k.
            cut = np.partition(a, -self.k, axis=1)[:, -self.k][:, None]
            a[a < cut] = 0.0
        return a

    def decode(self, A: np.ndarray) -> np.ndarray:
        from .probe import _quiet_accelerate_blas

        with _quiet_accelerate_blas():
            return A @ self.decoder.T + self.pre_bias

    def reconstruct(self, Z: np.ndarray) -> np.ndarray:
        return self.decode(self.encode(Z))

    def ablate(self, Z: np.ndarray, latents: np.ndarray) -> np.ndarray:
        """Subtract the selected latents' contribution from the real features.

        ``Z - sum_{j in latents} a_j(Z) d_j``. Note this edits the *actual*
        features, not their reconstruction: whatever the SAE failed to capture
        passes through untouched. Ablating the reconstruction instead would
        silently also delete the reconstruction error, which is a much larger
        edit than the one being asked for and would flatter the method.
        """
        from .probe import _quiet_accelerate_blas

        latents = np.asarray(latents, dtype=int)
        if latents.size == 0:
            return np.array(Z, dtype=float, copy=True)
        A = self.encode(Z)
        with _quiet_accelerate_blas():
            return np.asarray(Z, dtype=float) - A[:, latents] @ self.decoder[:, latents].T


def fit_sae(
    Z: np.ndarray,
    n_latents: Optional[int] = None,
    k: int = 16,
    steps: int = 2000,
    lr: float = 1e-3,
    seed: int = 0,
    device: Optional[str] = None,
    progress: bool = False,
) -> SAEFit:
    """Fit a top-k SAE on ``Z`` (n, d). Full batch; this data is small.

    ``n_latents`` defaults to 4d, the usual overcomplete starting point. With a
    few hundred proteins that is far more parameters than data, which is why
    the returned fit reports its dead-latent fraction.
    """
    import torch

    Z = np.asarray(Z, dtype=np.float32)
    n, d = Z.shape
    m = int(n_latents) if n_latents else 4 * d
    if k > m:
        raise ValueError(f"k={k} exceeds the dictionary width m={m}")
    if n < 2:
        raise ValueError("need at least two examples to fit an SAE")

    dev = torch.device(device) if device else torch.device("cpu")
    g = torch.Generator(device="cpu").manual_seed(seed)
    X = torch.from_numpy(Z).to(dev)

    # Decoder initialised from random data points, the usual trick: a
    # dictionary seeded with directions the data actually occupies starts with
    # far fewer dead latents than a Gaussian init.
    idx = torch.randint(0, n, (m,), generator=g)
    D = X[idx].clone().T.contiguous()  # (d, m)
    D += 0.01 * torch.randn(D.shape, generator=g).to(dev)
    D /= D.norm(dim=0, keepdim=True).clamp(min=1e-8)

    W_enc = D.T.clone()  # (m, d), tied init
    b_enc = torch.zeros(m, device=dev)
    pre = X.mean(dim=0).clone()

    D.requires_grad_(True)
    W_enc.requires_grad_(True)
    b_enc.requires_grad_(True)
    pre.requires_grad_(True)
    opt = torch.optim.Adam([D, W_enc, b_enc, pre], lr=lr)

    loss_val = float("nan")
    for step in range(steps):
        opt.zero_grad(set_to_none=True)
        centred = X - pre
        a = torch.relu(centred @ W_enc.T + b_enc)
        if k < m:
            topv, topi = torch.topk(a, k, dim=1)
            a = torch.zeros_like(a).scatter_(1, topi, topv)
        recon = a @ D.T + pre
        loss = ((recon - X) ** 2).sum(dim=1).mean()
        loss.backward()
        opt.step()
        with torch.no_grad():
            D /= D.norm(dim=0, keepdim=True).clamp(min=1e-8)
        loss_val = float(loss.detach())
        if progress and step % max(1, steps // 5) == 0:
            print(f"    sae step {step:>5d}  loss {loss_val:.5f}")

    with torch.no_grad():
        fit = SAEFit(
            decoder=D.detach().cpu().numpy().astype(float),
            encoder=W_enc.detach().cpu().numpy().astype(float),
            enc_bias=b_enc.detach().cpu().numpy().astype(float),
            pre_bias=pre.detach().cpu().numpy().astype(float),
            k=k,
            r2=float("nan"),
            dead_fraction=float("nan"),
            mean_l0=float("nan"),
            n_fit=n,
            steps=steps,
            final_loss=loss_val,
        )

    A = fit.encode(Z.astype(float))
    recon = fit.decode(A)
    resid = ((Z - recon) ** 2).sum()
    total = ((Z - Z.mean(axis=0)) ** 2).sum()
    fit.r2 = float(1.0 - resid / total) if total > 0 else float("nan")
    fit.dead_fraction = float((A.max(axis=0) <= 0).mean())
    fit.mean_l0 = float((A > 0).sum(axis=1).mean())
    return fit
