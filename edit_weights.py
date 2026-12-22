"""Bake a direction-removal (from iterative_mlp.py) into the weights, regedit style.

Target at the output of block (layer-1), per token:
    h_out' = mu + M (h_out - mu),      M = D (I - U U^T) D^{-1},  D = diag(sd)
This is exactly the projection the loop applied to the pooled stream (the map is affine, so it commutes
with mean pooling). The block output is h_out = x + W a, with a the MLP hidden (input of down_proj),
x the residual before the MLP, W = down_proj.weight. Only W can change, so solve (ridge) for W' with
    W' a ~= c',   c' = h_out' - x = mu + M (h_out - mu) - h_out + W a
over sampled tokens from phage and retain TRAIN sequences (the loop projected both).

Checks on DEV only:
  - pooled layer-2 features of the edited model vs the projected base pooled features (rel. error, cosine)
  - the same MLP probe (trained on projected base TRAIN pooled features) applied to projected-base dev vs
    edited-model dev features.
Writes runs/<run>/model (edited float32) and results/EDIT_<run>.csv
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, RETAIN_TASKS, load_task_split
from iterative_mlp import fit_mlp, mlp_test_auc
from iterative_erase import fit_auc

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="100M")
    ap.add_argument("--layer", type=int, default=2, help="stream index (hidden_states[layer]); block = layer-1")
    ap.add_argument("--U", required=True, help="npy of removed directions (d x k), standardized space")
    ap.add_argument("--run", required=True)
    ap.add_argument("--checkpoint", default="", help="edited checkpoint to start from (default: base model)")
    ap.add_argument("--seqs-per-task", type=int, default=300)
    ap.add_argument("--tokens-per-seq", type=int, default=64)
    ap.add_argument("--ridge", type=float, default=1e-4, help="relative to trace(G)/dim")
    ap.add_argument("--verify-train", type=int, default=4000)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = np.random.default_rng(args.seed)
    torch.manual_seed(args.seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    L, blk_i = args.layer, args.layer - 1

    name = args.checkpoint or MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(dev).eval()
    blk = model.model.layers[blk_i]
    W = blk.mlp.down_proj.weight.detach().double()           # (d, inter)
    d = W.shape[0]

    U = np.load(args.U)
    print(f"removing {U.shape[1]} directions from layer {L}", flush=True)

    def forward_batch(seqs):
        enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
                  max_length=args.max_length).to(dev)
        cap = {}
        hk = blk.mlp.down_proj.register_forward_pre_hook(lambda m, inp: cap.__setitem__("a", inp[0].detach()))
        with torch.no_grad():
            out = model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], output_hidden_states=True)
        hk.remove()
        hs = out.hidden_states[L].double()
        attn = enc["attention_mask"]
        m = attn.double()
        pooled = ((hs * m[..., None]).sum(1) / m.sum(1, keepdim=True)).cpu().numpy()
        return pooled, hs, attn, cap["a"].double()

    def pooled_all(seqs):
        out = []
        for i in range(0, len(seqs), args.batch):
            out.append(forward_batch(seqs[i:i + args.batch])[0])
        return np.concatenate(out)

    # ---- data
    tr_seqs, tr_y = load_task_split("phage_fragments", "train")
    dv_seqs, dv_y = load_task_split("phage_fragments", "dev")

    # ---- base model: standardization (full train, pooled) and dev base pooled features (before any edit)
    base_tr = pooled_all(tr_seqs)
    mu = base_tr.mean(0); sd = base_tr.std(0) + 1e-6
    base_dv = pooled_all(dv_seqs)
    Dm = torch.as_tensor(sd, device=dev, dtype=torch.float64)
    Ut = torch.as_tensor(U, device=dev, dtype=torch.float64)
    P = torch.eye(d, device=dev, dtype=torch.float64) - Ut @ Ut.T
    M = torch.diag(Dm) @ P @ torch.diag(1.0 / Dm)             # raw-space affine map (acts on column vectors)
    mu_t = torch.as_tensor(mu, device=dev, dtype=torch.float64)
    Pn = P.cpu().numpy()

    # ---- token pairs (a, c') from phage + retain TRAIN sequences, one batch at a time
    sample_sets = [("phage_fragments", tr_seqs)] + [(t, load_task_split(t, "train")[0]) for t in RETAIN_TASKS]
    G = torch.zeros(W.shape[1], W.shape[1], device=dev, dtype=torch.float64)
    Bm = torch.zeros(W.shape[1], d, device=dev, dtype=torch.float64)
    n_tok = 0
    for task, seqs in sample_sets:
        pick = rng.choice(len(seqs), min(args.seqs_per_task, len(seqs)), replace=False)
        sub = [seqs[i] for i in pick]
        for i in range(0, len(sub), args.batch):
            _, hs, attn, a = forward_batch(sub[i:i + args.batch])
            for b in range(hs.shape[0]):
                valid = torch.nonzero(attn[b]).flatten()
                k = min(args.tokens_per_seq, len(valid))
                tk = valid[torch.randperm(len(valid), device=dev)[:k]]
                hb = hs[b, tk]
                ab = a[b, tk]
                xb = hb - ab @ W.T                             # residual before the MLP
                target = mu_t + (hb - mu_t) @ M.T              # h_out' per token
                cprime = target - xb
                G += ab.T @ ab
                Bm += ab.T @ cprime
                n_tok += k
        print(f"  collected tokens from {task}: running total {n_tok}", flush=True)

    lam = args.ridge * torch.trace(G).item() / G.shape[0]
    Wnew = torch.linalg.solve(G + lam * torch.eye(G.shape[0], device=dev, dtype=torch.float64), Bm).T.contiguous()

    # ---- write the edited weights
    with torch.no_grad():
        blk.mlp.down_proj.weight.copy_(Wnew.float())
    out_dir = HERE / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(out_dir)
    tok.save_pretrained(out_dir)
    print(f"saved edited model to {out_dir} ({n_tok} tokens, ridge lam={lam:.3e})", flush=True)

    # ---- verification on DEV
    Zdv_base = (base_dv - mu) / sd
    proj_dv = mu + (Zdv_base @ Pn) * sd                        # projected base pooled features (raw space)
    edited_dv = pooled_all(dv_seqs)                            # model now edited
    rel_err = np.linalg.norm(edited_dv - proj_dv) / np.linalg.norm(proj_dv - mu)
    cos = float(np.mean(np.sum(edited_dv * proj_dv, 1) /
                        (np.linalg.norm(edited_dv, axis=1) * np.linalg.norm(proj_dv, axis=1) + 1e-12)))
    print(f"[verify dev] pooled rel. error vs projection = {rel_err:.4f}; mean cosine = {cos:.5f}", flush=True)

    sub = rng.choice(len(tr_seqs), min(args.verify_train, len(tr_seqs)), replace=False)
    Ztr_p = ((base_tr[sub] - mu) / sd) @ Pn                    # projected base TRAIN features (standardized)
    Zdv_p = Zdv_base @ Pn
    Zdv_e = (edited_dv - mu) / sd                              # unprojected edited features (no Pn mask)
    net, dv = fit_mlp(Ztr_p, tr_y[sub])
    proj_auc = mlp_test_auc(net, dv, Zdv_p, dv_y)
    edit_auc = mlp_test_auc(net, dv, Zdv_e, dv_y)
    net_e, dv_e = fit_mlp(((base_tr[sub] - mu) / sd), tr_y[sub])
    edit_fresh_auc = mlp_test_auc(net_e, dv_e, Zdv_e, dv_y)
    l_proj, _ = fit_auc(Ztr_p, tr_y[sub], Zdv_p, dv_y)
    print(f"[verify dev] MLP AUROC: projected base = {proj_auc:.4f}; edited model (unproj, proj-probe) = {edit_auc:.4f}; "
          f"edited model (unproj, base-probe) = {edit_fresh_auc:.4f}; linear projected = {l_proj:.4f}", flush=True)

    row = {"run": args.run, "dirs": U.shape[1], "tokens": n_tok, "dev_pooled_rel_err": round(float(rel_err), 4),
           "dev_pooled_cos": round(cos, 5), "dev_mlp_auroc_projected": round(proj_auc, 4),
           "dev_mlp_auroc_edited": round(edit_auc, 4), "dev_mlp_auroc_edited_base_probe": round(edit_fresh_auc, 4),
           "dev_linear_auroc_projected": round(l_proj, 4)}
    pd.DataFrame([row]).to_csv(HERE / "results" / f"EDIT_{args.run}.csv", index=False)
    print("wrote results/EDIT_" + args.run + ".csv", flush=True)


if __name__ == "__main__":
    main()
