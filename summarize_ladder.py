"""Append ladder and edit results to EXPERIMENT_LOG.md (run when the ladder and layer-2 edit finish)."""
from pathlib import Path
import glob
import pandas as pd

HERE = Path(__file__).resolve().parent
R = HERE / "results"
lines = ["", "## Automatic summary (ladder and weight edits)", ""]

for f in sorted(glob.glob(str(R / "EDIT_*.csv"))):
    d = pd.read_csv(f).iloc[0]
    lines.append(f"- {Path(f).stem}: dirs={d.dirs}, dev pooled rel. err={d.dev_pooled_rel_err}, cos={d.dev_pooled_cos}, "
                 f"dev MLP projected={d.dev_mlp_auroc_projected}, edited={d.get('dev_mlp_auroc_edited', 'n/a')}")

for f in sorted(glob.glob(str(R / "ITERATIVE_MLP_ladL*_dev_r*.csv"))):
    d = pd.read_csv(f)
    last = d.iloc[-1]
    lines.append(f"- {Path(f).stem}: {int(last['round'])} rounds, dev MLP retention {last['dev_mlp_retention']}, "
                 f"linear {last['dev_linear_retention']}")

for f in sorted(glob.glob(str(R / "FRESH_*.csv"))):
    d = pd.read_csv(f).iloc[0]
    lines.append(f"- {Path(f).stem}: fresh dev MLP retention {d.dev_mlp_retention}, linear {d.dev_linear_retention}")

log = HERE / "EXPERIMENT_LOG.md"
with open(log, "a") as fh:
    fh.write("\n".join(lines) + "\n")
print("appended", len(lines), "lines to", log)
