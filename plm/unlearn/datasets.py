"""Loaders for real secondary-structure datasets.

Standard SS benchmarks ship in incompatible shapes -- three-line FASTA, CSV,
JSONL, and the one-hot ``.npz`` bundles used by CB513/CullPDB/NetSurfP. This
module sniffs the format so nothing upstream has to care, and every path ends
in the same ``list[SSRecord]``.

``load_ss_dataset()`` is the single entry point. It also runs the corpus through
``audit_corpus()``, because a real dataset can fail the evaluation for reasons
that have nothing to do with the unlearning method -- too few proteins, a
collapsed class balance, or secondary structure that the backbone already
predicts perfectly. Better to see that before burning a GPU run.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .data import (
    AMINO_ACIDS,
    Q3,
    Q8,
    Q8_TO_Q3,
    SSRecord,
    class_balance,
    majority_baseline,
    read_ss_fasta,
)

#: Column-name candidates, matched case-insensitively.
_ID = ("id", "pdb_id", "name", "accession", "chain", "protein_id")
_SEQ = ("seq", "sequence", "primary", "input", "aa", "protein")
_SS = ("ss", "ss3", "q3", "dssp3", "dssp", "sst3", "label",
       "secondary_structure", "dssp8", "ss8", "q8")
_FAM = ("family", "fold", "superfamily", "cath", "scop", "cluster")

#: The one-hot residue order NetSurfP / CullPDB `.npz` bundles use.
_NPZ_RESIDUE_ORDER = "ACEDGFIHKMLNQPSRTWVYX"
_NPZ_Q8_ORDER = "LBEGIHST"  # CullPDB's 8-state column order


def _pick(row: Dict[str, str], keys: Sequence[str]) -> Optional[str]:
    low = {k.lower().strip(): v for k, v in row.items() if k}
    for k in keys:
        v = low.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return None


def _clean(seq: str, ss: str) -> Optional[Tuple[str, str]]:
    """Normalise one record, or return None if it cannot be used.

    Non-standard residues are mapped to X rather than dropped: deleting a
    residue would shift every downstream SS label by one and silently corrupt
    the alignment the whole evaluation rests on.
    """
    seq = "".join(c if c in AMINO_ACIDS else "X" for c in seq.strip().upper())
    ss = ss.strip().upper()
    if len(seq) != len(ss) or not seq:
        return None
    ss = "".join(Q8_TO_Q3.get(c, "C") for c in ss)
    return seq, ss


def load_ss_dataset(
    path: "str | Path",
    audit: bool = True,
    max_records: Optional[int] = None,
) -> List[SSRecord]:
    """Load any supported SS dataset into records.

    Supported: ``.fasta``/``.fa``/``.txt`` (three-line), ``.csv``/``.tsv``,
    ``.json``/``.jsonl``, ``.npz``/``.npy`` (one-hot bundles).
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"no such dataset: {path}")

    suffix = path.suffix.lower()
    if suffix in (".fasta", ".fa", ".fas", ".txt"):
        records = read_ss_fasta(str(path))
    elif suffix in (".csv", ".tsv"):
        records = _load_table(path, delimiter="\t" if suffix == ".tsv" else ",")
    elif suffix in (".json", ".jsonl", ".ndjson"):
        records = _load_json(path)
    elif suffix in (".npz", ".npy"):
        records = _load_npz(path)
    else:
        raise ValueError(
            f"unrecognised extension {suffix!r}. Supported: .fasta/.fa, .csv/.tsv, "
            ".json/.jsonl, .npz/.npy"
        )

    cleaned: List[SSRecord] = []
    skipped = 0
    for r in records:
        c = _clean(r.sequence, r.ss)
        if c is None:
            skipped += 1
            continue
        cleaned.append(SSRecord(id=r.id, sequence=c[0], ss=c[1], family=r.family))
        if max_records and len(cleaned) >= max_records:
            break

    if skipped:
        print(f"  skipped {skipped} records with mismatched sequence/SS lengths")
    if not cleaned:
        raise ValueError(f"{path} yielded no usable records")
    print(f"  loaded {len(cleaned)} proteins from {path.name}")

    if audit:
        print(audit_corpus(cleaned))
    return cleaned


def _load_table(path: Path, delimiter: str) -> List[SSRecord]:
    out: List[SSRecord] = []
    with open(path, newline="") as fh:
        for i, row in enumerate(csv.DictReader(fh, delimiter=delimiter)):
            seq, ss = _pick(row, _SEQ), _pick(row, _SS)
            if not seq or not ss:
                continue
            out.append(SSRecord(
                id=_pick(row, _ID) or f"r{i}", sequence=seq, ss=ss,
                family=_pick(row, _FAM),
            ))
    return out


