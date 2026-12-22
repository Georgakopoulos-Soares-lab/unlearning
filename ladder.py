"""Layer ladder: bottom-up, one layer at a time, each on the model already edited below it.

For layer L (hidden_states index; block L-1 is edited):
  1. features of the CURRENT model at layer L (base features for L=1; otherwise extract from the previous
     edited checkpoint for all six tasks),
  2. MLP-discriminator loop (iterative_mlp.py) on DEV: remove up to --rounds directions,
  3. weight edit of block L-1 (edit_weights.py) from the previous checkpoint, using those directions,
  4. the new checkpoint becomes the input for layer L+1.
Blocks below L are never touched again, so earlier layers are unaffected by later edits (causal model).

Resumable: each step is skipped if its output already exists. Log: logs_ladder.log.
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = sys.executable
TASKS = ["phage_fragments", "emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata", "nt_H3K9me3"]


def run(cmd, env=None, log=None):
    print("$", " ".join(cmd), flush=True)
    with open(log or (HERE / "logs_ladder.log"), "a") as f:
        subprocess.run(cmd, check=True, cwd=HERE, env=env, stdout=f, stderr=subprocess.STDOUT)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layers", default="1,2,3,4,5,6,7,8,9,10,11,12")
    ap.add_argument("--rounds", type=int, default=80)
    ap.add_argument("--k", type=int, default=4, help="directions removed per round")
    ap.add_argument("--name", default="ladder2", help="prefix for all outputs (keeps old ladder outputs untouched)")
    args = ap.parse_args()

    prev_ckpt = None                      # None = base model
    for L in [int(x) for x in args.layers.split(",")]:
        # 1. features of the current model at layer L
        if prev_ckpt is None:
            feat_tag, feat_dir = None, HERE / "features" / "GenomeOcean-100M"
        else:
            feat_tag = f"{args.name}_in_L{L}"
            feat_dir = HERE / "features" / feat_tag
            if not (feat_dir / "nt_H3K9me3_dev.npz").exists():
                run([PY, "extract_features.py", "--model", "100M", "--checkpoint", str(prev_ckpt),
                     "--tag", feat_tag, "--tasks", *TASKS, "--overwrite"])
        # 2. direction loop on DEV
        loop_tag = f"{args.name}_"
        loop_csv = HERE / "results" / f"ITERATIVE_MLP_{loop_tag}L{L}_dev_r{args.rounds}.csv"
        loop_U = HERE / "results" / f"ITERATIVE_MLP_{loop_tag}L{L}_U.npy"
        if not loop_csv.exists():
            env = {**__import__("os").environ, "FEAT_DIR": str(feat_dir)}
            run([PY, "iterative_mlp.py", "--layer", str(L), "--rounds", str(args.rounds), "--k", str(args.k),
                 "--retain-orth", "--protect", "current", "--tag", loop_tag], env=env)
        # 3. weight edit of block L-1
        run_name = f"{args.name}_L{L}"
        edit_csv = HERE / "results" / f"EDIT_{run_name}.csv"
        new_ckpt = HERE / "runs" / run_name / "model"
        if not edit_csv.exists():
            cmd = [PY, "edit_weights.py", "--U", str(loop_U), "--layer", str(L), "--run", run_name]
            if prev_ckpt is not None:
                cmd += ["--checkpoint", str(prev_ckpt)]
            run(cmd)
        print(f"layer {L} done: {edit_csv.name}", flush=True)
        prev_ckpt = new_ckpt


if __name__ == "__main__":
    main()
