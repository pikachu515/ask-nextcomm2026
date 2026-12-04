"""기지국을 제어하지 않을 때(엣지 서버만 쓸 때) 결과 다시 보기

deadline_sim.py 의 "둘 다 마감 순서" 계열은 통신 줄(무선 구간)도 마감 순서로 정할 수 있다고 가정했다.
ASK 는 기지국 스케줄러를 제어하지 않으므로, 통신 줄은 온 순서대로 두고 엣지 서버가 볼 수 있는 것만 쓴다.
  - AI 줄만 마감 순서
  - 미리 거르기·축약 응답 판단은 AI 줄 맨 앞과 도착 시점에서만 한다
  - 도착 시점 예측에서 통신 줄 상태는 모른다 (자기 업로드 시간만 안다)
deadline 모의실험(시드 100개, 과부하는 30개)과 SUMO 교차로(시드 10개)를 같은 조건으로 다시 돌린다.
기존 결과 파일은 바꾸지 않는다.

결과: results/edge_only_deadline.csv, ../sumo_crossing/results/edge_only_sumo.csv

실행
  python edge_only_check.py            # deadline + SUMO (약 10분)
  python edge_only_check.py --no-sumo  # deadline 만
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "sumo_crossing"))
import deadline_sim as dl  # noqa: E402

EDGE_POLICIES = [
    ("fifo", "온 순서대로", dict(net="fifo", ai="fifo", admit=False)),
    ("edf_ai", "AI만 마감 순서", dict(net="fifo", ai="edf", admit=False)),
    ("edge_admit", "AI 마감 순서 + 미리 거르기 (엣지만)", dict(net="fifo", ai="edf", admit=True, edge_only=True)),
    ("edge_fallback", "AI 마감 순서 + 단계적 대응 (엣지만)", dict(net="fifo", ai="edf", admit=False, fallback=True, edge_only=True)),
    ("edf_both", "참고: 둘 다 마감 순서 (엣지 전송 허가 가정)", dict(net="edf", ai="edf", admit=False)),
    ("edf_fallback", "참고: 둘 다 + 단계적 대응 (엣지 전송 허가 가정)", dict(net="edf", ai="edf", admit=False, fallback=True)),
]


def deadline_part(lam, seeds):
    p = {**dl.PARAMS, "lam": lam}
    res = {k: [] for k, _, _ in EDGE_POLICIES}
    for s in seeds:
        reqs = dl.attach_coarse(dl.make_requests(s, p), s)
        for k, _, fl in EDGE_POLICIES:
            res[k].append(dl.evaluate(reqs, dl.run(reqs, p, **fl), p))
    rows = []
    for k, label, _ in EDGE_POLICIES:
        r = res[k]
        on, onci = dl.mean_ci([x["on_time_pct"] for x in r])
        lo, loci = dl.mean_ci([x["lost_s_mean"] for x in r])
        st, _ = dl.mean_ci([x["stopped_pct"] for x in r])
        co, _ = dl.mean_ci([x["coarse_pct"] for x in r])
        rows.append(dict(lam=lam, ai_util=round(lam * p["ai_mean"], 2), policy=k, label=label, n_seeds=len(seeds),
                         on_time_pct=round(on, 2), on_time_ci95=round(onci, 2), lost_s_mean=round(lo, 3),
                         lost_s_ci95=round(loci, 3), stopped_pct=round(st, 2), coarse_pct=round(co, 2)))
    return rows


def sumo_part(n_seeds):
    import crossing_sumo as cs
    p = cs.PARAMS
    cs.build_net()
    rows = []
    for lam in (12.0, 13.0):
        q = {**dl.PARAMS, "lam": lam}
        pools = {k: [] for k, _, _ in EDGE_POLICIES}
        for s in range(p["pool_seeds"]):
            reqs = dl.make_requests(10_000 + s, q)
            for k, _, fl in EDGE_POLICIES:
                done = dl.run(reqs, q, **fl)
                for i, r in enumerate(reqs):
                    if r["D"] > 0.1:
                        t_ans, ref = done[i]
                        code = 2.0 if ref == "coarse" else float(ref)
                        pools[k].append((r["D"], t_ans - r["t"], code))
        pool = {k: (lambda a: a[np.argsort(a[:, 0])])(np.array(v, float)) for k, v in pools.items()}
        pol = ["ideal"] + [k for k, _, _ in EDGE_POLICIES]
        res = {k: [cs.run(s, k, pool, p) for s in range(n_seeds)] for k in pol}
        base = np.array([x["total_loss_veh_min"] for x in res["ideal"]])
        util = round(lam * dl.PARAMS["ai_mean"], 2)
        print(f"SUMO · AI 서버 이용률 {util} · 시드 {n_seeds}개")
        for k, label, _ in EDGE_POLICIES:
            extra = np.array([x["total_loss_veh_min"] for x in res[k]]) - base
            half = 1.984 * extra.std(ddof=1) / math.sqrt(len(extra)) if len(extra) > 1 else 0.0
            rows.append(dict(ai_util=util, policy=k, label=label, n_seeds=n_seeds,
                             extra_loss_veh_min=round(float(extra.mean()), 2), extra_loss_ci95=round(half, 2),
                             braked=round(np.mean([x["n_stop"] for x in res[k]]), 1)))
            print(f"  {label:<34} 추가 손실 {extra.mean():6.2f} ± {half:.2f} 차량·분")
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=100)
    ap.add_argument("--over-seeds", type=int, default=30)
    ap.add_argument("--sumo-seeds", type=int, default=10)
    ap.add_argument("--no-sumo", action="store_true")
    a = ap.parse_args()
    rows = deadline_part(dl.PARAMS["lam"], range(a.seeds)) + deadline_part(13.0, range(a.over_seeds))
    for r in rows:
        print(f"이용률 {r['ai_util']:.2f}  {r['label']:<34} 마감 내 {r['on_time_pct']:6.2f}%  손실 {r['lost_s_mean']:.3f}s"
              f"  완전 정지 {r['stopped_pct']:5.2f}%  축약 {r['coarse_pct']:4.1f}%")
    with open(HERE / "results" / "edge_only_deadline.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    if not a.no_sumo:
        srows = sumo_part(a.sumo_seeds)
        with open(HERE.parent / "sumo_crossing" / "results" / "edge_only_sumo.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(srows[0]))
            w.writeheader()
            w.writerows(srows)


if __name__ == "__main__":
    main()
