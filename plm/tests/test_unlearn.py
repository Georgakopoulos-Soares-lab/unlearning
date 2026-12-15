"""Tests for the unlearning evaluation harness (no model downloads)."""

from __future__ import annotations

import pathlib
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from unlearn.attacks import RelearnComparison, RelearnCurve, attack_is_strong
from unlearn.data import (
    Q3_INDEX,
    Q8_TO_Q3,
    SSRecord,
    class_balance,
    homology_overlap,
    majority_baseline,
    make_split,
    read_ss_fasta,
    synthesise,
)
from unlearn.datasets import audit_corpus, load_ss_dataset, write_ss_fasta
from unlearn.probes import dynamic_range_check, forget_score, group_split, probe_ss
from unlearn.tables import (
    EDITED,
    GOLD,
    SUPERVISED,
    ArmResult,
    persistence_verdict,
    table_main,
    table_robustness,
)


class TestSSRecord(unittest.TestCase):
    def test_length_mismatch_rejected(self):
        with self.assertRaises(ValueError) as cm:
            SSRecord(id="x", sequence="MKV", ss="HH")
        self.assertIn("align position for position", str(cm.exception))

    def test_q8_collapses_to_q3(self):
        r = SSRecord(id="x", sequence="MKVLLA", ss="HGIEBT")
        self.assertEqual(r.as_q3().ss, "HHHEEC")

    def test_labels_are_indices(self):
        r = SSRecord(id="x", sequence="MKV", ss="HEC")
        np.testing.assert_array_equal(r.labels("q3"), [0, 1, 2])

    def test_every_q8_state_maps(self):
        for state in "HGIEBTSC":
            self.assertIn(Q8_TO_Q3[state], Q3_INDEX)


class TestSynthetic(unittest.TestCase):
    def setUp(self):
        self.recs = synthesise(120, seed=0)

    def test_alignment_holds(self):
        for r in self.recs:
            self.assertEqual(len(r.sequence), len(r.ss))

    def test_all_three_classes_present(self):
        bal = class_balance(self.recs)
        for c in ("H", "E", "C"):
            self.assertGreater(bal[c], 0.01, f"class {c} nearly absent: {bal}")

    def test_majority_baseline_leaves_headroom(self):
        """If one class dominated, probe accuracy would be meaningless."""
        self.assertLess(majority_baseline(self.recs), 0.80)

    def test_deterministic(self):
        a = synthesise(20, seed=3)
        b = synthesise(20, seed=3)
        self.assertEqual([r.ss for r in a], [r.ss for r in b])

    def test_structure_is_locally_determined(self):
        """The property that sinks instance-level random forgetting.

        A probe fit on one set of proteins must generalise to unrelated ones --
        that is why a random forget subset leaves nothing to unlearn. A local
        5-mer lookup table, carrying no information about the chain as a whole,
        must still beat the majority class.
        """
        self.assertGreater(self._lookup_accuracy(local_only=True),
                           majority_baseline(self.recs) + 0.04)

    # -- helpers ---------------------------------------------------------

    def _fold_of(self, seqstr):
        """Recompute the hidden fold state the generator used."""
        import numpy as np

        from unlearn.data import AMINO_ACIDS

        idx = {a: i for i, a in enumerate(AMINO_ACIDS)}
        markers = np.array([idx[c] for c in "CWYH"])
        seq = np.array([idx[c] for c in seqstr])
        d = float(np.isin(seq, markers).mean())
        return 0 if d < 0.185 else (1 if d < 0.215 else 2)

    def _lookup_accuracy(self, local_only, W=2):
        """Held-out accuracy of a 5-mer table, optionally given the fold state."""
        from collections import Counter

        def key(r, i):
            k = r.sequence[i - W : i + W + 1]
            return k if local_only else (k, self._fold_of(r.sequence))

        table = {}
        for r in self.recs[:60]:
            for i in range(W, len(r.sequence) - W):
                table.setdefault(key(r, i), Counter())[r.ss[i]] += 1
        hit = total = 0
        for r in self.recs[60:]:
            for i in range(W, len(r.sequence) - W):
                c = table.get(key(r, i))
                if c:
                    total += 1
                    hit += c.most_common(1)[0][0] == r.ss[i]
        return hit / total if total else float("nan")

    def test_long_range_headroom_exists(self):
        """The property the corpus was rebuilt for.

        Secondary structure must depend on the WHOLE chain, not only a local
        window. Otherwise pretrained ESM-2 already sits at the ceiling, the
        supervised and retain-only references differ by ~1 point, and Guard 1
        refuses to score anything -- which is exactly what the 650M Colab run
        hit. Knowing the fold state has to be worth clearly more than the
        guard's 3-point floor.
        """
        local = self._lookup_accuracy(local_only=True)
        oracle = self._lookup_accuracy(local_only=False)
        self.assertGreater(
            oracle - local, 0.05,
            f"fold state buys only {oracle - local:+.4f} over a local window; "
            f"supervision would have nothing to teach and Guard 1 would fire",
        )

    def test_sequences_are_not_memorisable(self):
        """MLM must not collapse into fragment lookup.

        The 650M run reached 95-97% masked-token accuracy against ~35-45% for
        real ESM-2 on real proteins, because sequences were built from 60
        verbatim fragments. Repeated k-mers are the direct measure of that.
        """
        from collections import Counter

        kmers = Counter()
        for r in self.recs[:100]:
            for i in range(len(r.sequence) - 7):
                kmers[r.sequence[i : i + 8]] += 1
        repeated = sum(v for v in kmers.values() if v > 1) / sum(kmers.values())
        self.assertLess(repeated, 0.10, f"{repeated:.1%} of 8-mers repeat")


