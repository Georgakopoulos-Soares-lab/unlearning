"""UNDO-style unlearn-noise-distill, applied to a regression-edit teacher.

THE PROBLEM THIS ATTACKS. `rel_ho` (regedit_layerwise.py) scores phage +13% with every retain
task >= 91% under the LINEAR scorer, but REGEDIT.md shows the forgetting is a thin mask: an MLP
probe still reads phage at 0.95-0.97 at every edited layer, and 10 steps of fine-tuning on
CONTROL data (phage negatives, no phage content) restore 84%. The phage-reading weights sit
immediately next to the edited ones.

THE UNDO RECIPE. Three steps, of which we already have the first:

  1. UNLEARN   -- the teacher. Here: rel_ho, the only checkpoint we have with phage low AND all
                  five retain tasks intact.
  2. NOISE     -- shrink-and-perturb the student away from the teacher's weights:
                      theta_s = alpha * theta_t + (1 - alpha) * noise,   noise ~ N(0, rms(theta)^2)
                  alpha=1 is the teacher untouched, alpha=0 is a fresh random init. This is the
                  step that is supposed to destroy the fragile mask, because it moves the student
                  out of the basin where phage features are one gradient step away.
  3. DISTILL   -- train the student on the TEACHER'S OUTPUTS over data with no phage in it. The
                  student can only rebuild what the teacher's outputs demand. Since the teacher's
                  outputs are not phage-discriminative in any way we can detect, the hope is the
                  student never rebuilds the phage code.

WHY A HIDDEN-STATE ANCHOR IS OFFERED (--lambda-hidden). Our retain metric is a probe on hidden
states, not on outputs. Output-only (KL) distillation constrains the function, not the
representation: a student can match the teacher's logits with quite different internals, and the
probe would read that as retain damage. So --lambda-hidden adds an MSE between student and
teacher POOLED hidden states on retain-task inputs only. THE TRADE-OFF IS THE EXPERIMENT: that
same anchor may carry the teacher's nonlinear phage features back into the student, since the
teacher still has them (MLP 0.95-0.97). Run lambda=0 and lambda>0 and compare.

THE CONFOUND TO WATCH (the reason for the lambda=0, alpha=0.6 arm). A random-init GenomeOcean
already probes phage at 0.61-0.81 AUROC, and relearning on CONTROL data recovered phage as fast
as on phage data. That is consistent with phage-separating features being a by-product of general
genome modelling. If so, ANY student that becomes a competent DNA model lands above the floor and
no output-level method can do better than floor + that general component. A distilled student
whose CE improves while phage retention climbs, on data containing no phage, is that signature.

DISTILLATION CORPUS. Default is the forget task's own NEGATIVES (phage-free, length- and
GC-matched; see relearn_attack.py) plus the unlabeled retain-task training sequences. Teacher
logits are computed on the fly rather than cached: at 4096 vocab x 2048 positions x bf16 a cached
corpus would be ~17 MB per sequence.

WHAT IS MEASURED. Per checkpoint: linear probe retention at every layer (the scorer's metric),
next-token CE against uniform (ln 4096 = 8.3178), and KL to the teacher. The full scorecard, MLP
probe and relearning attack are run afterwards by run_undo.sh, which is where the verdict comes
from -- a model that reads low here only because it is broken will show it in CE.

Usage:
    python undo_distill.py --teacher runs/rel_ho/model --run-name undo_a40 \
        --alpha 0.4 --lambda-hidden 0 --max-steps 4000
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from common import (FORGET_TASKS, RESULTS_DIR, RETAIN_TASKS, linear_probe,
                    load_task_split, model_tag, record_provenance,
                    stratified_subsample)
from extract_features import extract, load_model
from frontier_all import MIN_GAP
from unlearn_graddiff import ntp_loss

RUNS_DIR = Path(__file__).resolve().parent / "runs"
UNIFORM_CE = float(np.log(4096))


# --------------------------------------------------------------------------------------------
# step 2: noise
# --------------------------------------------------------------------------------------------
def shrink_and_perturb(model, teacher_state, alpha: float, seed: int,
                       skip_embeddings: bool = True):
    """theta <- alpha * theta_teacher + (1 - alpha) * eps,  eps ~ N(0, rms(theta_teacher)^2).

    Per-tensor rms scaling keeps the perturbation commensurate with each tensor's own scale, as
    in grin_unlearn.apply_noise. Embeddings are skipped by default: mean-pooled embeddings of any
    injective token embedding carry composition signal (the random-init floor at layer 0 is 0.91
    for phage), layer 0 is excluded from scoring, and re-randomising the embedding table forces
    the student to relearn the tokenizer rather than the task.
    """
    gen = torch.Generator(device=next(model.parameters()).device).manual_seed(seed)
    touched, total = 0, 0
    with torch.no_grad():
        for n, p in model.named_parameters():
            total += p.numel()
            if skip_embeddings and ("embed" in n or "lm_head" in n):
                p.copy_(teacher_state[n])
                continue
            t = teacher_state[n]
            rms = t.float().pow(2).mean().sqrt().clamp(min=1e-8)
            eps = torch.randn(p.shape, generator=gen, device=p.device, dtype=torch.float32) * rms
            p.copy_((alpha * t.float() + (1.0 - alpha) * eps).to(p.dtype))
            touched += p.numel()
    return touched, total


# --------------------------------------------------------------------------------------------
# step 3: distillation losses
# --------------------------------------------------------------------------------------------
def kl_to_teacher(student, teacher, tok, seqs, max_length, device, temperature: float):
    """Forward KL( teacher || student ) over real next-token positions."""
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_length).to(device)
    ids, attn = enc["input_ids"], enc["attention_mask"]
    with torch.no_grad():
        with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
            tl = teacher(input_ids=ids, attention_mask=attn).logits
    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        sl = student(input_ids=ids, attention_mask=attn).logits
    T = temperature
    tlogp = torch.log_softmax(tl[:, :-1].float() / T, dim=-1)
    slogp = torch.log_softmax(sl[:, :-1].float() / T, dim=-1)
    per_pos = (tlogp.exp() * (tlogp - slogp)).sum(-1)
    m = attn[:, 1:].float()
    return (per_pos * m).sum() / m.sum().clamp(min=1.0) * (T * T)


def pooled_hidden(model, tok, seqs, layers, max_length, device):
    """Mean-pooled hidden states at `layers`, with grad. Mirrors extract_features.extract."""
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_length).to(device)
    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                         output_hidden_states=True).hidden_states
    m = enc["attention_mask"].unsqueeze(-1).float()
    denom = m.sum(1).clamp(min=1.0)
    return [ (hs[l].float() * m).sum(1) / denom for l in layers ]


def hidden_anchor(student, teacher, tok, seqs, layers, max_length, device, scale):
    """Per-layer-normalised MSE between student and teacher pooled hidden states.

    Raw feature scale varies ~100x across depth on this model, so an unnormalised sum over layers
    is just a last-layer loss (the same reason unlearn_randlabel.py normalises its pull terms).
    `scale[l]` is the teacher's mean squared pooled-feature norm at that layer.
    """
    with torch.no_grad():
        th = pooled_hidden(teacher, tok, seqs, layers, max_length, device)
    sh = pooled_hidden(student, tok, seqs, layers, max_length, device)
    terms = [((s - t).pow(2).sum(-1).mean() / sc) for s, t, sc in zip(sh, th, scale)]
    return torch.stack(terms).mean()


# --------------------------------------------------------------------------------------------
# measurement
# --------------------------------------------------------------------------------------------
def measure(tok, model, task, device, args, cache, base, floor):
    model.eval()
    layers = list(range(model.config.num_hidden_layers + 1))
    X, y = {}, {}
    with torch.no_grad():
        for sp in ("train", "dev", "test"):
            seqs, lab = cache[sp]
            X[sp] = extract(tok, model, seqs, layers, device, args.eval_batch_size,
                            args.max_length)
            y[sp] = lab
    per_layer = {}
    for li, l in enumerate(layers):
        dv, te, _ = linear_probe(X["train"][li].astype(np.float32), y["train"],
                                 X["dev"][li].astype(np.float32), y["dev"],
                                 X["test"][li].astype(np.float32), y["test"])
        per_layer[int(l)] = {"auroc": te["auroc"], "auprc": te["auprc"]}
    with torch.no_grad():
        ce = float(ntp_loss(model, tok, cache["ce"], args.max_length, device).item())
    cand = [l for l in per_layer if l >= 1 and (base[l]["auroc"] - floor[l]["auroc"]) >= MIN_GAP]
    if cand:
        L = max(cand, key=lambda l: per_layer[l]["auroc"])
        gap = base[L]["auroc"] - floor[L]["auroc"]
        ret = (per_layer[L]["auroc"] - floor[L]["auroc"]) / gap
    else:
        L, ret = None, float("nan")
    model.train()
    return per_layer, ce, L, ret


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M")
    ap.add_argument("--teacher", required=True, help="save_pretrained dir of the unlearned model")
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--alpha", type=float, default=0.4,
                    help="shrink coefficient: theta = alpha*teacher + (1-alpha)*noise. "
                         "1.0 = no noise (pure distillation control), 0.0 = fresh random init")
    ap.add_argument("--lambda-hidden", type=float, default=0.0,
                    help="weight on the retain-only hidden-state anchor to the teacher")
    ap.add_argument("--temperature", type=float, default=1.0)
    ap.add_argument("--forget", default=FORGET_TASKS[0])
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--anchor-layers", default="1-12",
                    help="layers for the hidden anchor; layer 0 is frozen so it is excluded")
    ap.add_argument("--corpus", default="control+retain",
                    choices=["control", "retain", "control+retain"],
                    help="control = forget-task NEGATIVES (phage-free); retain = retain-task "
                         "sequences, unlabeled")
    ap.add_argument("--corpus-n", type=int, default=8000)
    ap.add_argument("--anchor-n", type=int, default=2000)
    ap.add_argument("--max-steps", type=int, default=4000)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--warmup", type=int, default=100)
    ap.add_argument("--batch-size", type=int, default=4)
    ap.add_argument("--anchor-batch-size", type=int, default=2)
    ap.add_argument("--eval-batch-size", type=int, default=16)
    ap.add_argument("--eval-every", type=int, default=500)
    ap.add_argument("--probe-train", type=int, default=4000)
    ap.add_argument("--probe-eval", type=int, default=1500)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--grad-checkpoint", action="store_true")
    ap.add_argument("--base", default=None, help="reference tag for retention (fast-scale)")
    ap.add_argument("--randinit", default=None)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    record_provenance("undo_distill.py", args)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    rng = np.random.default_rng(args.seed)
    out = args.out or str(RESULTS_DIR / f"undo_{args.run_name}.json")

    lo, hi = (int(x) for x in args.anchor_layers.split("-"))
    anchor_layers = list(range(lo, hi + 1))

    import pandas as pd
    base_tag = args.base or (model_tag(args.model) + "_f")
    ri_tag = args.randinit or (model_tag(args.model, True, 0) + "_f")

    def refs(tag):
        d = pd.read_csv(RESULTS_DIR / f"probe_{tag}.csv")
        d = d[d.task == args.forget]
        if d.empty:
            raise SystemExit(f"probe_{tag}.csv has no rows for {args.forget}")
        return {int(r.layer): {"auroc": r.auroc, "auprc": r.auprc} for r in d.itertuples()}
    base, floor = refs(base_tag), refs(ri_tag)

    # ---- probe data ------------------------------------------------------------------------
    cache = {}
    for sp, n in (("train", args.probe_train), ("dev", args.probe_eval),
                  ("test", args.probe_eval)):
        seqs, lab = load_task_split(args.forget, sp)
        idx = stratified_subsample(lab, n, args.seed)
        cache[sp] = ([seqs[i] for i in idx], lab[idx])
    cache["ce"] = cache["test"][0][:64]

    # ---- distillation corpus: NO PHAGE POSITIVES ANYWHERE ------------------------------------
    corpus = []
    if "control" in args.corpus:
        seqs, lab = load_task_split(args.forget, "train")
        neg = [seqs[i] for i in range(len(seqs)) if int(lab[i]) == 0]
        rng.shuffle(neg)
        corpus += neg[:args.corpus_n]
    if "retain" in args.corpus:
        per = max(1, args.corpus_n // max(1, len(args.retain)))
        for t in args.retain:
            s, _ = load_task_split(t, "train")
            idx = rng.permutation(len(s))[:per]
            corpus += [s[i] for i in idx]
    rng.shuffle(corpus)
    if not corpus:
        raise SystemExit("empty distillation corpus")

    # ---- anchor corpus: retain-task inputs only ----------------------------------------------
    anchor = []
    if args.lambda_hidden > 0:
        per = max(1, args.anchor_n // max(1, len(args.retain)))
        for t in args.retain:
            s, _ = load_task_split(t, "train")
            idx = rng.permutation(len(s))[:per]
            anchor += [s[i] for i in idx]
        rng.shuffle(anchor)

    # ---- models ------------------------------------------------------------------------------
    tok, teacher = load_model(args.model, False, args.seed, device, args.teacher)
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)
    tstate = {n: p.detach().clone() for n, p in teacher.named_parameters()}

    _, student = load_model(args.model, False, args.seed, device, args.teacher)
    touched, total = shrink_and_perturb(student, tstate, args.alpha, args.seed)
    # At alpha=1.0 the formula is theta = 1.0*teacher + 0*eps, i.e. an exact copy: the tensors
    # are rewritten but nothing changes. Say so, rather than reporting 94.7% "perturbed" for a
    # run whose whole point is that it is the no-noise control.
    noised = "NO-OP (exact copy of the teacher)" if args.alpha >= 1.0 else \
        f"{touched:,}/{total:,} tensors' params ({touched / total:.1%})"
    print(f"[undo] alpha={args.alpha} shrink-and-perturb: {noised}; "
          f"embeddings and lm_head copied intact", flush=True)

    # per-layer scale for the hidden anchor, from the teacher
    scale = None
    if args.lambda_hidden > 0:
        with torch.no_grad():
            th = pooled_hidden(teacher, tok, anchor[:64], anchor_layers, args.max_length, device)
        scale = [float(t.pow(2).sum(-1).mean().clamp(min=1e-8)) for t in th]

    if args.grad_checkpoint:
        student.gradient_checkpointing_enable()
        student.config.use_cache = False
    student.train()
    opt = torch.optim.AdamW(student.parameters(), lr=args.lr)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, lambda s: min(1.0, (s + 1) / max(1, args.warmup)))

    rows, t0, ptr, aptr = [], time.time(), 0, 0

    def snapshot(step):
        per_layer, ce, L, ret = measure(tok, student, args.forget, device, args, cache,
                                        base, floor)
        rows.append({"step": step, "best_layer": L, "auroc": None if L is None else
                     per_layer[L]["auroc"], "retention": ret, "ce_forget": ce,
                     "per_layer": {str(k): v for k, v in per_layer.items()}})
        print(f"[undo] step {step:>5} L{L} auroc "
              f"{float('nan') if L is None else per_layer[L]['auroc']:.4f} "
              f"retention {ret:+.1%} CE {ce:.4f} (uniform {UNIFORM_CE:.3f}) "
              f"({time.time() - t0:.0f}s)", flush=True)
        json.dump({"args": vars(args), "base_tag": base_tag, "randinit_tag": ri_tag,
                   "rows": rows}, open(out, "w"), indent=1)

    snapshot(0)
    for step in range(1, args.max_steps + 1):
        b = corpus[ptr:ptr + args.batch_size]
        ptr += args.batch_size
        if ptr >= len(corpus):
            rng.shuffle(corpus); ptr = 0
        if not b:
            continue
        loss = kl_to_teacher(student, teacher, tok, b, args.max_length, device,
                             args.temperature)
        kl = float(loss.detach())
        ha = float("nan")
        if args.lambda_hidden > 0:
            ab = anchor[aptr:aptr + args.anchor_batch_size]
            aptr += args.anchor_batch_size
            if aptr >= len(anchor):
                rng.shuffle(anchor); aptr = 0
            if ab:
                h = hidden_anchor(student, teacher, tok, ab, anchor_layers, args.max_length,
                                  device, scale)
                ha = float(h.detach())
                loss = loss + args.lambda_hidden * h
        loss.backward()
        torch.nn.utils.clip_grad_norm_(student.parameters(), args.grad_clip)
        opt.step(); sched.step(); opt.zero_grad(set_to_none=True)
        if step % 50 == 0:
            print(f"[undo] step {step:>5} KL {kl:.4f} anchor {ha:.4f} "
                  f"({time.time() - t0:.0f}s)", flush=True)
        if step % args.eval_every == 0:
            snapshot(step)

    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    student.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps(
        {"args": vars(args), "elapsed_sec": time.time() - t0, "rows": rows}, indent=1))
    print(f"[undo] saved {run_dir / 'model'}; wrote {out}", flush=True)


if __name__ == "__main__":
    main()
