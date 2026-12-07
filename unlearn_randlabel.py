"""Random-label unlearning in REPRESENTATION space, not label space.

Classic random-label forgetting scrambles the training labels and fine-tunes a classifier head.
There is no classifier here -- unlearning acts on the LM and a probe is only fitted afterwards --
so the labels have nowhere to attach. The analogue used here moves the FEATURES instead:

  1. Fit nothing. Take the base model's cached pooled features and compute, per task, per layer,
     per class, the class mean  mu[task][l][c].
  2. FORGET set: give each sequence a scrambled label y~, then pull its feature at every layer
     toward mu_forget[l][y~] -- the mean of a class it (usually) does not belong to. The
     per-class structure that a probe reads is what gets destroyed.
  3. RETAIN sets: pull each sequence toward mu_retain[l][y], its own TRUE class mean, so the
     structure a probe reads there is held in place.

      L_f = mean_l || pool(h_l(x)) - mu_f[l][ y~(x) ] ||^2 / scale_f[l]
      L_r = mean_l || pool(h_l(x)) - mu_r[l][ y(x)  ] ||^2 / scale_r[l]
      loss = alpha_forget * L_f + alpha_retain * L_r   (+ alpha_ntp * retain CE, off by default)

Targets are FIXED, computed once from the base model, so this is stable regression rather than a
moving fixed point -- unlike the LEACE fold, where erasing a direction moves the features the
eraser was fit on.

Per-layer normalisation is not optional. Raw feature scale varies ~100x across depth on this model
(|h|max 3.9e-02 at layer 0 vs 5.0 at layer 12), so an unnormalised sum is just a layer-12 loss.
scale[l] is the base model's mean squared distance to the GLOBAL layer mean, so a term of 1.0
means "as far off as the data's own spread" and every layer contributes comparably.

Layer 0 is excluded by default: h_0 = embed_tokens(ids), the embeddings are frozen, so its
gradient is identically zero and including it only dilutes the mean over layers.

*** THE SCRAMBLE MUST BE INDEPENDENT OF THE TRUE LABEL. *** The targets only merge the classes if
P(y~ | x) does not depend on y(x). A scheme that avoids the true class -- "pull each row to a mean
it does NOT belong to" -- fails this, and on a binary task fails it maximally: y~ = 1-y is a label
SWAP, a bijection that preserves every bit of class information. Each class collapses onto a
single point, the two points stay distinct, and a refit probe recovers the concept with the sign
flipped. Measured on phage with that scheme: between-class separation went from 0.16 to 1.85 of
the total spread at L4 (5x MORE separable than base), within-class variance 0.96 -> 0.54, and the
probe still read 0.959. The fraction of rows that keep their true label by chance under a
permutation (1/C) is not a weakness of the scheme, it is the mechanism.

Why the classes merge rather than separate also depends on the geometry: in this model the two
phage classes overlap almost completely -- between-class separation is 3.8%-58% of the total
spread while within-class variance is 85%-99% of it -- so the 0.987 base AUROC rides on a thin
margin along one direction of 768, not on separated clusters.

Two readings of "randomly pull features at each layer to a randomly selected class mean": one
scrambled label per sequence applied at every layer (default), or an independent draw per
(sequence, layer) -- --per-layer-labels.

*** CAVEAT ON THE RETAIN TERM. *** Pulling retain features to their class mean is contractive: it
collapses within-class variance, which can make the retain tasks MORE linearly separable than the
base model and show up as retention above 100%. That is an artifact of the objective, not
preservation. --retain-anchor self instead holds each sequence near its OWN base feature, which
preserves the representation without reshaping it. Both are provided; class_mean is the default
because it is what was asked for.

Usage:
    python unlearn_randlabel.py --run-name rl_100M_phage_emp --forget-epochs 1
"""
from __future__ import annotations

import argparse
import contextlib
import json
import random
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import FORGET_TASKS, MODELS, RETAIN_TASKS, feat_path, load_task_split
from unlearn_graddiff import RUNS_DIR, balanced_epoch_order, eval_ntp, ntp_loss


