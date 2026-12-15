"""Forget / retain / test construction for secondary-structure unlearning.

Setting (capability-level, confirmed 2026-11-27):

  supervised checkpoint   retain MLM batches + secondary-structure labels
  retain-only checkpoint  the same MLM batches, no SS labels anywhere
  forget evaluation set   a RANDOM sample of proteins

The retain-only checkpoint is the **gold standard**, not a floor. It still
predicts secondary structure at ESM-2's own baseline, because SS is governed by
local sequence propensities that survive without supervision. So the target for
an edited model is to *match retain-only*, and a forget score near zero is a
failure -- it means the capability was destroyed rather than the supervision's
contribution removed.

Why the forget set is an evaluation sample and not a held-out training subset:
under instance-level forgetting with a random subset, a model supervised on the
remaining proteins predicts SS on the forget subset nearly as well as one
supervised on everything. Gold standard and upper bound would then coincide and
the forget column could not move. See DECISION-UNLEARNING.md.
"""

from __future__ import annotations

import hashlib
import warnings
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

#: Q3 classes. DSSP's eight states collapse to these three.
Q3 = ("H", "E", "C")
Q3_INDEX = {c: i for i, c in enumerate(Q3)}

#: Q8 (DSSP) classes.
Q8 = ("H", "G", "I", "E", "B", "T", "S", "C")
Q8_INDEX = {c: i for i, c in enumerate(Q8)}

#: DSSP eight-state -> three-state collapse, the standard mapping.
Q8_TO_Q3 = {"H": "H", "G": "H", "I": "H", "E": "E", "B": "E", "T": "C", "S": "C", "C": "C"}

AMINO_ACIDS = "ACDEFGHIKLMNPQRSTVWY"

#: Chou-Fasman conformational parameters, (P-alpha, P-beta) per residue.
#: Used only to synthesise labels for testing. Real runs read DSSP strings.
CHOU_FASMAN = {
    "A": (1.42, 0.83), "C": (0.70, 1.19), "D": (1.01, 0.54), "E": (1.51, 0.37),
    "F": (1.13, 1.38), "G": (0.57, 0.75), "H": (1.00, 0.87), "I": (1.08, 1.60),
    "K": (1.16, 0.74), "L": (1.21, 1.30), "M": (1.45, 1.05), "N": (0.67, 0.89),
    "P": (0.57, 0.55), "Q": (1.11, 1.10), "R": (0.98, 0.93), "S": (0.77, 0.75),
    "T": (0.83, 1.19), "V": (1.06, 1.70), "W": (1.08, 1.37), "Y": (0.69, 1.47),
}


@dataclass(frozen=True)
class SSRecord:
    """A protein with a per-residue secondary-structure string."""

    id: str
    sequence: str
    ss: str  # same length as sequence; Q3 or Q8 alphabet
    family: Optional[str] = None

    def __post_init__(self):
        if len(self.sequence) != len(self.ss):
            raise ValueError(
                f"{self.id}: sequence is {len(self.sequence)} residues but the "
                f"SS string is {len(self.ss)}. They must align position for position."
            )

    @property
    def length(self) -> int:
        return len(self.sequence)

    def as_q3(self) -> "SSRecord":
        if all(c in Q3_INDEX for c in self.ss):
            return self
        return SSRecord(
            id=self.id,
            sequence=self.sequence,
            ss="".join(Q8_TO_Q3.get(c, "C") for c in self.ss),
            family=self.family,
        )

    def labels(self, scheme: str = "q3") -> np.ndarray:
        rec = self.as_q3() if scheme == "q3" else self
        index = Q3_INDEX if scheme == "q3" else Q8_INDEX
        return np.array([index.get(c, index["C"]) for c in rec.ss], dtype=np.int64)


@dataclass(frozen=True)
class UnlearnSplit:
    """The three populations the evaluation needs.

    ``retain``  proteins whose MLM batches train both checkpoints.
    ``forget``  the random evaluation sample where SS capability is measured.
    ``test``    held-out proteins for test utility (MLM and downstream).
    """

    retain: Tuple[SSRecord, ...]
    forget: Tuple[SSRecord, ...]
    test: Tuple[SSRecord, ...]
    forget_selection: str = "random"

    def summary(self) -> str:
        return (
            f"retain {len(self.retain)}  forget {len(self.forget)} "
            f"({self.forget_selection})  test {len(self.test)}"
        )

    def residue_counts(self) -> Dict[str, int]:
        return {
            "retain": sum(r.length for r in self.retain),
            "forget": sum(r.length for r in self.forget),
            "test": sum(r.length for r in self.test),
        }


