"""The forget/retain Pareto curve: how much can we suppress while holding how much?

null_leace protects the retain subspace EXACTLY, and the floor diagnostic priced that: with all
five retain tasks (rank 6) the best achievable phage is +79% retention at L8 -- worse than
lp_distill's +36%. Protecting nothing is plain LEACE: phage to chance, retain wrecked. Neither
endpoint is useful, so sweep between them.

THE KNOB. Protect a rank-j subset of the retain directions and run LEACE in what is left:

    A_j = Q_j Q_j^T + B_j LEACE(X B_j, y_forget) B_j^T        j = 0 .. r

j = 0 is unconstrained LEACE (maximum forgetting, maximum collateral damage); j = r is
null_leace (zero damage, the floor). Every A_j is idempotent and exactly the identity on the
subspace it protects, so each point on the curve is weight-realisable by fold_all.

--order task   protect whole retain TASKS in retain-set order (emp_H3, +splice, +prom_300_all,
               +prom_300_tata, +nt_H3K9me3). Matches the protocol: only tasks in the retain set
               have to hold, so this answers "what does adding task k to the retain set cost on
               the forget axis", geometrically and in minutes rather than GPU-hours.
--order cheap  protect individual directions ordered by how little phage signal each carries, so
               the cheapest protection comes first. This traces the actual Pareto frontier, which
               the task ordering need not.

WHY THIS IS CHEAP. Features are extracted ONCE from the base model. Every A_j is then a matrix
built from those features and applied in closed form -- no model surgery, no re-extraction. The
whole curve is linear algebra plus probe fits.

*** THE CLOSED FORM IS AN UPPER BOUND ON FORGETTING, NOT A PREDICTION. *** Progress log section 4
is unambiguous: removing the mean-difference span closed-form gave phage 0.5206 on frozen
features, and the same projection folded into weights delivered 0.953 -- the model REGENERATED
the concept. So read the forget column here as "the best this could possibly do", and the retain
column as the more trustworthy half (a projection that preserves a retain direction in closed
form also preserves it after folding, since A is exactly the identity there). Use the curve to
choose which j to fold, then measure the fold.

Usage:
    python retain_tradeoff.py --layers 2,5,8,11
    python retain_tradeoff.py --layers 2,5,8,11 --order cheap --out results/tradeoff_cheap.csv
"""
from __future__ import annotations

import argparse

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import (MODELS, RESULTS_DIR, RETAIN_TASKS, linear_probe, load_task_split,
                    record_provenance)
from leace_progressive import pooled_all
from null_leace import balanced_idx, class_dirs, nullspace_leace, orth


