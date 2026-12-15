"""Secondary-structure unlearning evaluation for ESM-2.

Capability-level setting: the supervised checkpoint sees retain MLM batches plus
SS labels, the retain-only checkpoint sees the same MLM batches and no SS labels
anywhere, and the forget set is a random evaluation sample. The retain-only
checkpoint is the GOLD STANDARD -- an edited model should match it, not score
zero. See DECISION-UNLEARNING.md.
"""

from .attacks import (
    DEFAULT_AUDIT_STEPS,
    RelearnComparison,
    RelearnCurve,
    attack_is_strong,
    relearn_attack,
)
from .datasets import audit_corpus, load_ss_dataset, write_ss_fasta
from .data import (
    Q3,
    Q8,
    SSRecord,
    UnlearnSplit,
    class_balance,
    homology_overlap,
    majority_baseline,
    make_split,
    read_ss_fasta,
    synthesise,
)
from .model import TrainCost, mlm_utility, residue_embeddings, train_checkpoint
from .probes import (
    ProbeResult,
    dynamic_range_check,
    forget_score,
    group_split,
    layerwise_probe,
    probe_ss,
)
from .tables import (
    EDITED,
    GOLD,
    SUPERVISED,
    ArmResult,
    persistence_verdict,
    table_main,
    table_robustness,
    to_markdown,
    to_markdown_single,
)

__all__ = [
    "DEFAULT_AUDIT_STEPS", "EDITED", "GOLD", "Q3", "Q8", "SUPERVISED",
    "audit_corpus", "load_ss_dataset", "write_ss_fasta",
    "ArmResult", "ProbeResult", "attack_is_strong", "RelearnComparison", "RelearnCurve", "SSRecord",
    "TrainCost", "UnlearnSplit", "class_balance", "dynamic_range_check",
    "forget_score", "group_split", "homology_overlap", "layerwise_probe",
    "majority_baseline", "make_split", "mlm_utility", "persistence_verdict",
    "probe_ss", "read_ss_fasta", "relearn_attack", "residue_embeddings",
    "synthesise", "to_markdown_single", "table_main", "table_robustness", "to_markdown",
    "train_checkpoint",
]
