# Unlearning evaluation: design record

**Date:** 2026-11-27
**Driven by:** Trishita's requirements — forget set selected randomly; tables carrying
test utility, forget utility and efficiency; plus utility on forget after relearning
attacks and probing.
**Setting:** capability-level, random evaluation sample.

---

## 1. The setting, and why it is not instance-level

Confirmed reading of "select forget set randomly":

| --- | --- |
| --- | --- |
| Supervised checkpoint | retain MLM batches **+** secondary-structure labels |
| Retain-only checkpoint | the same MLM batches, **no** SS labels anywhere |
| Forget set | a **random** sample of proteins, used for evaluation only |

The alternative reading — a random subset of proteins whose SS supervision is stripped
while the rest keep theirs — was rejected, and the reason is structural rather than a
matter of taste.

Secondary structure is governed by **local, universal** sequence propensities. That is
why SS predictors trained on one set of proteins transfer to unrelated ones at all. So
under instance-level random forgetting, a model supervised on the remaining 90% predicts
SS on the forgotten 10% nearly as well as one supervised on everything. The gold standard
and the upper bound would coincide, the forget column could not move, and a flat result
would say nothing about the method.

`tests/test_unlearn.py::test_structure_is_locally_determined` asserts this property
directly on the synthetic corpus rather than leaving it as an argument.

## 2. Three rows, and why the gold standard is the target

Every table carries **supervised**, **retain-only (gold)** and **edited**.

The retain-only checkpoint is a *gold standard*, not a floor. It never saw SS supervision
yet still predicts secondary structure at ESM-2's own baseline, because the pretrained
backbone already carries structural signal. So:

> Success is the edited row **matching retain-only**. A forget score near the majority
> baseline is a failure — it means the capability was destroyed rather than the
> supervision's contribution removed.

`probes.forget_score()` returns `gap_to_gold` alongside `removed`. Reporting `removed`
alone would hide over-forgetting, since a model that goes *past* the gold standard scores
above 1.0 and would otherwise read as the best result in the table.

## 3. Random splitting and family overlap

Random splitting allows homologous sequences to cross partitions. All forget families
also appeared in retain for the synthetic corpus. When actual overlap is high, the
forget evaluation gives the probe more opportunity to detect residual signal. For
utility, a family-held-out split tests generalization across the annotated families.

The pooled DSSP export lacks family annotations. The runner reports family overlap as
`NOT MEASURED` and reports exact sequence duplicates separately.

## 4. Two guards, both on the references

The tables can look complete while measuring nothing. Each guard runs **before** the
edited arm is scored, and a failure stops the run.

**Guard 1 — dynamic range (Table 1).** If supervised and retain-only probe nearly the same
on the forget set, SS supervision added nothing there and no edit can move the forget
column. Floor: 0.03 accuracy. Also fails when the gold standard sits at the majority
baseline, which means the probe is reading class priors rather than structure.

**Guard 2 — attack strength (Table 2).** The relearning attack must lift the gold standard
clearly above its majority baseline. This was not a hypothetical: the first version used a
single learning rate for the pretrained final block and the randomly-initialised head, the
head underfit and collapsed to the majority class, and the gold standard sat at exactly
0.3997 / 0.3997 / 0.4015 across the whole audit while a linear probe on the *same frozen
features* reached 0.5078.

