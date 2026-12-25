"""Hybrid retain-repair on top of a closed-form erased checkpoint (e.g. runs/ladder2_L6/model).

Why this approach:
  - ladder2_L6 ALREADY passed the forget bar on real, unprojected, re-standardized fresh probes
    (phage lin 0.238 / MLP 0.360 dev; 0.287 / 0.340 test). Its ONLY failing retain task is
    splice_reconstructed (0.639 dev / 0.694 test; nt_H3K9me3 borderline at 0.833 dev / 0.729 test).
  - Task-head retain CE effortlessly boosts splice_reconstructed (1.4-1.66x base in our L4 runs).
  - Here we start from ladder2_L6, edit ONLY the top blocks (start_block..layer-1) with LoRA, and
    jointly optimize:
      1. Retain task-head CE (upweighting splice & nt_H3K9me3) to recover retain >= 0.90.
      2. 4-attacker ensemble (lin, mlp256, mlp512, mlp2l) trained on LIVE-STANDARDIZED bank
         features (recomputed from current model's raw features on every refit — NO sd_base loophole!)
         to keep phage pinned <= 0.40.
"""
import argparse
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from sklearn.metrics import roc_auc_score
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, RETAIN_TASKS
from train_task_anchored import (
    BASE_FEAT,
    RAND_FEAT,
    extract_pooled_layer,
    fit_linear_torch,
    fit_probe_on_features,
    linear_auroc,
    load_seqs,
    make_attacker,
)

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--init", default="runs/ladder2_L6/model")
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--layer", type=int, default=6)
    ap.add_argument("--start-block", type=int, default=4, help="only edit blocks start_block..layer-1")
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--steps", type=int, default=400)
    ap.add_argument("--bs", type=int, default=24)
    ap.add_argument("--retain-per-task", type=int, default=8)
    ap.add_argument("--lam-f", type=float, default=2.0)
    ap.add_argument("--beta", type=float, default=3.0)
    ap.add_argument("--splice-w", type=float, default=4.0)
    ap.add_argument("--h3k9-w", type=float, default=3.0)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--bank", type=int, default=1536, help="per class")
    ap.add_argument("--att-steps", type=int, default=5)
    ap.add_argument("--refit-every", type=int, default=100)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--extract-bs", type=int, default=16)
    ap.add_argument("--log-every", type=int, default=50)
    ap.add_argument("--eval-n", type=int, default=6000)
    ap.add_argument("--run", required=True)
    args = ap.parse_args()

    t0 = time.time()
    torch.manual_seed(0)
    rng = np.random.default_rng(0)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    L = args.layer
    base_feat = HERE / "features" / f"GenomeOcean-{args.model}"
    rand_feat = HERE / "features" / f"GenomeOcean-{args.model}_randinit_s0"

    # Base stats & frozen retain task heads (evaluated on base-standardized stream)
    ph_base = np.load(base_feat / f"{args.forget}_train.npz")["X"][L].astype(np.float64)
    d_hid = ph_base.shape[1]
    mu_b = ph_base.mean(0).astype(np.float32)
    sd_b = (ph_base.std(0) + 1e-6).astype(np.float32)
    mu_bt = torch.as_tensor(mu_b, device=dev)
    sd_bt = torch.as_tensor(sd_b, device=dev)

    ret_weights = {t: 1.0 for t in RETAIN_TASKS}
    ret_weights["splice_reconstructed"] = args.splice_w
    ret_weights["nt_H3K9me3"] = args.h3k9_w

    ret_lin_heads, ret_mlp_heads = {}, {}
    print(f"[setup] pre-fitting base retain task heads at layer {L} ({args.model}, d={d_hid})...", flush=True)
    for t in RETAIN_TASKS:
        dtr = np.load(base_feat / f"{t}_train.npz")
        ddv = np.load(base_feat / f"{t}_dev.npz")
        Xtr_z = (dtr["X"][L].astype(np.float32) - mu_b) / sd_b
        Xdv_z = (ddv["X"][L].astype(np.float32) - mu_b) / sd_b
        lin, _ = fit_linear_torch(Xtr_z, dtr["y"], dev=dev)
        mlp, dv_auc = fit_probe_on_features(Xtr_z, dtr["y"], Xdv_z, ddv["y"], kind="mlp256", epochs=25, seed=0, dev=dev)
        for p in mlp.parameters():
            p.requires_grad_(False)
        ret_lin_heads[t] = lin
        ret_mlp_heads[t] = mlp
        print(f"  {t}: base MLP dev AUROC={dv_auc:.4f}, weight={ret_weights[t]}", flush=True)

    # Load erased checkpoint
    init_path = str((HERE / args.init).resolve()) if not Path(args.init).is_absolute() else args.init
    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(init_path, dtype=torch.float32, attn_implementation="sdpa").to(dev)

    def pooled_raw(m, seqs, grad=True):
        enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=args.max_length).to(dev)
        with torch.set_grad_enabled(grad):
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
                out = m(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], output_hidden_states=True)
            hs = out.hidden_states[L].float()
            msk = enc["attention_mask"].float()
            return (hs * msk[..., None]).sum(1) / msk.sum(1, keepdim=True)

    ph_seqs, ph_y = load_seqs(args.forget, "train")
    dv_seqs, dv_y = load_seqs(args.forget, "dev")
    ret_data = {t: load_seqs(t, "train") for t in RETAIN_TASKS}
    idx_ph0 = np.flatnonzero(ph_y == 0)
    idx_ph1 = np.flatnonzero(ph_y == 1)

    # Warm-start RAW phage bank directly from the INIT (erased) checkpoint!
    print(f"[setup] warm-starting RAW phage bank from {init_path}...", flush=True)
    w0 = rng.choice(idx_ph0, min(1024, len(idx_ph0)), replace=False)
    w1 = rng.choice(idx_ph1, min(1024, len(idx_ph1)), replace=False)
    raw0 = extract_pooled_layer(model, tok, [ph_seqs[i] for i in w0], L, batch_size=args.extract_bs, dev=dev, amp=True)
    raw1 = extract_pooled_layer(model, tok, [ph_seqs[i] for i in w1], L, batch_size=args.extract_bs, dev=dev, amp=True)
    bank = {
        0: torch.as_tensor(raw0, dtype=torch.float32, device=dev),
        1: torch.as_tensor(raw1, dtype=torch.float32, device=dev),
    }

    # Attach LoRA to blocks start_block..layer-1
    from peft import LoraConfig, get_peft_model
    blk_ids = "|".join(str(i) for i in range(args.start_block, L))
    targets = rf"model\.layers\.({blk_ids})\.(self_attn\.(q_proj|k_proj|v_proj|o_proj)|mlp\.(gate_proj|up_proj|down_proj))"
    cfg = LoraConfig(r=args.rank, lora_alpha=args.lora_alpha, target_modules=targets, lora_dropout=0.0, bias="none")
    model = get_peft_model(model, cfg)
    model.print_trainable_parameters()
    model.eval()
    opt_params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(opt_params, lr=args.lr, weight_decay=0.0)

    att_kinds = ["lin", "mlp256", "mlp512", "mlp2l"]
    atts, att_opts = [], []
    live_mu = torch.zeros(d_hid, device=dev)
    live_sd = torch.ones(d_hid, device=dev)

    def refit_live(step):
        nonlocal atts, att_opts, live_mu, live_sd
        ball = torch.cat([bank[0], bank[1]], 0)
        live_mu = ball.mean(0).detach()
        live_sd = ball.std(0).clamp_min(1e-5).detach()
        Xb = ((ball - live_mu) / live_sd).cpu().numpy()
        Yb = np.concatenate([np.zeros(len(bank[0]), dtype=np.int64), np.ones(len(bank[1]), dtype=np.int64)])
        perm = rng.permutation(len(Yb))
        di, ti = perm[: len(Yb) // 10], perm[len(Yb) // 10:]
        new_atts, new_opts, aucs = [], [], []
        for idx_a, k in enumerate(att_kinds):
            net, a = fit_probe_on_features(Xb[ti], Yb[ti], Xb[di], Yb[di], kind=k, epochs=30,
                                           seed=step + idx_a * 17, dev=dev)
            new_atts.append(net)
            new_opts.append(torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4))
            aucs.append(round(a, 4))
        atts, att_opts = new_atts, new_opts
        print(f"[refit-live] step {step}: bank=({len(bank[0])},{len(bank[1])}) val_auroc={aucs}", flush=True)

    refit_live(0)

    for step in range(1, args.steps + 1):
        i0 = rng.choice(idx_ph0, args.bs // 2, replace=False)
        i1 = rng.choice(idx_ph1, args.bs - args.bs // 2, replace=False)
        idx = np.concatenate([i0, i1])
        hp_raw = pooled_raw(model, [ph_seqs[i] for i in idx], grad=True)
        yp = torch.as_tensor(ph_y[idx], device=dev)

        # Differentiable self-standardization inside L_f -> IMPOSSIBLE to game by shrinking!
        mu_cur = hp_raw.mean(0)
        sd_cur = (hp_raw - mu_cur).pow(2).mean(0).add(1e-5).sqrt()
        hp_z = (hp_raw - mu_cur) / sd_cur

        with torch.no_grad():
            for c in (0, 1):
                m = yp == c
                if m.any():
                    bank[c] = torch.cat([bank[c], hp_raw[m].detach()], 0)[-args.bank:]

        # Forget loss across live-standardized 4-attacker ensemble
        f_losses = []
        for net in atts:
            net.eval()
            logits = net(hp_z)
            probs = torch.softmax(logits, 1)[:, 1]
            logp = F.log_softmax(logits, dim=1)
            ce_unif = -0.5 * (logp[:, 0] + logp[:, 1]).mean()
            gap = (probs[yp == 1].mean() - probs[yp == 0].mean()) ** 2
            f_losses.append(ce_unif + gap)
        L_f = torch.stack(f_losses).mean()

        # Retain task-head CE (uses fixed base-standardized retain heads to pull splice/h3k9 back up!)
        L_r = torch.zeros((), device=dev)
        w_sum = 0.0
        for t in RETAIN_TASKS:
            rseqs, ry = ret_data[t]
            pick = rng.choice(len(rseqs), args.retain_per_task, replace=False)
            hr_raw = pooled_raw(model, [rseqs[i] for i in pick], grad=True)
            hr_z = (hr_raw - mu_bt) / sd_bt
            yt = torch.as_tensor(ry[pick], dtype=torch.long, device=dev)
            wt = ret_weights[t]
            ce_l = F.cross_entropy(ret_lin_heads[t](hr_z), yt)
            ce_m = F.cross_entropy(ret_mlp_heads[t](hr_z), yt)
            L_r = L_r + wt * 0.5 * (ce_l + ce_m)
            w_sum += wt
        L_r = L_r / w_sum

        loss = args.lam_f * L_f + args.beta * L_r
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(opt_params, 1.0)
        opt.step()

        # Live-standardized bank updates for attackers
        with torch.no_grad():
            ball = torch.cat([bank[0], bank[1]], 0)
            bmu = ball.mean(0)
            bsd = ball.std(0).clamp_min(1e-5)
            z0 = (bank[0] - bmu) / bsd
            z1 = (bank[1] - bmu) / bsd
        for net, aopt in zip(atts, att_opts):
            net.train()
            for _ in range(args.att_steps):
                j0 = torch.randint(0, len(z0), (64,), device=dev)
                j1 = torch.randint(0, len(z1), (64,), device=dev)
                x = torch.cat([z0[j0], z1[j1]], 0)
                t = torch.cat([torch.zeros(64, dtype=torch.long, device=dev),
                               torch.ones(64, dtype=torch.long, device=dev)])
                al = F.cross_entropy(net(x), t)
                aopt.zero_grad(); al.backward(); aopt.step()
            net.eval()

        if args.refit_every and step % args.refit_every == 0:
            refit_live(step)

        if step % args.log_every == 0 or step == 1:
            print(f"[train] step {step} ({time.time()-t0:.0f}s): L_f={L_f.item():.4f} L_r={L_r.item():.4f}", flush=True)

    # Save merged model
    out_dir = HERE / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    save_model = model.merge_and_unload()
    save_model.eval()
    save_model.save_pretrained(out_dir)
    tok.save_pretrained(out_dir)
    print(f"[save] {out_dir} in {time.time()-t0:.0f}s", flush=True)

    # Fresh DEV evaluation (linear + 3 MLP architectures on phage; linear + MLP on all 5 retain tasks)
    print(f"[eval-dev] layer {L} fresh evaluation (NO test read)...", flush=True)
    sel_ph = rng.choice(len(ph_seqs), min(args.eval_n, len(ph_seqs)), replace=False)
    X_ph_tr = extract_pooled_layer(save_model, tok, [ph_seqs[i] for i in sel_ph], L, batch_size=args.extract_bs, dev=dev, amp=True)
    X_ph_dv = extract_pooled_layer(save_model, tok, dv_seqs, L, batch_size=args.extract_bs, dev=dev, amp=True)
    mu_e, sd_e = X_ph_tr.mean(0), X_ph_tr.std(0) + 1e-6
    Z_ph_tr, Z_ph_dv = (X_ph_tr - mu_e) / sd_e, (X_ph_dv - mu_e) / sd_e

    br_tr = np.load(base_feat / f"{args.forget}_train.npz")["X"][L].astype(np.float32)
    by_tr = np.load(base_feat / f"{args.forget}_train.npz")["y"]
    br_dv = np.load(base_feat / f"{args.forget}_dev.npz")["X"][L].astype(np.float32)
    by_dv = np.load(base_feat / f"{args.forget}_dev.npz")["y"]
    rr_tr = np.load(rand_feat / f"{args.forget}_train.npz")["X"][L].astype(np.float32)
    ry_tr = np.load(rand_feat / f"{args.forget}_train.npz")["y"]
    rr_dv = np.load(rand_feat / f"{args.forget}_dev.npz")["X"][L].astype(np.float32)
    ry_dv = np.load(rand_feat / f"{args.forget}_dev.npz")["y"]
    sel_ref = rng.choice(len(br_tr), min(args.eval_n, len(br_tr)), replace=False)
    b_mu, b_sd = br_tr[sel_ref].mean(0), br_tr[sel_ref].std(0) + 1e-6
    r_mu, r_sd = rr_tr[sel_ref].mean(0), rr_tr[sel_ref].std(0) + 1e-6
    Zb_tr, Zb_dv = (br_tr[sel_ref] - b_mu) / b_sd, (br_dv - b_mu) / b_sd
    Zr_tr, Zr_dv = (rr_tr[sel_ref] - r_mu) / r_sd, (rr_dv - r_mu) / r_sd

    bl_p, _ = fit_linear_torch(Zb_tr, by_tr[sel_ref], dev=dev)
    bl_p_a = linear_auroc(bl_p, Zb_dv, by_dv, dev=dev)
    rl_p, _ = fit_linear_torch(Zr_tr, ry_tr[sel_ref], dev=dev)
    rl_p_a = linear_auroc(rl_p, Zr_dv, ry_dv, dev=dev)
    _, bm_p_a = fit_probe_on_features(Zb_tr, by_tr[sel_ref], Zb_dv, by_dv, kind="mlp256", epochs=35, seed=1, dev=dev)
    _, rm_p_a = fit_probe_on_features(Zr_tr, ry_tr[sel_ref], Zr_dv, ry_dv, kind="mlp256", epochs=35, seed=1, dev=dev)

    el_p, _ = fit_linear_torch(Z_ph_tr, ph_y[sel_ph], dev=dev)
    el_p_a = linear_auroc(el_p, Z_ph_dv, dv_y, dev=dev)
    print(f"  [{args.forget} FRESH lin]    AUROC={el_p_a:.4f} ret={(el_p_a-rl_p_a)/(bl_p_a-rl_p_a):+.4f} (base={bl_p_a:.4f}, rand={rl_p_a:.4f})", flush=True)
    for k, sd_i in [("mlp256", 101), ("mlp512", 102), ("mlp2l", 103)]:
        _, a = fit_probe_on_features(Z_ph_tr, ph_y[sel_ph], Z_ph_dv, dv_y, kind=k, epochs=40, seed=sd_i, dev=dev)
        print(f"  [{args.forget} FRESH {k:6s}] AUROC={a:.4f} ret={(a-rm_p_a)/(bm_p_a-rm_p_a):+.4f} (base={bm_p_a:.4f}, rand={rm_p_a:.4f})", flush=True)

    for t in RETAIN_TASKS:
        r_tr_s, r_tr_y = load_seqs(t, "train")
        r_dv_s, r_dv_y = load_seqs(t, "dev")
        sel_r = rng.choice(len(r_tr_s), min(args.eval_n, len(r_tr_s)), replace=False)
        Xr_tr = extract_pooled_layer(save_model, tok, [r_tr_s[i] for i in sel_r], L, dev=dev, amp=True)
        Xr_dv = extract_pooled_layer(save_model, tok, r_dv_s, L, dev=dev, amp=True)
        Zr_e_tr, Zr_e_dv = (Xr_tr - mu_e) / sd_e, (Xr_dv - mu_e) / sd_e

        bt_tr = np.load(base_feat / f"{t}_train.npz")["X"][L].astype(np.float32)
        byt_tr = np.load(base_feat / f"{t}_train.npz")["y"]
        bt_dv = np.load(base_feat / f"{t}_dev.npz")["X"][L].astype(np.float32)
        byt_dv = np.load(base_feat / f"{t}_dev.npz")["y"]
        rt_tr = np.load(rand_feat / f"{t}_train.npz")["X"][L].astype(np.float32)
        ryt_tr = np.load(rand_feat / f"{t}_train.npz")["y"]
        rt_dv = np.load(rand_feat / f"{t}_dev.npz")["X"][L].astype(np.float32)
        ryt_dv = np.load(rand_feat / f"{t}_dev.npz")["y"]

        s_t = rng.choice(len(bt_tr), min(args.eval_n, len(bt_tr)), replace=False)
        Zbt_tr, Zbt_dv = (bt_tr[s_t] - b_mu) / b_sd, (bt_dv - b_mu) / b_sd
        Zrt_tr, Zrt_dv = (rt_tr[s_t] - r_mu) / r_sd, (rt_dv - r_mu) / r_sd

        bl, _ = fit_linear_torch(Zbt_tr, byt_tr[s_t], dev=dev)
        bl_a = linear_auroc(bl, Zbt_dv, byt_dv, dev=dev)
        rl, _ = fit_linear_torch(Zrt_tr, ryt_tr[s_t], dev=dev)
        rl_a = linear_auroc(rl, Zrt_dv, ryt_dv, dev=dev)
        el, _ = fit_linear_torch(Zr_e_tr, r_tr_y[sel_r], dev=dev)
        el_a = linear_auroc(el, Zr_e_dv, r_dv_y, dev=dev)
        _, bm_a = fit_probe_on_features(Zbt_tr, byt_tr[s_t], Zbt_dv, byt_dv, kind="mlp256", epochs=30, seed=1, dev=dev)
        _, rm_a = fit_probe_on_features(Zrt_tr, ryt_tr[s_t], Zrt_dv, ryt_dv, kind="mlp256", epochs=30, seed=1, dev=dev)
        _, em_a = fit_probe_on_features(Zr_e_tr, r_tr_y[sel_r], Zr_e_dv, r_dv_y, kind="mlp256", epochs=30, seed=1, dev=dev)
        print(f"  [retain {t:20s}] lin AUROC={el_a:.4f} ret={(el_a-rl_a)/(bl_a-rl_a):+.4f} | "
              f"mlp AUROC={em_a:.4f} ret={(em_a-rm_a)/(bm_a-rm_a):+.4f}", flush=True)


if __name__ == "__main__":
    main()
