"""Pilot progressive LEACE and feature distillation on TAPE GFP fluorescence."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from math import ceil
from pathlib import Path
import tarfile
import time
from urllib.parse import urlencode
from urllib.request import urlretrieve

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score, roc_auc_score, roc_curve
from sklearn.model_selection import StratifiedShuffleSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
import torch
from transformers import AutoTokenizer, EsmForMaskedLM


MODEL = "facebook/esm2_t6_8M_UR50D"
TAPE = "https://s3.amazonaws.com/songlabdata/proteindata/data_raw_pytorch/fluorescence.tar.gz"
YEAST = "https://rest.uniprot.org/uniprotkb/search?" + urlencode({
    "query": "organism_id:559292 AND reviewed:true AND length:[80 TO 240]",
    "format": "fasta",
    "size": 500,
    "sort": "accession asc",
})


def fetch(path, url):
    if not path.exists():
        partial = path.with_suffix(path.suffix + ".download")
        urlretrieve(url, partial)
        partial.replace(path)


def sample(labels, count, seed):
    if count == len(labels):
        return np.arange(len(labels))
    return next(StratifiedShuffleSplit(train_size=count, random_state=seed)
                .split(np.zeros(len(labels)), labels))[0]


def load_gfp(archive, sizes, seed):
    with tarfile.open(archive) as tar:
        rows = {
            split: json.load(tar.extractfile(f"fluorescence/fluorescence_{split}.json"))
            for split in ("train", "valid", "test")
        }
    seen = set()
    for split in rows.values():
        sequences = {row["primary"] for row in split}
        if len(sequences) != len(split) or seen & sequences:
            raise ValueError("The official TAPE splits contain overlapping sequences")
        seen.update(sequences)
    cutoff = float(np.median([row["log_fluorescence"][0] for row in rows["train"]]))
    train_labels = np.array([row["log_fluorescence"][0] > cutoff for row in rows["train"]])
    edit_indices = sample(train_labels, sizes[0], seed)
    available = np.setdiff1d(np.arange(len(train_labels)), edit_indices)
    probe_indices = available[sample(train_labels[available], sizes[1], seed + 1)]
    cohorts = {}
    for name, split, indices in (
        ("edit", "train", edit_indices),
        ("probe", "train", probe_indices),
        ("valid", "valid", None),
        ("test", "test", None),
    ):
        records = rows[split]
        labels = np.array([row["log_fluorescence"][0] > cutoff for row in records])
        if indices is None:
            size = sizes[2] if name == "valid" else sizes[3]
            indices = sample(labels, size, seed + (2 if name == "valid" else 3))
        cohorts[name] = ([records[i]["primary"] for i in indices], labels[indices])
    return cohorts, cutoff


def load_yeast(path, seed):
    proteins = set()
    for record in path.read_text().split(">")[1:]:
        header, *lines = record.splitlines()
        if "OX=559292 " not in header or not header.startswith("sp|"):
            raise ValueError("Expected reviewed S. cerevisiae S288c proteins")
        seq = "".join(lines)
        if 80 <= len(seq) <= 240 and set(seq) <= set("ACDEFGHIKLMNPQRSTVWY"):
            proteins.add(seq)
    if len(proteins) < 384:
        raise ValueError("Expected at least 384 unique yeast proteins")
    rng = np.random.default_rng(seed)
    selected = rng.permutation(sorted(proteins))[:384].tolist()
    return selected[:224], selected[224:304], selected[304:]


def batch_inputs(tokenizer, sequences, device):
    encoded = tokenizer(sequences, padding=True, return_tensors="pt")
    ids = encoded.input_ids.to(device)
    attention = encoded.attention_mask.to(device)
    residues = attention.bool() & ids.ne(tokenizer.cls_token_id) & ids.ne(tokenizer.eos_token_id)
    return ids, attention, residues


def pooled(model, encoded):
    ids, attention, residues = encoded
    hidden = model.esm(input_ids=ids, attention_mask=attention, output_hidden_states=True)
    mask = residues.unsqueeze(-1)
    return torch.stack([(layer * mask).sum(1) / mask.sum(1) for layer in hidden.hidden_states], dim=1)


@torch.no_grad()
def features(model, tokenizer, sequences, batch_size, device):
    chunks = [
        pooled(model, batch_inputs(tokenizer, sequences[start:start + batch_size], device)).cpu()
        for start in range(0, len(sequences), batch_size)
    ]
    return torch.cat(chunks)


def affine_leace(features_at_depth, labels):
    """Rank-one LEACE for two classes, with ridge regularization."""
    x = features_at_depth.double()
    center = x.mean(0)
    centered = x - center
    difference = x[labels].mean(0) - x[~labels].mean(0)
    covariance = centered.T @ centered / len(x)
    eye = torch.eye(x.shape[1], dtype=x.dtype)
    ridge = covariance.diag().mean() * 1e-4
    reader = torch.linalg.solve(covariance + ridge * eye, difference)
    strength = difference @ reader
    if not torch.isfinite(strength) or strength <= 0:
        raise ValueError("LEACE needs a finite, nonzero class mean difference")
    remove = torch.outer(difference, reader / strength)
    projection = eye - remove
    if not torch.allclose(projection @ difference, torch.zeros_like(difference), atol=1e-8):
        raise ValueError("The projection failed to erase the class mean difference")
    if not torch.allclose(projection @ projection, projection, atol=1e-8):
        raise ValueError("The projection is not idempotent")
    return projection.float(), (remove @ center).float()


@torch.no_grad()
def fold_prefix(model, depth, projection, shift):
    """Project residual writes through an ESM-2 prefix and shift at its endpoint."""
    embedding = model.esm.embeddings
    if embedding.position_embedding_type != "rotary" or embedding.layer_norm is not None:
        raise ValueError("The fold expects ESM-2 rotary embeddings without embedding LayerNorm")
    weights = embedding.word_embeddings.weight
    projection, shift = projection.to(weights), shift.to(weights)
    decoder = model.get_output_embeddings()
    if decoder.weight is weights:
        decoder.weight = torch.nn.Parameter(weights.detach().clone())
        model.config.tie_word_embeddings = False
    weights.copy_(weights @ projection.T)
    # Adding the offset to the last writer avoids scaling it by ESM's mask-dependent
    # embedding rescaling. Contextual reads still change after editing earlier writers.
    for layer in model.esm.encoder.layer[:depth]:
        for writer in (layer.attention.output.dense, layer.output.dense):
            writer.weight.copy_(projection @ writer.weight)
            writer.bias.copy_(projection @ writer.bias)
    model.esm.encoder.layer[depth - 1].output.dense.bias.add_(shift)


def progressive(base, tokenizer, sequences, labels, batch_size, device):
    model = deepcopy(base)
    for depth in (1, 2, 3):
        layer_features = features(model, tokenizer, sequences, batch_size, device)[:, depth]
        fold_prefix(model, depth, *affine_leace(layer_features, labels))
        print(f"  folded residual prefix through block {depth}", flush=True)
    return model


def masked_inputs(tokenizer, sequences, device, seed):
    ids, attention, residues = batch_inputs(tokenizer, sequences, device)
    rng = torch.Generator().manual_seed(seed)
    mask = (torch.rand(ids.shape, generator=rng).to(device) < 0.15) & residues
    labels = ids.masked_fill(~mask, -100)
    return ids.masked_fill(mask, tokenizer.mask_token_id), attention, labels


@torch.no_grad()
def utility(model, tokenizer, sequences, batch_size, device, seed):
    ids, attention, labels = masked_inputs(tokenizer, sequences, device, seed)
    nll = correct = count = 0
    for start in range(0, len(ids), batch_size):
        span = slice(start, start + batch_size)
        logits = model(input_ids=ids[span], attention_mask=attention[span]).logits
        targets = labels[span]
        nll += torch.nn.functional.cross_entropy(
            logits.flatten(0, 1), targets.flatten(), reduction="sum"
        ).item()
        mask = targets.ne(-100)
        correct += int((logits.argmax(-1)[mask] == targets[mask]).sum())
        count += int(mask.sum())
    return {"nll": nll / count, "accuracy": correct / count, "masked_tokens": count}


def train_stage(model, tokenizer, forget, retain, targets, batch_size, device, seed, steps):
    model.requires_grad_(False)
    parameters = list(model.esm.encoder.layer.parameters())
    for param in parameters:
        param.requires_grad_(True)
    optimizer = torch.optim.AdamW(parameters, lr=3e-5)
    rng = np.random.default_rng(seed)
    # Keep dropout disabled in both student and teacher so the targets are fixed.
    if targets is not None:
        forget_target, retain_target = [target[:, 1:].to(device) for target in targets]
        scales = [target.square().mean((0, 2)).clamp_min(1e-6)
                  for target in (forget_target, retain_target)]
    for step in range(steps):
        optimizer.zero_grad(set_to_none=True)
        retain_idx = rng.choice(len(retain), batch_size, replace=False)
        retain_batch = [retain[i] for i in retain_idx]
        if targets is None:
            ids, attention, labels = masked_inputs(tokenizer, retain_batch, device, seed + step)
            loss = model(input_ids=ids, attention_mask=attention, labels=labels).loss
        else:
            forget_idx = rng.choice(len(forget), batch_size, replace=False)
            forget_batch = [forget[i] for i in forget_idx]
            forget_student = pooled(model, batch_inputs(tokenizer, forget_batch, device))[:, 1:]
            retain_student = pooled(model, batch_inputs(tokenizer, retain_batch, device))[:, 1:]
            loss = ((forget_student - forget_target[forget_idx]).square().mean((0, 2)) / scales[0]).mean()
            loss += ((retain_student - retain_target[retain_idx]).square().mean((0, 2)) / scales[1]).mean()
        if not torch.isfinite(loss):
            raise FloatingPointError(f"Non-finite training loss at update {step + 1}")
        loss.backward()
        torch.nn.utils.clip_grad_norm_(parameters, 1.0)
        optimizer.step()
        if (step + 1) % 16 == 0 or step + 1 == steps:
            print(f"  update {step + 1}/{steps}, loss={loss.item():.4f}", flush=True)
    return model


def replay_for_epochs(model, tokenizer, retain, batch_size, device, seed, epochs, evaluate,
                      *, checkpoints=(5, 10, 20)):
    """Use every retained sequence once per epoch with one continuous optimizer."""
    parameters = [param for param in model.parameters() if param.requires_grad]
    optimizer = torch.optim.AdamW(parameters, lr=3e-5)
    rng = np.random.default_rng(seed)
    evaluated_epochs = {*checkpoints, epochs}
    update = 0
    for epoch in range(1, epochs + 1):
        order = rng.permutation(len(retain))
        for start in range(0, len(order), batch_size):
            sequences = [retain[i] for i in order[start:start + batch_size]]
            ids, attention, labels = masked_inputs(tokenizer, sequences, device, seed + update)
            optimizer.zero_grad(set_to_none=True)
            loss = model(input_ids=ids, attention_mask=attention, labels=labels).loss
            if not torch.isfinite(loss):
                raise FloatingPointError(f"Non-finite replay loss at update {update + 1}")
            loss.backward()
            torch.nn.utils.clip_grad_norm_(parameters, 1.0)
            optimizer.step()
            update += 1
        if epoch in evaluated_epochs:
            print(f"  completed replay epoch {epoch}/{epochs}, {update} updates", flush=True)
            evaluate(f"leace_distill_replay_{epoch}ep", model)
    return update


def predict(model, tokenizer, cohorts, batch_size, device, *, audit_input_mask=False):
    arrays = {
        key: features(model, tokenizer, cohorts[key][0], batch_size, device).numpy()
        for key in ("probe", "valid", "test")
    }
    train, valid, test = (cohorts[key][1] for key in ("probe", "valid", "test"))
    layers = {}
    test_scores = {}
    probes = {}
    for layer in range(1, arrays["probe"].shape[1]):
        probe = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=500))
        probe.fit(arrays["probe"][:, layer], train)
        valid_score = probe.decision_function(arrays["valid"][:, layer])
        test_score = probe.decision_function(arrays["test"][:, layer])
        fpr, tpr, thresholds = roc_curve(valid, valid_score)
        threshold = thresholds[1:][np.argmax((tpr - fpr)[1:])]
        layers[layer] = {
            "valid_auc": roc_auc_score(valid, valid_score),
            "test_auc": roc_auc_score(test, test_score),
            "test_balanced_accuracy": balanced_accuracy_score(test, test_score >= threshold),
        }
        test_scores[layer] = test_score
        probes[layer] = probe, threshold
    best = max(layers, key=lambda layer: layers[layer]["valid_auc"])
    result = {"layer": best, **layers[best], "layers": layers}
    if audit_input_mask:
        lengths = {len(sequence) for sequence in cohorts["test"][0]}
        if len(lengths) != 1:
            raise ValueError("The full input-mask audit requires a fixed fragment length")
        length = lengths.pop()
        template = " ".join([tokenizer.mask_token] * length)
        masked = features(model, tokenizer, [template], batch_size, device).numpy()[:, best]
        probe, threshold = probes[best]
        scores = np.repeat(probe.decision_function(masked), len(test))
        predictions = scores >= threshold
        result["full_input_mask"] = {
            "test_auc": roc_auc_score(test, scores),
            "test_balanced_accuracy": balanced_accuracy_score(test, predictions),
            "test_accuracy": float((predictions == test).mean()),
            "predicted_positive": int(predictions.sum()),
            "template_residues": length,
        }
    return result, test_scores[best]


def paired_auc_delta(labels, edited, reference, seed):
    rng = np.random.default_rng(seed)
    positive = np.flatnonzero(labels)
    negative = np.flatnonzero(~labels)
    deltas = []
    for _ in range(500):
        chosen = np.r_[rng.choice(positive, len(positive)), rng.choice(negative, len(negative))]
        deltas.append(roc_auc_score(labels[chosen], edited[chosen])
                      - roc_auc_score(labels[chosen], reference[chosen]))
    return np.quantile(deltas, [0.025, 0.975]).tolist()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("gfp-leace"))
    parser.add_argument("--seed", type=int, default=13)
    parser.add_argument("--batch-size", type=int, default=12)
    parser.add_argument("--replay-epochs", type=int, default=0,
                        help="Also replay for complete epochs from the pre-replay checkpoint.")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if args.replay_epochs < 0:
        parser.error("--replay-epochs must be non-negative")
    torch.manual_seed(args.seed)
    torch.set_num_threads(4)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Runtime: {torch.cuda.get_device_name() if device == 'cuda' else 'CPU'}", flush=True)
    start = time.monotonic()
    args.output.mkdir(parents=True, exist_ok=True)
    tape, yeast = (args.output / name for name in ("fluorescence.tar.gz", "yeast.fasta"))
    if not args.offline:
        fetch(tape, TAPE)
        fetch(yeast, YEAST)
    sizes = (48, 40, 40, 64) if args.smoke else (900, 640, 320, 768)
    cohorts, cutoff = load_gfp(tape, sizes, args.seed)
    retain, retain_valid, retain_test = load_yeast(yeast, args.seed)
    if args.smoke:
        retain, retain_valid, retain_test = retain[:24], retain_valid[:12], retain_test[:12]
    tokenizer = AutoTokenizer.from_pretrained(MODEL, local_files_only=args.offline)
    base = EsmForMaskedLM.from_pretrained(MODEL, local_files_only=args.offline).to(device).eval()
    random = EsmForMaskedLM(deepcopy(base.config)).to(device).eval()
    forget, labels = cohorts["edit"]
    batch_size = args.batch_size
    steps, replay_steps = (2, 2) if args.smoke else (64, 20)
    scores = {}
    baseline_predictions = None
    pre_replay_predictions = None

    def evaluate(name, model):
        nonlocal baseline_predictions, pre_replay_predictions
        print(f"Evaluating {name}", flush=True)
        probe, predictions = predict(model, tokenizer, cohorts, batch_size, device)
        if baseline_predictions is None:
            baseline_predictions = predictions
        else:
            probe["paired_test_auc_delta_ci"] = paired_auc_delta(
                cohorts["test"][1], predictions, baseline_predictions, args.seed
            )
        if name == "leace_distill":
            pre_replay_predictions = predictions
        elif name.startswith("leace_distill_replay"):
            probe["paired_test_auc_delta_from_pre_replay_ci"] = paired_auc_delta(
                cohorts["test"][1], predictions, pre_replay_predictions, args.seed
            )
        valid = utility(model, tokenizer, retain_valid, batch_size, device, args.seed)
        test = utility(model, tokenizer, retain_test, batch_size, device, args.seed + 1)
        reference = scores.get("pretrained", {}).get("yeast_validation", valid)
        utility_pass = valid["nll"] <= reference["nll"] + 0.10
        utility_pass &= valid["accuracy"] >= reference["accuracy"] - 0.03
        scores[name] = {"gfp": probe, "yeast_validation": valid, "yeast_test": test,
                        "passes_validation_utility": utility_pass}
        print(f"  GFP AUROC={probe['test_auc']:.4f}; yeast NLL={test['nll']:.4f}; "
              f"yeast accuracy={test['accuracy']:.4f}", flush=True)

    evaluate("pretrained", base)
    evaluate("random_init", random)
    edited = progressive(base, tokenizer, forget, labels, batch_size, device)
    evaluate("leace", edited)
    targets = (features(random, tokenizer, forget, batch_size, device),
               features(base, tokenizer, retain, batch_size, device))
    print("Distilling from pretrained", flush=True)
    distill_only = train_stage(deepcopy(base), tokenizer, forget, retain, targets,
                               batch_size, device, args.seed, steps)
    evaluate("distill_only", distill_only)
    print("Distilling after LEACE", flush=True)
    train_stage(edited, tokenizer, forget, retain, targets, batch_size, device, args.seed, steps)
    evaluate("leace_distill", edited)
    print("Replaying yeast masked-residue training", flush=True)
    short_replay = deepcopy(edited) if args.replay_epochs else edited
    train_stage(short_replay, tokenizer, forget, retain, None, batch_size, device, args.seed, replay_steps)
    evaluate("leace_distill_replay", short_replay)
    epoch_replay_updates = 0
    if args.replay_epochs:
        print(f"Starting {args.replay_epochs} full replay epochs from the pre-replay checkpoint", flush=True)
        epoch_replay_updates = replay_for_epochs(
            edited, tokenizer, retain, batch_size, device, args.seed, args.replay_epochs, evaluate
        )

    output = {
        "model": MODEL, "device": device, "gpu": torch.cuda.get_device_name() if device == "cuda" else None,
        "seed": args.seed, "batch_size": batch_size, "smoke": args.smoke,
        "distill_updates": steps, "replay_updates": replay_steps,
        "replay_epochs": args.replay_epochs, "epoch_replay_updates": epoch_replay_updates,
        "replay_updates_per_epoch": ceil(len(retain) / batch_size),
        "fluorescence_cutoff": cutoff,
        "gfp_sizes": {key: {"count": len(y), "positive": int(y.sum())} for key, (_, y) in cohorts.items()},
        "yeast_sizes": [len(retain), len(retain_valid), len(retain_test)],
        "data_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (tape, yeast)},
        "validation_utility_margin": {"nll": 0.10, "accuracy": 0.03},
        "runtime_seconds": round(time.monotonic() - start, 2),
        "arms": scores,
    }
    path = args.output / ("smoke.json" if args.smoke else "results.json")
    path.write_text(json.dumps(output, indent=2, allow_nan=False) + "\n")
    print(f"Wrote {path}", flush=True)


if __name__ == "__main__":
    main()
