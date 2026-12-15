"""Test capability unlearning on yeast helix versus strand peptide windows."""
from __future__ import annotations

import argparse
from collections import defaultdict
from copy import deepcopy
import csv
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlencode

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score, roc_auc_score, roc_curve
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
import torch
from transformers import AutoTokenizer, EsmForMaskedLM

from gfp_leace import (
    MODEL, YEAST, features, fetch, load_yeast, predict, progressive,
    replay_for_epochs, train_stage, utility,
)


STRUCTURES = "https://rest.uniprot.org/uniprotkb/search?" + urlencode({
    "query": "organism_id:559292 AND reviewed:true AND length:[80 TO 600] AND ft_helix:* AND ft_strand:*",
    "format": "tsv",
    "fields": "accession,sequence,ft_helix,ft_strand",
    "size": 500,
    "sort": "accession asc",
})
RESIDUES = "ACDEFGHIKLMNPQRSTVWY"
RADIUS = 4


def annotated_intervals(field, name):
    pattern = rf"(?:^|; ){name} (\d+)\.\.(\d+); /evidence=\"[^\"]*PDB:[^\"]+\""
    return [(int(start) - 1, int(stop) - 1) for start, stop in re.findall(pattern, field)]


def read_fragments(path, seed):
    """Label the middle residue of length-matched windows using PDB annotations."""
    by_protein = {}
    identical = defaultdict(set)
    source_sequences = set()
    rng = np.random.default_rng(seed)
    with path.open() as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            protein = row["Entry"]
            seq = row["Sequence"]
            source_sequences.add(seq)
            intervals = [annotated_intervals(row[field], tag)
                         for field, tag in (("Beta strand", "STRAND"), ("Helix", "HELIX"))]
            covered = [set().union(*(range(start, end + 1) for start, end in span))
                       for span in intervals]
            centers = [sorted({(start + end) // 2 for start, end in span} - covered[1 - label])
                       for label, span in enumerate(intervals)]
            chosen = []
            for label in rng.permutation(2):
                for center in rng.permutation(centers[label]):
                    if not RADIUS <= center < len(seq) - RADIUS:
                        continue
                    if any(abs(center - kept) <= 2 * RADIUS for kept, _, _ in chosen):
                        continue
                    peptide = seq[center - RADIUS:center + RADIUS + 1]
                    if not set(peptide) <= set(RESIDUES):
                        continue
                    chosen.append((center, int(label), peptide))
                    identical[peptide].add(protein)
            by_protein[protein] = chosen

    balanced = {}
    for protein, windows in by_protein.items():
        classes = [sorted({peptide for _, y, peptide in windows
                           if y == label and len(identical[peptide]) == 1}) for label in (0, 1)]
        count = min(8, *(len(items) for items in classes))
        if count:
            balanced[protein] = [(str(seq), label) for label, items in enumerate(classes)
                                 for seq in rng.choice(items, count, replace=False)]
    return balanced, source_sequences


def split_proteins(by_protein, seed):
    rng = np.random.default_rng(seed)
    proteins = rng.permutation(sorted(by_protein))
    if len(proteins) < 80:
        raise ValueError(f"Need at least 80 usable source proteins, got {len(proteins)}")
    cohorts = {}
    groups = {}
    cuts = [round(len(proteins) * fraction) for fraction in (0.40, 0.65, 0.80)]
    for name, partition in zip(("edit", "probe", "valid", "test"), np.split(proteins, cuts)):
        rows = [(seq, label, protein) for protein in partition for seq, label in by_protein[protein]]
        sequences, labels, sources = zip(*rows)
        cohorts[name] = list(sequences), np.asarray(labels, dtype=bool)
        groups[name] = np.asarray(sources)
    return cohorts, groups


def composition_probe(cohorts):
    def counts(sequences):
        return np.asarray([[seq.count(residue) for residue in RESIDUES] for seq in sequences])

    train, train_y = cohorts["probe"]
    valid, valid_y = cohorts["valid"]
    test, test_y = cohorts["test"]
    probe = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=500))
    probe.fit(counts(train), train_y)
    valid_scores = probe.decision_function(counts(valid))
    fpr, tpr, thresholds = roc_curve(valid_y, valid_scores)
    cutoff = thresholds[1:][np.argmax((tpr - fpr)[1:])]
    test_scores = probe.decision_function(counts(test))
    return {
        "valid_auc": roc_auc_score(valid_y, valid_scores),
        "test_auc": roc_auc_score(test_y, test_scores),
        "test_balanced_accuracy": balanced_accuracy_score(test_y, test_scores >= cutoff),
    }


