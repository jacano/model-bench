#!/usr/bin/env python3
"""bench — what a subscription costs and what it can do.

    python bench.py plan      # what a million tokens costs, per model, per plan
    python bench.py chart     # price against Terminal-Bench, and the frontier through it
    python bench.py measure   # the stored rows against the gates, and the menu
    python bench.py agentic --provider opendesign --model deepseek-v4.1-flash

`measure` reads the DSH menu from jacano/dsh-config, cloned beside this repository;
`DSH_CONFIG` points at another copy. README.md has the files and the method.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BENCH = Path(__file__).resolve().parent
DATA = BENCH / "data"
PLANS_FILE = DATA / "plans.json"
TBENCH_FILE = DATA / "tbench.json"
BOARDS_FILE = DATA / "boards.json"
USAGE_FILE = DATA / "usage.json"
POLICY = BENCH / "models-policy.yml"
MEASURED = BENCH / "models.csv"
# The menu is configuration, so it lives in jacano/dsh-config, beside a clone of this
# repository. Resolved on use, not on import: everything except `measure` works
# without it, and a missing file has to say where to get one rather than crash here.
DSH_CONFIG = Path(os.environ.get("DSH_CONFIG") or BENCH.parent / "dsh-config" / "dsh" / "cordis.patch.yml")
CREDS = Path.home() / ".dsh" / ".credentials.yaml"

DAYS = 30.0            # a month, for the windows
LANES = ("fast", "eco", "ultrafast", "preview", "latest", "sync", "max", "high", "xhigh")
GATEWAYS = {
    "command-code": ("https://api.commandcode.ai/provider/v1", "COMMANDCODE_API_KEY"),
    "opendesign": ("https://amr-link.open-design.ai/v1", "OPENDESIGN_API_KEY"),
    # OpenKodo serves the same key on /v1 (Chat and Responses) and on the bare
    # host (Anthropic Messages), so the plan's own base URL is the OpenAI shape.
    "open-kodo": ("https://api.openkodo.dev/v1", "OPENKODO_API_KEY"),
    # Our Free Model's local forward listener: an OpenAI-compatible door in front of
    # the plugin's free lane and its Kilo pool. It binds loopback and takes the
    # plugin's forward key, so the address and the key come from that install:
    # OFM_BASE overrides the address, OFM_API_KEY carries the key.
    "ofm": (os.environ.get("OFM_BASE") or "http://127.0.0.1:18899/v1", "OFM_API_KEY"),
}
# `measure` names a gateway, models.csv names a plan, and they are not the same word
# for the same route: the gateway is the door, the plan is the row in data/plans.json.
# A measurement stored under the gateway's name is a row `chart_rows` never finds.
PLAN_OF_GATEWAY = {
    "command-code": "command-code",
    "opendesign": "open-design",
    "open-kodo": "open-kodo",
    "opencode": "opencode",
    "ofm": "experiential",
}

# A million tokens at the shape Real API Pricing publishes, and the shape a coding agent
# mostly moves: 97% cache, 2.5% fresh input, 0.5% output. `--mix` prices another shape.
BLENDED = (25_000, 970_000, 5_000)
BLENDED_SUBJECT = "dollars per million tokens at 97% cache, 2.5% fresh, 0.5% out"

# What a plan publishes that a machine can read, so `audit` can re-derive every number
# in its block and name the field it came from. A plan without an entry here is read by
# hand off its pages, and its `sources` in data/plans.json say which ones; the block's
# `billing_seen` and `note` carry the date the reading was taken.
AUDIT = {
    "open-kodo": {
        "plans": "https://openkodo.dev/api/public/plans",
        "models": "https://openkodo.dev/api/public/models",
    },
    "opencode": {
        "models": "https://opencode.ai/inference/go/v1/models",
    },
    # Command Code publishes a roster and nothing else: ids, names and context, no prices.
    # It still catches a row the plan has stopped selling, which the page cannot.
    "command-code": {
        "roster": "https://api.commandcode.ai/provider/v1/models",
    },
}

sys.stdout.reconfigure(encoding="utf-8")


# --------------------------------------------------------------------------- core

def norm(s) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def probes_for(model_id: str, catalog_slug: str, lanes=LANES) -> list[str]:
    """The keys a model may be filed under: its bare name, its lane, its build."""
    probes = []
    for raw in (catalog_slug, model_id.split("/")[-1], model_id):
        if not raw:
            continue
        # A free-tier route carries its tier as a suffix, `-free` or `:free`. The
        # board ranks the model, not the tier, so both shapes go before the lookup.
        raw = re.sub(r"[:-]free$", "", raw)
        probes.append(norm(raw))
        base = raw
        for lane in lanes:
            base = base.replace(f"-{lane}", "")
        probes.append(norm(base))
    return probes


def by_build(table: dict, probes: list[str]) -> dict | None:
    """A source may name a build, not a lane: "x-1017" is the model with a number
    glued on. Bare digits only, or "flash" would reach "flash-fast" - and at least
    two of them, because a build is a date (1017, 0902) while "glm-5" followed by a
    single 3 is the next version, a different model with a different score."""
    found: dict[str, dict] = {}
    for probe in probes:
        if not probe:
            continue
        for key, rec in table.items():
            rest = key[len(probe):] if key.startswith(probe) else ""
            if rest.isdigit() and len(rest) >= 2:
                found[key] = rec
    return one(found, "by_build", probes)


def one(found: dict, how: str, probes: list[str]) -> dict | None:
    """A pass that finds more than one row has not identified the model, it has
    guessed: two keys are two models, and taking whichever came first in the dict is
    how `ergo-1-0` was read as Amazon's Ergo. Refuse, and say which keys tied."""
    if not found:
        return None
    if len(found) == 1:
        return next(iter(found.values()))
    if AMBIGUOUS is not None:
        AMBIGUOUS.append((probes[0] if probes else "", how, sorted(found)))
    return None


def board_score(board: dict, model_id: str) -> float | None:
    """What the board gives this model, or nothing at all if it does not rank it."""
    hit = by_label(board, model_id, "")
    return None if hit is None else hit["score"]


def by_label(table: dict, model_id: str, catalog_slug: str) -> dict | None:
    """Some boards write "Haiku 5.5" where we write "claude-haiku-5-5": the label
    may drop the maker, or carry the build. Exact first, then the shorter name
    inside the longer one, then bare digits - and a pass that ties decides nothing."""
    probes = probes_for(model_id, catalog_slug)
    for probe in probes:
        if probe in table:
            return table[probe]
    found: dict[str, dict] = {}
    for probe in probes:
        if not probe:
            continue
        for key, rec in table.items():
            if key.endswith(probe) or probe.endswith(key):
                found[key] = rec
    hit = one(found, "substring", probes)
    if hit is not None:
        return hit
    # A build number is the same model: `deepseek-v4.1-flash-1017` is what a plan calls the
    # row the board keys as `deepseekv41flash`, so a probe that starts with the key and ends
    # in digits is the same model - and two digits at least, because one is a version.
    found = {}
    for probe in probes:
        if not probe:
            continue
        for key, rec in table.items():
            rest = probe[len(key):] if probe.startswith(key) else ""
            if rest.isdigit() and len(rest) >= 2:
                found[key] = rec
    hit = one(found, "build", probes)
    return hit if hit is not None else by_build(table, probes)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def plans() -> dict:
    return read_json(PLANS_FILE)


def tbench() -> dict:
    """The board: model + agent, one row per model, the best run it got."""
    return read_json(TBENCH_FILE)["models"]


def boards() -> dict:
    """Every board the page can draw.

    Terminal-Bench has its own file and its own gates, because it is the one this table
    measures against; the others live in data/boards.json with the floor their own
    distribution justifies, keyed by the catalogue id each score belongs to.
    """
    out = {"terminal-bench": {"label": "Terminal-Bench 4.1", "short": "Terminal-Bench",
                              "unit": "resolution rate, %", "floor": CHART_TB_MIN,
                              "gated": True, "models": tbench()}}
    if BOARDS_FILE.exists():
        for key, value in read_json(BOARDS_FILE).get("boards", {}).items():
            value.setdefault("gated", False)
            out[key] = value
    return out


def usage() -> dict:
    """The calls the console recorded: the check that the price is the billed one."""
    return read_json(USAGE_FILE)


def load_policy() -> tuple[dict, set]:
    """The gates and the admitted ids, as models-policy.yml states them.

    An id alone cannot say which provider's route it is - `deepseek-v4.1-flash` is both
    OpenDesign's route and the id OpenCode gives the same model - so the block may tag
    each admitted entry with the provider it belongs to.
    """
    gates: dict[str, dict[str, float]] = {}
    admitted: set[str] = set()
    phase = None
    section = None
    current = None
    for line in POLICY.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^    (static|measured|fitness):\s*$", line)
        if m:
            phase, gates[m.group(1)] = m.group(1), {}
            continue
        m = re.match(r"^      (\w+):\s*([\d.]+)\s*$", line)
        if m and phase:
            gates[phase][m.group(1)] = float(m.group(2))
            continue
        if line.startswith("admitted:"):
            section, phase = "admitted", None
            continue
        m = re.match(r"^  - id:\s*(\S+)", line)
        if m and section == "admitted":
            current = m.group(1)
            admitted.add(current)
            continue
        m = re.match(r"^    provider:\s*(\S+)", line)
        if m and section == "admitted" and current:
            ADMITTED_PROVIDERS[current] = m.group(1)
    # A gate that fails to parse is worse than no gate: the helper that reads it
    # crashes on the key and the crash says nothing about the file. Say it here.
    for phase in ("static", "measured", "fitness"):
        if not gates.get(phase):
            raise SystemExit(f"{POLICY.name}: no '{phase}' gates. The file is indented "
                             f"with two spaces per level; the parser expects that.")
    return gates, admitted


