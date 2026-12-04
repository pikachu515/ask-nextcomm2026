"""질의 크기별 ns-3 업로드 시간을 SUMO 교차로 모의실험에 넣어 보기

sim/sumo_crossing/crossing_sumo.py 는 deadline 모의실험이 만든 (마감, 응답 시간, 결과) 표본을
SUMO 차량에 붙인다. 이 스크립트는 표본을 만드는 부분만 apply_small_query.py 의 지연 모델로 바꾼다.
  - 업링크는 ns-3 업로드 시간을 지연으로만 넣는다 (줄 없음).
  - 업로드가 끝나지 않은 질의는 마감까지 답이 없고, 차는 정지선에 서서 스스로 확인한다 (결과 코드 1).
  - 요청 도착률은 ns-3 실험과 같은 초당 11건이다 (AI 서버 이용률 약 0.88).
crossing_sumo.py 와 기존 결과는 바꾸지 않는다.

결과: results/sumo_small_query.csv

실행
  python apply_to_sumo.py            # 시드 10개
  python apply_to_sumo.py --seeds 3  # 빠른 확인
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

CASES = [("L50", "기본 (100~300KB)", "200KB"), ("L50", "10KB", "10KB"),
         ("CROWD", "기본 (100~300KB)", "200KB"), ("CROWD", "10KB", "10KB")]
POLS = ["ideal", "fifo", "edf_both", "edf_fallback"]
LAM = 11.0


def pool_ns3(mu, sigma, q, dl_s, n_seeds):
    p = dict(dl.PARAMS, lam=LAM, dl=dl_s)
    pools = {k: [] for k, _, _ in dl.POLICIES}
    for s in range(n_seeds):
        seed = 10_000 + s
        reqs = dl.attach_coarse(dl.make_requests(seed, p), seed)
        sreqs, idx, failed = asq.shifted(reqs, seed, mu, sigma, q, dl_s)
        for k, _, fl in dl.POLICIES:
            done_s = dl.run(sreqs, p, **fl) if sreqs else []
            for j, i in enumerate(idx):
                r = reqs[i]
                if r["D"] > 0.1:
                    t_ans, ref = done_s[j]
                    code = 2.0 if ref == "coarse" else float(ref)
                    pools[k].append((r["D"], t_ans - r["t"], code))
            for i in failed:
                r = reqs[i]
                if r["D"] > 0.1:
                    pools[k].append((r["D"], r["D"], 1.0))     # 답 없음 → 마감에 서서 스스로 확인
    out = {}
    for k, rows in pools.items():
        a = np.array(rows, float)
        out[k] = a[np.argsort(a[:, 0])]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    a = ap.parse_args()
    sweep = asq.load_sweep()
    p = cs.PARAMS
    cs.build_net()
    label = dict(cs.POLICIES)
    rows = []
    for cond, skey, sname in CASES:
        r = sweep[(skey, cond)]
        q = float(r["incomplete_pct"]) / 100
        mu, sigma = asq.fit_lognormal(float(r["upload_p50_s"]), float(r["upload_mean_finished_s"]), q)
        pool = pool_ns3(mu, sigma, q, float(r["dl_p50_ms"]) / 1000, p["pool_seeds"])
        res = {k: [cs.run(s, k, pool, p) for s in range(a.seeds)] for k in POLS}
        base = np.array([x["total_loss_veh_min"] for x in res["ideal"]])
        print(f"{asq.COND_KO[cond]} · 질의 {sname} · 시드 {a.seeds}개")
        for k in POLS:
            extra = np.array([x["total_loss_veh_min"] for x in res[k]]) - base
            half = 1.984 * extra.std(ddof=1) / math.sqrt(len(extra)) if len(extra) > 1 else 0.0
            row = dict(condition=cond, condition_ko=asq.COND_KO[cond], size=sname, policy=k, label=label[k],
                       n_seeds=a.seeds, asked=round(np.mean([x["n_ask"] for x in res[k]]), 1),
                       braked=round(np.mean([x["n_stop"] for x in res[k]]), 1),
                       coarse=round(np.mean([x["n_coarse"] for x in res[k]]), 1),
                       creep=round(np.mean([x["n_creep"] for x in res[k]]), 1),
                       time_loss_mean_s=round(np.mean([x["time_loss"] for x in res[k]]), 2),
                       time_loss_not_asked_s=round(np.mean([x["time_loss_others"] for x in res[k]]), 2),
                       extra_loss_veh_min=round(float(extra.mean()), 2), extra_loss_ci95=round(half, 2),
                       max_halting=round(np.mean([x["max_queue"] for x in res[k]]), 1))
            rows.append(row)
            print(f"  {label[k]:<16} 감속 {row['braked']:6.1f}대  추가 손실 {row['extra_loss_veh_min']:7.2f} ± {half:.2f} 차량·분"
                  f"  안 물은 차 손실 {row['time_loss_not_asked_s']:.2f}s")
    with open(HERE / "results" / "sumo_small_query.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    main()