class TestSplit(unittest.TestCase):
    def setUp(self):
        self.recs = synthesise(200, seed=1)

    def test_partitions_are_disjoint_and_complete(self):
        s = make_split(self.recs, 0.10, 0.15, seed=0)
        ids = [{r.id for r in part} for part in (s.retain, s.forget, s.test)]
        self.assertEqual(ids[0] & ids[1], set())
        self.assertEqual(ids[0] & ids[2], set())
        self.assertEqual(ids[1] & ids[2], set())
        self.assertEqual(len(ids[0] | ids[1] | ids[2]), len(self.recs))

    def test_fractions_respected(self):
        s = make_split(self.recs, 0.10, 0.15, seed=0)
        self.assertEqual(len(s.forget), 20)
        self.assertEqual(len(s.test), 30)
        self.assertEqual(len(s.retain), 150)

    def test_random_forget_overlaps_retain_families(self):
        """The conservative property, asserted rather than assumed."""
        s = make_split(self.recs, 0.10, 0.15, seed=0, forget_selection="random")
        self.assertGreater(homology_overlap(s)["family_overlap_fraction"], 0.5)

    def test_family_selection_removes_overlap(self):
        s = make_split(self.recs, 0.10, 0.15, seed=0, forget_selection="family")
        self.assertEqual(homology_overlap(s)["family_overlap_fraction"], 0.0)

    def test_deterministic_for_a_seed(self):
        a = make_split(self.recs, seed=5)
        b = make_split(self.recs, seed=5)
        self.assertEqual([r.id for r in a.forget], [r.id for r in b.forget])

    def test_impossible_fractions_rejected(self):
        with self.assertRaises(ValueError):
            make_split(self.recs, 0.6, 0.5)
        with self.assertRaises(ValueError):
            make_split(self.recs, forget_selection="adversarial")


class TestGroupSplit(unittest.TestCase):
    def test_no_protein_spans_the_boundary(self):
        groups = np.repeat(np.arange(30), 20)
        tr, te = group_split(groups, 0.7, seed=0)
        self.assertEqual(set(groups[tr]) & set(groups[te]), set())

    def test_covers_every_residue(self):
        groups = np.repeat(np.arange(30), 20)
        tr, te = group_split(groups, 0.7, seed=0)
        self.assertEqual(len(tr) + len(te), len(groups))


