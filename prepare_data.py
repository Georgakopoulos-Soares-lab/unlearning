"""Build data/<task>/{train,dev,test}.csv for every forget/retain task.

GUE tasks are copied from GUE_data/GUE_benchmark/<task>/.
nt_H3K9me3 is downloaded from InstaDeepAI/nucleotide_transformer_downstream_tasks_revised
(train/test only), and a stratified 10% dev split is carved out of train (seed 0).

Add another task (e.g. the second forget set) later with:
    python prepare_data.py --add NAME=/path/to/dir_with_train_dev_test_csv
    python prepare_data.py --add NAME=/path/to/single.csv     # needs a 'split' column
"""
from __future__ import annotations

import argparse
import shutil

import numpy as np
import pandas as pd

from common import DATA_DIR, FORGET_TASKS, GUE_ROOT, RETAIN_TASKS, SPLITS, stratified_subsample

NT_REPO = "InstaDeepAI/nucleotide_transformer_downstream_tasks_revised"


def write(task: str, frames: dict[str, pd.DataFrame]) -> None:
    out = DATA_DIR / task
    out.mkdir(parents=True, exist_ok=True)
    for s, df in frames.items():
        df[["sequence", "label"]].to_csv(out / f"{s}.csv", index=False)
    desc = "  ".join(f"{s}={len(df)} {df.label.value_counts().sort_index().to_dict()}"
                     for s, df in frames.items())
    print(f"[data] {task}: {desc}", flush=True)


def prep_gue(task: str) -> None:
    out = DATA_DIR / task
    out.mkdir(parents=True, exist_ok=True)
    for s in SPLITS:
        shutil.copyfile(GUE_ROOT / task / f"{s}.csv", out / f"{s}.csv")
    write(task, {s: pd.read_csv(out / f"{s}.csv") for s in SPLITS})


def prep_nt(task: str, nt_name: str, dev_frac: float, seed: int) -> None:
    from huggingface_hub import hf_hub_download
    tr = pd.read_parquet(hf_hub_download(NT_REPO, f"{nt_name}/train.parquet", repo_type="dataset"))
    te = pd.read_parquet(hf_hub_download(NT_REPO, f"{nt_name}/test.parquet", repo_type="dataset"))
    y = tr.label.to_numpy()
    dev_idx = stratified_subsample(y, int(round(dev_frac * len(y))), seed)
    mask = np.zeros(len(y), bool)
    mask[dev_idx] = True
    write(task, {"train": tr[~mask].reset_index(drop=True),
                 "dev": tr[mask].reset_index(drop=True),
                 "test": te})


def prep_custom(name: str, src: str) -> None:
    from pathlib import Path
    p = Path(src)
    if p.is_dir():
        frames = {s: pd.read_csv(p / f"{s}.csv") for s in SPLITS}
    else:
        df = pd.read_csv(p)
        frames = {s: df[df.split == s].reset_index(drop=True) for s in SPLITS}
    write(name, frames)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dev-frac", type=float, default=0.1)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--add", action="append", default=[], metavar="NAME=PATH")
    args = ap.parse_args()

    if args.add:
        for spec in args.add:
            name, path = spec.split("=", 1)
            prep_custom(name, path)
        return

    for task in FORGET_TASKS + RETAIN_TASKS:
        if task.startswith("nt_"):
            prep_nt(task, task[3:], args.dev_frac, args.seed)
        else:
            prep_gue(task)


if __name__ == "__main__":
    main()
