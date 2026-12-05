"""Extract mean-pooled per-layer hidden states from GenomeOcean (pretrained or random init).

For every task/split, saves features/<tag>/<task>_<split>.npz with
    X      (n_saved_layers, N, d) float16   mean over non-pad tokens
    y      (N,)
    layers (n_saved_layers,)  index into HF hidden_states (0 = token embeddings,
                              i = output of block i; the last one has the final RMSNorm applied)
    idx    (N,)  row indices into data/<task>/<split>.csv (train may be subsampled)

Usage:
    python extract_features.py --model 100M
    python extract_features.py --model 500M --random-init --seed 0
    python extract_features.py --model 100M --checkpoint runs/gd_100M_phage/model --tag gd_100M_phage
    python extract_features.py --model 4B --layers 0,4,8,12,16,20,24 --batch-size 4
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import torch
from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer

from common import (FORGET_TASKS, MODELS, RETAIN_TASKS, SPLITS, feat_path, load_task_split,
                    model_tag, stratified_subsample)


def load_model(size: str, random_init: bool, seed: int, device: str, checkpoint: str | None = None):
    name = checkpoint or MODELS[size]
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    tok.padding_side = "right"
    kw = dict(dtype=torch.bfloat16, attn_implementation="sdpa")
    if random_init:
        torch.manual_seed(seed)
        cfg = AutoConfig.from_pretrained(name, trust_remote_code=True)
        model = AutoModelForCausalLM.from_config(cfg, **kw)
    else:
        model = AutoModelForCausalLM.from_pretrained(name, trust_remote_code=True, **kw)
    return tok, model.to(device).eval()


@torch.no_grad()
def extract(tok, model, seqs: list[str], layers: list[int], device: str,
            batch_size: int, max_length: int) -> np.ndarray:
    base = model.model  # skip the LM head
    lens = [len(s) for s in seqs]
    order = np.argsort(lens)[::-1]  # longest first -> OOM shows up immediately
    out = np.zeros((len(layers), len(seqs), model.config.hidden_size), dtype=np.float16)
    for i in range(0, len(seqs), batch_size):
        b = order[i:i + batch_size]
        enc = tok([seqs[j] for j in b], return_tensors="pt", padding=True, truncation=True,
                  max_length=max_length).to(device)
        hs = base(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                  output_hidden_states=True).hidden_states
        m = enc["attention_mask"].unsqueeze(-1).float()
        denom = m.sum(1).clamp(min=1.0)
        for li, l in enumerate(layers):
            out[li, b] = ((hs[l].float() * m).sum(1) / denom).cpu().numpy().astype(np.float16)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True, choices=list(MODELS))
    ap.add_argument("--random-init", action="store_true")
    ap.add_argument("--checkpoint", help="local save_pretrained dir (e.g. runs/<run>/model); needs --tag")
    ap.add_argument("--tag", help="feature dir name (default derived from --model)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--tasks", nargs="*", default=FORGET_TASKS + RETAIN_TASKS)
    ap.add_argument("--layers", default="all", help="comma list of hidden_state indices, or 'all'")
    ap.add_argument("--train-max", type=int, default=20000, help="stratified cap on train rows")
    ap.add_argument("--eval-max", type=int, default=0,
                    help="stratified cap on dev/test rows; 0 = all. Used for fast screening "
                         "sweeps. The subsample is stratified_subsample(y, n, seed), which is "
                         "deterministic, so every tag extracted with the same --eval-max and "
                         "--seed is scored on EXACTLY the same rows -- screening numbers stay "
                         "comparable to each other, though not to full-data numbers.")
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--max-length", type=int, default=2048, help="max tokens per sequence")
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args()
    from common import record_provenance      # every invocation, every hyperparameter
    record_provenance("extract_features.py", args)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    tag = args.tag or model_tag(args.model, args.random_init, args.seed)
    tok, model = load_model(args.model, args.random_init, args.seed, device, args.checkpoint)
    n_hs = model.config.num_hidden_layers + 1
    layers = list(range(n_hs)) if args.layers == "all" else [int(x) for x in args.layers.split(",")]
    print(f"[extract] {tag} on {device}; layers={layers}", flush=True)

    for task in args.tasks:
        for split in SPLITS:
            path = feat_path(tag, task, split)
            if path.exists() and not args.overwrite:
                print(f"[extract] skip {path.name} (exists)", flush=True)
                continue
            seqs, y = load_task_split(task, split)
            if split == "train":
                idx = stratified_subsample(y, args.train_max, args.seed)
            elif args.eval_max:
                idx = stratified_subsample(y, args.eval_max, args.seed)
            else:
                idx = np.arange(len(y))
            seqs, y = [seqs[i] for i in idx], y[idx]
            t0 = time.time()
            X = extract(tok, model, seqs, layers, device, args.batch_size, args.max_length)
            path.parent.mkdir(parents=True, exist_ok=True)
            np.savez(path, X=X, y=y, layers=np.array(layers), idx=idx)
            print(f"[extract] {task}/{split}: {X.shape} in {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
