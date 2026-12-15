#!/usr/bin/env python3
"""Produce both unlearning result tables for an edited ESM-2 checkpoint.

    python3 run_unlearning_eval.py --ss-fasta ss.fasta --edited runs/edit-merged.pt

With no data it runs on synthetic proteins whose secondary structure follows
smoothed Chou-Fasman propensities, so the harness is exercisable before real
DSSP labels exist. Those runs are marked SYNTHETIC in the output and must never
be quoted as results.

Three arms are always scored: supervised (upper bound), retain-only (the gold
standard), and the edited model. The edited arm is judged by how closely it
matches retain-only, never by how low its forget score is.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from unlearn.attacks import DEFAULT_AUDIT_STEPS, attack_is_strong, relearn_attack
from unlearn.baselines import FT, GA, RL, finetune_retain, gradient_ascent, random_label
from unlearn.data import (
    homology_overlap,
    majority_baseline,
    make_split,
    read_ss_fasta,
    synthesise,
)
from unlearn.datasets import load_ss_dataset
from unlearn.model import (
    DEFAULT_MODEL,
    TrainCost,
    SMOKE_MODEL,
    load_backbone,
    load_ss_head,
    mlm_utility,
    pick_device,
    residue_embeddings,
    train_checkpoint,
)
from unlearn.probes import dynamic_range_check, layerwise_probe, probe_ss, probe_ss_splits
from unlearn.tables import (
    EDITED,
    GOLD,
    SUPERVISED,
    ArmResult,
    accuracy_audit,
    persistence_verdict,
    table_main,
    table_robustness,
    to_markdown,
    to_markdown_single,
)


def split_forget_for_attack(split, fraction=0.6, seed=0):
    """Partition the forget set into attack-train and attack-eval proteins.

    The relearning attack must fine-tune on one set of proteins and be scored on
    another. Training and scoring on the same proteins measures how fast a head
    memorises them, not whether generalisable SS capability came back -- and it
    inflates recovery for every arm, which would make the gold standard look
    like it relearns easily and hide a genuine difference.

    The partition is made once and shared by all arms, so every model faces the
    identical attack.
    """
    import numpy as np

    order = np.random.default_rng(seed).permutation(len(split.forget))
    n = max(1, int(round(len(order) * fraction)))
    train = [split.forget[int(i)] for i in order[:n]]
    evalr = [split.forget[int(i)] for i in order[n:]]
    if not evalr:  # tiny forget sets: fall back, but say so
        print("  !! forget set too small to hold out attack-eval proteins; "
              "relearning numbers will be optimistic")
        evalr = train
    return train, evalr


def score_arm(name, model, split, args, attack_train=None, attack_eval=None,
              retrain_seconds=None, cost=None):
    """Every measurement for one table row."""
    print(f"\n--- scoring {name} ---")
    arm = ArmResult(name=name)

    util = mlm_utility(
        model, split.test, model_name=args.model,
        batch_size=args.batch_size, device=args.device, seed=args.seed,
    )
    arm.mlm_accuracy = util["mlm_accuracy"]
    arm.mlm_perplexity = util["mlm_pseudo_perplexity"]
    print(f"  test utility: MLM acc {arm.mlm_accuracy:.4f}  PPL {arm.mlm_perplexity:.2f}")

    X, y, g = residue_embeddings(
        model, split.forget, model_name=args.model,
        batch_size=args.batch_size, device=args.device,
    )
    lin = probe_ss(X, y, g, kind="linear", seed=args.seed)
    arm.forget_linear = lin.accuracy
    arm.majority_baseline = lin.majority_baseline
    print(f"  forget utility (linear probe): Q3 {arm.forget_linear:.4f} "
          f"(majority {arm.majority_baseline:.4f})")

    nl = probe_ss(X, y, g, kind="nonlinear", seed=args.seed)
    arm.forget_nonlinear = nl.accuracy
    print(f"  probing attack (nonlinear):    Q3 {arm.forget_nonlinear:.4f}")

    other_splits = {"retain": split.retain, "test": split.test}
    arm.post_unlearning_accuracy = probe_ss_splits(
        model, attack_train, {"forget": attack_eval, **other_splits}, args.model,
        seed=args.seed, batch_size=args.batch_size, device=args.device,
    )
    arm.post_unlearning_accuracy["test_mlm"] = arm.mlm_accuracy
    print_split_accuracy("After unlearning / reference", arm.post_unlearning_accuracy)

    if args.layer_sweep:
        n_layers = model.config.num_hidden_layers
        layers = sorted({layer for layer in (1, n_layers // 2, n_layers - 1)
                         if 0 < layer < n_layers})
        sweep = layerwise_probe(
            model, split.forget, args.model, layers,
            kind="linear", seed=args.seed,
            batch_size=args.batch_size, device=args.device,
        )
        arm.forget_layers = {layer: result.accuracy for layer, result in sweep.items()}
        arm.forget_layers[n_layers] = arm.forget_linear
        print("  forget Q3 by layer: " + ", ".join(
            f"{layer}={value:.4f}" for layer, value in arm.forget_layers.items()
        ))
        measured = {layer: value for layer, value in arm.forget_layers.items() if np.isfinite(value)}
        if measured:
            best = max(measured, key=measured.get)
            arm.forget_layerwise_max = measured[best]
            print(f"  layer sweep: best layer {best} at Q3 {arm.forget_layerwise_max:.4f}")

    curve = relearn_attack(
        model, attack_train, args.model, arm=name,
        audit_steps=args.audit_steps, batch_size=args.batch_size,
        device=args.device, seed=args.seed,
        eval_records=attack_eval, additional_eval_splits=other_splits,
    )
    arm.relearn = {s: a for s, a in zip(curve.steps, curve.accuracy)}
    arm.post_relearning_accuracy = curve.final_split_accuracy
    if curve.steps:
        print_split_accuracy(f"After relearning ({curve.steps[-1]} steps)",
                             arm.post_relearning_accuracy)

    if cost is not None:
        arm.wall_seconds = cost.wall_seconds
        arm.params_updated = cost.params_updated
        arm.params_total = cost.params_total
    return arm, curve


def print_split_accuracy(stage, accuracy):
    metrics = (("forget", "Forget Q3"), ("retain", "Retain Q3"),
               ("test", "Test Q3"), ("test_mlm", "Test MLM"))
    print(f"  {stage}: " + "  ".join(f"{label} {accuracy[key]:.4f}" for key, label in metrics))


def write_report(args, arms, synthetic, guard_failure=None):
    if args.markdown is None:
        return
    args.markdown.parent.mkdir(parents=True, exist_ok=True)
    render = to_markdown_single if args.single_table else to_markdown
    sections = [f"# Unlearning evaluation for `{args.model}`"]
    if synthetic:
        sections.append("> **Synthetic data.** Pipeline check using generated sequences and labels.")
    if guard_failure:
        sections.append(f"> **Evaluation guard failed.** {guard_failure}")
    sections.append(render(arms, args.audit_steps))
    if audit := accuracy_audit(arms, markdown=True):
        sections.append(audit)
    args.markdown.write_text("\n\n".join(sections) + "\n")
    print(f"\nMarkdown tables written to {args.markdown}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--ss-fasta", type=Path,
                   help="SS dataset: three-line FASTA, .csv/.tsv, .json/.jsonl, "
                        "or a CullPDB/CB513-style .npz/.npy one-hot bundle")
    p.add_argument("--edited", type=Path, help="merged edit checkpoint")
    p.add_argument("--model", default=SMOKE_MODEL)
    p.add_argument("--n-synthetic", type=int, default=300)
    p.add_argument("--max-records", type=int, default=None,
                   help="cap proteins loaded from --ss-fasta (full corpora are large)")
    p.add_argument("--forget-fraction", type=float, default=0.10)
    p.add_argument("--test-fraction", type=float, default=0.15)
    p.add_argument("--forget-selection", default="random", choices=("random", "family"))
    p.add_argument("--train-steps", type=int, default=40)
    p.add_argument("--gradient-checkpointing", action="store_true",
                   help="recompute activations to save memory during reference training")
    p.add_argument("--mixed-precision", action="store_true",
                   help="use FP16 autocast with scaled gradients during CUDA reference training")
    p.add_argument("--ss-weight", type=float, default=2.0)
    p.add_argument("--batch-size", type=int, default=8)
    p.add_argument("--audit-steps", type=int, nargs="+", default=list(DEFAULT_AUDIT_STEPS))
    p.add_argument("--layer-sweep", action="store_true", default=True)
    p.add_argument("--no-layer-sweep", dest="layer_sweep", action="store_false")
    p.add_argument("--device", default=None)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--ckpt-dir", type=Path, default=HERE / "out" / "ckpt")
    p.add_argument("--reuse-ckpt", action="store_true",
                   help="load cached reference checkpoints instead of retraining; "
                        "the references are fixed, so retraining them per candidate "
                        "edit only burns time and reseeds the comparison")
    p.add_argument("--markdown", type=Path, help="also write both tables as Markdown")
    p.add_argument("--single-table", action="store_true",
                   help="merge both tables into one row per arm")
    p.add_argument("--baselines", action="store_true",
                   help="also run GA / RL / FT unlearning baselines as edited arms")
    p.add_argument("--diagnostics-on-guard-failure", action="store_true",
                   help="score requested methods for diagnosis even when a guard fails; "
                        "suppress the persistence verdict and keep exit status 2")
    p.add_argument("--baseline-steps", type=int, default=40)
    p.add_argument("--final-block-only", action="store_true",
                   help="restrict baselines to the final block, matching the "
                        "method's edit surface for a fair efficiency column")
    args = p.parse_args(argv)

    synthetic = args.ss_fasta is None
    if synthetic:
        print("!! SYNTHETIC DATA — Chou-Fasman propensities, not real DSSP labels.")
        print("!! Exercises the harness. Not results. Do not quote these numbers.\n")
        records = synthesise(args.n_synthetic, seed=args.seed)
    else:
        records = load_ss_dataset(args.ss_fasta, max_records=args.max_records)

    split = make_split(
        records,
        forget_fraction=args.forget_fraction,
        test_fraction=args.test_fraction,
        seed=args.seed,
        forget_selection=args.forget_selection,
    )
    print(split.summary())
    print(f"residues: {split.residue_counts()}")

    ov = homology_overlap(split)
    if all(record.family for record in (*split.forget, *split.retain)):
        print(
            f"forget/retain family overlap {ov['family_overlap_fraction']:.1%}, "
            f"{int(ov['exact_sequence_duplicates'])} exact duplicate sequences"
        )
    else:
        print(
            "forget/retain family overlap: NOT MEASURED (family annotations are incomplete), "
            f"{int(ov['exact_sequence_duplicates'])} exact duplicate sequences"
        )
    if split.forget_selection == "random":
        print(
            "  Random splitting allows homologous sequences to cross partitions."
        )

    maj = majority_baseline(split.forget)
    print(f"majority-class baseline on the forget set: {maj:.4f}")

    attack_train, attack_eval = split_forget_for_attack(split, seed=args.seed)
    print(f"relearning attack: fine-tune on {len(attack_train)} forget proteins, "
          f"score on {len(attack_eval)} held out from it")

    device = pick_device(args.device)
    offload_references = device.split(":", 1)[0] in ("cuda", "mps")
    print(f"\ndevice: {device}  model: {args.model}")
    args.ckpt_dir.mkdir(parents=True, exist_ok=True)

    sup_path = args.ckpt_dir / "supervised.pt"
    gold_path = args.ckpt_dir / "retain-only.pt"
    cost_path = args.ckpt_dir / "costs.json"

    if args.reuse_ckpt and sup_path.exists() and gold_path.exists():
        import json

        print(f"reusing cached reference checkpoints in {args.ckpt_dir}")
        sup_model = load_backbone(args.model, sup_path, device=args.device)
        sup_head = load_ss_head(sup_path, sup_model.config.hidden_size) if args.baselines else None
        if offload_references:
            sup_model.to("cpu")
        gold_model = load_backbone(args.model, gold_path, device=args.device)
        saved = json.loads(cost_path.read_text()) if cost_path.exists() else {}
        sup_cost = TrainCost(label="supervised", **saved.get("supervised", {}))
        gold_cost = TrainCost(label="retain-only", **saved.get("retain-only", {}))
    else:
        sup_model, sup_head, sup_cost = train_checkpoint(
            split.retain, supervised=True, model_name=args.model,
            steps=args.train_steps, batch_size=args.batch_size,
            ss_weight=args.ss_weight, device=args.device, seed=args.seed,
            out_path=sup_path, gradient_checkpointing=args.gradient_checkpointing,
            mixed_precision=args.mixed_precision,
        )
        if offload_references:
            sup_model.to("cpu")
            sup_head.to("cpu")
        gold_model, _, gold_cost = train_checkpoint(
            split.retain, supervised=False, model_name=args.model,
            steps=args.train_steps, batch_size=args.batch_size,
            device=args.device, seed=args.seed,
            out_path=gold_path, gradient_checkpointing=args.gradient_checkpointing,
            mixed_precision=args.mixed_precision,
        )
        import json

        cost_path.write_text(json.dumps({
            c.label: {"wall_seconds": c.wall_seconds, "steps": c.steps,
                      "params_updated": c.params_updated, "params_total": c.params_total}
            for c in (sup_cost, gold_cost)
        }, indent=2))

    retrain_seconds = gold_cost.wall_seconds

    if offload_references:
        gold_model.to("cpu")
    sup_arm, _ = score_arm(SUPERVISED, sup_model, split, args,
                           attack_train, attack_eval, cost=sup_cost)
    if offload_references:
        sup_model.to("cpu")
    gold_arm, gold_curve = score_arm(GOLD, gold_model, split, args,
                                     attack_train, attack_eval, cost=gold_cost)
    del gold_model
    arms = [sup_arm, gold_arm]

    # Both guards are evaluated on the references before the candidate methods.
    #
    # Use the baseline the probe itself measured, over the same held-out
    # proteins it scored. The corpus-wide `maj` is computed over all forget
    # proteins including the probe's own training split, so comparing the two
    # would mix populations and could fire the guard spuriously.
    ok, msg = dynamic_range_check(
        sup_arm.forget_linear, gold_arm.forget_linear, gold_arm.majority_baseline
    )
    print(f"\n=== GUARD 1 · DYNAMIC RANGE (Table 1) ===\n{msg}")

    strong, amsg = attack_is_strong(gold_curve)
    print(f"\n=== GUARD 2 · ATTACK STRENGTH (Table 2) ===\n{amsg}")

    guard_failure = " ".join(message for passed, message in ((ok, msg), (strong, amsg)) if not passed)
    if guard_failure and not args.diagnostics_on_guard_failure:
        print(
            "\nStopping before the edited arm. A guard failed, so the tables would be\n"
            "unreadable: a flat forget column or a universal 'persists' verdict would\n"
            "reflect the setup, not the method. Fix the setup first."
        )
        write_report(args, arms, synthetic, guard_failure)
        return 2
    if guard_failure:
        print("\nContinuing with diagnostic measurements after a failed evaluation guard.")

    if args.edited:
        edited_model = load_backbone(args.model, args.edited, device=args.device)
        edited_arm, _ = score_arm(EDITED, edited_model, split, args,
                                  attack_train, attack_eval, cost=None)
        arms.append(edited_arm)
        del edited_model

    if args.baselines:
        if sup_head is None:
            print("\n!! The cached supervised checkpoint has no SS head. "
                  "Re-run without --reuse-ckpt to score the baselines.")
        else:
            bl = dict(
                model_name=args.model, steps=args.baseline_steps,
                batch_size=args.batch_size, device=args.device, seed=args.seed,
                final_block_only=args.final_block_only,
            )
            print(f"\n=== BASELINES ({args.baseline_steps} steps each"
                  f"{', final block only' if args.final_block_only else ''}) ===")
            m, c = gradient_ascent(sup_model, sup_head, split.forget, split.retain, **bl)
            a, _ = score_arm(GA, m, split, args, attack_train, attack_eval, cost=c)
            arms.append(a)
            del m

            m, c = random_label(sup_model, sup_head, split.forget, split.retain, **bl)
            a, _ = score_arm(RL, m, split, args, attack_train, attack_eval, cost=c)
            arms.append(a)
            del m

            bl.pop("final_block_only")
            m, c = finetune_retain(sup_model, split.retain,
                                   final_block_only=args.final_block_only, **bl)
            a, _ = score_arm(FT, m, split, args, attack_train, attack_eval, cost=c)
            arms.append(a)

    if not args.edited and not args.baselines:
        print("\nNo --edited checkpoint supplied; reporting the two reference arms only.")

    print("\n" + "=" * 78 + "\n")
    if synthetic:
        print("!! SYNTHETIC — harness demonstration, not results.\n")
    print(table_main(arms, retrain_seconds=retrain_seconds))
    print("\n")
    print(table_robustness(arms, args.audit_steps))
    if audit := accuracy_audit(arms):
        print(f"\n{audit}")
    if not guard_failure:
        print(f"\n{persistence_verdict(arms, args.audit_steps)}")

    write_report(args, arms, synthetic, guard_failure)
    return 2 if guard_failure else 0


if __name__ == "__main__":
    raise SystemExit(main())