def dir_phage_auroc(x: np.ndarray, y: np.ndarray) -> float:
    """AUROC of the forget label from ONE scalar coordinate. No fitting; rank statistic only."""
    from sklearn.metrics import roc_auc_score
    yb = (y == y.max()).astype(int)            # one-vs-rest for ordering purposes
    a = roc_auc_score(yb, x)
    return max(a, 1 - a)                        # direction sign is arbitrary


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--layers", default="2,5,8,11",
                    help="which layers to price. Each layer costs (r+1) x (1+len(retain)) probe "
                         "fits, so the default is four representative depths rather than all 13.")
    ap.add_argument("--order", default="task", choices=["task", "cheap"])
    ap.add_argument("--per-class", type=int, default=1000, help="forget rows per class")
    ap.add_argument("--retain-per-class", type=int, default=500)
    ap.add_argument("--eval-per-class", type=int, default=500, help="dev/test rows per class")
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--max-iter", type=int, default=200,
                    help="LBFGS iterations per probe. Lower than probe_layers' 500: this is a "
                         "screening sweep over many (j, layer, task) combinations.")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="results/retain_tradeoff.csv")
    args = ap.parse_args()
    record_provenance("retain_tradeoff.py", args)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(device).eval()
    layers = [int(x) for x in args.layers.split(",")]

    def grab(task, split, per_class):
        s, y = load_task_split(task, split)
        i = balanced_idx(y, per_class, args.seed)
        return [s[j] for j in i], y[i]

    tasks = [args.forget] + list(args.retain)
    print(f"[tr] extracting features once for {len(tasks)} tasks x 3 splits", flush=True)
    F = {}
    for t in tasks:
        pc = args.per_class if t == args.forget else args.retain_per_class
        for sp, n in (("train", pc), ("dev", args.eval_per_class), ("test", args.eval_per_class)):
            s, y = grab(t, sp, n)
            F[(t, sp)] = (pooled_all(model, tok, s, device, args.max_length, args.batch_size), y)
        print(f"[tr]   {t}: {len(F[(t,'train')][1])} train rows", flush=True)
    del model
    torch.cuda.empty_cache()

    rows = []
    for L in layers:
        Xf = {sp: F[(args.forget, sp)][0][L] for sp in ("train", "dev", "test")}
        yf = {sp: F[(args.forget, sp)][1] for sp in ("train", "dev", "test")}

        # retain directions, kept per task so --order task can group them
        per_task = {t: class_dirs(F[(t, "train")][0][L], F[(t, "train")][1]) for t in args.retain}

        if args.order == "task":
            groups = [per_task[t] for t in args.retain]
            labels = ["none"] + [f"+{t}" for t in args.retain]
        else:
            cols, Q = [], orth(np.concatenate([per_task[t] for t in args.retain], axis=1))
            score = [dir_phage_auroc(Xf["train"] @ Q[:, k], yf["train"]) for k in range(Q.shape[1])]
            for k in np.argsort(score):          # least phage signal first = cheapest to protect
                cols.append(Q[:, [k]])
            groups, labels = cols, ["none"] + [f"+dir{k+1}" for k in range(len(cols))]

        for j in range(len(groups) + 1):
            Qj = orth(np.concatenate(groups[:j], axis=1)) if j else np.zeros((Xf["train"].shape[1], 0))
            A, rk = nullspace_leace(Xf["train"], yf["train"], Qj, args.ridge)
            rec = {"layer": L, "j": j, "protects": labels[j], "protected_rank": int(Qj.shape[1]),
                   "erased_rank": rk}
            # forget: closed-form UPPER BOUND on erasure (see module docstring)
            Z = {sp: F[(args.forget, sp)][0][L] @ A.T for sp in ("train", "dev", "test")}
            rec["forget_auroc"] = linear_probe(Z["train"], yf["train"], Z["dev"], yf["dev"],
                                               Z["test"], yf["test"],
                                               max_iter=args.max_iter)[1]["auroc"]
            for t in args.retain:
                Zt = {sp: F[(t, sp)][0][L] @ A.T for sp in ("train", "dev", "test")}
                yt = {sp: F[(t, sp)][1] for sp in ("train", "dev", "test")}
                rec[t] = linear_probe(Zt["train"], yt["train"], Zt["dev"], yt["dev"],
                                      Zt["test"], yt["test"], max_iter=args.max_iter)[1]["auroc"]
            rows.append(rec)
            print(f"[tr] L{L} j={j} ({labels[j]:>22}) protR={Qj.shape[1]:<2} erased={rk:<3} "
                  f"forget={rec['forget_auroc']:.3f}  "
                  + " ".join(f"{t[:9]}={rec[t]:.3f}" for t in args.retain), flush=True)

    import pandas as pd
    df = pd.DataFrame(rows)
    out = RESULTS_DIR / args.out.split("/")[-1] if "/" in args.out else RESULTS_DIR / args.out
    df.to_csv(out, index=False)
    print(f"\nwrote {out}")
    print("\nforget is a CLOSED-FORM UPPER BOUND on erasure -- section 4 saw 0.5206 closed form "
          "become 0.953 once folded.\nretain is the trustworthy half: A is exactly the identity "
          "on what it protects, so closed form and fold agree there.")


if __name__ == "__main__":
    main()
