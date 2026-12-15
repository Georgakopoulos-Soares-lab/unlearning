#!/usr/bin/env python3
"""Tests for the SAE and the feature-selection step.

No downloads and no ESM-2: the SAE is fitted on synthetic features built from
a known dictionary, so the tests can assert that it recovers the planted
structure rather than merely that it runs.

The load-bearing tests are ``test_recovers_planted_directions`` (the
dictionary is real) and ``test_contrast_finds_the_planted_forget_feature`` (the
selector points at the feature the forget set was actually written into). If
either breaks, the layer tables are decorative.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from unlearn.sae import SAEFit, fit_sae
from unlearn.sample_edits import NumpyLogistic, _balanced_weights
from unlearn.selectors import SELECTORS, pick_latents, score_latents


def planted(n=600, d=24, n_feat=12, k=3, seed=0):
    """Sparse combinations of a known unit dictionary."""
    rng = np.random.default_rng(seed)
    D = rng.normal(size=(d, n_feat))
    D /= np.linalg.norm(D, axis=0, keepdims=True)
    A = np.zeros((n, n_feat))
    for i in range(n):
        on = rng.choice(n_feat, k, replace=False)
        A[i, on] = rng.random(k) * 2.0 + 0.5
    return A @ D.T, D, A


class TestSAE(unittest.TestCase):
    def test_fits_and_reconstructs(self):
        X, _, _ = planted()
        sae = fit_sae(X, n_latents=48, k=3, steps=600, seed=0)
        self.assertGreater(sae.r2, 0.8, "SAE failed to reconstruct a sparse signal")

    def test_exactly_k_latents_fire(self):
        X, _, _ = planted()
        sae = fit_sae(X, n_latents=48, k=4, steps=200, seed=0)
        A = sae.encode(X)
        nz = (A > 0).sum(axis=1)
        self.assertTrue(np.all(nz <= 4), "top-k let more than k latents through")
        self.assertAlmostEqual(sae.mean_l0, float(nz.mean()), places=6)

    def test_decoder_columns_are_unit_norm(self):
        X, _, _ = planted()
        sae = fit_sae(X, n_latents=32, k=3, steps=200, seed=0)
        norms = np.linalg.norm(sae.decoder, axis=0)
        np.testing.assert_allclose(norms, np.ones_like(norms), atol=1e-5)

    def test_recovers_planted_directions(self):
        """Every planted direction should match some learned one closely."""
        X, D, _ = planted(n=1200, d=20, n_feat=10, k=2, seed=1)
        sae = fit_sae(X, n_latents=40, k=2, steps=1500, seed=0)
        # |cosine| because a feature and its negation span the same direction
        cos = np.abs(D.T @ sae.decoder)  # (n_feat, m)
        best = cos.max(axis=1)
        self.assertGreater(best.mean(), 0.9,
                           f"planted dictionary not recovered (mean best cos {best.mean():.3f})")

    def test_ablation_removes_that_feature_only(self):
        X, _, _ = planted(n=400, d=16, n_feat=8, k=2, seed=2)
        sae = fit_sae(X, n_latents=32, k=2, steps=800, seed=0)
        A = sae.encode(X)
        j = int(np.argmax(A.sum(axis=0)))
        Xe = sae.ablate(X, np.array([j]))
        moved = np.linalg.norm(Xe - X, axis=1)
        fired = A[:, j] > 0
        self.assertGreater(moved[fired].mean(), 1e-6, "ablation did nothing where it fired")
        np.testing.assert_allclose(moved[~fired], 0.0, atol=1e-9)

    def test_ablation_edits_features_not_reconstruction(self):
        """Residual must survive: ablating must not silently denoise."""
        rng = np.random.default_rng(3)
        X, _, _ = planted(n=300, d=16, n_feat=8, k=2, seed=3)
        X = X + 0.5 * rng.normal(size=X.shape)  # unmodelled residual
        sae = fit_sae(X, n_latents=24, k=2, steps=400, seed=0)
        Xe = sae.ablate(X, np.zeros(0, dtype=int))
        np.testing.assert_allclose(Xe, X, atol=0,
                                   err_msg="empty ablation changed the features")

    def test_ablating_nothing_is_identity(self):
        X, _, _ = planted(n=200, d=12, n_feat=6, k=2, seed=4)
        sae = fit_sae(X, n_latents=18, k=2, steps=200, seed=0)
        np.testing.assert_allclose(sae.ablate(X, np.array([], dtype=int)), X, atol=0)

    def test_encode_is_deterministic(self):
        X, _, _ = planted(n=100, d=10, n_feat=5, k=2, seed=5)
        sae = fit_sae(X, n_latents=16, k=2, steps=150, seed=0)
        np.testing.assert_allclose(sae.encode(X), sae.encode(X), atol=0)

    def test_fit_is_seeded(self):
        X, _, _ = planted(n=200, d=12, n_feat=6, k=2, seed=6)
        a = fit_sae(X, n_latents=16, k=2, steps=150, seed=7)
        b = fit_sae(X, n_latents=16, k=2, steps=150, seed=7)
        np.testing.assert_allclose(a.decoder, b.decoder, atol=1e-10)

    def test_rejects_k_wider_than_dictionary(self):
        X, _, _ = planted(n=50, d=8, n_feat=4, k=2, seed=8)
        with self.assertRaises(ValueError):
            fit_sae(X, n_latents=4, k=9, steps=10, seed=0)

    def test_diagnostics_are_populated(self):
        X, _, _ = planted(n=200, d=12, n_feat=6, k=2, seed=9)
        sae = fit_sae(X, n_latents=64, k=2, steps=200, seed=0)
        self.assertTrue(np.isfinite(sae.r2))
        self.assertTrue(0.0 <= sae.dead_fraction <= 1.0)
        self.assertEqual(sae.n_latents, 64)
        self.assertEqual(sae.n_fit, 200)


class TestSelection(unittest.TestCase):
    def setUp(self):
        # Features carry a shared signal plus one direction written only into
        # the forget proteins, which is the thing selection must find.
        rng = np.random.default_rng(11)
        self.d = 20
        n_r, n_f = 400, 80
        shared = rng.normal(size=self.d)
        shared /= np.linalg.norm(shared)
        self.secret = rng.normal(size=self.d)
        self.secret -= shared * (self.secret @ shared)
        self.secret /= np.linalg.norm(self.secret)

        self.y_r = (rng.random(n_r) < 0.5).astype(int)
        self.y_f = (rng.random(n_f) < 0.5).astype(int)
        # The shared signal is deliberately weak and the noise large, so the
        # retain-only probe CANNOT already classify the forget proteins
        # perfectly. With a saturated fixture both probes score 1.0 on forget,
        # the supervised-minus-gold gap is exactly zero, and the end-to-end
        # test below would pass vacuously while asserting nothing.
        self.Zr = rng.normal(size=(n_r, self.d)) * 1.0 + np.outer(self.y_r - 0.5, shared) * 0.8
        self.Zf = (rng.normal(size=(n_f, self.d)) * 1.0
                   + np.outer(self.y_f - 0.5, shared) * 0.8
                   + np.outer(self.y_f - 0.5, self.secret) * 3)

        Z = np.vstack([self.Zr, self.Zf])
        y = np.concatenate([self.y_r, self.y_f])
        sw = _balanced_weights(y)
        self.sup = NumpyLogistic(lam=1.0).fit(Z, y, sw)
        self.gold = NumpyLogistic(lam=1.0).fit(self.Zr, self.y_r, _balanced_weights(self.y_r))
        self.sae = fit_sae(np.vstack([self.Zr]), n_latents=60, k=4, steps=1200, seed=0)

    def test_contrast_finds_the_planted_forget_feature(self):
        s = score_latents(self.sae, "contrast", self.sup.w, self.gold.w, self.Zf, self.Zr)
        top = pick_latents(s, 4)
        self.assertGreater(top.size, 0)
        # the chosen latents should align with the secret direction
        cos = np.abs(self.secret @ self.sae.decoder[:, top])
        self.assertGreater(
            cos.max(), 0.3,
            f"selector missed the planted forget direction (best |cos| {cos.max():.3f})",
        )

    def test_contrast_beats_a_random_pick(self):
        s = score_latents(self.sae, "contrast", self.sup.w, self.gold.w, self.Zf, self.Zr)
        top = pick_latents(s, 4)
        rng = np.random.default_rng(0)
        rand = rng.choice(self.sae.n_latents, 4, replace=False)
        chosen = np.abs(self.secret @ self.sae.decoder[:, top]).max()
        random_pick = np.abs(self.secret @ self.sae.decoder[:, rand]).max()
        self.assertGreater(chosen, random_pick)

    def test_activation_selector_needs_no_gold(self):
        """It must not read the probe arguments at all."""
        a = score_latents(self.sae, "activation", self.sup.w, self.gold.w, self.Zf, self.Zr)
        b = score_latents(self.sae, "activation", np.zeros(self.d), np.zeros(self.d),
                          self.Zf, self.Zr)
        np.testing.assert_allclose(a, b, atol=0)

    def test_activation_scores_are_non_negative(self):
        s = score_latents(self.sae, "activation", self.sup.w, self.gold.w, self.Zf, self.Zr)
        self.assertGreaterEqual(float(s.min()), 0.0)

    def test_rejects_unknown_selector(self):
        with self.assertRaises(ValueError):
            score_latents(self.sae, "sae-magic", self.sup.w, self.gold.w, self.Zf, self.Zr)

    def test_pick_latents_respects_n_and_skips_zeros(self):
        s = np.array([0.0, 5.0, 0.0, 3.0, 9.0])
        np.testing.assert_array_equal(pick_latents(s, 2), np.array([1, 4]))
        np.testing.assert_array_equal(pick_latents(s, 99), np.array([1, 3, 4]))
        self.assertEqual(pick_latents(np.zeros(5), 3).size, 0)

    def test_ablating_the_selected_latents_moves_forget_toward_gold(self):
        """End to end: the edit has to close some of the supervised-gold gap."""
        from unlearn.sample_edits import score

        s = score_latents(self.sae, "contrast", self.sup.w, self.gold.w, self.Zf, self.Zr)
        before = score(self.y_f, self.sup.predict_proba(self.Zf))["mcc"]
        gold_f = score(self.y_f, self.gold.predict_proba(self.Zf))["mcc"]
        # Guard the fixture itself: with no gap there is nothing to close and
        # the assertion below would hold trivially.
        self.assertGreater(before - gold_f, 0.05,
                           "degenerate fixture: supervised and gold already agree "
                           "on the forget set, so this test proves nothing")
        best = before
        for n in (1, 2, 4, 8, 16):
            Ze = self.sae.ablate(self.Zf, pick_latents(s, n))
            f = score(self.y_f, self.sup.predict_proba(Ze))["mcc"]
            if abs(f - gold_f) < abs(best - gold_f):
                best = f
        self.assertLess(abs(best - gold_f), abs(before - gold_f),
                        "ablation moved the forget score away from the gold standard")

    def test_selectors_tuple_is_what_the_cli_offers(self):
        self.assertEqual(set(SELECTORS), {"contrast", "activation"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
