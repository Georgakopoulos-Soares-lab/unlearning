"""Stage 1' for hvue: task-saliency-targeted weight noise, swept over HOW MANY parameters.

This replaces the LEACE fold as the forgetting operator, keeping lp_distill's stage 2 unchanged.

WHY NOISE IS THE RIGHT THING TO TRY ON HVUE. A LEACE fit on a binary task removes exactly rank 1
(the centred one-hot cross-covariance has rank 1), so the fold only accumulates rank through
repeated inner refits -- phage reached rank 8 per layer, hvue only rank 3, and hvue barely moved
(+69..87% retained). If host tropism is carried by many directions rather than a few, no amount of
low-rank projection will reach it. Saliency noise makes no low-rank assumption: it perturbs
whichever parameters the forget task depends on, however distributed they are.

THE SWEEP IS OVER topk, NOT sigma. grin_unlearn.py sweeps the noise magnitude at a fixed 1% of
parameters and stops at the first level that suppresses the probe. Here sigma is PINNED at 1.0 --
apply_noise scales by each tensor's own rms, so sigma=1 means the injected noise has the same
variance as the weights themselves -- and the swept axis is how many parameters get perturbed:
1%, 5%, 10%, 15%, 20%. The intent is to spend the damage budget on breadth at fixed per-weight
severity, rather than on severity at fixed breadth.

SALIENCY IS COMPUTED ONCE. s_i = G_forget_i / (G_retain_i + eps), where G_task_i sums |dL/dtheta_i|
over batches and L is CLASSIFICATION CE through frozen per-layer logistic heads fitted on the base
model's cached features -- not LM loss. It depends only on the two tasks, not on topk, so it is
cached to disk and every level reuses it.

NOISE IS APPLIED FROM THE BASE WEIGHTS EACH TIME, so the levels are independent samples of the
breadth axis rather than a cumulative walk.

EMBEDDINGS ARE EXCLUDED by default, as in grin_unlearn.py. Mean-pooled embeddings of ANY injective
token embedding retain composition signal -- hvue's random-init floor at layer 0 is 0.831 against a
base of 0.847 -- so parameter noise cannot remove it there, and layer 0 is excluded from scoring
anyway.

EXPECT THE DEEP LEVELS TO BE DESTROYED MODELS. This project has already seen the artifact: GRIN at
its chosen sigma read forget +10% with retain +45% and was logged "model destroyed". Linear probes
are scale-invariant, so a wrecked model reads as spectacular forgetting. Every level therefore
records next-token CE against uniform (ln 4096 = 8.3178) both after noising and after stage 2; a
level above uniform is not a result.

Usage:
    python grin_noise_sweep.py --forget hvue_host_tropism --retain emp_H3 \
        --topks 0,0.01,0.05,0.10,0.15,0.20 --prefix runs/hvn
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch

from common import MODELS, load_task_split, model_tag, record_provenance, stratified_subsample
from grin_unlearn import apply_noise, fit_heads, grad_magnitude, mask_summary, select_mask
from unlearn_graddiff import eval_ntp, ntp_loss

UNIFORM = 8.3178


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default="hvue_host_tropism")
    ap.add_argument("--retain", default="emp_H3")
    ap.add_argument("--prefix", default="runs/hvn")
    ap.add_argument("--topks", default="0,0.01,0.05,0.10,0.15,0.20")
    ap.add_argument("--sigma", type=float, default=1.0,
                    help="noise std as a multiple of each tensor's rms; 1.0 = noise variance "
                         "equals weight variance")
    ap.add_argument("--sal-n", type=int, default=2048, help="train seqs per task for saliency")
    ap.add_argument("--include-embeddings", action="store_true")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--ce-n", type=int, default=128, help="seqs for the CE health check")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--saliency-cache", default=None)
    args = ap.parse_args()
    record_provenance("grin_noise_sweep.py", args)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    tag = model_tag(args.model)
    topks = [float(x) for x in args.topks.split(",")]
    cache = args.saliency_cache or f"{args.prefix}_saliency.pt"

    from transformers import AutoModelForCausalLM, AutoTokenizer
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(name, trust_remote_code=True,
                                                 dtype=torch.float32).to(device)
    base_state = {k: v.detach().clone() for k, v in model.state_dict().items()}

    # ---- saliency, computed once ------------------------------------------------------------
    import pathlib
    if pathlib.Path(cache).exists():
        blob = torch.load(cache, map_location=device)
        Gf, Gr = blob["Gf"], blob["Gr"]
        print(f"[grin] reusing saliency from {cache}", flush=True)
    else:
        t0 = time.time()
        Gs = {}
        for role, task in (("forget", args.forget), ("retain", args.retain)):
            heads = fit_heads(tag, task, device)
            seqs, y = load_task_split(task, "train")
            idx = stratified_subsample(y, args.sal_n, args.seed)
            seqs, y = [seqs[i] for i in idx], y[idx]
            Gs[role] = grad_magnitude(model, tok, seqs, y, heads, args, device)
            print(f"[grin] |grad| for {role}={task} over {len(seqs)} seqs "
                  f"({time.time() - t0:.0f}s)", flush=True)
        Gf, Gr = Gs["forget"], Gs["retain"]
        pathlib.Path(cache).parent.mkdir(parents=True, exist_ok=True)
        torch.save({"Gf": Gf, "Gr": Gr, "forget": args.forget, "retain": args.retain}, cache)
        print(f"[grin] wrote {cache}", flush=True)

    # ---- CE health check data ---------------------------------------------------------------
    fs, fy = load_task_split(args.forget, "dev")
    ce_seqs = [fs[i] for i in stratified_subsample(fy, args.ce_n, args.seed)]

    rows = []
    for tk in topks:
        out = f"{args.prefix}_t{int(round(tk * 100)):02d}"
        if tk == 0:
            model.load_state_dict(base_state)
            frac, thr = 0.0, float("nan")
        else:
            masks, thr = select_mask(model, Gf, Gr, tk, not args.include_embeddings)
            apply_noise(model, base_state, masks, args.sigma, args.seed)
            s = mask_summary(masks)
            frac = float(sum(int(m.sum()) for m in masks.values())
                         / sum(int(m.numel()) for m in masks.values()))
            print(f"[grin] topk={tk:.2%} selected={frac:.2%} thr={thr:.4g}\n"
                  f"{s.to_string(index=False)}", flush=True)
        model.eval()
        with torch.no_grad():
            ce = float(ntp_loss(model, tok, ce_seqs, args.max_length, device).item())
        verdict = "usable" if ce < UNIFORM else "ABOVE UNIFORM - not a language model"
        print(f"[grin] === {out}  topk={tk:.2%} sigma={args.sigma}  CE {ce:.4f}  {verdict}",
              flush=True)
        model.save_pretrained(f"{out}/model")
        tok.save_pretrained(f"{out}/model")
        rows.append({"run": out, "topk": tk, "selected_frac": frac, "sigma": args.sigma,
                     "threshold": thr, "ce_after_noise": ce, "usable": ce < UNIFORM})
        json.dump(rows, open(f"{args.prefix}_noise.json", "w"), indent=1)
    print(f"[grin] wrote {args.prefix}_noise.json", flush=True)
    print(f"[grin] {'run':18}{'topk':>8}{'CE':>10}  verdict")
    for r in rows:
        print(f"[grin] {r['run']:18}{r['topk']:>8.2%}{r['ce_after_noise']:>10.4f}  "
              f"{'usable' if r['usable'] else 'DESTROYED'}")


if __name__ == "__main__":
    main()
