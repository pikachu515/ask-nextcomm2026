"""ns-3 값을 deadline 모의실험에 넣어 보기

sim/deadline/deadline_sim.py 를 import 해서, PARAMS 사본의 ul_mbps·air·dl 만
results/ns3_fitted_params.json 값으로 바꿔 돌린다. 원본 파일과 결과는 건드리지 않는다.
시드 수는 기존 결과와 같은 100개다.

결과: results/deadline_with_ns3.csv
  조건마다 정책별 마감 내 응답 비율 등을 기존 가정값 결과와 나란히 적는다.

실행
  python apply_to_deadline.py
  python apply_to_deadline.py --seeds 20   # 빠른 확인
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "deadline"))
import deadline_sim as ds  # noqa: E402

CONDS = ["L0", "L95", "CROWD", "CROWD+QoS"]  # L0 은 참고용 (지시서 조건은 L95, CROWD, CROWD+QoS)
METRICS = ["on_time_pct", "slowed_pct", "stopped_pct", "lost_s_mean", "coarse_pct", "creep_pct",
           "resp_p50", "resp_p99"]


def summarize(res):
    out = {}
    for k, label, _ in ds.POLICIES:
        out[k] = {"label": label}
        for m in METRICS:
            out[k][m] = ds.mean_ci([r[m] for r in res[k]])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=100)
    a = ap.parse_args()
    fitted = json.loads((HERE / "results" / "ns3_fitted_params.json").read_text(encoding="utf-8"))
    seeds = range(a.seeds)

    base = summarize(ds.run_all(seeds))
    print(f"기존 가정값: ul_mbps={ds.PARAMS['ul_mbps']}, air={ds.PARAMS['air']}, dl={ds.PARAMS['dl']}")
    rows = []
    for cond in CONDS:
        if cond not in fitted["deadline"] or "unusable" in fitted["deadline"][cond]:
            print(f"{cond}: 쓸 수 있는 ns-3 값이 없어 건너뜀")
            continue
        ov = {k: fitted["deadline"][cond][k] for k in ("ul_mbps", "air", "dl")}
        print(f"{cond}: {ov}")
        res = summarize(ds.run_all(seeds, **ov))
        for k, label, _ in ds.POLICIES:
            row = dict(condition=cond, policy=k, label=label, n_seeds=a.seeds,
                       ul_mbps=ov["ul_mbps"], air=ov["air"], dl=ov["dl"])
            for m in METRICS:
                b, bci = base[k][m]
                n, nci = res[k][m]
                row[f"{m}_base"] = round(b, 3)
                row[f"{m}_base_ci95"] = round(bci, 3)
                row[f"{m}_ns3"] = round(n, 3)
                row[f"{m}_ns3_ci95"] = round(nci, 3)
            rows.append(row)
            print(f"  {k:13s} 마감 내 응답 {base[k]['on_time_pct'][0]:6.2f}% → {res[k]['on_time_pct'][0]:6.2f}%"
                  f"  손실 {base[k]['lost_s_mean'][0]:.3f}s → {res[k]['lost_s_mean'][0]:.3f}s")
    with open(HERE / "results" / "deadline_with_ns3.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    main()
