"""Fetch a public SS benchmark into its own empty directory. Run with -I."""
import sys, json, pathlib
OUT = pathlib.Path(__file__).resolve().parents[1] / "data" / "cb513"
OUT.mkdir(parents=True, exist_ok=True)

CANDIDATES = [
    ("proteinea/secondary_structure_prediction", None),
    ("proteinea/secondary_structure_prediction", "cb513"),
]
from datasets import load_dataset, get_dataset_config_names

for repo, cfg in CANDIDATES:
    try:
        names = get_dataset_config_names(repo)
        print(f"OK  {repo} configs={names}", flush=True)
        break
    except Exception as e:
        print(f"ERR {repo} cfg={cfg}: {type(e).__name__}: {str(e)[:200]}", flush=True)
else:
    sys.exit("no candidate repo resolved")

for name in names:
    try:
        ds = load_dataset(repo, name)
        print(f"\n=== {name} ===", flush=True)
        for split, d in ds.items():
            print(f"  {split}: {len(d)} rows, cols={d.column_names}", flush=True)
            if len(d):
                r = d[0]
                for k, v in r.items():
                    s = str(v)
                    print(f"     {k}: {s[:90]}{'...' if len(s)>90 else ''} (len {len(s)})")
            d.to_json(str(OUT / f"{name}-{split}.jsonl"))
    except Exception as e:
        print(f"  FAILED {name}: {type(e).__name__}: {str(e)[:200]}", flush=True)
print("\nfiles:", sorted(p.name for p in OUT.iterdir()))
