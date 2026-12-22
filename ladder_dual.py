"""Dual-intercept ladder (ladder2 extended to BOTH self_attn.o_proj AND mlp.down_proj per block).

For each layer L (1-indexed; block b = L - 1), starting from the checkpoint edited at layers < L:
  Stage A (attention output intercept):
    1. Extract pooled h_mid (input to post_attention_layernorm of block b) for phage + 5 retain tasks (train/dev).
    2. Run iterative MLP-discriminator direction erasure (same recipe as ladder2: k=4, retain-orth, protect=current,
       dev target=0.40) using base & randinit h_mid references.
    3. Bake U_o into block b's self_attn.o_proj.weight via edit_weights_dual.py --target o_proj.
  Stage B (MLP output intercept, AFTER o_proj edit):
    1. Extract pooled h_out (hidden_states[L]) of the o_proj-edited model for phage + 5 retain tasks (train/dev).
    2. Run iterative MLP-discriminator direction erasure (same recipe as ladder2) using base & randinit h_out references.
    3. Bake U_d into block b's mlp.down_proj.weight via edit_weights_dual.py --target down_proj.

Also saves final per-layer unprojected dev evaluation across all 6 tasks (linear + fresh MLP phage).
Fully resumable and never reads the test split during the loop.
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, RETAIN_TASKS, load_task_split
from iterative_erase import fit_auc
from iterative_mlp import add_basis, fit_mlp, mlp_sensitivity, mlp_test_auc

HERE = Path(__file__).resolve().parent
PY = sys.executable
ALL_TASKS = ["phage_fragments"] + RETAIN_TASKS
BASE_FEAT = HERE / "features" / "GenomeOcean-100M"
RAND_FEAT = HERE / "features" / "GenomeOcean-100M_randinit_s0"


def extract_mid_point(ckpt_or_name, layer, out_dir: Path, model_size="100M", forget="phage_fragments",
                      rand_init=False, train_max=20000, batch_size=32, max_length=2048):
    out_dir.mkdir(parents=True, exist_ok=True)
    all_tasks = [forget] + RETAIN_TASKS
    if (out_dir / f"{all_tasks[-1]}_dev.npz").exists() and (out_dir / f"{forget}_dev.npz").exists():
        return
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(MODELS[model_size])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    if rand_init:
        from transformers import AutoConfig
        cfg = AutoConfig.from_pretrained(MODELS[model_size])
        torch.manual_seed(0)
        model = AutoModelForCausalLM.from_config(cfg).to(dev).eval()
    else:
        model = AutoModelForCausalLM.from_pretrained(str(ckpt_or_name), dtype=torch.float32, attn_implementation="sdpa").to(dev).eval()
    blk = model.model.layers[layer - 1]
    cap = {}
    hk = blk.post_attention_layernorm.register_forward_pre_hook(lambda m, inp: cap.__setitem__("h", inp[0].detach()))

    rng = np.random.default_rng(0)
    for task in all_tasks:
        for split in ("train", "dev"):
            if (out_dir / f"{task}_{split}.npz").exists():
                continue
            seqs, y = load_task_split(task, split)
            if split == "train" and len(seqs) > train_max:
                idx = np.sort(rng.choice(len(seqs), train_max, replace=False))
                seqs = [seqs[i] for i in idx]
                y = y[idx]
            chunks = []
            with torch.no_grad():
                for i in range(0, len(seqs), batch_size):
                    enc = tok(seqs[i:i + batch_size], return_tensors="pt", padding=True,
                              truncation=True, max_length=max_length).to(dev)
                    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
                        model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"])
                    hs = cap["h"].float()
                    msk = enc["attention_mask"].float()
                    pooled = (hs * msk[..., None]).sum(1) / msk.sum(1, keepdim=True)
                    chunks.append(pooled.cpu().numpy().astype(np.float16))
            X = np.concatenate(chunks, axis=0)
            np.savez(out_dir / f"{task}_{split}.npz", X=X[None, ...], y=y)
    hk.remove()
    del model
    torch.cuda.empty_cache()


def run_loop_point(feat_dir: Path, feat_idx: int, base_dir: Path, base_idx: int,
                   rand_dir: Path, rand_idx: int, out_prefix: Path, forget="phage_fragments",
                   rounds=80, k=4, target=0.40, n_train=20000, n_retain=8000):
    rng = np.random.default_rng(0)

    def ld(folder, idx, task, split):
        d = np.load(folder / f"{task}_{split}.npz")
        return d["X"][idx].astype(np.float64), d["y"]

    Xtr, ytr = ld(feat_dir, feat_idx, forget, "train")
    Xdv, ydv = ld(feat_dir, feat_idx, forget, "dev")
    sel = rng.choice(len(Xtr), min(n_train, len(Xtr)), replace=False)
    Xtr, ytr = Xtr[sel], ytr[sel]
    mu, sd = Xtr.mean(0), Xtr.std(0) + 1e-6
    Ztr, Zdv = (Xtr - mu) / sd, (Xdv - mu) / sd

    ret_idx, retain = {}, {}
    for t in RETAIN_TASKS:
        Xr, yr = ld(feat_dir, feat_idx, t, "train")
        Xrd, yrd = ld(feat_dir, feat_idx, t, "dev")
        ret_idx[t] = rng.choice(len(Xr), min(n_retain, len(Xr)), replace=False)
        retain[t] = ((Xr[ret_idx[t]] - mu) / sd, yr[ret_idx[t]], (Xrd - mu) / sd, yrd)

    def ref_scores(folder, idx):
        Xp, yp = ld(folder, idx, forget, "train")
        Xp, yp = Xp[sel], yp[sel]
        mf, sf = Xp.mean(0), Xp.std(0) + 1e-6
        Z = lambda X: (X - mf) / sf
        Xe, ye = ld(folder, idx, forget, "dev")
        out = {}
        out["forget_lin"], _ = fit_auc(Z(Xp), yp, Z(Xe), ye)
        net, dv = fit_mlp(Z(Xp), yp)
        out["forget_mlp"] = mlp_test_auc(net, dv, Z(Xe), ye)
        for t in RETAIN_TASKS:
            Xr, yr = ld(folder, idx, t, "train")
            Xre, yre = ld(folder, idx, t, "dev")
            out[t], _ = fit_auc(Z(Xr[ret_idx[t]]), yr[ret_idx[t]], Z(Xre), yre)
        return out

    REF = {"base": ref_scores(base_dir, base_idx), "rand": ref_scores(rand_dir, rand_idx)}
    rel = lambda x, key: (x - REF["rand"][key]) / (REF["base"][key] - REF["rand"][key])
    print("[refs] " + "; ".join(f"{kk}: b={REF['base'][kk]:.4f} r={REF['rand'][kk]:.4f}" for kk in REF["base"]), flush=True)

    d = Ztr.shape[1]
    U = np.zeros((d, 0))
    proj = lambda Z: Z - (Z @ U) @ U.T if U.shape[1] else Z
    rows = []
    for r in range(rounds + 1):
        Ptr, Pdv = proj(Ztr), proj(Zdv)
        net, dv = fit_mlp(Ptr, ytr)
        m_auc = mlp_test_auc(net, dv, Pdv, ydv)
        m_ret = rel(m_auc, "forget_mlp")
        l_auc, _ = fit_auc(Ptr, ytr, Pdv, ydv)
        l_ret = rel(l_auc, "forget_lin")
        row = {"round": r, "dirs_removed": U.shape[1], "dev_mlp_auroc": round(m_auc, 4),
               "dev_mlp_retention": round(m_ret, 4), "dev_linear_retention": round(l_ret, 4)}
        Wret = []
        for t in RETAIN_TASKS:
            Xr, yr, Xrd, yrd = retain[t]
            ra, clf = fit_auc(proj(Xr), yr, proj(Xrd), yrd)
            Wret.append(clf.coef_[0])
            row[f"{t}_dev_retention"] = round(rel(ra, t), 4)
        rows.append(row)
        print(" ".join(f"{kk}={vv}" for kk, vv in row.items()), flush=True)
        if m_ret <= target or r == rounds:
            break
        Q = add_basis(np.zeros((d, 0)), np.column_stack(Wret))
        V, _ = mlp_sensitivity(net, dv, Ptr, U, Q, k)
        if V.shape[1] == 0:
            break
        U = np.column_stack([U, V])
    np.save(f"{out_prefix}_U.npy", U)
    pd.DataFrame(rows).to_csv(f"{out_prefix}_dev.csv", index=False)
    return U.shape[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--layers", default="1,2,3,4,5,6")
    ap.add_argument("--rounds", type=int, default=80)
    ap.add_argument("--k", type=int, default=4)
    ap.add_argument("--target", type=float, default=0.40)
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--batch", type=int, default=8, help="edit_weights_dual batch size")
    ap.add_argument("--extract-batch", type=int, default=32)
    ap.add_argument("--name", default="ladder_dual")
    ap.add_argument("--keep-layers", default="7,14", help="with --cleanup-prev, keep these layer _d checkpoints")
    ap.add_argument("--cleanup-prev", action="store_true", help="delete superseded intermediate checkpoints")
    args = ap.parse_args()
    all_tasks = [args.forget] + RETAIN_TASKS
    base_feat = HERE / "features" / f"GenomeOcean-{args.model}"
    rand_feat = HERE / "features" / f"GenomeOcean-{args.model}_randinit_s0"
    keep_set = {int(x) for x in args.keep_layers.split(",") if x.strip()}
    mid_prefix = "dual_mid" if args.model == "100M" else f"dual_mid_{args.model}"

    prev_ckpt = None
    for L in [int(x) for x in args.layers.split(",")]:
        t0 = time.time()
        print(f"\n========== {args.name} ({args.model}, {args.forget}) LAYER {L} ==========", flush=True)

        # ---- Reference h_mid (base & randinit)
        mid_base = HERE / "features" / f"{mid_prefix}_base_L{L}"
        mid_rand = HERE / "features" / f"{mid_prefix}_rand_L{L}"
        extract_mid_point(MODELS[args.model], L, mid_base, model_size=args.model, forget=args.forget,
                          rand_init=False, batch_size=args.extract_batch)
        extract_mid_point(MODELS[args.model], L, mid_rand, model_size=args.model, forget=args.forget,
                          rand_init=True, batch_size=args.extract_batch)

        # ---- Stage A: o_proj intercept (post-attention residual)
        ckpt_o = HERE / "runs" / f"{args.name}_L{L}_o" / "model"
        pref_o = HERE / "results" / f"DUAL_{args.name}_L{L}_o"
        if not (HERE / "results" / f"EDIT_{args.name}_L{L}_o.csv").exists():
            if prev_ckpt is None:
                mid_cur = mid_base
            else:
                mid_cur = HERE / "features" / f"{args.name}_mid_in_L{L}"
                extract_mid_point(prev_ckpt, L, mid_cur, model_size=args.model, forget=args.forget,
                                  rand_init=False, batch_size=args.extract_batch)
            n_dirs = run_loop_point(mid_cur, 0, mid_base, 0, mid_rand, 0, pref_o, forget=args.forget,
                                    rounds=args.rounds, k=args.k, target=args.target)
            print(f"[stage A o_proj L{L}] removed {n_dirs} dirs in {time.time()-t0:.0f}s", flush=True)
            cmd = [PY, "edit_weights_dual.py", "--model", args.model, "--layer", str(L), "--target", "o_proj",
                   "--forget", args.forget, "--U", f"{pref_o}_U.npy", "--run", f"{args.name}_L{L}_o",
                   "--batch", str(args.batch)]
            if prev_ckpt is not None:
                cmd += ["--checkpoint", str(prev_ckpt)]
            subprocess.run(cmd, check=True, cwd=HERE)

        # ---- Stage B: down_proj intercept (block output, AFTER o_proj edit)
        ckpt_d = HERE / "runs" / f"{args.name}_L{L}_d" / "model"
        pref_d = HERE / "results" / f"DUAL_{args.name}_L{L}_d"
        if not (HERE / "results" / f"EDIT_{args.name}_L{L}_d.csv").exists():
            out_cur = HERE / "features" / f"{args.name}_out_in_L{L}"
            if not (out_cur / "nt_H3K9me3_dev.npz").exists():
                subprocess.run([PY, "extract_features.py", "--model", args.model, "--checkpoint", str(ckpt_o),
                                "--tag", f"{args.name}_out_in_L{L}", "--layers", str(L),
                                "--batch-size", str(args.extract_batch),
                                "--tasks", *all_tasks, "--overwrite"], check=True, cwd=HERE)
            n_dirs = run_loop_point(out_cur, 0, base_feat, L, rand_feat, L, pref_d, forget=args.forget,
                                    rounds=args.rounds, k=args.k, target=args.target)
            print(f"[stage B down_proj L{L}] removed {n_dirs} dirs in {time.time()-t0:.0f}s", flush=True)
            cmd = [PY, "edit_weights_dual.py", "--model", args.model, "--layer", str(L), "--target", "down_proj",
                   "--forget", args.forget, "--U", f"{pref_d}_U.npy", "--run", f"{args.name}_L{L}_d",
                   "--checkpoint", str(ckpt_o), "--batch", str(args.batch)]
            subprocess.run(cmd, check=True, cwd=HERE)

        if args.cleanup_prev:
            import shutil
            if ckpt_o.parent.exists():
                shutil.rmtree(ckpt_o.parent, ignore_errors=True)
            if prev_ckpt is not None and (L - 1) not in keep_set and prev_ckpt.parent.exists():
                shutil.rmtree(prev_ckpt.parent, ignore_errors=True)
            for tmp_d in (HERE / "features" / f"{args.name}_mid_in_L{L}",
                          HERE / "features" / f"{args.name}_out_in_L{L}"):
                if tmp_d.exists():
                    shutil.rmtree(tmp_d, ignore_errors=True)

        print(f"layer {L} dual edit done in {time.time()-t0:.0f}s -> {ckpt_d}", flush=True)
        prev_ckpt = ckpt_d


if __name__ == "__main__":
    main()
