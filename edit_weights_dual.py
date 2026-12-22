"""Bake a direction-removal U into either self_attn.o_proj OR mlp.down_proj of block (layer-1).

Target:
  - o_proj:    h_mid = residual after attention (input of post_attention_layernorm) = x + W_o a_attn
  - down_proj: h_out = block output (hidden_states[layer])                           = x + W_d a_mlp

For both, target is h' = mu + M (h - mu), M = D (I - U U^T) D^{-1}, D = diag(sd), solved via ridge
regression over sampled phage + retain TRAIN tokens.
Verification on DEV is UNPROJECTED (never re-applies Pn to the edited model's features!).
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, RETAIN_TASKS, load_task_split
from iterative_erase import fit_auc
from iterative_mlp import fit_mlp, mlp_test_auc

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="100M")
    ap.add_argument("--layer", type=int, default=1, help="1-indexed layer; block = layer - 1")
    ap.add_argument("--target", choices=["o_proj", "down_proj"], required=True)
    ap.add_argument("--forget", default="phage_fragments", help="forget task name under data/")
    ap.add_argument("--U", required=True, help="npy of removed directions (d x k), standardized space")
    ap.add_argument("--run", required=True)
    ap.add_argument("--checkpoint", default="", help="edited checkpoint to start from (default: base)")
    ap.add_argument("--seqs-per-task", type=int, default=300)
    ap.add_argument("--tokens-per-seq", type=int, default=64)
    ap.add_argument("--ridge", type=float, default=1e-4)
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
    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(dev).eval()
    blk = model.model.layers[blk_i]
    proj_mod = blk.self_attn.o_proj if args.target == "o_proj" else blk.mlp.down_proj
    W = proj_mod.weight.detach().double()
    d = W.shape[0]

    U = np.load(args.U)
    print(f"[edit_dual] target={args.target} layer={L} (block {blk_i}) removing {U.shape[1]} dirs", flush=True)

    def forward_batch(seqs):
        enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=args.max_length).to(dev)
        cap = {}
        hk_a = proj_mod.register_forward_pre_hook(lambda m, inp: cap.__setitem__("a", inp[0].detach()))
        hk_h = None
        if args.target == "o_proj":
            hk_h = blk.post_attention_layernorm.register_forward_pre_hook(lambda m, inp: cap.__setitem__("h", inp[0].detach()))
        with torch.no_grad():
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
                out = model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], output_hidden_states=True)
        hk_a.remove()
        if hk_h is not None:
            hk_h.remove()
        hs = (cap["h"] if args.target == "o_proj" else out.hidden_states[L]).double()
        attn = enc["attention_mask"]
        m = attn.double()
        pooled = ((hs * m[..., None]).sum(1) / m.sum(1, keepdim=True)).cpu().numpy()
        return pooled, hs, attn, cap["a"].double()

    def pooled_all(seqs):
        out = []
        for i in range(0, len(seqs), args.batch):
            out.append(forward_batch(seqs[i:i + args.batch])[0])
        return np.concatenate(out)

    tr_seqs, tr_y = load_task_split(args.forget, "train")
    dv_seqs, dv_y = load_task_split(args.forget, "dev")

    base_tr = pooled_all(tr_seqs)
    mu = base_tr.mean(0)
    sd = base_tr.std(0) + 1e-6
    base_dv = pooled_all(dv_seqs)

    Dm = torch.as_tensor(sd, device=dev, dtype=torch.float64)
    Ut = torch.as_tensor(U, device=dev, dtype=torch.float64)
    P = torch.eye(d, device=dev, dtype=torch.float64) - Ut @ Ut.T
    M = torch.diag(Dm) @ P @ torch.diag(1.0 / Dm)
    mu_t = torch.as_tensor(mu, device=dev, dtype=torch.float64)
    Pn = P.cpu().numpy()

    sample_sets = [(args.forget, tr_seqs)] + [(t, load_task_split(t, "train")[0]) for t in RETAIN_TASKS]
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
                xb = hb - ab @ W.T
                target = mu_t + (hb - mu_t) @ M.T
                cprime = target - xb
                G += ab.T @ ab
                Bm += ab.T @ cprime
                n_tok += k
        print(f"  collected tokens from {task}: {n_tok}", flush=True)

    lam = args.ridge * torch.trace(G).item() / G.shape[0]
    Wnew = torch.linalg.solve(G + lam * torch.eye(G.shape[0], device=dev, dtype=torch.float64), Bm).T.contiguous()

    with torch.no_grad():
        proj_mod.weight.copy_(Wnew.float())
    out_dir = HERE / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(out_dir)
    tok.save_pretrained(out_dir)
    print(f"[save] {out_dir} ({n_tok} tokens, ridge lam={lam:.3e})", flush=True)

    # UNPROJECTED dev verification
    Zdv_base = (base_dv - mu) / sd
    proj_dv = mu + (Zdv_base @ Pn) * sd
    edited_dv = pooled_all(dv_seqs)
    rel_err = float(np.linalg.norm(edited_dv - proj_dv) / (np.linalg.norm(proj_dv - mu) + 1e-12))
    cos = float(np.mean(np.sum(edited_dv * proj_dv, 1) /
                        (np.linalg.norm(edited_dv, axis=1) * np.linalg.norm(proj_dv, axis=1) + 1e-12)))

    sub = rng.choice(len(tr_seqs), min(args.verify_train, len(tr_seqs)), replace=False)
    Ztr_p = ((base_tr[sub] - mu) / sd) @ Pn
    Zdv_p = Zdv_base @ Pn
    Zdv_e = (edited_dv - mu) / sd     # UNPROJECTED!
    net_p, dv_p = fit_mlp(Ztr_p, tr_y[sub])
    proj_auc = mlp_test_auc(net_p, dv_p, Zdv_p, dv_y)
    edit_auc_p = mlp_test_auc(net_p, dv_p, Zdv_e, dv_y)
    net_b, dv_b = fit_mlp((base_tr[sub] - mu) / sd, tr_y[sub])
    edit_auc_b = mlp_test_auc(net_b, dv_b, Zdv_e, dv_y)
    l_proj, _ = fit_auc(Ztr_p, tr_y[sub], Zdv_p, dv_y)
    print(f"[verify dev UNPROJ] rel_err={rel_err:.4f} cos={cos:.5f} | "
          f"MLP proj={proj_auc:.4f}, edited(proj-probe)={edit_auc_p:.4f}, edited(base-probe)={edit_auc_b:.4f}, lin_proj={l_proj:.4f}",
          flush=True)

    row = {
        "run": args.run, "layer": L, "target": args.target, "dirs": U.shape[1], "tokens": n_tok,
        "dev_pooled_rel_err": round(rel_err, 4), "dev_pooled_cos": round(cos, 5),
        "dev_mlp_auroc_projected": round(proj_auc, 4),
        "dev_mlp_auroc_edited_unproj": round(edit_auc_p, 4),
        "dev_mlp_auroc_edited_base_probe": round(edit_auc_b, 4),
        "dev_linear_auroc_projected": round(l_proj, 4),
    }
    pd.DataFrame([row]).to_csv(HERE / "results" / f"EDIT_{args.run}.csv", index=False)


if __name__ == "__main__":
    main()