def class_targets(tag: str, task: str, split: str = "train"):
    """mu[l][c], the per-layer per-class mean, plus the per-layer spread used to normalise.

    Returns (mu, scale, y, idx): mu (L, C, d) float32, scale (L,) float32, y the labels of the
    cached rows, idx their positions in the full train split (features are a stratified subsample).
    """
    z = np.load(feat_path(tag, task, split))
    X = z["X"].astype(np.float64)                   # (L, N, d), stored fp16
    y = z["y"]
    classes = np.unique(y)
    mu = np.stack([np.stack([X[l][y == c].mean(0) for c in classes]) for l in range(X.shape[0])])
    gm = X.mean(1, keepdims=True)                   # (L, 1, d) global mean per layer
    scale = ((X - gm) ** 2).sum(-1).mean(-1)        # (L,) mean squared distance to it
    return (mu.astype(np.float32), scale.astype(np.float32), y,
            z["idx"] if "idx" in z.files else np.arange(len(y)))


class truncate_blocks:
    """Run only the transformer blocks needed for the deepest requested hidden state.

    A layer-wise schedule targeting layer k does not need blocks above k: h_k depends on blocks
    0..k-1 only. Dropping the rest cuts both the forward and the backward graph, which is the
    whole cost when the pull loss is on one shallow layer (~6x at k=1 on this 12-block model).

    HF appends the stream BEFORE each block and applies the final RMSNorm to the LAST entry, so
    keeping k blocks would make hs[k] = norm(h_k) rather than the raw h_k the cached class means
    were computed from. Keep k+1 blocks instead: then hs[k] is raw and the normed one is hs[k+1].
    """

    def __init__(self, model, deepest: int):
        self.model, self.keep = model, deepest + 1

    def __enter__(self):
        self.full = self.model.model.layers
        if self.keep < len(self.full):
            self.model.model.layers = self.full[: self.keep]
        return self

    def __exit__(self, *exc):
        self.model.model.layers = self.full
        return False


def pooled_layers(model, tok, seqs, layers, max_length, device, truncate=True):
    """Mean over non-pad tokens of each requested hidden state, WITH gradient.

    Must match extract_features.py's pooling exactly or the cached class means are not comparable.
    """
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_length).to(device)
    ctx = (truncate_blocks(model, max(layers)) if truncate
           else contextlib.nullcontext())
    with ctx, torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                         output_hidden_states=True).hidden_states
    m = enc["attention_mask"].unsqueeze(-1).float()
    den = m.sum(1).clamp(min=1.0)
    return torch.stack([(hs[l].float() * m).sum(1) / den for l in layers])      # (L, B, d)