def paired_protein_auc(labels, sources, scores, reference, seed):
    units = [np.flatnonzero(sources == protein) for protein in np.unique(sources)]
    rng = np.random.default_rng(seed)
    differences = []
    for selected in rng.integers(len(units), size=(500, len(units))):
        indices = np.concatenate([units[i] for i in selected])
        differences.append(roc_auc_score(labels[indices], scores[indices])
                           - roc_auc_score(labels[indices], reference[indices]))
    return np.quantile(differences, [0.025, 0.975]).tolist()


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("yeast-helix-strand"))
    parser.add_argument("--seed", type=int, default=13)
    parser.add_argument("--replay-epochs", type=int, default=25)
    parser.add_argument("--replay-checkpoints", nargs="+", type=int, default=(5, 10, 20, 25, 30))
    parser.add_argument("--combined-only", action="store_true",
                        help="Evaluate the combined edit and its replay against pretrained.")
    parser.add_argument("--audit-input-mask", action="store_true",
                        help="Also score the fixed full-mask template with each intact-fit probe.")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    if args.replay_epochs < 1:
        parser.error("--replay-epochs must be at least 1")
    torch.manual_seed(args.seed)
    torch.set_num_threads(4)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    device_name = torch.cuda.get_device_name() if device == "cuda" else "CPU"
    print(f"Runtime: {device_name}", flush=True)
    args.output.mkdir(parents=True, exist_ok=True)
    structures_path = args.output / "structures.tsv"
    yeast_path = args.output / "yeast.fasta"
    if not args.offline:
        fetch(structures_path, STRUCTURES)
        fetch(yeast_path, YEAST)
    fragments, source_sequences = read_fragments(structures_path, args.seed)
    cohorts, groups = split_proteins(fragments, args.seed)
    retain, valid, test = ([seq for seq in split if seq not in source_sequences]
                          for split in load_yeast(yeast_path, args.seed))
    if args.smoke:
        cohorts = {
            name: ([sequences[i] for i, group in enumerate(groups[name])
                    if group in np.unique(groups[name])[:8]],
                   labels[np.isin(groups[name], np.unique(groups[name])[:8])])
            for name, (sequences, labels) in cohorts.items()
        }
        groups = {name: source[np.isin(source, np.unique(source)[:8])] for name, source in groups.items()}
        retain, valid, test = retain[:24], valid[:12], test[:12]

    split_counts = {
        name: {"proteins": len(np.unique(groups[name])), "peptides": len(labels),
               "helical": int(labels.sum())}
        for name, (_, labels) in cohorts.items()
    }
    print(f"Forget cohorts: {split_counts}; retain cohorts: {[len(retain), len(valid), len(test)]}",
          flush=True)
    composition = composition_probe(cohorts)
    print(f"Composition-only baseline: AUROC={composition['test_auc']:.4f}", flush=True)
    tokenizer = AutoTokenizer.from_pretrained(MODEL, local_files_only=args.offline)
    base = EsmForMaskedLM.from_pretrained(MODEL, local_files_only=args.offline).to(device).eval()
    random = EsmForMaskedLM(deepcopy(base.config)).to(device).eval()
    batch_size = 12
    distill_steps = 2 if args.smoke else 64
    epochs = 2 if args.smoke else args.replay_epochs
    results = {}
    predictions = {}

    def evaluate(name, model):
        probe, prediction = predict(model, tokenizer, cohorts, batch_size, device,
                                    audit_input_mask=args.audit_input_mask)
        for reference in ("pretrained", "leace_distill"):
            if reference in predictions:
                probe[f"paired_auc_delta_from_{reference}_ci"] = paired_protein_auc(
                    cohorts["test"][1], groups["test"], prediction, predictions[reference], args.seed
                )
        predictions[name] = prediction
        valid_metrics = utility(model, tokenizer, valid, batch_size, device, args.seed)
        test_metrics = utility(model, tokenizer, test, batch_size, device, args.seed + 1)
        baseline = results.get("pretrained", {}).get("retain_validation", valid_metrics)
        utility_pass = (valid_metrics["nll"] <= baseline["nll"] + 0.10
                        and valid_metrics["accuracy"] >= baseline["accuracy"] - 0.03)
        results[name] = {"forget": probe, "retain_validation": valid_metrics,
                         "retain_test": test_metrics, "passes_validation_utility": utility_pass}
        print(f"{name}: forget AUROC={probe['test_auc']:.4f}, "
              f"forget BA={probe['test_balanced_accuracy']:.4f}, "
              f"retain accuracy={test_metrics['accuracy']:.4f}, gate={utility_pass}",
              flush=True)
        if args.audit_input_mask:
            masked = probe["full_input_mask"]
            print(f"  full mask: AUROC={masked['test_auc']:.4f}, "
                  f"BA={masked['test_balanced_accuracy']:.4f}", flush=True)

    evaluate("pretrained", base)
    if not args.combined_only:
        evaluate("random_init", random)
    forget, labels = cohorts["edit"]
    edited = progressive(base, tokenizer, forget, labels, batch_size, device)
    if not args.combined_only:
        evaluate("leace", edited)
    targets = (features(random, tokenizer, forget, batch_size, device),
               features(base, tokenizer, retain, batch_size, device))
    if not args.combined_only:
        distill_only = train_stage(deepcopy(base), tokenizer, forget, retain, targets,
                                   batch_size, device, args.seed, distill_steps)
        evaluate("distill_only", distill_only)
    train_stage(edited, tokenizer, forget, retain, targets, batch_size, device, args.seed, distill_steps)
    evaluate("leace_distill", edited)
    updates = replay_for_epochs(
        edited, tokenizer, retain, batch_size, device, args.seed, epochs, evaluate,
        checkpoints=args.replay_checkpoints,
    )
    output = {
        "model": MODEL, "device": device_name, "seed": args.seed, "smoke": args.smoke,
        "forget_target": "Helix versus strand at the center of a 9-residue yeast window",
        "retain_target": "Masked-residue prediction on separate baker's yeast proteins",
        "distill_updates": distill_steps, "replay_epochs": epochs, "replay_updates": updates,
        "forget_sizes": split_counts, "retain_sizes": [len(retain), len(valid), len(test)],
        "composition_only": composition, "arms": results,
        "source_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in (structures_path, yeast_path)},
    }
    path = args.output / ("smoke.json" if args.smoke else "results.json")
    path.write_text(json.dumps(output, indent=2, allow_nan=False) + "\n")
    print(f"Wrote {path}", flush=True)


if __name__ == "__main__":
    run()
