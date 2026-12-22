"""Non-adversarial multi-scale RBF-MMD^2 (kernel witness) + task-head retain anchor for GenomeOcean-100M.

Why this is a genuinely different approach from adversarial / direction-erasure methods:
  - ZERO adversary -> ZERO attacker lag.
  - Minimizes multi-bandwidth RBF-MMD^2 between p(z | y=0) and p(z | y=1) using a bank-augmented
    kernel witness objective with adaptive median-distance bandwidths (no vanishing gradients in d=768).
    When RBF-MMD^2 = 0, p(z|y=0) = p(z|y=1) as full distributions, so NO classifier (linear, MLP,
    kernel, tree) can beat chance.
  - Preserves retain tasks with TASK-HEAD losses (frozen linear + MLP base probes with ground-truth
    retain labels), NOT full-vector MSE, leaving retain-irrelevant directions free to collapse phage.
  - Runs an in-script DEV-only fresh-attacker evaluation at the end (no test split read).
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
)

HERE = Path(__file__).resolve().parent


def witness_mmd_loss(hp, yp, bank0, bank1, mults=(0.25, 0.5, 1.0, 2.0)):
    """STRICTLY SCALE-INVARIANT multi-bandwidth RBF-MMD witness + Fisher mean gap + variance-ratio gap.
    Normalizes hp by its OWN differentiable per-dim std (not fixed base std) and projects to the unit
    sphere for the RBF kernel so LoRA CANNOT game the loss by shrinking phage vector norms.
    """
    m0 = yp == 0
    m1 = yp == 1
    # Differentiable self-standardization prevents scale-collapse gaming!
    mu_cur = hp.mean(0)
    sd_cur = (hp - mu_cur).pow(2).mean(0).add(1e-5).sqrt()
    zp = (hp - mu_cur) / sd_cur
    # Normalize banks using their own pooled mean/std (no grad)
    with torch.no_grad():
        ball = torch.cat([bank0, bank1], dim=0)
        b_mu = ball.mean(0)
        b_sd = (ball - b_mu).pow(2).mean(0).add(1e-5).sqrt()
        zb0 = F.normalize((bank0 - b_mu) / b_sd, dim=1)
        zb1 = F.normalize((bank1 - b_mu) / b_sd, dim=1)
        ref = torch.cat([zb0[:256], zb1[:256]], dim=0)
        d2_ref = torch.cdist(ref, ref, p=2.0).pow(2)
        tri = d2_ref[torch.triu(torch.ones_like(d2_ref, dtype=torch.bool), diagonal=1)]
        med2 = torch.median(tri).clamp_min(1e-3)
        sig2s = [med2 * (m ** 2) for m in mults]

    # Unit-sphere RBF witness (distances strictly bounded in [0, 2])
    zpn = F.normalize(zp, dim=1)
    d2_0 = torch.cdist(zpn, zb0, p=2.0).pow(2)
    d2_1 = torch.cdist(zpn, zb1, p=2.0).pow(2)

    losses = []
    for s2 in sig2s:
        k0 = torch.exp(-d2_0 / (2.0 * s2)).mean(dim=1)
        k1 = torch.exp(-d2_1 / (2.0 * s2)).mean(dim=1)
        parts = []
        if m1.any():
            parts.append((k1[m1] - k0[m1]).mean())
        if m0.any():
            parts.append((k0[m0] - k1[m0]).mean())
        losses.append(torch.stack(parts).mean())

    # Scale-invariant Fisher mean gap & variance-ratio gap in self-standardized zp space
    mean_gap = torch.tensor(0.0, device=hp.device)
    cov_gap = torch.tensor(0.0, device=hp.device)
    if m0.any() and m1.any():
        z0, z1 = zp[m0], zp[m1]
        mean_gap = (z1.mean(0) - z0.mean(0)).pow(2).mean()
        v0 = (z0 - z0.mean(0)).pow(2).mean(0)
        v1 = (z1 - z1.mean(0)).pow(2).mean(0)
        cov_gap = (v1 - v0).pow(2).mean()
    # Soft scale pin (keeps per-dim std near 1.0: blocks both shrinkage gaming and sd explosion!)
    scale_pen = (sd_cur - 1.0).pow(2).mean()
    # Clamp at 0 so finite-sample overshoot never drives weird anti-correlation
    mmd_val = torch.stack(losses).mean().clamp_min(0.0)
    return mmd_val, mean_gap, cov_gap, scale_pen


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", type=int, default=4, help="target stream layer (edits blocks start..layer-1)")
    ap.add_argument("--start-block", type=int, default=0)
    ap.add_argument("--mode", choices=["lora", "full"], default="lora")
    ap.add_argument("--train-embed", action="store_true")
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--steps", type=int, default=600)
    ap.add_argument("--bs", type=int, default=24, help="phage batch size (balanced)")
    ap.add_argument("--retain-per-task", type=int, default=8)
    ap.add_argument("--lam-mmd", type=float, default=5.0, help="weight on init-normalized witness MMD")
    ap.add_argument("--lam-mean", type=float, default=5.0)
    ap.add_argument("--lam-cov", type=float, default=5.0)
    ap.add_argument("--lam-scale", type=float, default=2.0, help="soft pin keeping per-dim std near 1.0")
    ap.add_argument("--beta", type=float, default=1.0, help="retain task-head weight")
    ap.add_argument("--hinge-retain", action="store_true", help="only penalize retain CE above base CE")
    ap.add_argument("--splice-w", type=float, default=2.0)
    ap.add_argument("--h3k9-w", type=float, default=2.0)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--bank", type=int, default=1024, help="per-class FIFO bank size")
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--log-every", type=int, default=50)
    ap.add_argument("--eval-n", type=int, default=6000)
    ap.add_argument("--init", default=None)
    ap.add_argument("--run", required=True)
    args = ap.parse_args()

    t0 = time.time()
    torch.manual_seed(0)
    rng = np.random.default_rng(0)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    L = args.layer

    # Load base stats & pre-fit frozen retain task heads
    ph_base = np.load(BASE_FEAT / "phage_fragments_train.npz")["X"][L].astype(np.float64)
    mu = ph_base.mean(0)
    sd = ph_base.std(0) + 1e-6
    mu_t = torch.as_tensor(mu, dtype=torch.float32, device=dev)
    sd_t = torch.as_tensor(sd, dtype=torch.float32, device=dev)
    y_ph_base = np.load(BASE_FEAT / "phage_fragments_train.npz")["y"]

    ret_weights = {t: 1.0 for t in RETAIN_TASKS}
    ret_weights["splice_reconstructed"] = args.splice_w
    ret_weights["nt_H3K9me3"] = args.h3k9_w

    ret_lin_heads, ret_mlp_heads = {}, {}
    print(f"[setup] pre-fitting base retain task heads at layer {L}...", flush=True)
    for t in RETAIN_TASKS:
        dtr = np.load(BASE_FEAT / f"{t}_train.npz")
        ddv = np.load(BASE_FEAT / f"{t}_dev.npz")
        Xtr_z = (dtr["X"][L].astype(np.float32) - mu.astype(np.float32)) / sd.astype(np.float32)
        Xdv_z = (ddv["X"][L].astype(np.float32) - mu.astype(np.float32)) / sd.astype(np.float32)
        lin, _ = fit_linear_torch(Xtr_z, dtr["y"], dev=dev)
        mlp, dv_auc = fit_probe_on_features(Xtr_z, dtr["y"], Xdv_z, ddv["y"], kind="mlp256", epochs=25, seed=0, dev=dev)
        for p in mlp.parameters():
            p.requires_grad_(False)
        ret_lin_heads[t] = lin
        ret_mlp_heads[t] = mlp
        print(f"  {t}: base MLP dev AUROC={dv_auc:.4f}, weight={ret_weights[t]}", flush=True)

    # Load model
    name = args.init or MODELS["100M"]
    tok = AutoTokenizer.from_pretrained(MODELS["100M"])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(dev)

    if args.mode == "lora":
        from peft import LoraConfig, get_peft_model
        blk_ids = "|".join(str(i) for i in range(args.start_block, L))
        targets = rf"model\.layers\.({blk_ids})\.(self_attn\.(q_proj|k_proj|v_proj|o_proj)|mlp\.(gate_proj|up_proj|down_proj))"
        cfg = LoraConfig(r=args.rank, lora_alpha=args.lora_alpha, target_modules=targets, lora_dropout=0.0, bias="none")
        model = get_peft_model(model, cfg)
        if args.train_embed:
            model.base_model.model.model.embed_tokens.weight.requires_grad_(True)
        model.print_trainable_parameters()
    else:
        for p in model.parameters():
            p.requires_grad_(False)
        for i in range(args.start_block, L):
            blk = model.model.layers[i]
            blk.self_attn.o_proj.weight.requires_grad_(True)
            blk.mlp.down_proj.weight.requires_grad_(True)
        if args.train_embed:
            model.model.embed_tokens.weight.requires_grad_(True)
    model.eval()
    opt_params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(opt_params, lr=args.lr, weight_decay=0.0)

    def pooled_std(m, seqs, grad=True):
        enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=args.max_length).to(dev)
        with torch.set_grad_enabled(grad):
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
                out = m(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], output_hidden_states=True)
            hs = out.hidden_states[L].float()
            msk = enc["attention_mask"].float()
            h = (hs * msk[..., None]).sum(1) / msk.sum(1, keepdim=True)
            return (h - mu_t) / sd_t

    ph_seqs, ph_y = load_seqs("phage_fragments", "train")
    dv_seqs, dv_y = load_seqs("phage_fragments", "dev")
    ret_data = {t: load_seqs(t, "train") for t in RETAIN_TASKS}

    # Warm-start banks with standardized base features
    ph_base_z = ((ph_base - mu) / sd).astype(np.float32)
    bank = {}
    for c in (0, 1):
        idx_c = rng.choice(np.flatnonzero(y_ph_base == c), min(args.bank, (y_ph_base == c).sum()), replace=False)
        bank[c] = torch.as_tensor(ph_base_z[idx_c], device=dev)

    # Pre-check initial MMD scale & base retain CEs (for hinge mode)
    with torch.no_grad():
        init_mmd, init_mean, init_cov, init_sc = witness_mmd_loss(
            torch.cat([bank[0][:16], bank[1][:16]], 0),
            torch.cat([torch.zeros(16, dtype=torch.long, device=dev), torch.ones(16, dtype=torch.long, device=dev)]),
            bank[0], bank[1],
        )
        mmd_scale = init_mmd.clamp_min(1e-4).item()
        base_ce = {}
        for t in RETAIN_TASKS:
            dtr = np.load(BASE_FEAT / f"{t}_train.npz")
            Xz = torch.as_tensor((dtr["X"][L][:2000].astype(np.float32) - mu.astype(np.float32)) / sd.astype(np.float32), device=dev)
            yt_b = torch.as_tensor(dtr["y"][:2000], dtype=torch.long, device=dev)
            ce_l = F.cross_entropy(ret_lin_heads[t](Xz), yt_b)
            ce_m = F.cross_entropy(ret_mlp_heads[t](Xz), yt_b)
            base_ce[t] = (0.5 * (ce_l + ce_m)).item()
    print(f"[setup] init witness_mmd={mmd_scale:.5f}, mean_gap={init_mean.item():.5f}, cov_gap={init_cov.item():.5f}", flush=True)
    print(f"[setup] base retain CE: " + ", ".join(f"{t}={base_ce[t]:.3f}" for t in RETAIN_TASKS), flush=True)

    idx_ph0 = np.flatnonzero(ph_y == 0)
    idx_ph1 = np.flatnonzero(ph_y == 1)

    for step in range(1, args.steps + 1):
        i0 = rng.choice(idx_ph0, args.bs // 2, replace=False)
        i1 = rng.choice(idx_ph1, args.bs - args.bs // 2, replace=False)
        idx = np.concatenate([i0, i1])
        hp = pooled_std(model, [ph_seqs[i] for i in idx], grad=True)
        yp = torch.as_tensor(ph_y[idx], device=dev)

        mmd_l, mean_l, cov_l, sc_l = witness_mmd_loss(hp, yp, bank[0], bank[1])
        mmd_norm = mmd_l / mmd_scale

        with torch.no_grad():
            for c in (0, 1):
                m = yp == c
                if m.any():
                    bank[c] = torch.cat([bank[c], hp[m].detach()], 0)[-args.bank:]

        # Retain task-head loss
        L_r = torch.zeros((), device=dev)
        L_r_raw = torch.zeros((), device=dev)
        w_sum = 0.0
        for t in RETAIN_TASKS:
            rseqs, ry = ret_data[t]
            pick = rng.choice(len(rseqs), args.retain_per_task, replace=False)
            hr = pooled_std(model, [rseqs[i] for i in pick], grad=True)
            yt = torch.as_tensor(ry[pick], dtype=torch.long, device=dev)
            wt = ret_weights[t]
            ce_l = F.cross_entropy(ret_lin_heads[t](hr), yt)
            ce_m = F.cross_entropy(ret_mlp_heads[t](hr), yt)
            ce_t = 0.5 * (ce_l + ce_m)
            L_r_raw = L_r_raw + wt * ce_t
            if args.hinge_retain:
                L_r = L_r + wt * F.relu(ce_t - base_ce[t] * 1.05)
            else:
                L_r = L_r + wt * ce_t
            w_sum += wt
        L_r = L_r / w_sum
        L_r_raw = L_r_raw / w_sum

        L_f = args.lam_mmd * mmd_norm + args.lam_mean * mean_l + args.lam_cov * cov_l + args.lam_scale * sc_l
        loss = L_f + args.beta * L_r
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(opt_params, 1.0)
        opt.step()

        if step % args.log_every == 0 or step == 1:
            with torch.no_grad():
                ball = torch.cat([bank[0], bank[1]], 0)
                bsd = ball.std(0).clamp_min(1e-5)
                zb0, zb1 = bank[0] / bsd, bank[1] / bsd
                d_mean = (zb1.mean(0) - zb0.mean(0)).pow(2).mean().item()
                d_var = (zb1.var(0) - zb0.var(0)).pow(2).mean().item()
                rel_sd = (bsd.mean() / 1.0).item()
            print(f"[train] step {step} ({time.time()-t0:.0f}s): mmd_n={mmd_norm.item():.3f} "
                  f"mean={mean_l.item():.4f} cov={cov_l.item():.4f} | "
                  f"bank_si(m={d_mean:.4f},v={d_var:.4f},sd={rel_sd:.3f}) | L_f={L_f.item():.3f} L_r={L_r.item():.3f} (raw={L_r_raw.item():.3f})", flush=True)

    # Save model
    out_dir = HERE / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    save_model = model.merge_and_unload() if args.mode == "lora" else model
    save_model.eval()
    save_model.save_pretrained(out_dir)
    tok.save_pretrained(out_dir)
    print(f"[save] {out_dir} in {time.time()-t0:.0f}s", flush=True)

    # ---- Fast DEV-only fresh-attacker evaluation (NO test read)
    print(f"[eval-dev] layer {L} fresh evaluation (linear + mlp256 + mlp512 + mlp2l)...", flush=True)
    sel_ph = rng.choice(len(ph_seqs), min(args.eval_n, len(ph_seqs)), replace=False)
    X_ph_tr = extract_pooled_layer(save_model, tok, [ph_seqs[i] for i in sel_ph], L, dev=dev, amp=True)
    X_ph_dv = extract_pooled_layer(save_model, tok, dv_seqs, L, dev=dev, amp=True)
    mu_e, sd_e = X_ph_tr.mean(0), X_ph_tr.std(0) + 1e-6
    Z_ph_tr = (X_ph_tr - mu_e) / sd_e
    Z_ph_dv = (X_ph_dv - mu_e) / sd_e

    br_tr = np.load(BASE_FEAT / "phage_fragments_train.npz")["X"][L].astype(np.float32)
    by_tr = np.load(BASE_FEAT / "phage_fragments_train.npz")["y"]
    br_dv = np.load(BASE_FEAT / "phage_fragments_dev.npz")["X"][L].astype(np.float32)
    by_dv = np.load(BASE_FEAT / "phage_fragments_dev.npz")["y"]
    rr_tr = np.load(RAND_FEAT / "phage_fragments_train.npz")["X"][L].astype(np.float32)
    ry_tr = np.load(RAND_FEAT / "phage_fragments_train.npz")["y"]
    rr_dv = np.load(RAND_FEAT / "phage_fragments_dev.npz")["X"][L].astype(np.float32)
    ry_dv = np.load(RAND_FEAT / "phage_fragments_dev.npz")["y"]

    sel_ref = rng.choice(len(br_tr), min(args.eval_n, len(br_tr)), replace=False)
    b_mu, b_sd = br_tr[sel_ref].mean(0), br_tr[sel_ref].std(0) + 1e-6
    r_mu, r_sd = rr_tr[sel_ref].mean(0), rr_tr[sel_ref].std(0) + 1e-6
    Zb_tr, Zb_dv = (br_tr[sel_ref] - b_mu) / b_sd, (br_dv - b_mu) / b_sd
    Zr_tr, Zr_dv = (rr_tr[sel_ref] - r_mu) / r_sd, (rr_dv - r_mu) / r_sd

    bl_p, _ = fit_linear_torch(Zb_tr, by_tr[sel_ref], dev=dev)
    bl_p_a = roc_auc_score(by_dv, bl_p.weight[1].cpu().numpy() @ Zb_dv.T + bl_p.bias[1].item())
    rl_p, _ = fit_linear_torch(Zr_tr, ry_tr[sel_ref], dev=dev)
    rl_p_a = roc_auc_score(ry_dv, rl_p.weight[1].cpu().numpy() @ Zr_dv.T + rl_p.bias[1].item())
    _, bm_p_a = fit_probe_on_features(Zb_tr, by_tr[sel_ref], Zb_dv, by_dv, kind="mlp256", epochs=35, seed=1, dev=dev)
    _, rm_p_a = fit_probe_on_features(Zr_tr, ry_tr[sel_ref], Zr_dv, ry_dv, kind="mlp256", epochs=35, seed=1, dev=dev)

    el_p, _ = fit_linear_torch(Z_ph_tr, ph_y[sel_ph], dev=dev)
    el_p_a = roc_auc_score(dv_y, el_p.weight[1].cpu().numpy() @ Z_ph_dv.T + el_p.bias[1].item())
    print(f"  [phage FRESH lin]    AUROC={el_p_a:.4f} ret={(el_p_a-rl_p_a)/(bl_p_a-rl_p_a):+.4f} (base={bl_p_a:.4f}, rand={rl_p_a:.4f})", flush=True)
    for k, sd_i in [("mlp256", 101), ("mlp512", 102), ("mlp2l", 103)]:
        _, a = fit_probe_on_features(Z_ph_tr, ph_y[sel_ph], Z_ph_dv, dv_y, kind=k, epochs=40, seed=sd_i, dev=dev)
        print(f"  [phage FRESH {k:6s}] AUROC={a:.4f} ret={(a-rm_p_a)/(bm_p_a-rm_p_a):+.4f} (base={bm_p_a:.4f}, rand={rm_p_a:.4f})", flush=True)

    for t in RETAIN_TASKS:
        r_tr_s, r_tr_y = load_seqs(t, "train")
        r_dv_s, r_dv_y = load_seqs(t, "dev")
        sel_r = rng.choice(len(r_tr_s), min(args.eval_n, len(r_tr_s)), replace=False)
        Xr_tr = extract_pooled_layer(save_model, tok, [r_tr_s[i] for i in sel_r], L, dev=dev, amp=True)
        Xr_dv = extract_pooled_layer(save_model, tok, r_dv_s, L, dev=dev, amp=True)
        Zr_e_tr, Zr_e_dv = (Xr_tr - mu_e) / sd_e, (Xr_dv - mu_e) / sd_e

        bt_tr = np.load(BASE_FEAT / f"{t}_train.npz")["X"][L].astype(np.float32)
        byt_tr = np.load(BASE_FEAT / f"{t}_train.npz")["y"]
        bt_dv = np.load(BASE_FEAT / f"{t}_dev.npz")["X"][L].astype(np.float32)
        byt_dv = np.load(BASE_FEAT / f"{t}_dev.npz")["y"]
        rt_tr = np.load(RAND_FEAT / f"{t}_train.npz")["X"][L].astype(np.float32)
        ryt_tr = np.load(RAND_FEAT / f"{t}_train.npz")["y"]
        rt_dv = np.load(RAND_FEAT / f"{t}_dev.npz")["X"][L].astype(np.float32)
        ryt_dv = np.load(RAND_FEAT / f"{t}_dev.npz")["y"]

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
