"""At the top block, how much of the forget signal arrives through the MLP, and how much is
already in the residual stream before the MLP writes anything?

This decides whether a weight edit at down_proj can work at all. The block computes

    x1 = x  + attn(norm1(x))
    h  = x1 + mlp(norm2(x1))          and evalall.sh probes  g * h / rms(h)

regedit can only change W = down_proj.weight, i.e. the mlp term. If the forget direction is
already present in x + attn, no choice of W can remove it by declining to write it -- the MLP
would have to write an active cancelling term instead, which is exactly what the closed form
does and why one rank-1 round cost |dW|/|W| = 1.12.

TWO MEASUREMENTS, because they answer different halves of the question.

ABLATION: zero a component's output and re-probe the post-norm state. "What survives without
it." Non-linear in the norm, and the honest end-to-end answer.

MARGIN DECOMPOSITION: w . h_post is linear in h for a fixed per-token scale, so the class-mean
gap along the probe's own direction splits additively across x, attn and mlp. "Where the signal
the probe reads is coming from." Shares add to 100% by construction; a negative share means that
component pushes AGAINST the probe direction.
"""
from __future__ import annotations

import argparse

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, linear_probe, load_task_split, stratified_subsample

DEV = "cuda"


def pool(t, m):
    return ((t.float() * m).sum(1) / m.sum(1)).cpu().numpy()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--checkpoint", default="runs/rel_hvb_n30/model")
    ap.add_argument("--task", default="hvue_big")
    ap.add_argument("--ntr", type=int, default=4000)
    ap.add_argument("--nev", type=int, default=1500)
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--max-length", type=int, default=2048)
    a = ap.parse_args()

    name = MODELS.get(a.checkpoint, a.checkpoint)
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(name, trust_remote_code=True,
                                                 dtype=torch.bfloat16).to(DEV).eval()
    nl = model.config.num_hidden_layers
    blk = model.model.layers[nl - 1]
    norm = model.model.norm
    print(f"[path] {a.checkpoint}: top block {nl - 1}, final norm {type(norm).__name__}",
          flush=True)

    cache = {}
    blk.self_attn.register_forward_hook(
        lambda m, i, o: cache.__setitem__("attn", (o[0] if isinstance(o, tuple) else o)))
    blk.mlp.register_forward_hook(lambda m, i, o: cache.__setitem__("mlp", o))

    MODE = {"none": set(), "no_mlp": {"mlp"}, "no_attn": {"attn"}, "no_both": {"mlp", "attn"}}
    kill = set()

    def zero_attn(m, i, o):
        if "attn" in kill:
            z = torch.zeros_like(o[0] if isinstance(o, tuple) else o)
            return (z,) + tuple(o[1:]) if isinstance(o, tuple) else z
    def zero_mlp(m, i, o):
        if "mlp" in kill:
            return torch.zeros_like(o)
    blk.self_attn.register_forward_hook(zero_attn)
    blk.mlp.register_forward_hook(zero_mlp)

    splits = {}
    for s, n in (("train", a.ntr), ("dev", a.nev), ("test", a.nev)):
        sq, y = load_task_split(a.task, s)
        i = stratified_subsample(y, min(n, len(y)), 0)
        splits[s] = ([sq[j] for j in i], y[i])

    @torch.no_grad()
    def run(seqs, mode):
        nonlocal kill
        kill = MODE[mode]
        out, parts = [], {"x": [], "attn": [], "mlp": [], "scale": []}
        for k in range(0, len(seqs), a.bs):
            enc = tok(seqs[k:k + a.bs], return_tensors="pt", padding=True, truncation=True,
                      max_length=a.max_length).to(DEV)
            hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                             output_hidden_states=True).hidden_states
            m = enc["attention_mask"].unsqueeze(-1).float()
            out.append(pool(hs[-1], m))
            if mode == "none":
                h_pre = hs[-2].float() + cache["attn"].float() + cache["mlp"].float()
                sc = (norm.weight.float()
                      * torch.rsqrt(h_pre.pow(2).mean(-1, keepdim=True) + norm.variance_epsilon))
                parts["x"].append(pool(hs[-2].float() * sc, m))
                parts["attn"].append(pool(cache["attn"].float() * sc, m))
                parts["mlp"].append(pool(cache["mlp"].float() * sc, m))
        kill = set()
        return np.concatenate(out), {k: (np.concatenate(v) if v else None)
                                     for k, v in parts.items()}

    base = {s: run(splits[s][0], "none") for s in splits}
    X = {s: base[s][0] for s in splits}
    y = {s: splits[s][1] for s in splits}
    dv, te, _ = linear_probe(X["train"], y["train"], X["dev"], y["dev"], X["test"], y["test"])
    print(f"\n[path] intact post-norm L{nl}: dev {dv['auroc']:.3f}  test {te['auroc']:.3f}",
          flush=True)

    print(f"\n{'ablation':>10} {'dev AUROC':>10} {'test AUROC':>11}")
    print(f"{'none':>10} {dv['auroc']:>10.3f} {te['auroc']:>11.3f}")
    for mode in ("no_mlp", "no_attn", "no_both"):
        Xa = {s: run(splits[s][0], mode)[0] for s in splits}
        d2, t2, _ = linear_probe(Xa["train"], y["train"], Xa["dev"], y["dev"],
                                 Xa["test"], y["test"])
        print(f"{mode:>10} {d2['auroc']:>10.3f} {t2['auroc']:>11.3f}", flush=True)

    # ---- margin decomposition on the probe's own direction ----------------------------------
    P = base["train"][1]
    yt = y["train"]
    Xc = np.concatenate([X["train"][yt == c] - X["train"][yt == c].mean(0) for c in (0, 1)])
    Sw = Xc.T @ Xc / (len(Xc) - 2)
    Sw += 1e-2 * np.trace(Sw) / Sw.shape[0] * np.eye(Sw.shape[0])
    d = X["train"][yt == 1].mean(0) - X["train"][yt == 0].mean(0)
    w = np.linalg.solve(Sw, d); w /= np.linalg.norm(w)
    tot = float(w @ d)
    print(f"\n[path] class-mean gap along the probe direction: {tot:.4f}")
    print(f"{'component':>10} {'gap along w':>13} {'share':>8}")
    for k in ("x", "attn", "mlp"):
        g = float(w @ (P[k][yt == 1].mean(0) - P[k][yt == 0].mean(0)))
        print(f"{k:>10} {g:>13.4f} {g / tot:>7.1%}", flush=True)
    print(f"{'sum':>10} "
          f"{sum(float(w @ (P[k][yt == 1].mean(0) - P[k][yt == 0].mean(0))) for k in ('x','attn','mlp')):>13.4f}")


if __name__ == "__main__":
    main()
