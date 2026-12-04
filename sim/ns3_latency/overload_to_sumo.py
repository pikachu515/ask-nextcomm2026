"""AI 서버가 넘칠 때(초당 13건) 작은 질의 + 엣지만 쓰는 단계적 대응을 SUMO 교차로에 넣기

overload_small_query.py 와 같은 지연 모델로 (마감, 응답 시간, 결과) 표본을 만들어
sumo_crossing/crossing_sumo.py 에 붙인다. 기지국 제어·전송 허가 없음 (edge_only).

결과: results/overload_sumo.csv

실행
  python overload_to_sumo.py            # 시드 10개
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "deadline"))
sys.path.insert(0, str(HERE.parent / "sumo_crossing"))
import deadline_sim as dl  # noqa: E402
import crossing_sumo as cs  # noqa: E402
import apply_small_query as asq  # noqa: E402
from overload_small_query import POLS, LAM  # noqa: E402

CASES = [("L95", "10KB"), ("CROWD", "10KB")]
USE = ["fifo", "edge_fallback"]


def pool(mu, sigma, q, dl_s, n_seeds):
    p = dict(dl.PARAMS, lam=LAM, dl=dl_s)
    flags = {k: fl for k, _, fl in POLS}
    pools = {k: [] for k in USE}
    for s in range(n_seeds):
        seed = 10_000 + s
        reqs = dl.attach_coarse(dl.make_requests(seed, p), seed)
        sreqs, idx, failed = asq.shifted(reqs, seed, mu, sigma, q, dl_s)
        for k in USE:
            done_s = dl.run(sreqs, p, **flags[k]) if sreqs else []
            for j, i in enumerate(idx):
                r = reqs[i]
                if r["D"] > 0.1:
                    t_ans, ref = done_s[j]
                    pools[k].append((r["D"], t_ans - r["t"], 2.0 if ref == "coarse" else float(ref)))
            for i in failed:
                r = reqs[i]
                if r["D"] > 0.1:
                    pools[k].append((r["D"], r["D"], 1.0))
    return {k: (lambda a: a[np.argsort(a[:, 0])])(np.array(v, float)) for k, v in pools.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    a = ap.parse_args()
    sweep = asq.load_sweep()
    p = cs.PARAMS
    cs.build_net()
    label = {k: lb for k, lb, _ in POLS}
    rows = []
    for cond, size in CASES:
        r = sweep[(size, cond)]
        q = float(r["incomplete_pct"]) / 100
        mu, sigma = asq.fit_lognormal(float(r["upload_p50_s"]), float(r["upload_mean_finished_s"]), q)
        pl = pool(mu, sigma, q, float(r["dl_p50_ms"]) / 1000, p["pool_seeds"])
        res = {k: [cs.run(s, k, pl, p) for s in range(a.seeds)] for k in ["ideal"] + USE}
        base = np.array([x["total_loss_veh_min"] for x in res["ideal"]])
        print(f"{asq.COND_KO[cond]} · {size} · 초당 {LAM:.0f}건 · 시드 {a.seeds}개", flush=True)
        for k in USE:
            extra = np.array([x["total_loss_veh_min"] for x in res[k]]) - base
            half = 1.984 * extra.std(ddof=1) / math.sqrt(len(extra)) if len(extra) > 1 else 0.0
            rows.append(dict(condition=cond, condition_ko=asq.COND_KO[cond], size=size, lam=LAM, policy=k,
                             label=label[k], n_seeds=a.seeds, extra_loss_veh_min=round(float(extra.mean()), 2),
                             extra_loss_ci95=round(half, 2), braked=round(np.mean([x["n_stop"] for x in res[k]]), 1)))
            print(f"  {label[k]:<28} 추가 손실 {extra.mean():6.2f} ± {half:.2f} 차량·분", flush=True)
    with open(HERE / "results" / "overload_sumo.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    main()