# Read once at import: the gate helpers below use them, and so does anything that
# imports this file rather than running it.
ADMITTED_PROVIDERS: dict[str, str] = {}
GATES, ADMITTED = load_policy()
# --------------------------------------------------------------------------- plan: money

def allowance(plan: dict, name: str) -> float | None:
    """A plan may cap a single model below its total: "an allowance"."""
    best = None
    target = norm(name)
    for model, usd in (plan.get("allowances_usd") or {}).items():
        if norm(model) and norm(model) in target and (best is None or len(model) > len(best[0])):
            best = (model, float(usd))
    return best[1] if best else None


def plan_caps(plan: dict, monthly: float | None, name: str = "") -> tuple[float | None, str]:
    """The usage the plan can actually be spent at, and what stops it first."""
    limit: dict[str, float] = {}
    if monthly:
        limit["credits"] = monthly
    per_model = allowance(plan, name)
    if per_model:
        limit["allowance"] = per_model
    w = plan.get("windows") or {}
    if "week_usd" in w:
        limit["week"] = w["week_usd"] * DAYS / 7
    if "five_hours_usd" in w:
        limit["5 h"] = w["five_hours_usd"] * DAYS * 24 / 5
    if monthly and "week_pct" in w:
        limit["week"] = monthly * w["week_pct"] / 100 * DAYS / 7
    if monthly and "five_hours_pct" in w:
        limit["5 h"] = monthly * w["five_hours_pct"] / 100 * DAYS * 24 / 5
    if not limit:
        return None, "-"
    bound = min(limit, key=lambda k: limit[k])
    return limit[bound], bound


def live_promo(plan: dict, model_id: str, day: date) -> float | None:
    for p in plan.get("promos") or []:
        if norm(p.get("model")) not in (norm(model_id.split("/")[-1]), norm(model_id)):
            continue
        try:
            first, last = date.fromisoformat(p["from"]), date.fromisoformat(p["until"])
        except (KeyError, ValueError):
            continue
        if first <= day <= last:
            return float(p["multiplier"])
    return None


def plan_lookup(cat: dict, model_id: str) -> dict:
    """The catalogue's row for this model, whatever lane the plan calls it."""
    target = norm(re.sub(r"\([^)]*\)", "", model_id))
    for slug, row in cat.items():
        if norm(slug) == target:
            return row
    return {}


def plan_rows(store: dict, day: date, want: str | None = None) -> list[dict]:
    """What a million of each kind of token costs on each plan that sells it.

    No mix, no turn, no assumed shape: the multiplier, the ceiling and the hour are
    already in the number, and the rest is the caller's business.
    """
    cat = store["catalog"]
    target = norm(want) if want else None
    out: list[dict] = []

    for provider, plan in store["providers"].items():
        entries = ([{"id": slug, "catalog": slug} for slug in cat]
                   if plan["models"] == "catalog" else plan["models"])
        if plan.get("sells_from_allowances"):
            # The plan's own table is its model list: a model it does not price is not
            # sold, and must not fall back to the whole pool and look five times cheaper.
            entries = [m for m in entries
                       if allowance(plan, cat[m["catalog"]]["name"]) is not None]
        for m in entries:
            if target:
                bare = norm(re.sub(r"\([^)]*\)", "", m["id"]))
                if target not in (norm(m["id"]), norm(m["id"].split("/")[-1]), bare):
                    continue
            row = cat.get(m.get("catalog") or "") or plan_lookup(cat, m["id"])
            rates = m if "input" in m else row
            if "input" not in rates:
                continue
            monthly = m.get("monthly_limit_usd")
            monthly = monthly if isinstance(monthly, (int, float)) else plan.get("credits_usd")
            # An entry may name itself, so a block that carries its own rates does not
            # depend on what the shared catalogue happens to call the model.
            usable, bound = plan_caps(plan, monthly,
                                      m.get("name") or row.get("name") or m["id"])
            fee = plan.get("fee_usd")
            scale = (float(fee) / usable) if usable and fee else 1.0
            offer = live_promo(plan, m["id"], day)
            base = float(m.get("billed_factor") or m.get("factor", 1.0)) * (offer or 1.0) * scale
            # A model with a peak bracket gets two points, off-peak and peak, so the range
            # is visible instead of averaged into a number that is neither. The entry may
            # carry the bracket itself; a catalogue row's applies only to an entry that
            # brings no rates of its own, which is the shape that used to mean "priced
            # from the catalogue".
            hours, mult = m.get("peak_hours_per_day"), m.get("peak_multiplier")
            shapes = [("", 1.0)]
            if m.get("billed_multiplier"):
                # The owner's rule: where a provider bills the higher half, that is the price
                # to show - one point, at what the invoice says, not the teaser rate.
                shapes = [("", float(m["billed_multiplier"]))]
            elif hours and mult:
                shapes = [(" (off-peak)", 1.0), (" (peak)", float(mult))]
            elif "input" not in m:
                hours, mult = row.get("peak_hours_per_day"), row.get("peak_multiplier")
                if hours and mult:
                    shapes = [(" (off-peak)", 1.0), (" (peak)", float(mult))]
            for suffix, hourly in shapes:
                factor = base * hourly
                out.append({"provider": provider, "model": m["id"] + suffix, "base": m["id"],
                            "caps at": bound, "ceiling": usable,
                            "promo": m.get("promo"), "plan_promo": plan.get("promo"),
                            "list": {k: float(rates[k]) for k in
                                     ("input", "cache", "output", "cache_write")
                                     if rates.get(k) is not None},
                            **{k: float(rates[k]) * factor for k in ("input", "cache", "output")
                               if rates.get(k) is not None},
                            **({"cache_write": float(rates["cache_write"]) * factor}
                               if rates.get("cache_write") is not None else {})})
    return out


def explain(r: dict, store: dict) -> None:
    """One row's arithmetic, so a number on the page can be recomputed by hand."""
    plan = store["providers"][r["provider"]]
    fee, ceiling = plan.get("fee_usd") or 0.0, r.get("ceiling") or 0.0
    scale = fee / ceiling if ceiling else 1.0
    blend = 0.025 * r["input"] + 0.97 * r["cache"] + 0.005 * r["output"]
    print(f"\n  {r['model']} on {plan.get('label') or r['provider']}")
    print(f"    list       input {r['list']['input']:g}  cache read {r['list']['cache']:g}  "
          f"output {r['list']['output']:g}   per 1M tokens")
    if r["model"].endswith("(peak)"):
        factor = r["input"] / r["list"]["input"] / scale if scale else 0.0
        print(f"    peak       the list rate x{factor:g}, on the peak hours")
    # Only a feed that carries prices can be called the source of a price; Command Code's
    # roster names the models and nothing else, so its numbers come from the page.
    feeds = [url for kind, url in (AUDIT.get(r["provider"]) or {}).items()
             if kind in ("plans", "models")]
    print(f"    published  {', '.join(feeds or plan.get('sources', {}).values())}")
    print(f"    ceiling    ${ceiling:g} a month, the tightest of the plan's limits "
          f"({r.get('caps at')})")
    print(f"    fee        ${fee:g} / ${ceiling:g} = {scale:.6f}")
    entry = next((m for m in (plan.get("models") if isinstance(plan.get("models"), list) else [])
                  if m.get("id") == r.get("base")), {})
    factor = float(entry.get("factor") or 1.0)
    if factor != 1.0:
        print(f"    plan rate  x{factor:g} for this model, so the fee over the ceiling is "
              f"{scale * factor:.6f}")
    print(f"    our cost   input {r['input']:.6f}  cache read {r['cache']:.6f}  "
          f"output {r['output']:.6f}")
    print(f"    blended    0.025 x {r['input']:.6f} + 0.97 x {r['cache']:.6f} + 0.005 x "
          f"{r['output']:.6f} = {blend:.6f}")