A pinned gold standard makes **every** edited model look like it persists. A weak attack
is to Table 2 what a missing positive control is to any other measurement. Fixed by giving
the fresh head its own learning rate (50× the block's by default) and checking the lift.

## 5. Probing is swept over depth

An edit applied to the last blocks can leave the capability fully decodable earlier in the
stack, so reporting only the final layer would overstate forgetting. `layerwise_probe()`
sweeps a set of depths and Table 2 reports the **best layer found**, not the last one.

All probe splits are **grouped by protein**. Residues within a chain are not independent;
a residue-level shuffle would put a residue's own neighbours in the probe's training set
and inflate every number in the table.

## 6. What the tables answer

Table 2 plus `persistence_verdict()` answers Trishita's question directly, in three
outcomes rather than two:

- **Persists** — the edited arm tracks the gold standard under probing *and* relearning.
  Not merely hidden: a probe cannot read it out, and fine-tuning recovers it no faster
  than for a model that never had the supervision.
- **Does not persist** — some attack recovers more than the gold standard. The capability
  was suppressed, not removed.
- **Over-forgotten** — the edited arm falls *below* the gold standard. Collateral damage,
  which should also show as a test-utility cost in Table 1.

## 7. Measured: early relearning steps carry the signal

An end-to-end synthetic run on `esm2_t6_8M` exercised both verdict paths.

| Edited arm is | Probe gap | Best-layer gap | Relearn gap (worst) | Verdict |
| --- | --- | --- | --- | --- |
| retain-only (perfect edit) | +0.0000 | +0.0000 | −0.0007 | **PERSISTS** |
| supervised (no edit at all) | +0.0575 | +0.0315 | +0.1107 | **RECOVERED** |

Two things fall out of the second row.

**The relearning attack is the sharpest detector.** It separated the arms by +0.1107, about
twice the nonlinear probe (+0.0575) and three times the best-layer probe (+0.0315). A
method that passes probing can still fail relearning, so probing alone is not enough.

**Discrimination decays fast with attack length.** The supervised-minus-gold gap by audit
point:

| step | 8 | 24 | 48 | 96 |
| --- | --- | --- | --- | --- |
| gap | +0.1108 | +0.0665 | +0.0336 | +0.0168 |

It roughly halves at each point: the gold standard catches up as fine-tuning proceeds, and
by step 96 both arms have largely relearned the task from the attack data alone.

**Reporting only the final audit point would have given the wrong answer.** At step 96 the
gap is +0.0168, inside the ±0.03 tolerance, which reads as "persists" — a false positive
for a model that had not been edited at all. `persistence_verdict()` therefore takes the
worst gap across *all* audit points, not the last one. Keep step 8 in the schedule; it is
where the evidence is.

## 8. The 650M Colab run, and what it exposed

Two runs at `esm2_t33_650M_UR50D` on a T4 (SS weight 10 and 30) both **failed Guard 1**
and scored no baselines.

| SS weight | Supervised linear Q3 | Retain-only | Gap | Floor |
| --- | ---: | ---: | ---: | ---: |
| 10 | 54.92% | 53.69% | +1.22 | 3.00 |
| 30 | 54.24% | 53.74% | +0.50 | 3.00 |

The original generator drew from 60 verbatim fragments, and 60.9% of the 8-mers
repeated. The supervised and retain-only references reached 95.85% and 97.18% MLM
accuracy at weight 10. Those observations are consistent with fragment lookup.
The generator also based its secondary-structure labels on a 7-residue window,
which may have made the task accessible to the retain-only representation.

Raising the loss weight from 10 to 30 narrowed the linear Q3 gap and reduced
supervised MLM accuracy on this synthetic split.

### The fix

Two changes to `synthesise()`:

1. **Point substitution after assembly** (`mutation_rate=0.15`) over a 900-fragment
   vocabulary, so fragments never recur verbatim. Repeated 8-mers: **60.9% → 2.7%**.
2. **A long-range term.** A hidden fold state, set by marker-residue density across the
   *whole* chain, shifts the helix/strand thresholds. A model restricted to a local window
   cannot recover it.

Measured on the rebuilt corpus:

| Predictor | Accuracy | Over majority |
| --- | ---: | ---: |
| majority class | 0.4164 | — |
| local 5-mer window | 0.5417 | +0.1253 |
| 5-mer **+ oracle fold** | 0.6230 | +0.2066 |

The **+8.1-point** spread between the local and oracle rows is the headroom secondary-
structure supervision can buy. It sits well clear of the 3-point floor, where the old
corpus offered ~1 point.

`test_long_range_headroom_exists` and `test_sequences_are_not_memorisable` assert both
properties, so this cannot silently regress.

## 9. Real datasets

`unlearn/datasets.py` loads three-line FASTA, CSV/TSV, JSON/JSONL and CullPDB/CB513-style
one-hot `.npz`/`.npy` bundles, sniffing the format and normalising to `SSRecord`. All four
round-trip byte-exact in the tests.

Two correctness rules it enforces, both about alignment:

- Non-standard residues map to **X**, never dropped — deleting one would shift every later
  SS label by a position and silently corrupt the whole evaluation.
- Records whose sequence and SS lengths disagree are **skipped with a warning**, never
  padded or trimmed. `read_ss_fasta` previously raised, so a single malformed entry
  aborted an entire corpus; real DSSP dumps routinely contain a few.

`audit_corpus()` runs on load and reports protein count, residue count, length
distribution, Q3 balance and majority baseline, flagging a corpus too small to split, a
collapsed class balance, or sequences over ESM-2's 1,022-residue crop — all cheaper to
find here than 45 minutes into a GPU run.

The local `data/cb513/default-train.jsonl` is the pooled, 10,792-row Proteinea export.
The original CB513 distribution contains 513 sequences. [Proteinea export](https://huggingface.co/datasets/proteinea/secondary_structure_prediction) · [CB513 distribution](https://www.compbio.dundee.ac.uk/jpred/legacy/data/)

## 10. Status

The unlearning harness has 56 unit tests. The ESM-2 8M Colab run on pooled DSSP
data completed both reference audits. Its 1.50-point linear Q3 gap fell below
the 3.00-point floor. The relearning check passed, and both reference checkpoints
were saved.

[Synthetic Colab report](pilots/colab-gpu/esm2-650m-run-report.md) · [Pooled DSSP report](pilots/real-dssp/esm2-8m-run-report.md)
