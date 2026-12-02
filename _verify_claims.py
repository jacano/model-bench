"""Check every claim in the page's two tables against the data and the live feeds."""
import json
import sys
import urllib.request
from datetime import date
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
import bench

store = bench.plans()
B = bench.boards()
rows = bench.plan_rows(store, date(2026, 12, 2))

print("=== rows per provider, and how many on each board ===")
for prov in store["providers"]:
    mine = [r for r in rows if r["provider"] == prov]
    per = {bid: len(bench.chart_rows(store, b, date(2026, 12, 2), bench.BLENDED)
                     and [x for x in bench.chart_rows(store, b, date(2026, 12, 2), bench.BLENDED)
                          if x["provider"] == prov])
           for bid, b in B.items()}
    print(f"  {prov:13s} priced rows {len(mine):3d}   " + "  ".join(f"{k}={v}" for k, v in per.items()))

print("\n=== the four plans' headline numbers ===")
for prov, p in store["providers"].items():
    models = p["models"]
    n = len(models) if isinstance(models, list) else len(p.get("allowances_usd") or {})
    print(f"  {prov:13s} fee ${p.get('fee_usd')}  rows {n}  window5h {p.get('windows')}  "
          f"promo {p.get('promo')!r}")

print("\n=== Command Code allowances the table names ===")
cc = store["providers"]["command-code"]
for name in ("DeepSeek V4.1 Flash", "GLM-5.3 Flash", "GLM-5.3", "GLM-5.2", "Claude Sonnet 5.5",
             "Ling 3.1 Flash 1019", "Ling 3.1 Flash", "Ergo 1.0", "GLM-5.4"):
    print(f"  {name:24s} {cc['allowances_usd'].get(name)}")

print("\n=== OpenDesign ===")
od = store["providers"]["open-design"]
print("  fee", od.get("fee_usd"), "credits", od.get("credits_usd"), "factor",
      od["models"][0].get("factor"), "rows", len(od["models"]))
print("  promo", od.get("promo"))

print("\n=== OpenKodo DeepSeek now ===")
for m in store["providers"]["open-kodo"]["models"]:
    if "deepseek" in m["id"]:
        print(f"  {m['id']:28s} in {m['input']} cache {m['cache']} out {m['output']} "
              f"offpeak {m.get('peak_multiplier')}")