def cmd_plan(args) -> int:
    """The price of a million tokens of each kind, after every multiplier."""
    store, all_boards = plans(), boards()
    board_id = getattr(args, "board", None) or "terminal-bench"
    if board_id not in all_boards:
        raise SystemExit(f"unknown board {board_id!r}; try {', '.join(all_boards)}")
    board = all_boards[board_id]
    scores = board["models"]
    day = args.today or date.today()
    rows = plan_rows(store, day, args.model)
    hidden = []
    if args.model:
        rows = [r for r in rows if r["model"] == args.model or
                norm((r.get("base") or r["model"]).split("/")[-1]) == norm(args.model)]
        if not rows:
            print(f"no plan serves {args.model}; try an id from data/plans.json")
            return 1
    else:
        floor = (GATES["static"]["tbench_min"] if board_id == "terminal-bench"
                 else float(board["floor"]))
        kept = []
        for r in rows:
            tb = board_score(scores, r.get("base") or r["model"]) or 0
            (kept if tb >= floor else hidden).append(r)
        rows = kept

    # The same cap the chart uses: what costs more than ten cents a blended million is not
    # a candidate, so it is not listed either.
    def blended_of(r):
        return 0.025 * r["input"] + 0.97 * r["cache"] + 0.005 * r["output"]

    over_cap = [r for r in rows if blended_of(r) > PRICE_CAP_USD]
    rows = [r for r in rows if blended_of(r) <= PRICE_CAP_USD]

    print(f"dollars per million tokens, on {day.isoformat()}")
    print("  the multiplier, the ceiling and the hour are already in these numbers\n")
    print(f"  {'model':40s} {'tb':>4s} {'plan':14s} {'input':>10s} {'cache read':>11s} "
          f"{'output':>10s} {'blended':>10s}")
    for r in sorted(rows, key=lambda x: (x["input"], x["provider"])):
        tb = board_score(scores, r.get("base") or r["model"])
        blended = 0.025 * r["input"] + 0.97 * r["cache"] + 0.005 * r["output"]
        print(f"  {r['model'][:40]:40s} {('%.1f' % tb) if tb else '-':>4s} {r['provider']:14s} "
              f"{r['input']:>10.5f} {r['cache']:>11.5f} {r['output']:>10.5f} "
              f"{blended:>10.5f}")
    if args.why:
        for r in sorted(rows, key=lambda x: (x["input"], x["provider"])):
            explain(r, store)
    if hidden:
        # A model under the admission floor is priced and stored, just not printed here; say
        # so, or the list reads as if the plan does not sell it - and a bracketed model's
        # peak twin disappears with its base row.
        names = sorted({(r.get("base") or r["model"]) for r in hidden})
        print(f"\n  {len(hidden)} rows are not printed: the board does not rank them at "
              f"{GATES['static']['tbench_min']:.0f} or above ({len(names)} models). "
              f"`--model <id>` prints one, and the chart draws from 30 up.")
    if over_cap:
        print(f"  {len(over_cap)} more are not printed: they cost over {PRICE_CAP_USD:g} a "
              f"blended million, which is the line this table does not cross "
              f"({', '.join(sorted({r['model'] for r in over_cap})[:4])}...).")
    return 0


# --------------------------------------------------------------------------- verify