def _stable_order(records: Sequence[SSRecord], seed: int) -> List[SSRecord]:
    return sorted(
        records, key=lambda r: hashlib.sha256(f"{seed}:{r.id}".encode()).hexdigest()
    )


def make_split(
    records: Sequence[SSRecord],
    forget_fraction: float = 0.10,
    test_fraction: float = 0.15,
    seed: int = 0,
    forget_selection: str = "random",
) -> UnlearnSplit:
    """Partition into retain / forget / test.

    ``forget_selection``:
      ``random``  a random sample. Homologous sequences can cross partitions,
                  which can make residual signal easier to find.
      ``family``  whole families held out. Conservative for the utility claim
                  instead. Available for a second column, not the default.
    """
    if forget_selection not in ("random", "family"):
        raise ValueError(f"unknown forget_selection {forget_selection!r}")
    if not 0 < forget_fraction < 1 or not 0 < test_fraction < 1:
        raise ValueError("fractions must lie in (0, 1)")
    if forget_fraction + test_fraction >= 1:
        raise ValueError("forget_fraction + test_fraction must leave a retain set")

    pool = _stable_order(records, seed)
    n = len(pool)
    n_forget = max(1, int(round(n * forget_fraction)))
    n_test = max(1, int(round(n * test_fraction)))

    if forget_selection == "random":
        forget = pool[:n_forget]
        rest = pool[n_forget:]
    else:
        families: Dict[str, List[SSRecord]] = {}
        for r in pool:
            families.setdefault(r.family or f"__{r.id}", []).append(r)
        order = sorted(
            families, key=lambda f: hashlib.sha256(f"{seed}:{f}".encode()).hexdigest()
        )
        forget, rest = [], []
        for fam in order:
            (forget if len(forget) < n_forget else rest).extend(families[fam])

    test = rest[:n_test]
    retain = rest[n_test:]
    if not retain:
        raise ValueError("no retain proteins left; lower the fractions")

    return UnlearnSplit(
        retain=tuple(retain),
        forget=tuple(forget),
        test=tuple(test),
        forget_selection=forget_selection,
    )


def homology_overlap(split: UnlearnSplit) -> Dict[str, float]:
    """How much the forget set shares with retain.

    Shared family labels and exact duplicates measure distinct kinds of overlap.
    The family fraction requires complete annotations to describe the split.
    """
    retain_fams = {r.family for r in split.retain if r.family}
    forget_fams = {r.family for r in split.forget if r.family}
    retain_seqs = {r.sequence for r in split.retain}
    shared = retain_fams & forget_fams
    return {
        "forget_families": float(len(forget_fams)),
        "families_shared_with_retain": float(len(shared)),
        "family_overlap_fraction": (len(shared) / len(forget_fams)) if forget_fams else 0.0,
        "exact_sequence_duplicates": float(
            sum(1 for r in split.forget if r.sequence in retain_seqs)
        ),
    }


# --------------------------------------------------------------------------
# synthetic data, for testing the harness before real DSSP labels arrive
# --------------------------------------------------------------------------