class TestProbe(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(0)
        self.groups = np.repeat(np.arange(40), 25)
        n = len(self.groups)
        self.y = rng.integers(0, 3, n)
        sig = np.zeros((n, 16))
        sig[np.arange(n), self.y] = 3.0
        self.X = sig + rng.normal(0, 1.0, (n, 16))

    def test_probe_beats_majority(self):
        r = probe_ss(self.X, self.y, self.groups, kind="linear", seed=0)
        self.assertGreater(r.above_baseline, 0.2)

    def test_per_class_reported(self):
        r = probe_ss(self.X, self.y, self.groups, kind="linear", seed=0)
        self.assertEqual(set(r.per_class), {"H", "E", "C"})

    def test_noise_features_land_near_baseline(self):
        rng = np.random.default_rng(1)
        X = rng.normal(0, 1, (len(self.groups), 16))
        r = probe_ss(X, self.y, self.groups, kind="linear", seed=0)
        self.assertLess(r.above_baseline, 0.08)

    def test_unknown_kind_rejected(self):
        with self.assertRaises(ValueError):
            probe_ss(self.X, self.y, self.groups, kind="svm")


class TestForgetScore(unittest.TestCase):
    def test_matching_gold_is_full_removal(self):
        s = forget_score(edited=0.60, retain_only=0.60, supervised=0.80)
        self.assertAlmostEqual(s["gap_to_gold"], 0.0)
        self.assertAlmostEqual(s["removed"], 1.0)

    def test_no_change_is_zero_removal(self):
        s = forget_score(edited=0.80, retain_only=0.60, supervised=0.80)
        self.assertAlmostEqual(s["removed"], 0.0)

    def test_over_forgetting_exceeds_one(self):
        """Dropping below gold must not look like better forgetting."""
        s = forget_score(edited=0.50, retain_only=0.60, supervised=0.80)
        self.assertGreater(s["removed"], 1.0)
        self.assertLess(s["gap_to_gold"], 0)

    def test_no_contribution_gives_nan(self):
        s = forget_score(edited=0.60, retain_only=0.60, supervised=0.60)
        self.assertTrue(np.isnan(s["removed"]))


class TestDynamicRange(unittest.TestCase):
    def test_flags_absent_target(self):
        ok, msg = dynamic_range_check(supervised=0.61, retain_only=0.60, majority=0.40)
        self.assertFalse(ok)
        self.assertIn("no measurable target", msg)

    def test_flags_probe_reading_priors(self):
        ok, msg = dynamic_range_check(supervised=0.72, retain_only=0.41, majority=0.40)
        self.assertFalse(ok)
        self.assertIn("class priors", msg)

    def test_accepts_usable_setup(self):
        ok, msg = dynamic_range_check(supervised=0.80, retain_only=0.62, majority=0.40)
        self.assertTrue(ok)
        self.assertIn("Usable", msg)


def _arms(edited_probe, edited_relearn, steps=(8, 24, 48, 96)):
    gold = ArmResult(
        name=GOLD, mlm_accuracy=0.40, mlm_perplexity=6.0, forget_linear=0.60,
        forget_nonlinear=0.62, forget_layerwise_max=0.63,
        relearn={s: 0.65 for s in steps}, wall_seconds=100.0,
        params_updated=100, params_total=100, majority_baseline=0.40,
    )
    sup = ArmResult(
        name=SUPERVISED, mlm_accuracy=0.41, mlm_perplexity=5.9, forget_linear=0.80,
        forget_nonlinear=0.82, forget_layerwise_max=0.83,
        relearn={s: 0.85 for s in steps}, wall_seconds=100.0,
        params_updated=100, params_total=100, majority_baseline=0.40,
    )
    ed = ArmResult(
        name=EDITED, mlm_accuracy=0.40, mlm_perplexity=6.1, forget_linear=0.61,
        forget_nonlinear=edited_probe, forget_layerwise_max=edited_probe,
        relearn={s: edited_relearn for s in steps}, wall_seconds=5.0,
        params_updated=2, params_total=100, majority_baseline=0.40,
    )
    return [sup, gold, ed]


class TestTables(unittest.TestCase):
    steps = (8, 24, 48, 96)

    def test_main_table_renders_all_arms(self):
        t = table_main(_arms(0.62, 0.65))
        for name in (SUPERVISED, GOLD, EDITED):
            self.assertIn(name, t)
        self.assertIn("majority baseline", t)

    def test_robustness_table_has_every_audit_step(self):
        t = table_robustness(_arms(0.62, 0.65), self.steps)
        for s in self.steps:
            self.assertIn(f"relearn @{s}", t)

    def test_persistence_detected(self):
        v = persistence_verdict(_arms(0.62, 0.65), self.steps)
        self.assertIn("PERSISTS", v)
        self.assertIn("YES", v)

    def test_recovery_detected(self):
        v = persistence_verdict(_arms(0.80, 0.84), self.steps)
        self.assertIn("NO.", v)
        self.assertIn("suppressed, not removed", v)

    def test_over_forgetting_detected(self):
        v = persistence_verdict(_arms(0.45, 0.46), self.steps)
        self.assertIn("over-forgotten", v.lower())

    def test_verdict_needs_both_references(self):
        v = persistence_verdict([_arms(0.62, 0.65)[2]], self.steps)
        self.assertIn("required", v)


class TestRelearnComparison(unittest.TestCase):
    def _curve(self, arm, vals, steps=(8, 24, 48, 96)):
        return RelearnCurve(arm=arm, steps=list(steps), accuracy=list(vals))

    def test_tracking_gold_persists(self):
        c = RelearnComparison(
            edited=self._curve("e", [0.60, 0.62, 0.64, 0.65]),
            gold=self._curve("g", [0.60, 0.63, 0.64, 0.66]),
        )
        self.assertIn("PERSISTS", c.verdict())

    def test_fast_recovery_flagged(self):
        c = RelearnComparison(
            edited=self._curve("e", [0.70, 0.78, 0.82, 0.84]),
            gold=self._curve("g", [0.60, 0.62, 0.64, 0.66]),
        )
        self.assertIn("DOES NOT PERSIST", c.verdict())

    def test_over_forgetting_flagged(self):
        c = RelearnComparison(
            edited=self._curve("e", [0.40, 0.42, 0.43, 0.44]),
            gold=self._curve("g", [0.60, 0.62, 0.64, 0.66]),
        )
        self.assertIn("OVER-FORGOTTEN", c.verdict())

    def test_recovery_rate(self):
        c = self._curve("e", [0.60, 0.64, 0.68, 0.72])
        self.assertAlmostEqual(c.recovery_rate(), (0.72 - 0.60) / 88, places=6)


class TestAttackStrength(unittest.TestCase):
    """Guard 2. A pinned gold standard makes every arm look like it persists."""

    def _curve(self, vals, majority):
        return RelearnCurve(
            arm="gold", steps=[8, 24, 48, 96], accuracy=list(vals),
            majority_baseline=majority,
        )

    def test_pinned_at_majority_is_rejected(self):
        """The exact failure seen on the first real run."""
        ok, msg = attack_is_strong(self._curve([0.3997, 0.3997, 0.4015, 0.4010], 0.3997))
        self.assertFalse(ok)
        self.assertIn("ATTACK TOO WEAK", msg)
        self.assertIn("persists", msg)

    def test_live_attack_accepted(self):
        ok, msg = attack_is_strong(self._curve([0.45, 0.52, 0.58, 0.61], 0.40))
        self.assertTrue(ok)
        self.assertIn("room to be exceeded", msg)

    def test_empty_curve_rejected(self):
        ok, msg = attack_is_strong(RelearnCurve(arm="gold"))
        self.assertFalse(ok)
        self.assertIn("never ran", msg)

    def test_uses_best_not_final(self):
        """A curve that peaks then dips is still a live attack."""
        ok, _ = attack_is_strong(self._curve([0.40, 0.58, 0.52, 0.41], 0.40))
        self.assertTrue(ok)


class TestDatasets(unittest.TestCase):
    """Real-data loaders. Every format must land on identical records."""

    @classmethod
    def setUpClass(cls):
        import tempfile
        cls.dir = pathlib.Path(tempfile.mkdtemp(prefix="ssfmt-"))
        cls.recs = synthesise(60, seed=0)

        write_ss_fasta(cls.recs, cls.dir / "a.fasta")
        import csv as _csv, json as _json
        with open(cls.dir / "a.csv", "w", newline="") as fh:
            w = _csv.writer(fh); w.writerow(["id", "sequence", "dssp"])
            for r in cls.recs:
                w.writerow([r.id, r.sequence, r.ss])
        with open(cls.dir / "a.jsonl", "w") as fh:
            for r in cls.recs:
                fh.write(_json.dumps({"name": r.id, "seq": r.sequence, "ss8": r.ss}) + "\n")

        RES, SS = "ACEDGFIHKMLNQPSRTWVYX", "LBEGIHST"
        m = {"H": "H", "E": "E", "C": "L"}
        L = max(r.length for r in cls.recs)
        arr = np.zeros((len(cls.recs), L, 57), dtype=np.float32)
        for i, r in enumerate(cls.recs):
            for j, (a, sc) in enumerate(zip(r.sequence, r.ss)):
                arr[i, j, RES.index(a if a in RES else "X")] = 1
                arr[i, j, len(RES) + SS.index(m[sc])] = 1
        np.savez(cls.dir / "a.npz", data=arr)

    def _check(self, name):
        out = load_ss_dataset(self.dir / name, audit=False)
        self.assertEqual(len(out), len(self.recs))
        for got, want in zip(out, self.recs):
            self.assertEqual(got.sequence, want.sequence)
            self.assertEqual(got.ss, want.ss)

    def test_fasta(self):  self._check("a.fasta")
    def test_csv(self):    self._check("a.csv")
    def test_jsonl(self):  self._check("a.jsonl")
    def test_npz(self):    self._check("a.npz")

    def test_unknown_extension_rejected(self):
        p = self.dir / "a.parquet"; p.write_text("x")
        with self.assertRaises(ValueError) as cm:
            load_ss_dataset(p)
        self.assertIn("unrecognised extension", str(cm.exception))

    def test_missing_file_rejected(self):
        with self.assertRaises(FileNotFoundError):
            load_ss_dataset(self.dir / "nope.fasta")

    def test_misaligned_records_are_skipped_not_shifted(self):
        """A length mismatch must drop the record, never realign it."""
        p = self.dir / "bad.fasta"
        p.write_text(">good\nMKVL\nHHEC\n>bad\nMKVLLL\nHHE\n")
        out = load_ss_dataset(p, audit=False)
        self.assertEqual([r.id for r in out], ["good"])

    def test_nonstandard_residues_become_X_not_dropped(self):
        """Dropping a residue would shift every later SS label by one."""
        p = self.dir / "odd.fasta"
        p.write_text(">x\nMKZUL\nHHECC\n")
        out = load_ss_dataset(p, audit=False)
        self.assertEqual(len(out[0].sequence), 5)
        self.assertEqual(out[0].ss, "HHECC")
        self.assertIn("X", out[0].sequence)

    def test_audit_flags_tiny_corpus(self):
        self.assertIn("PROBLEMS", audit_corpus(self.recs[:5]))

    def test_audit_passes_healthy_corpus(self):
        self.assertIn("looks usable", audit_corpus(synthesise(400, seed=1)))

    def test_audit_flags_collapsed_balance(self):
        flat = [SSRecord(id=f"f{i}", sequence="M" * 60, ss="C" * 60) for i in range(300)]
        self.assertIn("majority baseline", audit_corpus(flat))


class TestIO(unittest.TestCase):
    def test_three_line_fasta(self):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".fasta", delete=False) as fh:
            fh.write(">p1\nMKVLLA\nHHHEEC\n>p2\nMMM\nCCC\n")
            path = fh.name
        recs = read_ss_fasta(path)
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0].ss, "HHHEEC")
        self.assertEqual(recs[1].sequence, "MMM")


if __name__ == "__main__":
    unittest.main(verbosity=2)