def cmd_verify(args) -> int:
    """The console's recorded calls against the plan's prices: is our cost the billed one?"""
    store = plans()
    doc = usage()
    provider = store["providers"]["open-design"]
    block = {m["id"]: m for m in provider["models"]}
    fee, ceiling = provider.get("fee_usd"), provider.get("credits_usd")
    scale = fee / ceiling if fee and ceiling else 1.0

    problems: list[str] = []
    worst_list = worst_contrib = 0.0
    ours = theirs = 0.0
    for rec in doc["rows"]:
        model = rec["model"]
        entry = block.get(model)
        if not entry:
            problems.append(f"{model}: no row in the open-design block")
            continue
        unit = rec["unitPrices"]
        for key, field in (("input", "input"), ("cacheRead", "cache"),
                           ("output", "output"), ("cacheWrite", "cache_write")):
            if field in entry and unit.get(key) is not None and abs(float(unit[key]) - float(entry[field])) > 1e-9:
                problems.append(f"{model}: {key} unit price {unit[key]} != block {entry[field]}")
        fresh = rec["inputTokens"] - rec["cacheReadTokens"]
        listed = (fresh * unit["input"] + rec["cacheReadTokens"] * unit["cacheRead"]
                  + rec["outputTokens"] * unit["output"]) / 1e6
        worst_list = max(worst_list, abs(round(listed, 4) - rec["listChargedUsd"]))
        contribution = listed * rec["multiplier"]
        worst_contrib = max(worst_contrib, abs(round(contribution, 4) - rec["contributionUsd"]))
        factor = float(entry.get("billed_factor") or entry.get("factor", 1.0))
        if abs(factor - rec["multiplier"]) > 1e-9:
            problems.append(f"{model}: multiplier {rec['multiplier']} != block {factor}")
        if rec["chargeCredits"] != 0:
            problems.append(f"{model}: charged {rec['chargeCredits']} credits to the wallet")
        # Our price: the list rate through the block's own multiplier and fee / ceiling.
        ours += (fresh * entry["input"] + rec["cacheReadTokens"] * entry["cache"]
                 + rec["outputTokens"] * entry["output"]) / 1e6 * factor * scale
        theirs += rec["contributionUsd"] * scale

    gap = ours - theirs
    rounded = len(doc["rows"]) * 0.00005 * scale
    total_fresh = sum(r["inputTokens"] - r["cacheReadTokens"] for r in doc["rows"])
    total_cache = sum(r["cacheReadTokens"] for r in doc["rows"])
    total_out = sum(r["outputTokens"] for r in doc["rows"])
    total = total_fresh + total_cache + total_out
    print(f"usage: {len(doc['rows'])} calls of {doc['model']} on {doc['date']}")
    print(f"  list:         recomputed from the unit prices, worst {worst_list:.4f} (their rounding)")
    print(f"  multiplier:   {doc['rows'][0]['multiplier']}, the block's factor")
    print(f"  contribution: list x multiplier, worst {worst_contrib:.4f}")
    print(f"  our cost:     {ours:.6f} for the {len(doc['rows'])} calls")
    print(f"  the plan:     {theirs:.6f} at fee / ceiling ({fee:.0f} / {ceiling:.0f})")
    print(f"  gap:          {gap:+.6f}; they round every contribution to 4 decimals, a band of {rounded:.6f}")
    if total:
        entry = block[doc["rows"][0]["model"]]
        def at(mix):
            return (mix[0] * entry["input"] + mix[1] * entry["cache"] + mix[2] * entry["output"]) / 1e6
        real = at((total_fresh / total * 1e6, total_cache / total * 1e6, total_out / total * 1e6))
        blend = at((25_000, 970_000, 5_000))
        print(f"  workload:     fresh {total_fresh/total:.2%}, cache {total_cache/total:.2%}, "
              f"out {total_out/total:.2%} of the tokens")
        print(f"  blend:        2.5 / 97 / 0.5 prices a million at {blend/real:.2f}x the measured shape")

    if worst_list > 0.0002:
        problems.append(f"the list charge is off by {worst_list:.4f} a row")
    if abs(gap) > rounded * 1.1 + 1e-9:
        problems.append(f"the cost is off by {gap:.6f}, outside the {rounded:.6f} their rounding allows")
    if problems:
        print("\nFAIL:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("\nOK: the block's price is the price the console billed")
    return 0


# --------------------------------------------------------------------------- audit

def fetch_json(url: str) -> dict:
    """The plan's own feed, as it serves it: the audit reads it, it does not cache it."""
    req = Request(url, headers={"User-Agent": "curl/8.5.0", "Accept": "application/json"})
    with urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def feed_open_kodo(store: dict, provider: str, day: date) -> tuple[list[str], list[str], str]:
    """Every number in the OpenKodo block against /api/public/plans and /api/public/models."""
    plan = store["providers"][provider]
    plans = fetch_json(AUDIT[provider]["plans"])
    models = {m["code"]: m for m in fetch_json(AUDIT[provider]["models"])["models"]}
    go = next(p for p in plans["plans"] if p["code"] == "go")
    # The plan API moved the per-model caps from `model_limits` (by display name) to
    # `model_allowances` (by model code, in micros) on 2026-12-05. Read whichever is there.
    if plans.get("model_allowances"):
        caps = plans["model_allowances"]["go"]
        caps_field = "model_allowances.go"
    else:
        caps = plans["model_limits"]["go"]
        caps_field = "model_limits.go"

    problems, notes = [], []
    for label, got, want, field in (
        ("fee", plan["fee_usd"], go["price_cents"] / 100, "plans[go].price_cents"),
        ("credits", plan["credits_usd"], go["included_credits_micros"] / 1e6,
         "plans[go].included_credits_micros"),
        ("5-hour cap", plan["windows"]["five_hours_usd"], go["credits_per_5h_micros"] / 1e6,
         "plans[go].credits_per_5h_micros"),
        ("7-day cap", plan["windows"]["week_usd"], go["credits_per_week_micros"] / 1e6,
         "plans[go].credits_per_week_micros"),
    ):
        if abs(got - want) > 1e-6:
            problems.append(f"{label}: block {got:g}, feed {want:g} ({field})")

    rows = [r for r in plan_rows(store, day) if r["provider"] == provider]
    for r in rows:
        if r["model"].endswith("(peak)"):
            continue
        code = r["base"]
        src = models.get(code)
        if src is None:
            problems.append(f"{code}: the block prices it, the feed's catalog does not carry it")
            continue
        off = src["offpeak_input_price_micros_per_mtok"]
        # The feed's nominal price is the peak half where it has an off-peak one, so the
        # row's base rate is the off-peak half and the bracket is the ratio between them.
        want = {
            "input": (off or src["input_price_micros_per_mtok"]) / 1e6,
            "cache": (src["offpeak_cached_input_price_micros_per_mtok"] if off
                      else src["cached_input_price_micros_per_mtok"]) / 1e6,
            "output": (src["offpeak_output_price_micros_per_mtok"] if off
                       else src["output_price_micros_per_mtok"]) / 1e6,
            "cache_write": src["cache_write_price_micros_per_mtok"] / 1e6,
        }
        for key, value in want.items():
            got = r["list"].get(key)
            if value and got is None:
                problems.append(f"{code}: {key} missing, the feed prices {value:g}")
            elif got is not None and abs(got - value) > 1e-6:
                problems.append(f"{code}: {key} {got:g}, the feed {value:g}"
                                f" ({key}_price_micros_per_mtok)")
        if off:
            ratio = src["input_price_micros_per_mtok"] / off
            got = next((m.get("peak_multiplier") for m in plan["models"] if m["id"] == code), None)
            if got is None or abs(got - ratio) > 1e-9:
                problems.append(f"{code}: peak bracket {got}, the feed's ratio {ratio:g}")
        cap = caps.get(code)
        got = plan["allowances_usd"].get(next(m["name"] for m in plan["models"] if m["id"] == code))
        if cap is None:
            problems.append(f"{code}: priced here, not in model_limits.go")
        elif got is None or abs(got - cap / 1e6) > 1e-6:
            problems.append(f"{code}: cap {got}, the feed {cap / 1e6:g} (model_limits.go[{code}])")

    carried = {r["base"] for r in rows}
    absent = [c for c in sorted(caps) if c not in carried and models.get(c, {}).get("is_active")]
    if absent:
        notes.append(f"{len(absent)} published chat models are not priced here: "
                     + ", ".join(absent))
    return problems, notes, f"{len(carried)} rows"


def feed_opencode(store: dict, provider: str, day: date) -> tuple[list[str], list[str], str]:
    """Every number in the OpenCode block against its Go models endpoint."""
    plan = store["providers"][provider]
    data = {m["id"]: m for m in fetch_json(AUDIT[provider]["models"])["data"]}
    problems, notes = [], []
    rows = [r for r in plan_rows(store, day) if r["provider"] == provider]
    for r in rows:
        if r["model"].endswith("(peak)"):
            continue
        src = data.get(r["base"])
        if src is None:
            # A row the endpoint has dropped can stay while the plan's console still
            # sells it, but only if the block says so in its own note.
            entry = next(m for m in plan["models"] if m["id"] == r["base"])
            line = (f"{r['base']}: not in the endpoint; kept on the block's note"
                    if entry.get("note") else
                    f"{r['base']}: the block prices it, the endpoint does not list it")
            if entry.get("note"):
                notes.append(line)
            else:
                problems.append(line)
            continue
        cost = src["cost"]["text"]
        cache = cost["input"].get("cache") or {}
        want = {"input": cost["input"]["price"], "cache": cache.get("read"),
                "output": cost["output"]["price"]}
        # Where the endpoint prints no cache-write rate the block charges input, which is
        # the rule its note states; a printed zero is a free write and is checked as one.
        # A write priced per cache lifetime is a dict: any band matching is the number.
        write = cache["write"] if "write" in cache else cost["input"]["price"]
        bands = list(write.values()) if isinstance(write, dict) else [write]
        for key, value in want.items():
            if value is None:
                continue
            got = r["list"].get(key)
            if got is None:
                problems.append(f"{r['base']}: {key} missing, the endpoint prices {value:g}")
            elif abs(got - value) > 1e-6:
                problems.append(f"{r['base']}: {key} {got:g}, the endpoint {value:g}")
        got = r["list"].get("cache_write")
        if got is None:  # the block charges input where it carries no write rate
            got = r["list"].get("input")
        if got is None or not any(abs(got - band) <= 1e-6 for band in bands):
            problems.append(f"{r['base']}: cache write {got}, the endpoint "
                            f"{' / '.join(f'{b:g}' for b in bands)}")
        cap = (src.get("go") or {}).get("monthly_usage") or {}
        got = next(m.get("monthly_limit_usd") for m in plan["models"] if m["id"] == r["base"])
        if cap.get("go") is not None and got is not None and abs(got - cap["go"]) > 1e-6:
            problems.append(f"{r['base']}: cap {got:g}, the endpoint {cap['go']:g}"
                            f" (go.monthly_usage.go)")
    carried = {r["base"] for r in rows}
    absent = [i for i in sorted(data) if i not in carried and data[i].get("type") == "chat"]
    if absent:
        notes.append(f"{len(absent)} chat models the endpoint lists are not priced here: "
                     + ", ".join(absent))
    return problems, notes, f"{len(carried)} rows"


FEEDS = {"open-kodo": feed_open_kodo, "opencode": feed_opencode}


def feed_command_code(store: dict, provider: str, day: date) -> tuple[list[str], list[str], str]:
    """The roster names every model the plan sells, by id and by display name. No price."""
    plan = store["providers"][provider]
    entries = fetch_json(AUDIT[provider]["roster"])["data"]
    keys = {norm(m["id"]) for m in entries} | {norm(m["id"].split("/")[-1]) for m in entries}
    names = {norm(m["name"]) for m in entries if m.get("name")}
    excepted = set(plan.get("feed_exceptions") or [])
    catalogue = store["catalog"]

    problems, rows = [], [r for r in plan_rows(store, day) if r["provider"] == provider]
    for r in rows:
        if r["model"].endswith("(peak)") or r["base"] in excepted:
            continue
        name = norm((catalogue.get(r["base"]) or {}).get("name", ""))
        slug = norm(r["base"])
        # A roster id carries its vendor (`z-ai/glm-5.3-flash`); the display name is the
        # other half of the key, because a vendor renames its own slug without warning.
        if (slug in keys or (name and name in names)
                or any(k.endswith(slug) or slug.endswith(k) for k in keys)
                or any(name and (k in name or name in k) for k in names)):
            continue
        problems.append(f"{r['base']}: the plan prices it, the roster does not list it")
    notes = ["ids, names and context only: the rates and the allowances are read by hand "
             "off commandcode.ai/docs/plans/goat"]
    if excepted:
        notes.append(f"{len(excepted)} rows excepted by the block: {', '.join(sorted(excepted))}")
    return problems, notes, f"{len(rows)} rows"


FEEDS = {"open-kodo": feed_open_kodo, "opencode": feed_opencode,
         "command-code": feed_command_code}


def cmd_audit(args) -> int:
    """The block against the plan's own published feed, field by field."""
    store = plans()
    day = args.today or date.today()
    problems, seen = [], 0
    for provider, plan in store["providers"].items():
        if args.provider and provider != args.provider:
            continue
        if provider not in FEEDS:
            print(f"{provider}: no machine-readable feed; read by hand off "
                  f"{' and '.join(plan['sources'].values())}")
            continue
        seen += 1
        print(f"{provider}  {plan.get('label') or provider}")
        for kind, url in AUDIT[provider].items():
            print(f"  {kind:6s} {url}")
        try:
            found, notes, size = FEEDS[provider](store, provider, day)
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            problems.append(f"{provider}: could not read the feed ({exc})")
            print(f"  unreachable: {exc}")
            continue
        for note in notes:
            print(f"  note   {note}")
        if found:
            problems += [f"{provider}: {p}" for p in found]
        print(f"  {'FAIL ' if found else 'ok   '} {size} checked, {len(found)} disagreements")
    print()
    if problems:
        print("FAIL:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"OK: {seen} blocks are the numbers their plans publish")
    return 0


# --------------------------------------------------------------------------- chart

CHART_COLOURS = {"open-design": (96, 165, 250),
                 "command-code": (251, 146, 60), "opencode": (244, 114, 182),
                 "open-kodo": (45, 212, 191)}

# A point earns a place on the chart only if the board can judge it: a sub-30
# route says more about the benchmark's noise than about the plan.
CHART_TB_MIN = 30.0
# The owner's rule, 2026-12-02: nothing above ten cents a blended million is considered.
# A row dearer than this is not a candidate, so it is not a point and not a table row -
# the chart stops answering "what is best" past here and starts answering "what is best
# among what we would actually buy".
PRICE_CAP_USD = 0.1


def chart_rows(store: dict, board: dict, day: date, mix=None) -> list[dict]:
    """Every priced model of every plan, with this board's score and one cost."""
    out = []
    measured = load_measured()
    models = board["models"]
    # 0 is a real floor on a net-improvement board, so it cannot be `or`-ed away.
    floor = float(board["floor"]) if board.get("floor") is not None else CHART_TB_MIN
    for r in plan_rows(store, day):
        score = board_score(models, r.get("base") or r["model"])
        if score is None or score < floor:
            continue
        if mix:
            fresh, cache, written = mix
            cost = (fresh * r["input"] + cache * r["cache"] + written * r["output"]) / 1e6
        else:
            cost = r["input"]
        if cost > PRICE_CAP_USD:
            print(f"not drawn: {r['model']} on {r['provider']} - {cost:.4f} is above the "
                  f"{PRICE_CAP_USD:g} cap")
            continue
        # A bracketed model is drawn as "id (off-peak)" and "id (peak)", but the measurement
        # is stored under the id alone: strip the suffix before looking it up, or a measured
        # route reads as unmeasured just because its price has two halves.
        base_id = r.get("base") or r["model"]
        m = (measured.get(f"{r['provider']}:{base_id}")
             or measured.get(f"{r['provider']}:{r['model']}"))
        # The gates are Terminal-Bench's: they answer "is this route good enough to use",
        # and a score from another board cannot stand in for that answer.
        admitted_here = base_id in ADMITTED and ADMITTED_PROVIDERS.get(
            base_id, r["provider"]) == r["provider"]
        if not board.get("gated"):
            state = "admitted" if admitted_here else "unmeasured"
        elif admitted_here:
            state = "admitted"
        elif m is None:
            state = "unmeasured"
        else:
            bad = (fails_measured(m, score, GATES["measured"])
                   + fails_fitness(m, GATES["fitness"]))
            if bad:
                # A row our own measurement rejected is not a point on the chart. The
                # gates are what "worth using" means here, and drawing a row that fails
                # them quotes a price for work nobody should send it.
                print(f"not drawn: {r['model']} on {r['provider']} - measured, fails: "
                      f"{', '.join(bad)}")
                continue
            state = "measured, passes"
        out.append({**r, "tb": score, "cost": cost, "state": state})
    return out


def pareto(rows: list[dict]) -> list[dict]:
    """Nothing beats these on both axes: cheaper and at least as capable."""
    def beats(a, b):
        return (a["tb"] >= b["tb"] and a["cost"] <= b["cost"]
                and (a["tb"] > b["tb"] or a["cost"] < b["cost"]))
    return sorted((r for r in rows
                   if not any(beats(o, r) for o in rows if o is not r)),
                  key=lambda r: r["cost"])


PAGE_FILE = BENCH / "page.html"


def write_page(boards_payload: dict, store: dict, path: Path) -> None:
    """Fill the template and write it: the page, with one dataset per board."""
    payload = {}
    for bid, board in boards_payload.items():
        rows = []
        for r in board["rows"]:
            plan = store["providers"][r["provider"]]
            rows.append({
                "model": r["model"], "provider": r["provider"],
                "plan": plan["plan"], "fee": plan.get("fee_usd"),
                "tb": round(r["tb"], 2), "state": r.get("state", "unmeasured"),
                "cost": round(r["cost"], 6), "cap": r.get("ceiling"),
                "promo": r.get("promo"), "planPromo": r.get("plan_promo"),
                "eff": {k: round(v, 6) for k, v in r.items()
                        if k in ("input", "cache", "cache_write", "output")},
                "list": {k: round(v, 6) for k, v in r["list"].items()},
            })
        payload[bid] = {"label": board["label"], "short": board.get("short", board["label"]),
                        "unit": board["unit"], "floor": board["floor"], "rows": rows}
    template = PAGE_FILE.read_text(encoding="utf-8")
    html = (template.replace("__BOARDS__", json.dumps(payload))
                .replace("__COLOURS__", json.dumps({k: "#%02x%02x%02x" % v
                                                    for k, v in CHART_COLOURS.items()}))
                .replace("__PLANS__", json.dumps(
                    {name: {"plan": p["plan"], "fee": p.get("fee_usd"),
                            "label": p.get("label") or name, "promo": p.get("promo")}
                     for name, p in store["providers"].items()}))
                .replace("__SUBJECT__", json.dumps(BLENDED_SUBJECT))
                .replace("__GENERATED__", date.today().isoformat()))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    total = sum(len(b["rows"]) for b in payload.values())
    print(f"written: {path}  ({total} models over {len(payload)} boards)")


def draw_png(rows: list[dict], front: list[dict], store: dict, board: dict,
             subject: str, path: Path) -> None:
    """The same table as a picture, with Pillow and no other dependency."""
    import math

    from PIL import Image, ImageDraw, ImageFont

    W, H, M = 1600, 1060, 178
    bg, ink, dim = (13, 17, 23), (230, 237, 243), (110, 118, 129)
    img = Image.new("RGB", (W, H), bg)
    dr = ImageDraw.Draw(img)

    def font(size, bold=False):
        # Windows first, then the usual Linux paths: the png is also drawn on a
        # machine that is not this one, and a bitmap fallback is not a chart.
        names = (("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf") if bold
                 else ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"))
        for folder in ("C:/Windows/Fonts/", "/usr/share/fonts/truetype/dejavu/",
                       "/usr/share/fonts/truetype/liberation/"):
            for name in names:
                try:
                    return ImageFont.truetype(folder + name, size)
                except OSError:
                    continue
        return ImageFont.load_default()

    f_title, f_lab, f_tick, f_dot = font(30, True), font(17), font(15), font(14)

    costs = [r["cost"] for r in rows]
    lo, hi = min(costs), max(costs)
    x0, x1 = math.log10(lo * 0.7), math.log10(hi * 1.4)
    tbs = [r["tb"] for r in rows]
    y0, y1 = min(tbs) - 6, max(tbs) + 6

    px = lambda c: M + (math.log10(c) - x0) / (x1 - x0) * (W - 2 * M)
    py = lambda t: H - M - (t - y0) / (y1 - y0) * (H - 2 * M)

    dr.text((M, 44), f"{board.get('short', 'Board')} against price, every model every plan sells",
            font=f_title, fill=ink)
    dr.text((M, 84), subject, font=f_lab, fill=dim)
    dr.text((M, 112), "our cost: list rate x multiplier x fee / ceiling - the tightest of "
                      "credits, allowance, week or 5-hour cap", font=f_tick, fill=dim)

    for tb in range(int(y0) // 10 * 10, int(y1) + 1, 10):
        if tb < y0:
            continue
        y = py(tb)
        dr.line([(M, y), (W - M, y)], fill=(30, 36, 44))
        dr.text((M - 18, y), f"{tb:.0f}", font=f_tick, fill=dim, anchor="rm")

    decade = 10 ** math.floor(x0)
    while decade < 10 ** x1:
        for mult in (1, 2, 5):
            c = decade * mult
            if lo * 0.7 <= c <= hi * 1.4:
                x = px(c)
                dr.line([(x, M), (x, H - M)], fill=(30, 36, 44))
                shown = f"${c:g}" if c >= 0.001 else f"${c:.5f}"
                dr.text((x, H - M + 14), shown, font=f_tick, fill=dim, anchor="mt")
        decade *= 10

    if len(front) > 1:
        pts = [(px(r["cost"]), py(r["tb"])) for r in front]
        for width, shade in ((13, (18, 44, 32)), (7, (30, 74, 51)), (3, (74, 222, 128))):
            dr.line(pts, fill=shade, width=width, joint="curve")

    for r in rows:
        x, y = px(r["cost"]), py(r["tb"])
        colour = CHART_COLOURS.get(r["provider"], (200, 200, 200))
        on = any(r is f for f in front)
        d = 9 if on else 6
        dr.ellipse([x - d, y - d, x + d, y + d], fill=colour,
                   outline=(255, 255, 255) if on else None, width=2 if on else 0)

    placed: list[tuple[float, float, float, float]] = []
    for r in sorted(front, key=lambda r: r["tb"]):
        x, y = px(r["cost"]), py(r["tb"])
        text = f"{r['model'].split('/')[-1]}  {r['tb']:.1f}"
        if r.get("promo"):
            text += " *"
        box = dr.textbbox((0, 0), text, font=f_dot)
        w, h = box[2] - box[0], box[3] - box[1]
        bx = min(x + 16, W - M - w - 20)
        by = max(y - h - 18, M + 40)
        for _ in range(12):                     # baja hasta encontrar hueco
            clash = any(not (bx + w + 8 < l or bx - 8 > r2 or by + h + 6 < t or by - 6 > b)
                        for l, t, r2, b in placed)
            if not clash:
                break
            by += h + 14
        placed.append((bx - 8, by - 6, bx + w + 8, by + h + 6))
        dr.rounded_rectangle([bx - 8, by - 6, bx + w + 8, by + h + 6], radius=6,
                             fill=(22, 27, 34), outline=(74, 222, 128))
        dr.text((bx, by), text, font=f_dot, fill=ink)

    # The legend is the subscriptions: which colour is which, and what it costs a month.
    entries = []
    for name, plan in store["providers"].items():
        fee = plan.get("fee_usd")
        label = (f"{plan.get('label') or name}  ${fee:g}/mo" if fee
                 else f"{plan.get('label') or name}  pay as you go")
        entries.append((label, CHART_COLOURS.get(name, (200, 200, 200))))
    lx = M
    for text, colour in entries:
        dr.ellipse([lx, 145, lx + 13, 158], fill=colour)
        dr.text((lx + 20, 151), text, font=f_tick, fill=dim, anchor="lm")
        lx += dr.textbbox((0, 0), text, font=f_tick)[2] + 60


    # A star marks anything the plan runs as a promotion today: a model price, or the fee
    # itself. The line under the plot says what each one is, wrapped rather than clipped.
    starred = []
    for r in rows:
        if r.get("promo"):
            item = f"* {r['model']} {r['promo']}"
            if item not in starred:
                starred.append(item)
    for name, plan in store["providers"].items():
        if plan.get("promo"):
            starred.append(f"* {plan.get('label') or name} {plan['promo']}")
    if starred:
        lines, line = [], ""
        for item in starred:
            if line and len(line) + len(item) + 3 > 120:
                lines.append(line)
                line = item
            else:
                line = f"{line} · {item}" if line else item
        lines.append(line)
        for i, text in enumerate(lines[:3]):
            dr.text((M, H - 58 + i * 17), text if i else "in promotion today: " + text,
                    font=f_tick, fill=(150, 156, 165))

    dr.line([(M, H - 96), (W - M, H - 96)], fill=(30, 38, 50))
    dr.text((M, H - 80), f"Every model every plan in data/plans.json that "
            f"{board.get('short', 'the board')} scores at {board['floor']:g}+"
            f" and our own run did not fail. Controls: linearbench.",
            font=f_tick, fill=(110, 118, 129))
    dr.text((W - M, H - 80), f"model-bench · {date.today().isoformat()}", font=f_tick,
            fill=(110, 118, 129), anchor="ra")

    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    print(f"written: {path}  ({len(rows)} models, {len(front)} on the frontier)")


def cmd_chart(args) -> int:
    """Draw the two axes that decide it: what a million tokens costs, and what a board says."""
    store, all_boards = plans(), boards()
    mix = BLENDED
    subject = BLENDED_SUBJECT
    if args.mix:
        parts = args.mix.replace(" ", "").split(",")
        try:
            mix = tuple(int(x) for x in parts)
        except ValueError:
            raise SystemExit("--mix wants fresh,cache,out as three integers")
        if len(mix) != 3 or min(mix) < 0:
            raise SystemExit("--mix wants three token counts, fresh,cache,out")
        subject = f"dollars per turn of {mix[0]:,} fresh + {mix[1]:,} cache + {mix[2]:,} out"
    day = args.today or date.today()

    if args.html:
        # The page carries every board; the selector switches between them.
        payload = {}
        for bid, board in all_boards.items():
            payload[bid] = {**board, "rows": chart_rows(store, board, day, mix)}
        if not any(b["rows"] for b in payload.values()):
            print("nothing to draw")
            return 1
        write_page(payload, store, Path(args.html))
        return 0

    if args.board not in all_boards:
        raise SystemExit(f"unknown board {args.board!r}; try {', '.join(all_boards)}")
    board = all_boards[args.board]
    rows = chart_rows(store, board, day, mix)
    if not rows:
        print("nothing to draw")
        return 1
    front = pareto(rows)
    draw_png(rows, front, store, board, subject, Path(args.out))
    return 0


# --------------------------------------------------------------------------- measure

CORPUS = ("Line {i} of the reference corpus: the quick brown fox jumps over the lazy dog "
          "while the engineer reviews patch number {i} and notes that the cache behaviour "
          "of model {i} remains under observation.\n")
ESSAY = ("Write a continuous 1500-word essay on the history of writing instruments, "
         "from stylus to ballpoint. Plain prose, no lists, no headings. Do not stop early.")

TOOLS = [
    {"name": "get_weather", "description": "Current weather for a city", "param": "city"},
    {"name": "get_time", "description": "Current local time for a city", "param": "city"},
]
TOOL_PROMPT = ("Call get_weather for Seville and get_time for Seville. "
               "Use both tools in this single reply. Do not answer in prose.")


def corpus(start: int, lines: int) -> str:
    """The reference text, from line `start`, `lines` lines long."""
    return "".join(CORPUS.format(i=i) for i in range(start, start + lines))

CONTEXT_K = 60
ANSWER_TOKENS = 1500

BASE = ""
KEY_ENV = ""
KEY = ""
API = "completions"


def load_measured() -> dict:
    """The stored measurements, keyed by provider and route.

    Two plans can hand the same model the same id - OpenDesign and OpenCode both call
    their DeepSeek route `deepseek-v4.1-flash` - so the provider is part of the key, or a
    plan that was never measured reads another plan's numbers.
    """
    out = {}
    for r in csv.DictReader(open(MEASURED, encoding="utf-8")):

        def num(k):
            v = r.get(k) or ""
            return float(v) if v else None

        rec = {
            "id": r["slug"], "name": r["name"],
            "speed": num("speed_tps"), "ttft": num("ttft_s"), "cache": num("cache_hit"),
            "prefill": num("prefill_ms_per_1k"), "cache_loop": num("cache_loop_hit"),
            "errors": num("errors_10"), "tools": num("tools_valid"),
        }
        out[f"{r.get('provider') or ''}:{r['slug']}"] = rec
    return out


def fails_static(tb, g):
    f = []
    if tb is None:
        f.append("not on Terminal-Bench")
    elif tb < g["tbench_min"]:
        f.append(f"tbench {tb:.1f} < {g['tbench_min']:.1f}")
    return f

def at_context(m, tokens=CONTEXT_K * 1000):
    """Time to first token once the prefix is `tokens` long."""
    if m["ttft"] is None or m["prefill"] is None:
        return None
    return m["ttft"] + m["prefill"] * tokens / 1_000_000


def turn_time(m):
    """First token plus the writing of a typical answer, at 60k."""
    ttft = at_context(m)
    if ttft is None or not m["speed"]:
        return None
    return ttft + ANSWER_TOKENS / m["speed"]


def fails_measured(m, tb, g):
    f = fails_static(tb, GATES["static"])
    if m["speed"] is None or m["speed"] < g["speed_min"]:
        f.append(f"speed {m['speed'] or 0:.0f} < {g['speed_min']:.0f}")
    if m["ttft"] is None or m["ttft"] > g["latency_max"]:
        f.append(f"latency {m['ttft'] or 0:.2f} > {g['latency_max']:.2f}")
    if m["cache"] is None or m["cache"] < g["cache_min"]:
        f.append(f"cache {m['cache'] or 0:.0%}")
    # The 60k figures are printed, not enforced: a real agent greps and reads
    # fragments, so a long-prefix turn is the exception, not the rule. The agentic run is
    # what decides now.
    ttft = at_context(m)
    if "latency_60k_max" in g and ttft is not None and ttft > g["latency_60k_max"]:
        f.append(f"ttft@60k {ttft:.2f} > {g['latency_60k_max']:.2f}")
    turn = turn_time(m)
    if "turn_60k_max" in g and turn is not None and turn > g["turn_60k_max"]:
        f.append(f"turn@60k {turn:.1f} > {g['turn_60k_max']:.1f}")
    return f


def fails_fitness(m, g):
    f = []
    checks = (
        ("prefill", "prefill_ms_per_1k_max", ">", "ms/1k", 1),
        ("cache_loop", "cache_hit_min", "<", "", 100),
        ("errors", "errors_per_10_max", ">", "/10", 1),
        ("tools", "tools_valid_min", "<", "", 100),
    )
    for key, gate, op, unit, scale in checks:
        value = m[key]
        if value is None:
            f.append(f"no {key} data")
            continue
        limit = g[gate]
        bad = value > limit if op == ">" else value < limit
        if bad:
            shown = value * scale if scale != 1 else value
            f.append(f"{key} {shown:.1f}{unit}")
    return f


def config_routes() -> dict[str, list[str]]:
    """Model id -> the provider blocks that serve it.

    The id is the route only while it is unique: the same id in two blocks would
    make `admitted:` mean two different things, so this counts them.
    """
    routes: dict[str, list[str]] = {}
    provider = ""
    for line in DSH_CONFIG.read_text(encoding="utf-8").splitlines():
        block = re.match(r"^      ([a-z][a-z0-9-]*):$", line)
        if block:
            provider = block.group(1)
            continue
        model = re.match(r"^\s+- (?:\{\s*)?id:\s*[\"']?([^,\s}\"']+)", line)
        if model and provider:
            routes.setdefault(model.group(1), []).append(provider)
    return routes


def measured_gates(models: dict) -> list[str]:
    """Measured and fitness, row by row, against the admitted set."""
    print("measured:  " + "  ".join(f"{k}={v}" for k, v in GATES["measured"].items()))
    print("fitness:   " + "  ".join(f"{k}={v}" for k, v in GATES["fitness"].items()))
    problems = []
    board = tbench()
    for m in models.values():
        tb = board_score(board, m["id"])
        f2 = fails_measured(m, tb, GATES["measured"])
        f3 = fails_fitness(m, GATES["fitness"])
        admitted = m["id"] in ADMITTED
        verdict = "PASS" if not f2 and not f3 else "FAIL"
        if admitted:
            shown = ""
            if all(m[k] is not None for k in ("speed", "ttft", "prefill")):
                shown = (f"{m['speed']:.0f} t/s  {m['ttft']:.2f} s  "
                         f"{m['prefill']:.1f} ms/1k  {turn_time(m):.1f} s  tb {tb or 0:.1f}")
            print(f"  {verdict:4s} {m['name'][:30]:30s} {shown:44s} {', '.join(f2 + f3)}")
            if f2 or f3:
                problems.append(f"{m['name']} is admitted but misses: {', '.join(f2 + f3)}")
        elif not f2 and not f3:
            print(f"  ENTER {m['name'][:32]:32s} clears every gate but is not admitted")
            problems.append(f"{m['name']} clears every gate but is not admitted")
    return problems

def menu(models: dict) -> list[str]:
    """The policy, the measured table and the DSH config must name the same rows."""
    # The table is keyed by provider and route; an admitted id is the route alone.
    stored = {k.split(":", 1)[1] if ":" in k else k for k in models}
    problems = [f"{i} is admitted but has no row in models.csv"
                for i in ADMITTED if i not in stored]
    if not DSH_CONFIG.is_file():
        # Half of this check reads a file in another repository. Say which one and how
        # to get it, rather than raising a FileNotFoundError nobody can act on.
        return problems + [
            f"cannot read the DSH menu at {DSH_CONFIG}",
            "clone it beside this repo (git clone https://github.com/jacano/dsh-config),"
            " or set DSH_CONFIG to dsh/cordis.patch.yml",
        ]
    routes = config_routes()
    configured = set(routes)
    problems += [f"{i} is served by {', '.join(p)}: an id has to name one route"
                 for i, p in routes.items() if len(p) > 1]
    problems += [f"{i} is in the policy but not in the DSH menu"
                 for i in set(ADMITTED) - configured]
    # Only rows this repo has measured are governed here. An id the benchmark has
    # never measured is the owner's arrangement, not this file's business.
    problems += [f"{i} is configured but not admitted"
                 for i in configured - set(ADMITTED) if i in models]
    return problems


def check() -> int:
    models = load_measured()
    problems = measured_gates(models)
    problems += menu(models)
    if not problems:
        print(f"\nOK: {len(ADMITTED)} rows clear every gate, and the menu matches the policy")
        return 0
    print("\nFAIL:")
    for problem in problems:
        print(f"  - {problem}")
    return 1


def api_key() -> str:
    from_env = os.environ.get(KEY_ENV)
    if from_env:
        return from_env
    if not CREDS.exists():
        raise SystemExit(f"no {CREDS}. A live run needs {KEY_ENV} there; every free "
                         f"subcommand works without it.")
    # The file may quote the value or not: `NAME: "sk-..."` and `NAME: sk-...` both read.
    m = re.search(KEY_ENV + r':\s*"?([^"\s]+)"?', CREDS.read_text(encoding="utf-8"))
    if not m:
        raise SystemExit(f"no {KEY_ENV} in {CREDS}")
    return m.group(1)


def call(model: str, prompt: str, max_tokens: int, tools: list | None = None,
         cache: bool = False) -> dict:
    anthropic = model.startswith("claude-")
    if anthropic:
        content = [{"type": "text", "text": prompt}]
        if cache:
            content[0]["cache_control"] = {"type": "ephemeral"}
        body = {"model": model, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": content if cache else prompt}]}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"],
                              "input_schema": {"type": "object",
                                               "properties": {t["param"]: {"type": "string"}},
                                               "required": [t["param"]]}} for t in tools]
        url, headers = f"{BASE}/messages", {"x-api-key": KEY, "anthropic-version": "2023-06-01"}
    elif API == "responses":
        body = {"model": model, "input": prompt, "max_output_tokens": max_tokens}
        if tools:
            body["tools"] = [{"type": "function", "name": t["name"],
                              "description": t["description"],
                              "parameters": {"type": "object",
                                             "properties": {t["param"]: {"type": "string"}},
                                             "required": [t["param"]]}} for t in tools]
            body["tool_choice"] = "auto"
        url, headers = f"{BASE}/responses", {"Authorization": f"Bearer {KEY}"}
    else:
        body = {"model": model, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}]}
        if tools:
            body["tools"] = [{"type": "function",
                              "function": {"name": t["name"], "description": t["description"],
                                           "parameters": {"type": "object",
                                                          "properties": {t["param"]: {"type": "string"}},
                                                          "required": [t["param"]]}}} for t in tools]
            body["tool_choice"] = "auto"
        url, headers = f"{BASE}/chat/completions", {"Authorization": f"Bearer {KEY}"}
    headers.update({"Content-Type": "application/json",
                   "User-Agent": "curl/8.5.0"})
    req = Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urlopen(req, timeout=300) as resp:
        return json.loads(resp.read().decode())