def _load_json(path: Path) -> List[SSRecord]:
    text = path.read_text()
    try:
        blob = json.loads(text)
        rows = blob if isinstance(blob, list) else blob.get("data", [])
    except json.JSONDecodeError:  # JSONL
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]

    out: List[SSRecord] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        seq, ss = _pick(row, _SEQ), _pick(row, _SS)
        if not seq or not ss:
            continue
        out.append(SSRecord(
            id=_pick(row, _ID) or f"r{i}", sequence=seq, ss=ss, family=_pick(row, _FAM)
        ))
    return out


def _load_npz(path: Path) -> List[SSRecord]:
    """Decode CullPDB/CB513-style one-hot bundles.

    These store a (n_proteins, length, channels) tensor where the first 21
    channels are the residue one-hot and a later block is the 8-state label.
    Padding positions are all-zero and are trimmed, not labelled.
    """
    blob = np.load(path, allow_pickle=True)
    arr = None
    if path.suffix.lower() == ".npy":
        arr = blob
    else:
        for key in ("data", "arr_0", "X", "features"):
            if key in getattr(blob, "files", []):
                arr = blob[key]
                break
        if arr is None and getattr(blob, "files", None):
            arr = blob[blob.files[0]]
    if arr is None:
        raise ValueError(f"could not find an array inside {path}")

    arr = np.asarray(arr)
    if arr.ndim == 2:  # flattened (n, length*channels)
        for channels in (57, 42, 50):
            if arr.shape[1] % channels == 0:
                arr = arr.reshape(arr.shape[0], -1, channels)
                break
    if arr.ndim != 3:
        raise ValueError(
            f"expected a 3-D (proteins, length, channels) array, got shape {arr.shape}"
        )

    n_res, n_ss = len(_NPZ_RESIDUE_ORDER), len(_NPZ_Q8_ORDER)
    out: List[SSRecord] = []
    for i in range(arr.shape[0]):
        block = arr[i]
        res_oh = block[:, :n_res]
        ss_oh = block[:, n_res : n_res + n_ss]
        valid = res_oh.sum(axis=1) > 0
        if not valid.any():
            continue
        ri = res_oh[valid].argmax(axis=1)
        si = ss_oh[valid].argmax(axis=1)
        seq = "".join(_NPZ_RESIDUE_ORDER[j] for j in ri)
        ss = "".join(_NPZ_Q8_ORDER[j] for j in si)
        out.append(SSRecord(id=f"p{i}", sequence=seq, ss=ss))
    return out


def audit_corpus(records: Sequence[SSRecord], min_proteins: int = 200) -> str:
    """Check a corpus can support the evaluation, before a GPU run.

    Three ways a real dataset still produces nothing:

    * too few proteins to split into retain / forget / test and still fit probes;
    * a collapsed class balance, where the majority baseline is so high that
      probe accuracy carries almost no information;
    * sequences so short that per-residue probes see too few examples.

    None of these is a property of the unlearning method, and all of them are
    cheaper to find here than after 45 minutes on a GPU.
    """
    n = len(records)
    bal = class_balance(records)
    maj = majority_baseline(records)
    lengths = np.array([r.length for r in records])
    total_res = int(lengths.sum())

    lines = [
        "",
        "  Corpus audit",
        f"    proteins          {n}",
        f"    residues          {total_res:,}",
        f"    length            median {int(np.median(lengths))}, "
        f"range {int(lengths.min())}-{int(lengths.max())}",
        f"    Q3 balance        H {bal['H']:.3f}  E {bal['E']:.3f}  C {bal['C']:.3f}",
        f"    majority baseline {maj:.4f}",
    ]

    problems: List[str] = []
    if n < min_proteins:
        problems.append(
            f"only {n} proteins; the three-way split plus grouped probe fitting wants "
            f"at least ~{min_proteins}"
        )
    if maj > 0.70:
        problems.append(
            f"majority baseline {maj:.3f} is very high — probe accuracy will carry "
            f"little information above it"
        )
    if np.median(lengths) < 30:
        problems.append(f"median length {int(np.median(lengths))} is very short")
    over = int((lengths > 1022).sum())
    if over:
        lines.append(
            f"    note              {over} proteins exceed ESM-2's 1022-residue crop "
            f"and will be truncated"
        )

    if problems:
        lines.append("    PROBLEMS")
        lines += [f"      - {p}" for p in problems]
    else:
        lines.append("    looks usable")
    return "\n".join(lines)


def write_ss_fasta(records: Sequence[SSRecord], path: "str | Path") -> None:
    """Write records back out as three-line FASTA, the canonical form here."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        for r in records:
            fh.write(f">{r.id}\n{r.sequence}\n{r.ss}\n")
    print(f"  wrote {len(records)} records to {path}")
