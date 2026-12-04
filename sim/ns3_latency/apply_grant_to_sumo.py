"""엣지 전송 허가 ns-3 결과를 SUMO 교차로 모의실험에 넣어 보기

apply_to_sumo.py 처럼 (마감, 응답 시간, 결과 코드) 표본을 만들어 sumo_crossing/crossing_sumo.py 에 붙인다.
표본은 analyze_grant.py 와 같은 방법으로 만든다 (같은 집계 대상, 같은 done[i]).
  결과 코드: 0 답, 1 답 없음(업로드·답 미완료 → 마감에 서서 스스로 확인), 2 축약 응답
조건: 행사 혼잡(L95)과 인파 밀집(CROWD), 질의 10KB, 초당 13건 (AI 서버 이용률 1.04). 표본은 ns-3 시드 전부를 모은다.
crossing_sumo.py 와 기존 결과는 바꾸지 않는다.

결과: results/sumo_grant.csv

실행
  python apply_grant_to_sumo.py            # SUMO 시드 10개
  python apply_grant_to_sumo.py --seeds 3  # 빠른 확인
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "sumo_crossing"))
import analyze_grant as ag  # noqa: E402
import crossing_sumo as cs  # noqa: E402
import run_grant as rg  # noqa: E402

CASES = [("L95", 10, 13), ("CROWD", 10, 13)]


def pool_ns3(cond, size, lam):
    pools, n_seeds = {}, 0
    for k, _, mode in ag.POLICIES:
        rows = []
        for seed in range(1, 11):
            if not (rg.RUNS / f"{rg.tag_of(cond, size, lam, mode, seed)}_grant.csv").exists():
                continue
            _, reqs, _, done, sel = ag.eval_run(cond, size, lam, seed, k, mode)
            n_seeds = max(n_seeds, seed)
            for i in sel:
                r = reqs[i]
                if r["D"] > 0.1:
                    t_ans, ref = done[i]
                    code = 2.0 if ref == "coarse" else float(bool(ref))
                    rows.append((r["D"], t_ans - r["t"], code))
        a = np.array(rows, float)
        pools[k] = a[np.argsort(a[:, 0])]
    return pools


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    a = ap.parse_args()
    p = cs.PARAMS
    cs.build_net()
    label = {k: lb for k, lb, _ in ag.POLICIES}
    label["ideal"] = "기다림 없음 (기준)"
    pols = ["ideal"] + [k for k, _, _ in ag.POLICIES]
    rows = []
    for cond, size, lam in CASES:
        pool = pool_ns3(cond, size, lam)
        res = {k: [cs.run(s, k, pool, p) for s in range(a.seeds)] for k in pols}
        base = np.array([x["total_loss_veh_min"] for x in res["ideal"]])
        print(f"{ag.COND_KO[cond]} · 질의 {size}KB · 초당 {lam}건 · SUMO 시드 {a.seeds}개")
        for k in pols:
            extra = np.array([x["total_loss_veh_min"] for x in res[k]]) - base
            half = 1.984 * extra.std(ddof=1) / math.sqrt(len(extra)) if len(extra) > 1 else 0.0
            row = dict(condition=cond, condition_ko=ag.COND_KO[cond], size_kb=size, lam=lam, policy=k, label=label[k],
                       n_seeds=a.seeds, pool_n=len(pool.get(k, [])),
                       asked=round(np.mean([x["n_ask"] for x in res[k]]), 1),
                       braked=round(np.mean([x["n_stop"] for x in res[k]]), 1),
                       coarse=round(np.mean([x["n_coarse"] for x in res[k]]), 1),
                       creep=round(np.mean([x["n_creep"] for x in res[k]]), 1),
                       time_loss_mean_s=round(np.mean([x["time_loss"] for x in res[k]]), 2),
                       time_loss_not_asked_s=round(np.mean([x["time_loss_others"] for x in res[k]]), 2),
                       extra_loss_veh_min=round(float(extra.mean()), 2), extra_loss_ci95=round(half, 2),
                       max_halting=round(np.mean([x["max_queue"] for x in res[k]]), 1))
            rows.append(row)
            print(f"  {label[k]:<36} 감속 {row['braked']:6.1f}대  추가 손실 {row['extra_loss_veh_min']:7.2f} ± {half:.2f} 차량·분")
    with open(HERE / "results" / "sumo_grant.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    main()