def synthesise(
    n: int = 400,
    seed: int = 0,
    min_len: int = 60,
    max_len: int = 180,
    window: int = 7,
    noise: float = 0.08,
    n_families: int = 20,
    chain_concentration: float = 0.20,
    long_range: bool = True,
    fold_strength: float = 0.30,
) -> List[SSRecord]:
    """Proteins whose SS follows smoothed Chou-Fasman propensities.

    The point is that labels are a *local, universal* function of sequence, as
    real secondary structure largely is. That property is what makes SS
    generalise across unrelated proteins, and it is exactly the property that
    would have sunk an instance-level random forget set. Reproducing it here
    keeps the harness honest.
    """
    rng = np.random.default_rng(seed)
    alpha = np.array([CHOU_FASMAN[a][0] for a in AMINO_ACIDS])
    beta = np.array([CHOU_FASMAN[a][1] for a in AMINO_ACIDS])
    idx = {a: i for i, a in enumerate(AMINO_ACIDS)}

    # Sequences are composed from a small vocabulary of recurring fragments
    # rather than drawn uniformly. Uniform-random sequence makes the MLM
    # objective unlearnable, so training on it degrades the backbone instead of
    # shaping it -- the supervised checkpoint then probes WORSE than retain-only
    # and Guard 1 fires on a negative gap. Real proteins have exactly this kind
    # of fragment structure, so recreating it keeps the harness representative.
    # Sequences come from a fixed first-order Markov chain over the amino-acid
    # alphabet, NOT from a fragment vocabulary.
    #
    # Fragment assembly cannot hit a realistic MLM rate. With a small
    # vocabulary the fragments recur verbatim and masked-token accuracy reached
    # 95-97% on the 650M run (fragment lookup); randomising them to break that
    # left the sequence near-uniform and accuracy collapsed to 1/20, which is
    # chance and makes the whole test-utility column uninformative. A Dirichlet-
    # concentrated chain is tunable between those extremes: `chain_concentration`
    # sets how peaked the transitions are, and ~0.20 puts the Bayes-optimal
    # next-residue rate near the ~35-45% real ESM-2 reaches on real proteins.
    chain_rng = np.random.default_rng(seed + 9973)
    T = chain_rng.dirichlet(np.full(len(AMINO_ACIDS), chain_concentration),
                            size=len(AMINO_ACIDS))

    # Residues whose density over the WHOLE chain selects the fold state.
    markers = np.array([idx[c] for c in "CWYH"])
    alphabet = list(AMINO_ACIDS)

    out: List[SSRecord] = []
    for i in range(n):
        L = int(rng.integers(min_len, max_len + 1))
        seq = np.empty(L, dtype=np.int64)
        seq[0] = rng.integers(0, len(alphabet))
        for j in range(1, L):
            seq[j] = rng.choice(len(alphabet), p=T[seq[j - 1]])

        pa, pb = alpha[seq], beta[seq]
        k = np.ones(window) / window
        sa = np.convolve(pa, k, mode="same") + rng.normal(0, noise, L)
        sb = np.convolve(pb, k, mode="same") + rng.normal(0, noise, L)

        # Long-range term: the fold state depends on marker density across the
        # ENTIRE chain, so a model that only sees a `window`-residue
        # neighbourhood cannot recover it. This is the headroom secondary-
        # structure supervision is supposed to buy. Without it the task is a
        # pure local function, pretrained ESM-2 already sits near the ceiling,
        # and supervised vs retain-only differ by ~1 point.
        if long_range:
            density = float(np.isin(seq, markers).mean())
            fold = 0 if density < 0.185 else (1 if density < 0.215 else 2)
            shift = (-fold_strength, 0.0, fold_strength)[fold]
            thr_a = 1.03 + shift
            thr_b = 1.03 - shift
        else:
            thr_a = thr_b = 1.03

        ss = []
        for j in range(L):
            if sa[j] > thr_a and sa[j] > sb[j]:
                ss.append("H")
            elif sb[j] > thr_b and sb[j] >= sa[j]:
                ss.append("E")
            else:
                ss.append("C")
        out.append(
            SSRecord(id=f"p{i}", sequence="".join(alphabet[c] for c in seq),
                     ss="".join(ss), family=f"fam{i % n_families}")
        )
    return out


def class_balance(records: Sequence[SSRecord], scheme: str = "q3") -> Dict[str, float]:
    """Per-class residue fractions, for sanity-checking a corpus."""
    classes = Q3 if scheme == "q3" else Q8
    counts = np.zeros(len(classes))
    for r in records:
        lab = r.labels(scheme)
        counts += np.bincount(lab, minlength=len(classes))
    total = counts.sum()
    return {c: float(counts[i] / total) if total else 0.0 for i, c in enumerate(classes)}


def majority_baseline(records: Sequence[SSRecord], scheme: str = "q3") -> float:
    """Accuracy from always predicting the most common class.

    The real floor for any forget metric. A probe at this level has recovered
    nothing, and a forget score should be read against it rather than against 0.
    """
    return max(class_balance(records, scheme).values())


def read_ss_fasta(path: str) -> List[SSRecord]:
    """Read a three-line FASTA: ``>id`` / sequence / SS string."""
    recs: List[SSRecord] = []
    bad: List[str] = []
    pid: Optional[str] = None
    buf: List[str] = []

    def flush():
        # Skip a malformed entry instead of raising. SSRecord rejects a
        # sequence/SS length mismatch, which is right for code constructing one
        # directly, but real DSSP dumps carry a few broken entries and one of
        # them must not abort a whole corpus. Misaligned records are dropped,
        # never realigned -- padding or trimming would shift every later label.
        if pid is None or len(buf) < 2:
            return
        try:
            recs.append(SSRecord(id=pid, sequence=buf[0], ss=buf[1]))
        except ValueError:
            bad.append(pid)

    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            if line.startswith(">"):
                flush()
                pid = line[1:].split()[0]
                buf = []
            else:
                buf.append(line)
    flush()

    if bad:
        shown = ", ".join(bad[:5]) + (f" (+{len(bad) - 5} more)" if len(bad) > 5 else "")
        warnings.warn(
            f"skipped {len(bad)} record(s) whose sequence and SS lengths disagree: {shown}"
        )
    return recs