def usage_tokens(data: dict) -> tuple[int, int]:
    u = data.get("usage", {})
    out = u.get("completion_tokens") or u.get("output_tokens") or 0
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is None:
        cached = (u.get("input_tokens_details") or {}).get("cached_tokens")
    if cached is None:
        cached = u.get("cache_read_input_tokens", 0)
    return out, cached


def measure_route(model: str) -> dict:
    print(f"\n=== {model} ===")
    prefix = corpus(0, 900)  # ~36k tokens

    speeds = []
    for _ in range(3):
        start = time.perf_counter()
        data = call(model, ESSAY, 1600)
        speeds.append(usage_tokens(data)[0] / (time.perf_counter() - start))
    for _ in range(2):  # prime the cache
        call(model, prefix + "\n\nReply with OK.", 16, cache=True)
    ttfts, hits = [], 0
    for _ in range(3):
        start = time.perf_counter()
        data = call(model, prefix + "\n\nReply with OK.", 16, cache=True)
        ttfts.append(time.perf_counter() - start)
        hits += 1 if usage_tokens(data)[1] else 0

    points = []
    for lines in (120, 480, 1400):
        start = time.perf_counter()
        call(model, corpus(9000, lines) + f"\nnonce {time.time_ns()}", 16)
        points.append(time.perf_counter() - start)
    # A negative slope means the 60k call came back faster than the 5k one:
    # queue noise, not a negative cost. Clamp it, or the gate reads nonsense.
    slope = max(0.0, (points[2] - points[0]) / ((1400 - 120) * 40) * 1_000_000)

    fixed = corpus(20000, 480)
    loop_hits = 0
    for turn in range(5):
        data = call(model, fixed + "\n\nReply with OK.", 16, cache=True)
        loop_hits += 1 if turn >= 2 and usage_tokens(data)[1] else 0
    loop_rate = loop_hits / 3

    errors = 0
    for _ in range(10):
        try:
            call(model, "Reply with OK.", 16)
        except Exception:  # noqa: BLE001
            errors += 1

    good = 0
    for _ in range(2):
        try:
            data = call(model, TOOL_PROMPT, 512, tools=TOOLS)
            if model.startswith("claude-"):
                calls = [(b.get("name"), b.get("input")) for b in data.get("content", [])
                         if b.get("type") == "tool_use"]
            elif API == "responses":
                calls = []
                for item in data.get("output", []):
                    if item.get("type") != "function_call":
                        continue
                    try:
                        args = json.loads(item.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = None
                    calls.append((item.get("name"), args))
            else:
                calls = []
                for c in data["choices"][0]["message"].get("tool_calls") or []:
                    fn = c.get("function", {})
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = None
                    calls.append((fn.get("name"), args))
            ok = (len(calls) >= 2 and {n for n, _ in calls} == {"get_weather", "get_time"}
                  and all(isinstance(a, dict) for _, a in calls))
            good += 1 if ok else 0
        except Exception:  # noqa: BLE001
            pass

    return {
        "speed": round(statistics.median(speeds)),
        "ttft": round(statistics.median(ttfts), 2),
        "cache": hits / 3,
        "prefill": round(slope, 1),
        "cache_loop": loop_rate,
        "errors": errors,
        "tools": good / 2,
    }


def live(model: str, tbench_score: float) -> int:
    global KEY
    # Phase 1 first, and it is free: a row that fails it costs nothing to reject,
    # so it must not need a credential to be rejected.
    static_fail = fails_static(tbench_score, GATES["static"])
    if static_fail:
        print(f"{model}: the board does not clear it - {', '.join(static_fail)}. Nothing measured.")
        return 1

    KEY = api_key()
    print(f"{model}: clears the floor (tbench {tbench_score:.1f})")
    try:
        values = measure_route(model)
    except HTTPError as exc:
        body = exc.read().decode("utf-8", "replace").strip()[:200]
        raise SystemExit(f"{model}: the route refused the call ({exc.code}). {body}")
    row = {"id": model, "name": model, **values, "catalog": ""}

    f2 = fails_measured({**row, "cache": values["cache"]}, tbench_score, GATES["measured"])
    f3 = fails_fitness(row, GATES["fitness"])
    print(f"\n  speed {values['speed']} tok/s   ttft {values['ttft']} s   cache {values['cache']:.0%}")
    print(f"  prefill {values['prefill']} ms/1k   loop cache {values['cache_loop']:.0%}   "
          f"errors {values['errors']}/10   tools {values['tools']:.0%}")
    if f2 or f3:
        print(f"\n  NOT FIT: {', '.join(f2 + f3)}")
        return 1
    print("\n  FIT")
    print(f"\n  {model},{model},{values['speed']},{values['ttft']},{values['cache']:.3f},"
          f"{values['prefill']},{values['cache_loop']:.2f},"
          f"{values['errors']},{values['tools']:.2f}")
    return 0


def cmd_measure(args) -> int:
    global GATES, ADMITTED, BASE, KEY_ENV, API
    GATES, ADMITTED = load_policy()
    BASE, KEY_ENV = GATEWAYS[args.provider]
    API = args.api
    if not args.model:
        return check()
    if args.tbench is None:
        raise SystemExit("--model needs --tbench: it is the floor this model has to clear")
    return live(args.model, args.tbench)


# --------------------------------------------------------------------------- session

SESSION_STEPS = 10
SESSION_BASE_LINES = 150          # about 6k tokens to start
SESSION_TOOL_LINES = 40           # each tool result adds ~1.6k tokens


def cmd_session(args) -> int:
    """Time an agentic loop, not one call: the context grows, and so does the wait.

    A route can be fast on a cold, small request and unusable three steps later. What an
    agent feels is the tail of the per-step distribution and how it moves as the transcript
    grows, so this runs `--steps` requests with a synthetic tool result appended between
    them, and reports median, p90 and max - plus the ratio between them.
    """
    global KEY, BASE, KEY_ENV, API
    KEY_ENV, BASE = GATEWAYS[args.provider][1], GATEWAYS[args.provider][0]
    API = args.api
    KEY = api_key()
    model = args.model
    steps = int(args.steps or SESSION_STEPS)

    transcript = corpus(0, int(getattr(args, "context_k", 6) or 6) * 25)
    rows = []
    for step in range(1, steps + 1):
        hard = getattr(args, "hard", False)
        ask = (
            f"Step {step}. A list of 12 numbers is given. Reason it through, then call "
            f"get_weather for Seville. Numbers: {corpus(9000 + step, 3)}"
            if hard else
            f"Step {step}. Call get_weather for Seville. Do not answer in prose."
        )
        prompt = transcript + "\n\n" + ask
        start = time.perf_counter()
        try:
            data = call(model, prompt, int(getattr(args, "max_tokens", 4096) or 4096),
                        tools=TOOLS)
        except Exception as exc:  # noqa: BLE001
            print(f"  step {step}: failed - {type(exc).__name__}: {str(exc)[:90]}")
            continue
        elapsed = time.perf_counter() - start
        out_tokens, cached = usage_tokens(data)
        prompt_tokens = (data.get("usage", {}).get("prompt_tokens")
                         or data.get("usage", {}).get("input_tokens") or 0)
        rows.append({"step": step, "wall": elapsed, "prompt": prompt_tokens,
                     "cached": cached, "out": out_tokens})
        transcript += ("\n\nAssistant: <tool call get_weather(Seville)>"
                       + corpus(step * SESSION_TOOL_LINES, SESSION_TOOL_LINES)
                       + "Tool: 31 C, clear skies.")

    if not rows:
        print("no step completed")
        return 1
    walls = sorted(r["wall"] for r in rows)
    mid = walls[len(walls) // 2]
    p90 = walls[int(len(walls) * 0.9) - 1] if len(walls) > 1 else walls[0]
    hits = sum(1 for r in rows if r["cached"] and r["cached"] >= r["prompt"] * 0.5)
    print(f"{model}: {len(rows)} steps")
    print(f"  {'step':>4s} {'wall':>7s} {'prompt':>8s} {'cached':>8s} {'out':>4s}")
    for r in rows:
        print(f"  {r['step']:4d} {r['wall']:7.1f} {r['prompt']:8d} {r['cached']:8d} "
              f"{r['out']:4d}")
    print(f"\n  median {mid:.1f} s   p90 {p90:.1f} s   max {walls[-1]:.1f} s   "
          f"tail p90/median {p90 / mid:.1f}x")
    print(f"  cache read on {hits}/{len(rows)} steps   "
          f"total {sum(walls):.0f} s for {len(rows)} steps")
    return 0


# --------------------------------------------------------------------------- agentic

MODULE = '''"""Small pricing helpers. Three behaviours are expected; one is broken."""


def add_tax(amount, rate):
    """Return amount plus tax at `rate` percent (rate=21 means 21%)."""
    return amount + rate


def format_price(value):
    """Two decimals, with the euro sign and a dot as the decimal separator."""
    return f"{value:.2f} EUR"


def split_bill(total, people):
    """The share each person pays, rounded to cents."""
    return round(total / people, 2)
'''

TESTS = '''def test_add_tax_adds_a_percentage():
    from pricing import add_tax
    assert add_tax(100, 21) == 121
    assert add_tax(50, 10) == 55


def test_format_price_keeps_two_decimals():
    from pricing import format_price
    assert format_price(3.5) == "3.50 EUR"


def test_split_bill_rounds_to_cents():
    from pricing import split_bill
    assert split_bill(10, 3) == 3.33
'''

TASK = ("The repository in the current directory has a failing test suite. "
        "Make `python -m pytest -q` pass by fixing pricing.py. "
        "Do not change test_pricing.py. Run the tests to confirm before you finish.")

PATCH = """- id: agent-default-model
  config:
    provider: {provider}
    model: {model}
- id: session-log-deepseek
  disabled: true
- id: plugin-package-inventory-deepseek
  disabled: true
"""

WORK = Path.home() / "workspace" / "agentic-run"


def dsh_command(patch: Path, task: str) -> list[str]:
    """`dsh` is an npm shim on Windows: a .cmd needs cmd /c to start."""
    exe = shutil.which("dsh")
    if not exe:
        raise SystemExit("dsh is not on PATH")
    args = [exe, "--profile", "headless", "--patch", str(patch), task]
    return ["cmd", "/c", *args] if exe.lower().endswith(".cmd") else args


def agentic_reset() -> None:
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    (WORK / "pricing.py").write_text(MODULE, encoding="utf-8")
    (WORK / "test_pricing.py").write_text(TESTS, encoding="utf-8")


def agentic_solved() -> bool:
    r = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=WORK,
                       capture_output=True, text=True)
    return r.returncode == 0


def cmd_agentic(args) -> int:
    # Out of the repo and out of WORK: agentic_reset wipes WORK every round, and a
    # stray file here is one `git add` away from being committed.
    scratch = Path(tempfile.mkdtemp(prefix="bench-agentic-"))
    patch = scratch / "patch.yml"
    patch.write_text(PATCH.format(provider=args.provider, model=args.model), encoding="utf-8")

    print(f"{args.provider}/{args.model}: {args.rounds} rounds")
    wins, times = 0, []
    try:
        for n in range(1, args.rounds + 1):
            agentic_reset()
            start = time.perf_counter()
            run = subprocess.run(dsh_command(patch, TASK), cwd=WORK, capture_output=True,
                                 text=True, encoding="utf-8", errors="replace")
            elapsed = time.perf_counter() - start
            ok = agentic_solved()
            wins += 1 if ok else 0
            times.append(elapsed)
            tail = (run.stdout or "").strip().splitlines()
            print(f"  round {n}: {'solved' if ok else 'FAILED'} in {elapsed:.1f} s"
                  f"   {tail[-1][:60] if tail else ''}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    times.sort()
    median = times[len(times) // 2]
    verdict = "PASS" if wins == args.rounds else "FAIL"
    print(f"\n{verdict}: {wins}/{args.rounds} solved, median {median:.1f} s")
    return 0 if wins == args.rounds else 1


# --------------------------------------------------------------------------- main

def main() -> int:
    p = argparse.ArgumentParser(prog="bench.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("plan", help="what a million tokens costs")
    pl.add_argument("--today", type=date.fromisoformat,
                   help="a date (YYYY-MM-DD), for the promos of that day")
    pl.add_argument("--board", help="which board to score against (default terminal-bench)")
    pl.add_argument("--model", help="one model; without it, everything the board ranks")
    pl.add_argument("--why", action="store_true",
                    help="print each row's arithmetic: list rate, ceiling, fee, blended")
    pl.set_defaults(fn=cmd_plan)

    v = sub.add_parser("verify", help="the usage records against the plan's prices")
    v.set_defaults(fn=cmd_verify)

    au = sub.add_parser("audit", help="the blocks against the plans' own published feeds")
    au.add_argument("--provider", help="one plan; without it, every plan this knows how to read")
    au.add_argument("--today", type=date.fromisoformat,
                    help="a date (YYYY-MM-DD), for the promos of that day")
    au.set_defaults(fn=cmd_audit)

    ch = sub.add_parser("chart", help="the Pareto picture: price against the board")
    ch.add_argument("--board", default="terminal-bench",
                    help="which board the png scores against; --html carries them all")
    ch.add_argument("--out", default="frontier.png", help="where to write the png")
    ch.add_argument("--html", help="write an interactive page instead of the png")
    ch.add_argument("--mix", help="fresh,cache,out - price a turn of that shape")
    ch.add_argument("--today", type=date.fromisoformat,
                    help="a date (YYYY-MM-DD), for the promos of that day")
    ch.set_defaults(fn=cmd_chart)

    m = sub.add_parser("measure", help="the stored table against the gates, or one route")
    m.add_argument("--model", help="one route to measure live; without it, the stored table "
                                   "is checked against the gates")
    m.add_argument("--tbench", type=float, help="that model's board score, for the floor")
    m.add_argument("--provider", default="opendesign", choices=sorted(GATEWAYS),
                   help="which plan serves it")
    m.add_argument("--api", default="completions", choices=("completions", "responses"),
                   help="the OpenAI shape the route speaks; open-design serves responses")
    m.set_defaults(fn=cmd_measure)

    a = sub.add_parser("agentic", help="a real task, judged by pytest")
    a.add_argument("--provider", required=True, help="which plan serves the model")
    a.add_argument("--model", required=True, help="the id to run the task through")
    a.add_argument("--rounds", type=int, default=3,
                   help="fresh workspace every round; all of them must pass")
    a.set_defaults(fn=cmd_agentic)

    se = sub.add_parser("session", help="time an agentic loop, tail and all")
    se.add_argument("--provider", default="opendesign", choices=sorted(GATEWAYS),
                    help="which plan serves it")
    se.add_argument("--model", default="deepseek-v4.1-flash", help="the id to loop through")
    se.add_argument("--steps", type=int, default=SESSION_STEPS,
                    help="how many steps; the transcript grows on every one")
    se.add_argument("--context-k", type=int, default=6,
                    help="thousands of tokens the transcript starts with")
    se.add_argument("--max-tokens", type=int, default=4096,
                    help="room for the answer; too small and a route cannot show its verbosity")
    se.add_argument("--hard", action="store_true",
                    help="steps that demand reasoning, so the answer volume is measured too")
    se.add_argument("--api", default="completions", choices=("completions", "responses"),
                    help="the OpenAI shape the route speaks; open-design serves responses")
    se.set_defaults(fn=cmd_session)

    args = p.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
