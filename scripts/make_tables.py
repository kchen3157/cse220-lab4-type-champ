#!/usr/bin/env python3
"""Build the report's Table 1 (DCACHE) and Table 2 (MLC) from `sci --visualize` output.

Usage:
  ./sci --visualize lab4_type_champ_repro > visualize.txt          (in scarab-infra)
  python3 scripts/make_tables.py visualize.txt [more.txt ...] [--rename old=new ...] [--csv out.csv]

The visualize output must contain the configurations `baseline` (golden_cove), `partB_best`
(DCACHE TYPE_STREAM + MLC TYPE_GHB) and `final` (DCACHE TYPE_CHAMP + DCACHE TYPE_STREAM) for the
20 SPEC2017 rate_int_v2 workloads, with the counters listed in scarab-infra/lab4_type_champ_repro.json.
--rename maps config names in the input to those three (for results collected under other names).

Definitions (per cache level, counters are SimPoint-weighted by sci):
  speedup     = final IPC / reference IPC - 1        (geomean over workloads)
  MPKI        = demand misses / 10,000               (10M-instruction SimPoints)
  coverage    = prefetch hits / (prefetch hits + demand misses)
  accuracy    = prefetch hits / (prefetch hits + unused prefetches)
  timeliness  = prefetch hits / (prefetch hits + late prefetches)
"""
import argparse
import csv
import math
import re
import sys
from pathlib import Path

WORKLOADS = ["perlbench_r", "perlbench_r_2", "perlbench_r_3", "gcc_r", "gcc_r_2", "gcc_r_3", "gcc_r_4", "gcc_r_5",
             "mcf_r", "omnetpp_r", "xalancbmk_r", "x264_r", "x264_r_2", "x264_r_3", "deepsjeng_r", "leela_r",
             "exchange2_r", "xz_r", "xz_r_2", "xz_r_3"]
LEVELS = {
    "dcache": {"title": "DCACHE (L1)", "miss": ["DCACHE_MISS", "DCACHE_MISS_OFFPATH"],
               "hit": "PREF_DCACHE_TOTAL_USED", "unuseful": "PREF_DCACHE_TOTAL_NOT_USED", "late": "DCACHE_PREF_LATE"},
    "mlc": {"title": "MLC (L2)", "miss": ["MLC_DEMAND_MISS"],
            "hit": "PREF_MLC_TOTAL_USED", "unuseful": "CORE_EVICTED_MLC_PREF_NOT_USED", "late": "MLC_PREF_LATE"},
}
KILO_INSTS = 10_000  # 10M-instruction SimPoints


def parse_visualize(path):
    """-> {stat: {config: {workload: value}}} from the markdown tables `sci --visualize` prints."""
    data, stat, header = {}, None, None
    for line in Path(path).read_text().splitlines():
        m = re.match(r"^Markdown table for (.+):$", line.strip())
        if m:
            stat, header = m.group(1), None
            data.setdefault(stat, {})
            continue
        if stat is None or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if set(cells) <= {"---"} or cells[0] == "Avg":
            continue
        workload = cells[0].split("/")[-1]
        for col, val in zip(header[1:], cells[1:]):
            cm = re.match(r"^(.+) \((.+)\)$", col)
            if not cm or "speedup" in col:
                continue
            try:
                data[stat].setdefault(cm.group(1), {})[workload] = float(val)
            except ValueError:
                pass
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("--rename", action="append", default=[], help="old=new config name")
    ap.add_argument("--csv", help="also write the per-workload numbers to this CSV file")
    args = ap.parse_args()
    rename = dict(r.split("=", 1) for r in args.rename)

    data = {}
    for path in args.inputs:
        for stat, by_cfg in parse_visualize(path).items():
            for cfg, vals in by_cfg.items():
                data.setdefault(stat, {}).setdefault(rename.get(cfg, cfg), {}).update(vals)

    def get(stat, cfg, w):
        v = data.get(stat, {}).get(cfg, {}).get(w)
        if v is None:
            sys.exit(f"missing {stat} for config {cfg}, workload {w}")
        return v

    rows = []
    for w in WORKLOADS:
        r = {"workload": w, "gc_ipc": get("IPC", "baseline", w), "pb_ipc": get("IPC", "partB_best", w),
             "ipc": get("IPC", "final", w)}
        for lv, spec in LEVELS.items():
            miss = sum(get(s, "final", w) for s in spec["miss"])
            ref = sum(get(s, "partB_best", w) for s in spec["miss"])
            hit, unuse, late = (get(spec[k], "final", w) for k in ("hit", "unuseful", "late"))
            r[lv] = {"ref_mpki": ref / KILO_INSTS, "mpki": miss / KILO_INSTS,
                     "miss_change": miss / ref - 1 if ref else None,
                     "coverage": hit / (hit + miss) if (hit + unuse + late) and hit + miss else None,
                     "accuracy": hit / (hit + unuse) if hit + unuse else None,
                     "timeliness": hit / (hit + late) if hit + late else None}
        rows.append(r)

    def gm(key, ref):
        return math.exp(sum(math.log(r[key] / r[ref]) for r in rows) / len(rows)) - 1

    def pct(x, sign=False):
        return "-" if x is None else (f"{100 * x:+.1f} %" if sign else f"{100 * x:.1f} %")

    out = [f"Geomean IPC over {len(rows)} rate_int_v2 workloads:",
           f"  final over Part B best:       {100 * gm('ipc', 'pb_ipc'):+.2f} %",
           f"  final over golden_cove:       {100 * gm('ipc', 'gc_ipc'):+.2f} %",
           f"  Part B best over golden_cove: {100 * gm('pb_ipc', 'gc_ipc'):+.2f} %", ""]
    cols = ["Workload", "Part B best IPC", "Final IPC", "Speedup", "Part B best MPKI", "Final MPKI",
            "Misses vs Part B best", "Coverage", "Accuracy", "Timeliness"]
    for n, (lv, spec) in enumerate(LEVELS.items(), 1):
        out += [f"## Table {n}: {spec['title']}", "", "| " + " | ".join(cols) + " |", "| :---- |" + " ----: |" * (len(cols) - 1)]
        for r in rows:
            m = r[lv]
            out.append(f"| {r['workload']} | {r['pb_ipc']:.3f} | {r['ipc']:.3f} | {pct(r['ipc'] / r['pb_ipc'] - 1, True)} | "
                       f"{m['ref_mpki']:.2f} | {m['mpki']:.2f} | {pct(m['miss_change'], True)} | {pct(m['coverage'])} | "
                       f"{pct(m['accuracy'])} | {pct(m['timeliness'])} |")
        out += [f"| **Geomean** | | | **{100 * gm('ipc', 'pb_ipc'):+.2f} %** |" + " |" * (len(cols) - 4), ""]
    print("\n".join(out))

    if args.csv:
        keys = ["ref_mpki", "mpki", "miss_change", "coverage", "accuracy", "timeliness"]
        with open(args.csv, "w", newline="") as f:
            wr = csv.writer(f)
            wr.writerow(["workload", "golden_cove_ipc", "partB_best_ipc", "final_ipc"] + [f"{lv}_{k}" for lv in LEVELS for k in keys])
            for r in rows:
                wr.writerow([r["workload"], f"{r['gc_ipc']:.4f}", f"{r['pb_ipc']:.4f}", f"{r['ipc']:.4f}"]
                            + ["" if r[lv][k] is None else f"{r[lv][k]:.4f}" for lv in LEVELS for k in keys])


if __name__ == "__main__":
    main()
