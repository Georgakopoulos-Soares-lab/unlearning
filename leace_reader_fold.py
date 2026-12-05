"""Fold a LEACE eraser DOWNSTREAM, into the tensors that READ the residual stream.

leace_fold.py folds A backward, into the writers (embed_tokens, o_proj, down_proj). That changes
what the stream CONTAINS, which is what a linear probe measures, but it is self-referential: the
blocks below the target then read a different stream, so the features A was fit on move, and the
fixed-point iteration oscillates (L1/L2/L3 each hit the --max-inner cap in leace_progressive).

The downstream fold has the opposite character. Block i reads the stream through an RMSNorm:

    x_i = RMSNorm_i(h_i) = g_i * h_i / rms(h_i)          (g_i elementwise, no bias in Mistral)
    then q/k/v_proj @ x_i   and   gate/up_proj @ x_i

Folding A into those projections leaves every writer alone, so h_i is bit-for-bit the base model's
h_i and the eraser stays valid for the features it was fit on. No feedback, no fixed point.

*** THE NAIVE FOLD W <- W @ A IS WRONG. *** It applies A in the post-gain basis:

    (W A) x = W A diag(g) h / rms(h)        -- A acting on diag(g) h

What we want is A applied to the STREAM, before the norm touches it:

    W RMSNorm(A h) = W diag(g) A h / rms(A h)

Those agree iff A commutes with diag(g), which it does not. Conjugating by the gain fixes it:

    Atil = diag(g) A diag(g)^-1    =>    (W Atil) x = W diag(g) A h / rms(h)

which is the target up to the scalar rms(A h) vs rms(h) -- i.e. A is applied in the right basis,
with the original scale. (All 24 gains here are in [0.148, 0.571], so diag(g)^-1 is well posed.)
--naive-reader switches the conjugation off to measure what it costs.

*** WHAT THIS CANNOT DO. *** A downstream fold does not remove the concept from the stream. The
residual skip carries h_l forward unchanged into every deeper layer and is an identity path with
no weight on it to fold into, so a probe on any h_j, j >= l, still sees the direction at full
strength. There is NO weight-only edit that reproduces a hook `h_l <- A h_l` for l > 0: the
blocks below l would have to both keep reading the original stream and write into an erased one.
l = 0 is the single exception, because nothing sits below the embedding table -- which is exactly
why leace_fold is exact there (1.6e-07) and nowhere else.

So the two folds answer different questions, and `--mode both` measures how they interact:

    reader   erases the concept from downstream COMPUTATION.  Probe on h_l: unchanged.
    writer   erases the concept from the REPRESENTATION.      Probe on h_l: chance.
    both     writers below l, then readers at/above l.
    confine  writers everywhere (leace_progressive's fold_all) + readers everywhere.

*** MEASURED: WHERE THE READER FOLD IS REDUNDANT. *** If the stream a reader sees lies in range(A)
then, A being idempotent, the fold is an exact no-op: Atil diag(g) h = diag(g) A h = diag(g) h.
The catch is that THE STREAM IS WRITTEN TWICE PER BLOCK and the two reader groups see different
states of it:

    q/k/v_proj  read input_layernorm(h_l)                 -- the block's input
    gate/up_proj read post_attention_layernorm(h_l + attn_l(...))  -- the MID-BLOCK stream

So with `--mode writer --layer l`, which folds the writers BELOW l, h_l is confined but the
mid-block state is not: block l's own o_proj is untouched, so attention writes an un-erased
component that the MLP then reads. Measured at l=2, relative drift of h_3 from adding block-2
reader folds on top of the writer fold:

    q/k/v only    3.3e-07   (no-op, float noise)
    gate/up only  1.3e-01   (real)

Under `--mode confine`, where fold_all puts EVERY o_proj and down_proj in range(A), the mid-block
state is confined too and both groups go to noise (<= 1e-06). That is the useful negative result:
once the writers are folded everywhere, there is provably no reader compensation left to apply --
the reader fold is numerically the identity -- so leace_progressive's oscillation cannot be fixed
by adding one. The fixed point is intrinsic to erasing from the representation, not an artifact.

--reader-group {all,attn,mlp} reproduces that decomposition.

Usage:
    python leace_reader_fold.py --mode reader --layer 0 --out runs/leace_rd_L0/model --verify
    python leace_reader_fold.py --mode both   --layer 2 --out runs/leace_both_L2/model --verify
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, load_task_split, stratified_subsample
from leace_fold import fit_eraser, fold as fold_writers
from leace_progressive import fold_all, pooled_all


def gain_conj(A: torch.Tensor, g: torch.Tensor) -> torch.Tensor:
    """diag(g) A diag(g)^-1: A expressed in the basis the RMSNorm gain hands the projection."""
    g = g.float()
    return g[:, None] * A.to(g.device) / g[None, :]


def fold_readers(model, A: np.ndarray, from_layer: int, gain: bool = True,
                 touch_lm_head: bool = True, group: str = "all") -> list[str]:
    """Fold A into every tensor that reads the residual stream at depth >= from_layer. In-place.

    q/k/v_proj read input_layernorm(h_l); gate/up_proj read post_attention_layernorm of the
    MID-BLOCK stream h_l + attn_l(...); lm_head reads model.norm. Each group is conjugated by its
    OWN gain, and the two see different states of the stream -- see the module docstring.
    """
    At = torch.as_tensor(A, dtype=torch.float32)
    touched = []
    with torch.no_grad():
        for i in range(from_layer, len(model.model.layers)):
            blk = model.model.layers[i]
            groups = []
            if group in ("all", "attn"):
                groups.append((blk.input_layernorm.weight,
                               [(f"model.layers.{i}.self_attn.{n}.weight",
                                 getattr(blk.self_attn, n).weight)
                                for n in ("q_proj", "k_proj", "v_proj")]))
            if group in ("all", "mlp"):
                groups.append((blk.post_attention_layernorm.weight,
                               [(f"model.layers.{i}.mlp.{n}.weight", getattr(blk.mlp, n).weight)
                                for n in ("gate_proj", "up_proj")]))
            for g, tensors in groups:
                M = gain_conj(At, g) if gain else At.to(g.device)
                for name, W in tensors:
                    W.copy_((W.float() @ M.to(W.device)).to(W.dtype))
                    touched.append(name)
        if touch_lm_head:
            g = model.model.norm.weight
            M = gain_conj(At, g) if gain else At.to(g.device)
            W = model.lm_head.weight
            W.copy_((W.float() @ M.to(W.device)).to(W.dtype))
            touched.append("lm_head.weight")
    return touched


@torch.no_grad()
def ntp_by_task(model, tok, tasks, device, n, max_length, batch_size, seed=0):
    """Mean next-token CE per task: the functional readout a downstream fold should move."""
    import torch.nn.functional as F
    out = {}
    for t in tasks:
        seqs, y = load_task_split(t, "dev")
        idx = stratified_subsample(y, n, seed)
        seqs = [seqs[i] for i in idx]
        tot, cnt = 0.0, 0
        for i in range(0, len(seqs), batch_size):
            enc = tok(seqs[i:i + batch_size], return_tensors="pt", padding=True,
                      truncation=True, max_length=max_length).to(device)
            ids, attn = enc["input_ids"], enc["attention_mask"]
            logits = model(input_ids=ids, attention_mask=attn).logits
            labels = ids[:, 1:].masked_fill(attn[:, 1:] == 0, -100)
            ce = F.cross_entropy(logits[:, :-1].float().reshape(-1, logits.shape[-1]),
                                 labels.reshape(-1), ignore_index=-100, reduction="sum")
            k = int((labels != -100).sum())
            tot += float(ce); cnt += k
        out[t] = tot / max(cnt, 1)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--tag", default=None, help="feature dir to fit on (default GenomeOcean-<model>)")
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--layer", type=int, default=0, help="target depth l")
    ap.add_argument("--mode", default="reader", choices=["reader", "writer", "both", "confine"])
    ap.add_argument("--rounds", type=int, default=1, help="iterated LEACE rounds when fitting A")
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--naive-reader", action="store_true",
                    help="fold W <- W @ A without conjugating by the RMSNorm gain (wrong basis)")
    ap.add_argument("--no-lm-head", action="store_true", help="leave lm_head alone")
    ap.add_argument("--reader-group", default="all", choices=["all", "attn", "mlp"],
                    help="which readers to fold: attn = q/k/v (see h_l), mlp = gate/up (see the "
                         "mid-block stream h_l + attn_l). They are redundant under different "
                         "conditions; see the module docstring.")
    ap.add_argument("--verify", action="store_true",
                    help="per-layer base-vs-folded feature drift, erased-direction residual, and NTP")
    ap.add_argument("--verify-n", type=int, default=64)
    ap.add_argument("--ntp-n", type=int, default=0, help="seqs per task for the NTP readout (0 = skip)")
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=None, help="save_pretrained dir (omit to only verify)")
    args = ap.parse_args()

    name = MODELS[args.model]
    tag = args.tag or f"GenomeOcean-{args.model}"
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa")
    n_layers = model.config.num_hidden_layers
    if not 0 <= args.layer < n_layers:
        raise SystemExit(f"--layer must be in 0..{n_layers - 1}")

    t0 = time.time()
    A = fit_eraser(tag, args.forget, args.layer, args.rounds, args.ridge)
    d = A.shape[0]
    rk = int(np.linalg.matrix_rank(A, tol=1e-8))
    print(f"[rd] eraser fit in {time.time() - t0:.0f}s; rank(A)={rk}/{d} "
          f"({d - rk} direction(s) removed)", flush=True)
    P = np.eye(d) - A
    print(f"[rd] idempotency |A@A - A|max = {np.abs(A @ A - A).max():.2e}; "
          f"symmetry |P - P.T|max = {np.abs(P - P.T).max():.2e} (LEACE's P is oblique)", flush=True)

    info = {"mode": args.mode, "layer": args.layer, "rank_A": rk, "n_removed": d - rk}

    base_feats = None
    if args.verify or args.ntp_n:
        seqs, ylab = load_task_split(args.forget, "dev")
        idx = stratified_subsample(ylab, args.verify_n, args.seed)
        vseqs = [seqs[i] for i in idx]
        model.to(device).eval()
        base_feats = pooled_all(model, tok, vseqs, device, args.max_length, args.batch_size)
        base_ntp = (ntp_by_task(model, tok, [args.forget, "emp_H3"], device, args.ntp_n,
                                args.max_length, args.batch_size, args.seed) if args.ntp_n else None)
        model.cpu()

    # ---- apply the fold -------------------------------------------------------
    touched = []
    if args.mode in ("writer", "both"):
        touched += fold_writers(model, A, args.layer, touch_embeddings=True)["touched"]
    if args.mode == "confine":
        touched += [f"<fold_all:{fold_all(model, A)} writers>"]
    # Reference for the redundancy check: the SAME model with the writer part applied but no
    # reader fold. Comparing against the base model instead would just re-measure the writer fold.
    mid_feats = None
    if args.verify and args.mode in ("both", "confine"):
        model.to(device).eval()
        mid_feats = pooled_all(model, tok, vseqs, device, args.max_length, args.batch_size)
        model.cpu()
    if args.mode in ("reader", "both", "confine"):
        frm = 0 if args.mode == "confine" else args.layer
        touched += fold_readers(model, A, frm, gain=not args.naive_reader,
                                touch_lm_head=not args.no_lm_head, group=args.reader_group)
    info["n_touched"] = len(touched)
    print(f"[rd] mode={args.mode} layer={args.layer} -> {len(touched)} tensors folded "
          f"({'naive' if args.naive_reader else 'gain-conjugated'} reader basis)", flush=True)

    # ---- verification ---------------------------------------------------------
    if args.verify:
        model.to(device).eval()
        got = pooled_all(model, tok, vseqs, device, args.max_length, args.batch_size)
        drift, resid = [], []
        for j, (b, g) in enumerate(zip(base_feats, got)):
            dmax = float(np.abs(g - b).max())
            scale = float(np.abs(b).max())
            drift.append(dmax / max(scale, 1e-12))
            resid.append(float(np.linalg.norm(g @ P.T) / max(np.linalg.norm(g), 1e-12)))
        info["layer_drift_rel"] = drift
        info["erased_residual"] = resid
        print("[rd] per-layer |folded-base|max / scale:", flush=True)
        print("[rd]   " + " ".join(f"{x:.1e}" for x in drift), flush=True)
        print("[rd] per-layer ||P h|| / ||h||  (0 = direction gone from the STREAM):", flush=True)
        print("[rd]   " + " ".join(f"{x:.1e}" for x in resid), flush=True)
        unchanged = [j for j, x in enumerate(drift) if x == 0.0]
        print(f"[rd] layers bit-identical to base: {unchanged}", flush=True)
        if args.mode == "reader":
            ok = all(drift[j] == 0.0 for j in range(args.layer + 1))
            print(f"[rd] CHECK no-feedback (layers 0..{args.layer} untouched): "
                  f"{'PASS' if ok else 'FAIL'} -- the eraser stays valid for the features it was "
                  f"fit on, so there is no fixed point to chase", flush=True)
        if mid_feats is not None:
            # Redundancy: how much the READER fold alone moved the forward pass, on top of the
            # writer fold. Near float noise => the reader fold is the identity => there is no
            # reader compensation available for an already-confined stream.
            rd = [float(np.abs(g - b).max() / max(np.abs(b).max(), 1e-12))
                  for b, g in zip(mid_feats, got)]
            info["reader_only_drift"] = rd
            print("[rd] reader fold ALONE, vs the same model without it:", flush=True)
            print("[rd]   " + " ".join(f"{x:.1e}" for x in rd), flush=True)
            worst = max(rd)
            print(f"[rd] redundancy: worst {worst:.1e} -> reader fold is "
                  f"{'the IDENTITY (no compensation available)' if worst < 1e-4 else 'DOING REAL WORK'}"
                  f" [mode={args.mode} group={args.reader_group}]", flush=True)
        model.cpu()

    if args.ntp_n:
        model.to(device).eval()
        ntp = ntp_by_task(model, tok, [args.forget, "emp_H3"], device, args.ntp_n,
                          args.max_length, args.batch_size, args.seed)
        info["ntp_base"], info["ntp_folded"] = base_ntp, ntp
        print("[rd] next-token CE (dev):", flush=True)
        for t in ntp:
            print(f"[rd]   {t:22s} {base_ntp[t]:.4f} -> {ntp[t]:.4f} "
                  f"({ntp[t] - base_ntp[t]:+.4f})", flush=True)
        model.cpu()

    if args.out:
        model.to(torch.bfloat16).save_pretrained(args.out)
        tok.save_pretrained(args.out)
        with open(f"{args.out}/fold_info.json", "w") as fh:
            json.dump({"args": vars(args), **info}, fh, indent=2, default=float)
        print(f"[rd] saved {args.out}", flush=True)


if __name__ == "__main__":
    main()