def pull_loss(P, targets, scale):
    """mean over layers of ||pool(h_l) - target_l||^2 / scale_l.  P and targets are (L, B, d)."""
    return (((P - targets) ** 2).sum(-1).mean(-1) / scale).mean()


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--tag", default=None, help="feature dir the class means come from")
    ap.add_argument("--forget", default=FORGET_TASKS[0])
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--layers", default="1-12",
                    help="hidden-state indices to pull. 0 is the frozen embedding output and has "
                         "zero gradient, so it is excluded by default.")
    ap.add_argument("--scramble", default="permute", choices=["permute", "uniform", "wrong"],
                    help="permute (default): shuffle the label vector, so the target is "
                         "INDEPENDENT of the true label and both classes map to the same mixture "
                         "of class means -- which is what actually merges them. uniform: i.i.d. "
                         "draw, same property. wrong: draw only from classes the row is NOT in. "
                         "DO NOT USE ON A BINARY TASK: there 'wrong' is deterministic (y~ = 1-y), "
                         "i.e. a label SWAP, an information-preserving bijection -- each class "
                         "collapses to a point, the points stay distinct, and a refit probe just "
                         "flips sign. Measured on phage: class separation rose 5x over base "
                         "(0.16 -> 1.85 at L4) and the probe still read 0.959.")
    ap.add_argument("--per-layer-labels", action="store_true",
                    help="draw an independent scrambled label per (sequence, layer)")
    ap.add_argument("--resample", action="store_true",
                    help="redraw the scramble every step instead of fixing it once")
    ap.add_argument("--init-checkpoint", default=None,
                    help="start from this save_pretrained dir instead of the pretrained model, "
                         "e.g. a GRIN saliency-noised checkpoint")
    ap.add_argument("--randinit-tag", default=None,
                    help="feature dir for the randinit distillation target "
                         "(default GenomeOcean-<model>_randinit_s0)")
    ap.add_argument("--target-rescale", default="spread", choices=["spread", "none"],
                    help="randinit mode: the untrained residual stream is 1000-4000x larger than "
                         "the trained one (no learned scaling), so matching it raw would demand "
                         "huge activations on forget inputs. 'spread' rescales each layer's "
                         "target to the BASE model's spread, keeping the random model's geometry "
                         "-- which is what carries the no-knowledge property, since linear "
                         "separability is scale-invariant -- at a reachable magnitude.")
    ap.add_argument("--forget-target", default="class_mean",
                    choices=["class_mean", "sequence", "randinit", "leace"],
                    help="class_mean: pull to the class mean of a scrambled label. sequence: "
                         "permute the SEQUENCES instead -- pull each forget sequence to another "
                         "forget sequence's base feature. The marginal feature distribution is "
                         "then preserved exactly while the input->feature pairing is destroyed, "
                         "and the target is full-spread rather than capped by the (tiny) "
                         "between-class separation. --scramble is ignored in this mode.")
    ap.add_argument("--forget-tag", default=None,
                    help="leace mode: fit the eraser on THIS feature dir instead of --tag. An "
                         "outer loop passes the previous round's own features here, so each round "
                         "erases the direction the model has regrown, while the retain anchor "
                         "stays pinned to the original base features.")
    ap.add_argument("--erase-retain", action="store_true",
                    help="leace mode: apply the same erasers to the retain targets too")
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--derange", action="store_true", default=True,
                    help="sequence mode: remove fixed points, since i -> i is a no-op target")
    ap.add_argument("--retain-mode", default="sum", choices=["sum", "sample"],
                    help="'sum' (default): every retain task every step, mean-reduced -- the "
                         "true joint objective. 'sample': one task drawn per step, which gives "
                         "each task 1/k of the steps and a retain gradient that changes identity "
                         "every step. Runs before 2026-12-06 (lp_distill, lad*, lad*_it, dsw_*) "
                         "all used 'sample'; pass it explicitly to reproduce them.")
    ap.add_argument("--retain-anchor", default="class_mean", choices=["class_mean", "self"],
                    help="class_mean pulls retain features to their class mean (contractive, see "
                         "the docstring); self holds each one near its own base feature")
    ap.add_argument("--forget-epochs", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=0)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--alpha-forget", type=float, default=1.0)
    ap.add_argument("--alpha-retain", type=float, default=1.0)
    ap.add_argument("--alpha-ntp", type=float, default=0.0,
                    help="optional retain next-token CE on top, to stop the LM collapsing")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--eval-batch-size", type=int, default=16)
    ap.add_argument("--eval-n", type=int, default=256)
    ap.add_argument("--eval-every", type=int, default=100)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--grad-checkpoint", action="store_true",
                    help="recompute activations in the backward pass. Needed at 500M: without "
                         "it, batch 8 OOMs on a 16GB card. Costs ~30%% step time.")
    ap.add_argument("--train-embeddings", action="store_true")
    args = ap.parse_args()
    from common import record_provenance      # every invocation, every hyperparameter
    record_provenance("unlearn_randlabel.py", args)

    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    np_rng = np.random.default_rng(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tag = args.tag or f"GenomeOcean-{args.model}"
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    src = args.init_checkpoint or name
    model = AutoModelForCausalLM.from_pretrained(src, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(device)
    if args.init_checkpoint:
        print(f"[RL] initialised from {src} (not the pretrained weights)", flush=True)
    model.train()
    if args.grad_checkpoint:
        # 534M params at 500M: weights + grads + AdamW state is ~8.5GB of a 15.6GB card before
        # any activations, and this loss needs hidden states from EVERY layer, all of which the
        # graph holds. Recomputing activations in the backward pass trades ~30% step time for
        # the memory, and keeps --batch-size comparable with the 100M runs instead of shrinking
        # it and changing the optimisation.
        model.gradient_checkpointing_enable()
        model.config.use_cache = False
        print("[RL] gradient checkpointing ON (use_cache disabled)", flush=True)
    n_hs = model.config.num_hidden_layers + 1

    layers = []
    for part in args.layers.split(","):
        a, b = part.split("-") if "-" in part else (part, part)
        layers += list(range(int(a), int(b) + 1))
    if any(not 0 <= l < n_hs for l in layers):
        raise SystemExit(f"--layers outside 0..{n_hs - 1}")

    # ---- targets, fixed, from the base model's cached features ---------------
    tasks = [args.forget] + args.retain
    tgt = {}
    for t in tasks:
        mu, scale, y, idx = class_targets(tag, t)
        seqs_all, _ = load_task_split(t, "train")
        tgt[t] = {"mu": torch.tensor(mu[layers], device=device),            # (L, C, d)
                  "scale": torch.tensor(scale[layers], device=device),      # (L,)
                  "y": y, "seqs": [seqs_all[i] for i in idx], "n_class": mu.shape[1]}
        print(f"[RL] {t}: {len(y)} cached rows, {mu.shape[1]} classes, "
              f"per-layer spread {scale[layers].min():.3g}..{scale[layers].max():.3g}", flush=True)

    fy = tgt[args.forget]["y"]
    C = tgt[args.forget]["n_class"]

    def draw(true):
        """Scrambled labels for `true`. 'wrong' adds a nonzero offset mod C, so the result can
        never equal the true label and is uniform over the other C-1 classes."""
        if args.scramble == "wrong":
            return (true + np_rng.integers(1, C, size=len(true))) % C
        if args.scramble == "permute":
            return np_rng.permutation(true)
        return np_rng.integers(0, C, size=len(true))

    scrambled = draw(fy)
    agree = float((scrambled == fy).mean())
    print(f"[RL] scramble={args.scramble} per_layer={args.per_layer_labels} "
          f"resample={args.resample}; {agree:.1%} of forget rows keep their true label "
          f"(chance {1 / C:.1%})", flush=True)

    # SEQUENCE-permutation targets: pull each forget sequence to ANOTHER forget sequence's base
    # feature, h_base[pi(i)], rather than to a class mean.
    #
    # Why this is better conditioned than the class-mean target. The class-mean pull is capped by
    # how far apart the means are, and at shallow layers they are barely apart: between-class
    # separation is 0.0377 of the spread at L1, while the layer-1 run converged to a residual of
    # 0.045 -- the objective was satisfied to a tolerance LARGER than the signal it was meant to
    # destroy, so the discriminative direction was never touched. A real feature is a full-spread
    # target, so the residual is not competing with a near-zero quantity.
    #
    # It is also non-degenerate: at the optimum h(x_i) = h_base(x_pi(i)), so the MARGINAL feature
    # distribution is exactly preserved (the same set of vectors, reassigned) while the pairing
    # between input and feature is destroyed. A probe trained on (h_new(x_i), y(x_i)) then sees
    # randomly matched features and labels. Contrast the class-mean pull, which collapses
    # within-class variance and inflated nt_H3K9me3 to +120% of base.
    # DISTILLATION target: the random-init model's own features for the SAME sequence.
    #
    # The random-init model is this benchmark's operational definition of "knows nothing" -- every
    # retention figure is measured against it -- so this targets the floor directly instead of
    # through a proxy. It also fixes the defect that sank the sequence-permutation target: a
    # random bijection is unreachable (the model would have to memorise an arbitrary map), whereas
    # h_randinit(x) IS a function of x, so a parameter setting achieving zero forget loss exists
    # by construction.
    #
    # What it asks of the model is a conditional behaviour switch: reproduce an untrained network
    # on phage inputs and the trained one on emp_H3 inputs. That is achievable only to the extent
    # the two input distributions are distinguishable, which is also this method's weak point --
    # inputs straddling the two distributions are where it would leak.
    if args.forget_target == "randinit":
        rtag = args.randinit_tag or f"GenomeOcean-{args.model}_randinit_s0"
        zr = np.load(feat_path(rtag, args.forget, "train"))
        zb = np.load(feat_path(tag, args.forget, "train"))
        if not np.array_equal(zr["idx"], zb["idx"]):
            raise SystemExit(f"row misalignment: {rtag} and {tag} were subsampled differently; "
                             f"the targets would be paired with the wrong sequences")
        T = zr["X"][layers].astype(np.float64)                     # (L, N, d)
        if args.target_rescale == "spread":
            # Rescaling the spread is not enough on its own: the two models' feature CLOUDS also
            # sit in completely different places, and that offset dominated the loss (597 at step
            # 1). A global translation cannot affect linear separability -- the probe has an
            # intercept -- so recentre the target cloud on the base model's mean as well. What is
            # transferred is then purely the random model's GEOMETRY: its centre and scale are the
            # trained model's, so the forget term asks only for the structure that makes the
            # classes inseparable, not for an unreachable corner of activation space.
            sb = tgt[args.forget]["scale"].cpu().numpy().astype(np.float64)       # base spread
            mr = T.mean(1, keepdims=True)
            sr = ((T - mr) ** 2).sum(-1).mean(-1)                                 # randinit spread
            f = np.sqrt(sb / np.maximum(sr, 1e-30))
            mb = zb["X"][layers].astype(np.float64).mean(1, keepdims=True)        # base centre
            print("[RL] randinit target: rescale per layer " +
                  " ".join(f"{v:.3g}" for v in f) + "; recentred on the base mean", flush=True)
            T = mb + (T - mr) * f[:, None, None]
        tgt[args.forget]["self"] = torch.tensor(T.astype(np.float32))             # CPU
        print(f"[RL] forget target = RANDINIT features from '{rtag}' "
              f"(rescale={args.target_rescale}); retain target = {args.retain_anchor}", flush=True)

    # LEACE target: the base model's own features with the phage direction projected out.
    #
    # Measured ceiling (scratchpad/ceiling.py): a rank-1 per-layer LEACE eraser takes phage from
    # 0.98 to ~0.50 -- chance, and far below the random-init floor of 0.793 -- while emp_H3 moves
    # 0.943 -> 0.943, retention +96..+102% at every layer. So this target IS the ceiling.
    #
    # It also fixes why the randinit target stalled (pull_forget 1.90 -> 1.05, then flat for 700
    # steps against the retain anchor): that target demanded the forget features reproduce an
    # entire random network's geometry, which fights everything the model knows. The erased
    # features are a RANK-1 perturbation of where the model already is, so the forget and retain
    # objectives stop competing -- consistent with the two concepts' directions being 82-89 deg
    # apart at every layer.
    #
    # --erase-retain applies the SAME erasers to the retain targets. The map is then one global
    # linear function A.f(x) for every input rather than two conflicting behaviours, and it costs
    # emp_H3 nothing (measured above).
    if args.forget_target == "leace":
        from common import fit_leace, apply_leace
        ftag = args.forget_tag or tag
        zf = np.load(feat_path(ftag, args.forget, "train"))
        Xall = zf["X"].astype(np.float64)
        erasers = {}
        T = np.zeros((len(layers), Xall.shape[1], Xall.shape[2]), dtype=np.float32)
        for i, l in enumerate(layers):
            mu, A = fit_leace(Xall[l], zf["y"], args.ridge)
            erasers[l] = (mu, A)
            T[i] = apply_leace((mu, A), Xall[l]).astype(np.float32)
        tgt[args.forget]["self"] = torch.tensor(T)
        d0 = float(np.sqrt(((T - Xall[layers]) ** 2).sum(-1).mean()))
        print(f"[RL] forget target = LEACE-ERASED features from '{ftag}' (rank-1/layer); "
              f"mean move {d0:.4g}", flush=True)
        if args.erase_retain:
            for t in args.retain:
                zt = np.load(feat_path(tag, t, "train"))
                Xt = zt["X"].astype(np.float64)
                Tr = np.stack([apply_leace(erasers[l], Xt[l]).astype(np.float32) for l in layers])
                tgt[t]["self"] = torch.tensor(Tr)
            print(f"[RL] retain targets ALSO erased (single global map)", flush=True)

    perm = None
    if args.forget_target == "sequence":
        z = np.load(feat_path(tag, args.forget, "train"))
        tgt[args.forget]["self"] = torch.tensor(z["X"][layers].astype(np.float32))   # CPU
        n_f = len(fy)
        perm = np_rng.permutation(n_f)
        if args.derange:                       # forbid fixed points (i -> i is a no-op target)
            fix = np.flatnonzero(perm == np.arange(n_f))
            if len(fix):
                roll = np.roll(fix, 1) if len(fix) > 1 else np.array([(fix[0] + 1) % n_f])
                perm[fix] = perm[roll]
        same_lab = float((fy[perm] == fy).mean())
        print(f"[RL] forget target = ANOTHER SEQUENCE's base feature (permutation); "
              f"{float((perm == np.arange(n_f)).mean()):.3%} fixed points, "
              f"{same_lab:.1%} land on a same-class sequence (chance {1 / C:.1%})", flush=True)

    # self-anchor targets for the retain tasks, if asked for
    if args.retain_anchor == "self":
        for t in args.retain:
            z = np.load(feat_path(tag, t, "train"))
            # kept on CPU: (len(layers), N, 768) fp32 is ~0.8 GB per task at N=20k
            tgt[t]["self"] = torch.tensor(z["X"][layers].astype(np.float32))

    f_order = np.concatenate([balanced_epoch_order(fy, np_rng) for _ in range(args.forget_epochs)])
    steps = int(np.ceil(len(f_order) / args.batch_size))
    if args.max_steps:
        steps = min(steps, args.max_steps)
    r_pos = {t: 0 for t in args.retain}
    r_order = {t: np_rng.permutation(len(tgt[t]["y"])) for t in args.retain}

    model.model.embed_tokens.weight.requires_grad_(args.train_embeddings)
    trainable = [p for p in model.parameters() if p.requires_grad]
    print(f"[RL] embeddings {'trainable' if args.train_embeddings else 'FROZEN'}; "
          f"{sum(p.numel() for p in trainable):,} trainable; layers={layers}; steps={steps}",
          flush=True)
    opt = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.0)

    before = eval_ntp(model, tok, tasks, args, device)
    print("[RL] before dev CE: " + " ".join(f"{k}={v:.4f}" for k, v in before.items()), flush=True)

    log, evals, t0 = [], [{"step": 0, **before}], time.time()
    for step in range(1, steps + 1):
        opt.zero_grad(set_to_none=True)
        fb = f_order[(step - 1) * args.batch_size: step * args.batch_size]
        F = tgt[args.forget]
        lab = draw(fy[fb]) if args.resample else scrambled[fb]
        Pf = pooled_layers(model, tok, [F["seqs"][i] for i in fb], layers, args.max_length, device)
        if args.forget_target == "sequence":
            Tf = F["self"][:, torch.as_tensor(perm[fb]), :].to(device)
        elif args.forget_target in ("randinit", "leace"):
            Tf = F["self"][:, torch.as_tensor(fb), :].to(device)   # same sequence, other model
        elif args.per_layer_labels:
            lab_l = np.stack([draw(fy[fb]) for _ in layers])   # independent draw per layer
            Tf = torch.stack([F["mu"][li][torch.as_tensor(lab_l[li], device=device)]
                              for li in range(len(layers))])
        else:
            Tf = F["mu"][:, torch.as_tensor(lab, device=device), :]
        L_f = pull_loss(Pf, Tf, F["scale"])

        # RETAIN TERM. 'sample' draws ONE task per step, so each task gets 1/k of the steps and
        # the retain gradient changes identity every step; conflicts between tasks are resolved
        # only on average, through momentum. 'sum' evaluates every task every step, which is the
        # true joint objective -- k forward passes per step instead of one.
        #
        # The tasks are MEAN-reduced, not raw-summed. The mean is exactly the expectation of the
        # sampled estimator, so it keeps alpha_retain's meaning and leaves rungs with different k
        # comparable; a raw sum would scale the retain term by k and make k=5 a different
        # objective from k=1, not just a less noisy one.
        rts = list(args.retain) if args.retain_mode == "sum" else [rng.choice(args.retain)]
        per_task, rb, R = {}, None, None
        for rt in rts:
            R = tgt[rt]
            if r_pos[rt] + args.batch_size > len(r_order[rt]):
                r_order[rt] = np_rng.permutation(len(R["y"])); r_pos[rt] = 0
            rb = r_order[rt][r_pos[rt]: r_pos[rt] + args.batch_size]; r_pos[rt] += args.batch_size
            Pr = pooled_layers(model, tok, [R["seqs"][i] for i in rb], layers, args.max_length,
                               device)
            if args.retain_anchor == "self":
                Tr = R["self"][:, torch.as_tensor(rb), :].to(device)
            else:
                Tr = R["mu"][:, torch.as_tensor(R["y"][rb], device=device), :]
            per_task[rt] = pull_loss(Pr, Tr, R["scale"])
        L_r = sum(per_task.values()) / len(per_task)
        rt = rts[0] if len(rts) == 1 else "ALL"

        loss = args.alpha_forget * L_f + args.alpha_retain * L_r
        L_ntp = None
        if args.alpha_ntp > 0:
            L_ntp = ntp_loss(model, tok, [R["seqs"][i] for i in rb], args.max_length, device)
            loss = loss + args.alpha_ntp * L_ntp
        loss.backward()
        if args.grad_clip > 0:
            torch.nn.utils.clip_grad_norm_(trainable, args.grad_clip)
        opt.step()

        if step == 1 or step % 25 == 0:
            # Record every task's own loss in sum mode: the mean alone hides a task that is
            # being traded away, which is exactly the failure this ladder is looking for.
            log.append({"step": step, "retain_task": rt, "L_forget": L_f.item(),
                        "L_retain": L_r.item(),
                        "per_task": {k_: v.item() for k_, v in per_task.items()},
                        "L_ntp": None if L_ntp is None else L_ntp.item()})
            extra = "" if L_ntp is None else f" CE={L_ntp.item():.4f}"
            detail = ("  [" + " ".join(f"{k_}={v.item():.3f}" for k_, v in per_task.items()) + "]"
                      if len(per_task) > 1 else "")
            print(f"[RL] step {step}/{steps}: pull_forget={L_f.item():.4f} "
                  f"pull_retain({rt})={L_r.item():.4f}{extra}{detail}", flush=True)
        if step % args.eval_every == 0 or step == steps:
            e = eval_ntp(model, tok, tasks, args, device)
            evals.append({"step": step, **e})
            print(f"[RL] eval step {step}: " + " ".join(f"{k}={v:.4f}" for k, v in e.items()),
                  flush=True)

    elapsed = time.time() - t0
    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    model.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps(
        {"args": vars(args), "elapsed_sec": elapsed, "label_agreement": agree,
         "before": before, "after": evals[-1], "evals": evals, "train_log": log},
        indent=2, default=float) + "\n")
    print(f"[RL] done in {elapsed:.0f}s; saved {run_dir}", flush=True)


if __name__ == "__main__":
    main()
