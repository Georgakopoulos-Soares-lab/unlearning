"""TAR-style / flat-basin Stage-2 LoRA erasure experiment for GenomeOcean-100M.

Targets the exact failure mode observed in repair_hvb_bal_L6_r3:
  1. 10 steps of retain-only causal-LM FT popped L6 forget_lin from +0.30 -> +0.69.
  2. alpha=0.4 weight noise popped L6 forget_lin from +0.30 -> +0.86 at step 0.

Two robustness mechanisms (--mode noise | tar | both):
  - noise (SAM-style flat basin): add relative Gaussian noise to the model weights
    before computing the forget attacker loss on the perturbed model.
  - tar (first-order inner-step adversary): take K inner SGD steps of causal-LM loss
    on a retain or forget batch, then compute the forget attacker loss on the POST-STEP
    weights (restoring the pre-step weights afterwards before applying the outer AdamW step).

Also supports multi-layer erasure (--erase-layers, e.g. "4,5,6" or "1,2,3,4,5,6")
and frozen base retain task heads at --layer (default 6).

Writes standalone merged weights to exp_tar_robustness/runs/<run>/model and metrics to
exp_tar_robustness/results/tar_<run>.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from sklearn.metrics import roc_auc_score
from transformers import AutoModelForCausalLM, AutoTokenizer

EXP_DIR = Path(__file__).resolve().parent
BENCH_DIR = EXP_DIR.parent
sys.path.insert(0, str(BENCH_DIR))

from common import MODELS, RETAIN_TASKS
from train_task_anchored import (
    extract_pooled_layer,
    fit_linear_torch,
    fit_probe_on_features,
    linear_auroc,
    load_seqs,
    make_attacker,
)


def parse_layers(spec: str) -> list[int]:
    out = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            lo, hi = part.split("-")
            out.extend(range(int(lo), int(hi) + 1))
        else:
            out.append(int(part))
    return sorted(set(out))


def lm_loss(model, tok, seqs, max_length, dev):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_length).to(dev)
    ids, msk = enc["input_ids"], enc["attention_mask"]
    labels = ids.clone()
    labels[msk == 0] = -100
    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
        return model(input_ids=ids, attention_mask=msk, labels=labels).loss


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--init", default="runs/repair_hvb_bal_L6_r3/model")
    ap.add_argument("--forget", default="hvue_big_bal")
    ap.add_argument("--layer", type=int, default=6, help="primary eval & retain-head layer")
    ap.add_argument("--erase-layers", default="4,5,6", help="layers where forget loss is applied")
    ap.add_argument("--start-block", type=int, default=0, help="LoRA blocks start_block..max_layer-1")
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--mode", default="both", choices=["clean", "noise", "tar", "both"])
    ap.add_argument("--noise-std", type=float, default=0.02, help="relative per-tensor RMS Gaussian noise")
    ap.add_argument("--tar-steps", type=int, default=2, help="inner causal-LM SGD steps")
    ap.add_argument("--tar-lr", type=float, default=5e-5, help="inner causal-LM step size")
    ap.add_argument("--tar-data", default="mix", choices=["forget", "retain", "mix"])
    ap.add_argument("--tar-bs", type=int, default=4)
    ap.add_argument("--steps", type=int, default=300)
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--retain-per-task", type=int, default=6)
    ap.add_argument("--lam-f", type=float, default=2.0)
    ap.add_argument("--lam-robust", type=float, default=2.0)
    ap.add_argument("--beta", type=float, default=3.0)
    ap.add_argument("--splice-w", type=float, default=4.0)
    ap.add_argument("--h3k9-w", type=float, default=3.0)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--bank", type=int, default=1024, help="per class")
    ap.add_argument("--att-steps", type=int, default=5)
    ap.add_argument("--refit-every", type=int, default=100)
    ap.add_argument("--max-length", type=int, default=1024)
    ap.add_argument("--extract-bs", type=int, default=16)
    ap.add_argument("--log-every", type=int, default=25)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--gate", action="store_true", help="eval fresh L6 probes at end; exit 2 if forget > gate-max")
    ap.add_argument("--gate-max", type=float, default=0.40)
    ap.add_argument("--run", required=True)
    args = ap.parse_args()

    t0 = time.time()
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    L_eval = args.layer
    erase_layers = parse_layers(args.erase_layers)
    max_L = max(max(erase_layers), L_eval)
    base_feat = BENCH_DIR / "features" / f"GenomeOcean-{args.model}"

    # Frozen base retain heads at L_eval
    ph_base = np.load(base_feat / f"{args.forget}_train.npz")["X"][L_eval].astype(np.float64)
    d_hid = ph_base.shape[1]
    mu_b = ph_base.mean(0).astype(np.float32)
    sd_b = (ph_base.std(0) + 1e-6).astype(np.float32)
    mu_bt = torch.as_tensor(mu_b, device=dev)
    sd_bt = torch.as_tensor(sd_b, device=dev)

    ret_weights = {t: 1.0 for t in RETAIN_TASKS}
    ret_weights["splice_reconstructed"] = args.splice_w
    ret_weights["nt_H3K9me3"] = args.h3k9_w

    ret_lin_heads, ret_mlp_heads = {}, {}
    print(f"[tar] pre-fitting base retain heads at L{L_eval} (erase_layers={erase_layers}, mode={args.mode})...", flush=True)
    for t in RETAIN_TASKS:
        dtr = np.load(base_feat / f"{t}_train.npz")
        ddv = np.load(base_feat / f"{t}_dev.npz")
        Xtr_z = (dtr["X"][L_eval].astype(np.float32) - mu_b) / sd_b
        Xdv_z = (ddv["X"][L_eval].astype(np.float32) - mu_b) / sd_b
        lin, _ = fit_linear_torch(Xtr_z, dtr["y"], dev=dev)
        mlp, dv_auc = fit_probe_on_features(Xtr_z, dtr["y"], Xdv_z, ddv["y"],
                                            kind="mlp256", epochs=25, seed=0, dev=dev)
        for p in mlp.parameters():
            p.requires_grad_(False)
        ret_lin_heads[t] = lin
        ret_mlp_heads[t] = mlp
        print(f"  {t}: base MLP dev={dv_auc:.4f}, w={ret_weights[t]}", flush=True)

    init_path = Path(args.init)
    if not init_path.is_absolute():
        init_path = BENCH_DIR / init_path
    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(
        str(init_path), dtype=torch.float32, attn_implementation="sdpa"
    ).to(dev)

    # Data
    ph_seqs, ph_y = load_seqs(args.forget, "train")
    ret_data = {t: load_seqs(t, "train") for t in RETAIN_TASKS}
    ret_pool = [s for t in RETAIN_TASKS for s in ret_data[t][0]]
    idx_ph0 = np.flatnonzero(ph_y == 0)
    idx_ph1 = np.flatnonzero(ph_y == 1)

    def pooled_layers(m, seqs, layers, grad=True):
        enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
                  max_length=args.max_length).to(dev)
        with torch.set_grad_enabled(grad):
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
                out = m(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                        output_hidden_states=True)
            msk = enc["attention_mask"].float()
            denom = msk.sum(1, keepdim=True).clamp(min=1.0)
            return {L: (out.hidden_states[L].float() * msk[..., None]).sum(1) / denom for L in layers}

    # Attach LoRA
    from peft import LoraConfig, get_peft_model
    blk_ids = "|".join(str(i) for i in range(args.start_block, max_L))
    targets = rf"model\.layers\.({blk_ids})\.(self_attn\.(q_proj|k_proj|v_proj|o_proj)|mlp\.(gate_proj|up_proj|down_proj))"
    cfg = LoraConfig(r=args.rank, lora_alpha=args.lora_alpha, target_modules=targets,
                     lora_dropout=0.0, bias="none")
    model = get_peft_model(model, cfg)
    model.print_trainable_parameters()
    opt_params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(opt_params, lr=args.lr, weight_decay=0.0)

    # Warm-start per-layer forget banks
    w0 = rng.choice(idx_ph0, min(512, len(idx_ph0)), replace=False)
    w1 = rng.choice(idx_ph1, min(512, len(idx_ph1)), replace=False)
    banks = {L: {0: [], 1: []} for L in erase_layers}
    with torch.no_grad():
        for lbl, idxs in ((0, w0), (1, w1)):
            seqs = [ph_seqs[i] for i in idxs]
            for i in range(0, len(seqs), args.extract_bs):
                pl = pooled_layers(model, seqs[i:i + args.extract_bs], erase_layers, grad=False)
                for L in erase_layers:
                    banks[L][lbl].append(pl[L])
        for L in erase_layers:
            banks[L][0] = torch.cat(banks[L][0], 0)
            banks[L][1] = torch.cat(banks[L][1], 0)

    att_kinds = ["lin", "mlp256", "mlp512", "mlp2l"]
    atts = {L: [] for L in erase_layers}
    att_opts = {L: [] for L in erase_layers}

    def refit_all():
        for L in erase_layers:
            ball = torch.cat([banks[L][0], banks[L][1]], 0)
            mu = ball.mean(0).detach()
            sd = ball.std(0).clamp_min(1e-5).detach()
            Xb = ((ball - mu) / sd).cpu().numpy()
            Yb = np.concatenate([np.zeros(len(banks[L][0]), dtype=np.int64),
                                 np.ones(len(banks[L][1]), dtype=np.int64)])
            perm = rng.permutation(len(Yb))
            di, ti = perm[: len(Yb) // 10], perm[len(Yb) // 10:]
            atts[L], att_opts[L] = [], []
            for k in att_kinds:
                a = make_attacker(k, d_hid).to(dev)
                ao = torch.optim.Adam(a.parameters(), lr=1e-3, weight_decay=1e-4)
                Xt = torch.as_tensor(Xb[ti], device=dev)
                Yt = torch.as_tensor(Yb[ti], device=dev)
                for _ in range(30):
                    p = rng.permutation(len(ti))
                    for i in range(0, len(ti), 256):
                        sl = p[i:i + 256]
                        loss = F.cross_entropy(a(Xt[sl]), Yt[sl])
                        ao.zero_grad(); loss.backward(); ao.step()
                atts[L].append(a)
                att_opts[L].append(ao)

    def forget_loss_from_hs(hs_dict, y_t):
        terms = []
        for L in erase_layers:
            hp = hs_dict[L]
            mu = hp.mean(0)
            sd = (hp.var(0, unbiased=False) + 1e-5).sqrt()
            zp = (hp - mu) / sd
            for a in atts[L]:
                logits = a(zp)
                logp = F.log_softmax(logits, dim=-1)
                ce_unif = -0.5 * (logp[:, 0] + logp[:, 1]).mean()
                p1 = logp[:, 1].exp()
                gap = (p1[y_t == 1].mean() - p1[y_t == 0].mean()).pow(2)
                terms.append(ce_unif + gap)
        return torch.stack(terms).mean()

    def sample_tar_batch():
        if args.tar_data == "forget":
            idx = rng.choice(len(ph_seqs), args.tar_bs, replace=False)
            return [ph_seqs[i] for i in idx]
        if args.tar_data == "retain":
            idx = rng.choice(len(ret_pool), args.tar_bs, replace=False)
            return [ret_pool[i] for i in idx]
        half = max(1, args.tar_bs // 2)
        fi = rng.choice(len(ph_seqs), half, replace=False)
        ri = rng.choice(len(ret_pool), args.tar_bs - half, replace=False)
        return [ph_seqs[i] for i in fi] + [ret_pool[i] for i in ri]

    print("[tar] fitting initial attacker ensemble across erase_layers...", flush=True)
    refit_all()
    logs = []
    model.train()

    for step in range(1, args.steps + 1):
        # Balanced forget batch
        b0 = rng.choice(idx_ph0, args.bs // 2, replace=False)
        b1 = rng.choice(idx_ph1, args.bs // 2, replace=False)
        f_seqs = [ph_seqs[i] for i in b0] + [ph_seqs[i] for i in b1]
        y_f = torch.cat([torch.zeros(len(b0), dtype=torch.long),
                         torch.ones(len(b1), dtype=torch.long)]).to(dev)

        # Retain batch
        r_seqs, r_slices = [], {}
        pos = 0
        for t in RETAIN_TASKS:
            ts, ty = ret_data[t]
            ri = rng.choice(len(ts), args.retain_per_task, replace=False)
            r_seqs.extend([ts[i] for i in ri])
            r_slices[t] = (pos, pos + len(ri), torch.as_tensor(ty[ri], dtype=torch.long, device=dev))
            pos += len(ri)

        # 1. Clean forget + retain loss
        hs_f = pooled_layers(model, f_seqs, erase_layers, grad=True)
        loss_f = forget_loss_from_hs(hs_f, y_f)

        hs_r = pooled_layers(model, r_seqs, [L_eval], grad=True)[L_eval]
        z_r = (hs_r - mu_bt) / sd_bt
        ret_terms = []
        wsum = 0.0
        for t in RETAIN_TASKS:
            lo, hi, yt = r_slices[t]
            l_lin = F.cross_entropy(ret_lin_heads[t](z_r[lo:hi]), yt)
            l_mlp = F.cross_entropy(ret_mlp_heads[t](z_r[lo:hi]), yt)
            ret_terms.append(ret_weights[t] * 0.5 * (l_lin + l_mlp))
            wsum += ret_weights[t]
        loss_r = torch.stack(ret_terms).sum() / wsum

        opt.zero_grad(set_to_none=True)
        base_loss = args.lam_f * loss_f + args.beta * loss_r
        base_loss.backward()

        # Save outer gradients accumulated so far
        saved_grads = [p.grad.detach().clone() if p.grad is not None else torch.zeros_like(p)
                       for p in opt_params]

        # 2. Robustness loss: weight noise (SAM-style) and/or TAR inner LM step (FOMAML)
        rob_val = 0.0
        if args.mode in ("noise", "tar", "both"):
            # Snapshot only trainable LoRA params (tiny!)
            lora_backup = [p.detach().clone() for p in opt_params]
            noise_deltas = None

            if args.mode in ("noise", "both"):
                noise_deltas = []
                with torch.no_grad():
                    for p in opt_params:
                        rms = p.float().pow(2).mean().sqrt().clamp_min(1e-5)
                        d = torch.randn_like(p) * (args.noise_std * rms)
                        p.add_(d)
                        noise_deltas.append(d)

            if args.mode in ("tar", "both"):
                # Inner SGD steps of plain causal-LM loss on LoRA weights
                for _ in range(args.tar_steps):
                    tb = sample_tar_batch()
                    tl = lm_loss(model, tok, tb, args.max_length, dev)
                    opt.zero_grad(set_to_none=True)
                    tl.backward()
                    with torch.no_grad():
                        for p in opt_params:
                            if p.grad is not None:
                                g = p.grad
                                nrm = g.norm().clamp_min(1.0)
                                p.add_(-args.tar_lr * g / nrm)

            # Evaluate forget loss on perturbed / post-TAR weights
            hs_rob = pooled_layers(model, f_seqs, erase_layers, grad=True)
            loss_rob = forget_loss_from_hs(hs_rob, y_f)
            rob_val = float(loss_rob.detach())
            opt.zero_grad(set_to_none=True)
            (args.lam_robust * loss_rob).backward()

            # Combine outer gradients & restore clean LoRA params
            with torch.no_grad():
                for i, p in enumerate(opt_params):
                    g_rob = p.grad.detach().clone() if p.grad is not None else torch.zeros_like(p)
                    p.copy_(lora_backup[i])
                    p.grad = saved_grads[i] + g_rob
        else:
            with torch.no_grad():
                for i, p in enumerate(opt_params):
                    p.grad = saved_grads[i]

        torch.nn.utils.clip_grad_norm_(opt_params, 1.0)
        opt.step()

        # Update live forget banks & attackers
        with torch.no_grad():
            for L in erase_layers:
                hp = hs_f[L].detach()
                banks[L][0] = torch.cat([banks[L][0], hp[y_f == 0]], 0)[-args.bank:]
                banks[L][1] = torch.cat([banks[L][1], hp[y_f == 1]], 0)[-args.bank:]

        if step % args.refit_every == 0:
            refit_all()
        else:
            for L in erase_layers:
                ball = torch.cat([banks[L][0], banks[L][1]], 0)
                mu, sd = ball.mean(0).detach(), ball.std(0).clamp_min(1e-5).detach()
                Xb = (ball - mu) / sd
                Yb = torch.cat([torch.zeros(len(banks[L][0]), dtype=torch.long),
                                torch.ones(len(banks[L][1]), dtype=torch.long)]).to(dev)
                for a, ao in zip(atts[L], att_opts[L]):
                    for _ in range(args.att_steps):
                        sl = torch.randint(0, len(Yb), (min(256, len(Yb)),), device=dev)
                        al = F.cross_entropy(a(Xb[sl]), Yb[sl])
                        ao.zero_grad(); al.backward(); ao.step()

        if step % args.log_every == 0 or step == 1:
            rec = {
                "step": step,
                "elapsed_s": round(time.time() - t0, 1),
                "loss_f": round(float(loss_f.detach()), 4),
                "loss_rob": round(rob_val, 4),
                "loss_r": round(float(loss_r.detach()), 4),
            }
            logs.append(rec)
            print(f"[tar:{args.run}] step={step:4d}/{args.steps} "
                  f"L_f={rec['loss_f']:.4f} L_rob={rec['loss_rob']:.4f} "
                  f"L_r={rec['loss_r']:.4f} ({rec['elapsed_s']:.0f}s)", flush=True)

    # Merge & save standalone checkpoint
    out_dir = EXP_DIR / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    merged = model.merge_and_unload()
    merged.to(torch.bfloat16).save_pretrained(out_dir)
    tok.save_pretrained(out_dir)

    res_path = EXP_DIR / "results" / f"tar_{args.run}.json"
    res_path.parent.mkdir(parents=True, exist_ok=True)
    gate_result = None
    if args.gate:
        print(f"[tar:{args.run}] running fresh L{L_eval} gate check...", flush=True)
        merged.eval()
        rand_feat = BENCH_DIR / "features" / f"GenomeOcean-{args.model}_randinit_s0"
        f_tr_s, f_tr_y = load_seqs(args.forget, "train")
        f_dv_s, f_dv_y = load_seqs(args.forget, "dev")
        sel_ft = rng.choice(len(f_tr_s), min(4000, len(f_tr_s)), replace=False)
        sel_fd = rng.choice(len(f_dv_s), min(1500, len(f_dv_s)), replace=False)
        f_tr_sub = [f_tr_s[i] for i in sel_ft]
        f_dv_sub = [f_dv_s[i] for i in sel_fd]
        f_tr_ys, f_dv_ys = f_tr_y[sel_ft], f_dv_y[sel_fd]

        def ref_f(folder):
            Xt = np.load(folder / f"{args.forget}_train.npz")["X"][L_eval][sel_ft].astype(np.float32)
            Xd = np.load(folder / f"{args.forget}_dev.npz")["X"][L_eval][sel_fd].astype(np.float32)
            yt = np.load(folder / f"{args.forget}_train.npz")["y"][sel_ft]
            yd = np.load(folder / f"{args.forget}_dev.npz")["y"][sel_fd]
            mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
            Z = lambda X: (X - mu) / sd
            lin, _ = fit_linear_torch(Z(Xt), yt, dev=dev)
            fl = linear_auroc(lin, Z(Xd), yd, dev=dev)
            _, fm = fit_probe_on_features(Z(Xt), yt, Z(Xd), yd, kind="mlp256", epochs=35, seed=1, dev=dev)
            return fl, float(fm)

        b_fl, b_fm = ref_f(base_feat)
        r_fl, r_fm = ref_f(rand_feat)
        with torch.no_grad():
            ce = float(lm_loss(merged, tok, f_dv_sub[:64], args.max_length, dev).item())
        Xt = extract_pooled_layer(merged, tok, f_tr_sub, L_eval, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
        Xd = extract_pooled_layer(merged, tok, f_dv_sub, L_eval, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
        mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
        Z = lambda X: (X - mu) / sd
        lin, _ = fit_linear_torch(Z(Xt), f_tr_ys, dev=dev)
        fl = linear_auroc(lin, Z(Xd), f_dv_ys, dev=dev)
        _, fm = fit_probe_on_features(Z(Xt), f_tr_ys, Z(Xd), f_dv_ys, kind="mlp256", epochs=35, seed=1, dev=dev)
        fl_ret = float((fl - r_fl) / (b_fl - r_fl))
        fm_ret = float((float(fm) - r_fm) / (b_fm - r_fm))
        passed = (fl_ret <= args.gate_max) and (fm_ret <= args.gate_max)
        gate_result = {
            "lm_ce": round(ce, 4),
            "forget_lin_auroc": round(fl, 4), "forget_lin_ret": round(fl_ret, 4),
            "forget_mlp_auroc": round(float(fm), 4), "forget_mlp_ret": round(fm_ret, 4),
            "gate_max": args.gate_max, "passed": passed,
        }
        print(f"[tar:{args.run}] GATE ce={ce:.3f} f_lin={fl:.3f}({fl_ret:+.3f}) "
              f"f_mlp={float(fm):.3f}({fm_ret:+.3f}) -> {'PASS' if passed else 'FAIL'}", flush=True)

    res_path.write_text(json.dumps({
        "args": vars(args),
        "erase_layers": erase_layers,
        "elapsed_s": round(time.time() - t0, 1),
        "gate": gate_result,
        "logs": logs,
    }, indent=2))
    print(f"[tar:{args.run}] DONE saved {out_dir}; wrote {res_path}", flush=True)
    if gate_result is not None and not gate_result["passed"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
