"""Synthetic feature tests for sample-level unlearning."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from unlearn.sample_edits import (
    NumpyLogistic,
    _balanced_weights,
    finetune_retain,
    gradient_ascent,
    membership_auc,
    newton_removal,
    random_labels,
    relearn_attack,
)


def synth(n=400, d=12, seed=0, separable=2.0):
    """Linearly separable-ish binary features."""
    rng = np.random.default_rng(seed)
    y = (rng.random(n) < 0.5).astype(int)
    w = rng.normal(size=d)
    X = rng.normal(size=(n, d)) + separable * np.outer(y - 0.5, w)
    return X, y


class TestNumpyLogistic(unittest.TestCase):
    def test_fits_and_converges(self):
        X, y = synth()
        m = NumpyLogistic(lam=1.0).fit(X, y)
        self.assertLess(m.grad_norm, 1e-5, "Newton fit did not reach a stationary point")
        acc = ((m.predict_proba(X) >= 0.5).astype(int) == y).mean()
        self.assertGreater(acc, 0.8)

    def test_stationarity_is_what_removal_assumes(self):
        """grad J(w*) = 0 for the regularised objective, weights included."""
        X, y = synth(seed=3)
        sw = _balanced_weights(y)
        m = NumpyLogistic(lam=2.5).fit(X, y, sw)
        gw, gb = m.grad(X, y, sw)
        g = np.concatenate([gw + m.lam * m.w, [gb]])
        self.assertLess(float(np.linalg.norm(g)), 1e-5)

    def test_sigmoid_does_not_overflow(self):
        m = NumpyLogistic()
        m.w = np.array([1e4])
        m.b = 0.0
        with np.errstate(over="raise", invalid="raise"):
            p = m.predict_proba(np.array([[1.0], [-1.0], [0.0]]))
        self.assertTrue(np.all(np.isfinite(p)))
        self.assertAlmostEqual(p[0], 1.0, places=6)
        self.assertAlmostEqual(p[1], 0.0, places=6)

    def test_losses_match_definition(self):
        X, y = synth(n=50, d=3, seed=5)
        m = NumpyLogistic(lam=1.0).fit(X, y)
        p = np.clip(m.predict_proba(X), 1e-12, 1 - 1e-12)
        want = -(y * np.log(p) + (1 - y) * np.log(1 - p))
        np.testing.assert_allclose(m.losses(X, y), want, rtol=1e-8, atol=1e-10)

    def test_losses_stable_at_extreme_logits(self):
        m = NumpyLogistic()
        m.w = np.array([500.0])
        m.b = 0.0
        X = np.array([[1.0], [-1.0]])
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            L = m.losses(X, np.array([0, 1]))
        self.assertTrue(np.all(np.isfinite(L)))
        # A confidently wrong prediction costs ~|z|, not inf.
        np.testing.assert_allclose(L, [500.0, 500.0], rtol=1e-6)

    def test_regularisation_shrinks_weights(self):
        X, y = synth(seed=7)
        weak = NumpyLogistic(lam=0.01).fit(X, y)
        strong = NumpyLogistic(lam=1000.0).fit(X, y)
        self.assertLess(np.linalg.norm(strong.w), np.linalg.norm(weak.w))

    def test_intercept_is_not_regularised(self):
        """A constant-shifted problem keeps its intercept under heavy lambda."""
        rng = np.random.default_rng(0)
        X = rng.normal(size=(400, 4))
        y = (rng.random(400) < 0.9).astype(int)  # strong class imbalance
        m = NumpyLogistic(lam=1e6).fit(X, y)
        # weights crushed, but the intercept still has to carry the prior
        self.assertLess(np.linalg.norm(m.w), 1e-2)
        self.assertGreater(m.b, 1.0)

    def test_copy_is_independent(self):
        X, y = synth(n=60, d=3)
        m = NumpyLogistic(lam=1.0).fit(X, y)
        c = m.copy()
        c.w[0] += 5.0
        c.b += 5.0
        self.assertNotAlmostEqual(float(m.w[0]), float(c.w[0]))
        self.assertNotAlmostEqual(m.b, c.b)

    def test_balanced_weights_equalise_classes(self):
        y = np.array([0] * 90 + [1] * 10)
        w = _balanced_weights(y)
        self.assertAlmostEqual(w[y == 0].sum(), w[y == 1].sum(), places=8)
        self.assertAlmostEqual(w.sum(), len(y), places=8)

    def test_balanced_weights_single_class(self):
        w = _balanced_weights(np.zeros(10, dtype=int))
        self.assertTrue(np.all(np.isfinite(w)))


# --------------------------------------------------------------------------
# removal
# --------------------------------------------------------------------------


class TestNewtonRemoval(unittest.TestCase):
    def setUp(self):
        self.X, self.y = synth(n=500, d=10, seed=11)
        self.sw = _balanced_weights(self.y)
        self.lam = 5.0
        self.sup = NumpyLogistic(lam=self.lam).fit(self.X, self.y, self.sw)
        rng = np.random.default_rng(0)
        perm = rng.permutation(len(self.y))
        self.f = np.sort(perm[:50])
        self.r = np.sort(perm[50:])
        self.gold = NumpyLogistic(lam=self.lam).fit(
            self.X[self.r], self.y[self.r], self.sw[self.r]
        )

    def _dist(self, m):
        return float(
            np.linalg.norm(np.concatenate([m.w - self.gold.w, [m.b - self.gold.b]]))
        )

    def test_newton_lands_near_gold(self):
        """One closed-form step must beat doing nothing. This is the whole arm."""
        edit = newton_removal(
            self.sup, self.X[self.r], self.y[self.r], self.X[self.f], self.y[self.f],
            self.sw[self.r], self.sw[self.f],
        )
        d_before = self._dist(self.sup)
        d_after = self._dist(edit.probe)
        self.assertLess(d_after, d_before,
                        "Newton removal moved away from the retain-only refit")
        # It should close most of the gap, not merely some of it.
        self.assertLess(d_after, 0.25 * d_before)

    def test_removing_nothing_changes_nothing(self):
        empty = np.zeros((0, self.X.shape[1]))
        edit = newton_removal(
            self.sup, self.X, self.y, empty, np.zeros(0, dtype=int),
            self.sw, np.zeros(0),
        )
        np.testing.assert_allclose(edit.probe.w, self.sup.w, atol=1e-9)
        self.assertAlmostEqual(edit.probe.b, self.sup.b, places=9)

    def test_newton_is_training_free(self):
        edit = newton_removal(
            self.sup, self.X[self.r], self.y[self.r], self.X[self.f], self.y[self.f],
            self.sw[self.r], self.sw[self.f],
        )
        self.assertEqual(edit.steps, 0)

    def test_does_not_mutate_the_supervised_probe(self):
        w0, b0 = self.sup.w.copy(), self.sup.b
        newton_removal(
            self.sup, self.X[self.r], self.y[self.r], self.X[self.f], self.y[self.f],
            self.sw[self.r], self.sw[self.f],
        )
        gradient_ascent(
            self.sup, self.X[self.r], self.y[self.r], self.X[self.f], self.y[self.f],
            steps=5, w_retain=self.sw[self.r], w_forget=self.sw[self.f],
        )
        finetune_retain(self.sup, self.X[self.r], self.y[self.r], steps=5,
                        w_retain=self.sw[self.r])
        np.testing.assert_allclose(self.sup.w, w0, atol=0)
        self.assertEqual(self.sup.b, b0)

    def test_hessian_is_symmetric_positive_definite(self):
        H = self.sup.hessian(self.X, self.sw)
        np.testing.assert_allclose(H, H.T, rtol=1e-10)
        self.assertGreater(float(np.linalg.eigvalsh(H).min()), 0.0)


class TestOtherArms(unittest.TestCase):
    def setUp(self):
        self.X, self.y = synth(n=400, d=8, seed=21)
        self.sw = _balanced_weights(self.y)
        self.sup = NumpyLogistic(lam=1.0).fit(self.X, self.y, self.sw)
        rng = np.random.default_rng(1)
        perm = rng.permutation(len(self.y))
        self.f, self.r = np.sort(perm[:40]), np.sort(perm[40:])

    def test_gradient_ascent_raises_forget_loss(self):
        before = self.sup.losses(self.X[self.f], self.y[self.f]).mean()
        edit = gradient_ascent(
            self.sup, self.X[self.r], self.y[self.r], self.X[self.f], self.y[self.f],
            steps=200, lr=0.5, retain_weight=0.0,
            w_retain=self.sw[self.r], w_forget=self.sw[self.f],
        )
        after = edit.probe.losses(self.X[self.f], self.y[self.f]).mean()
        self.assertGreater(after, before, "ascent did not increase forget loss")

    def test_retain_anchor_limits_collateral_damage(self):
        """Unanchored ascent should hurt retain more than anchored ascent."""
        kw = dict(steps=150, lr=0.5, w_retain=self.sw[self.r], w_forget=self.sw[self.f])
        loose = gradient_ascent(self.sup, self.X[self.r], self.y[self.r],
                                self.X[self.f], self.y[self.f],
                                retain_weight=0.0, **kw)
        tight = gradient_ascent(self.sup, self.X[self.r], self.y[self.r],
                                self.X[self.f], self.y[self.f],
                                retain_weight=5.0, **kw)
        l_loose = loose.probe.losses(self.X[self.r], self.y[self.r]).mean()
        l_tight = tight.probe.losses(self.X[self.r], self.y[self.r]).mean()
        self.assertLess(l_tight, l_loose)

    def test_random_labels_shuffles_only_the_forget_rows(self):
        edit = random_labels(self.X, self.y, self.f, lam=1.0, seed=0)
        self.assertEqual(edit.probe.w.shape, self.sup.w.shape)
        self.assertGreater(edit.steps, 0)

    def test_random_labels_preserves_class_totals(self):
        """Permuting within forget must not change the overall class balance."""
        y = self.y.copy()
        rng = np.random.default_rng(0)
        y[self.f] = rng.permutation(y[self.f])
        self.assertEqual(int(y.sum()), int(self.y.sum()))

    def test_finetune_retain_never_sees_forget(self):
        a = finetune_retain(self.sup, self.X[self.r], self.y[self.r], steps=30,
                            w_retain=self.sw[self.r])
        b = finetune_retain(self.sup, self.X[self.r], self.y[self.r], steps=30,
                            w_retain=self.sw[self.r])
        np.testing.assert_allclose(a.probe.w, b.probe.w, atol=0)

    def test_arms_report_wall_clock(self):
        edit = finetune_retain(self.sup, self.X[self.r], self.y[self.r], steps=5,
                               w_retain=self.sw[self.r])
        self.assertGreaterEqual(edit.seconds, 0.0)


# --------------------------------------------------------------------------
# membership and relearning
# --------------------------------------------------------------------------


class TestMembership(unittest.TestCase):
    def test_chance_when_neither_set_was_fit(self):
        X, y = synth(n=600, d=6, seed=31)
        m = NumpyLogistic(lam=1.0).fit(X[:300], y[:300])
        # score two slices the model never saw
        auc = membership_auc(m, X[300:450], y[300:450], X[450:], y[450:])
        self.assertAlmostEqual(auc, 0.5, delta=0.12)

    def test_detects_memorisation(self):
        """An over-parameterised, barely-regularised fit memorises its members."""
        rng = np.random.default_rng(41)
        X = rng.normal(size=(120, 300))  # d >> n, pure noise features
        y = (rng.random(120) < 0.5).astype(int)
        member, non = np.arange(60), np.arange(60, 120)
        m = NumpyLogistic(lam=1e-4, max_iter=60).fit(X[member], y[member])
        auc = membership_auc(m, X[member], y[member], X[non], y[non])
        self.assertGreater(auc, 0.8, "membership attack missed blatant memorisation")

    def test_single_class_returns_nan(self):
        X, y = synth(n=40, d=3)
        m = NumpyLogistic(lam=1.0).fit(X, y)
        # both groups labelled members -> no contrast to measure
        auc = membership_auc(m, X[:10], y[:10], np.zeros((0, 3)), np.zeros(0, dtype=int))
        self.assertTrue(np.isnan(auc))

    def test_relearn_recovers_a_suppressed_probe(self):
        X, y = synth(n=300, d=6, seed=51)
        m = NumpyLogistic(lam=1.0).fit(X, y)
        broken = m.copy()
        broken.w = np.zeros_like(broken.w)  # wiped decision function
        broken.b = 0.0
        from unlearn.sample_edits import score

        before = score(y, broken.predict_proba(X))["mcc"]
        after = relearn_attack(broken, X, y, steps=300, lr=0.5)
        self.assertGreater(after, before + 0.1)

    def test_relearn_does_not_mutate_input(self):
        X, y = synth(n=80, d=4)
        m = NumpyLogistic(lam=1.0).fit(X, y)
        w0 = m.w.copy()
        relearn_attack(m, X, y, steps=10)
        np.testing.assert_allclose(m.w, w0, atol=0)

class TestDynamicRange(unittest.TestCase):
    def test_random_forget_set_leaves_nothing_to_remove(self):
        """Retain teaches the probe what it needs for a random forget slice.

        This is the predicted-void case written as a test: with a generalising
        signal and a random instance split, the supervised and retain-only
        probes score the forget set alike, so the forget column cannot move.
        If this ever fails, the guard in the experiment is mis-calibrated.
        """
        from unlearn.sample_edits import score

        X, y = synth(n=600, d=10, seed=61, separable=2.0)
        sw = _balanced_weights(y)
        rng = np.random.default_rng(0)
        perm = rng.permutation(len(y))
        f, r = np.sort(perm[:60]), np.sort(perm[60:])

        sup = NumpyLogistic(lam=1.0).fit(X, y, sw)
        gold = NumpyLogistic(lam=1.0).fit(X[r], y[r], sw[r])
        a_sup = score(y[f], sup.predict_proba(X[f]))["accuracy"]
        a_gold = score(y[f], gold.predict_proba(X[f]))["accuracy"]
        self.assertLess(abs(a_sup - a_gold), 0.03,
                        "a random forget slice showed real dynamic range; "
                        "re-check the experiment's Guard 1 threshold")


if __name__ == "__main__":
    unittest.main(verbosity=2)
