"""AI 서버가 넘칠 때(초당 13건, 이용률 1.04) 작은 질의 + 엣지만 쓰는 대응 다시 보기 (지연 모델)

5.3절의 ns-3 실행(행사 혼잡, 10KB, 시드 3개)은 신뢰구간이 넓다. 이 스크립트는 apply_small_query.py 와 같은
지연 모델(ns-3 업로드 시간을 지연으로만 넣음)로 시드 100개를 돌려 방식 사이 차이를 다시 본다.
  - 업로드는 ns-3 크기 실험의 조건·크기별 분포에서 뽑는다 (줄 없음)
  - 기지국은 제어하지 않는다: 업로드 줄 순서·전송 허가 없음
  - 엣지가 볼 수 있는 것만 쓴다 (deadline_sim.run 의 edge_only=True)
기존 결과 파일은 바꾸지 않는다.

결과: results/overload_small_query.csv

실행
  python overload_small_query.py
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "deadline"))
import deadline_sim as ds  # noqa: E402
import apply_small_query as asq  # noqa: E402

CONDS = ["L50", "L95", "CROWD"]
SIZES = [("30KB", "30KB"), ("10KB", "10KB")]
LAM = 13.0
POLS = [
    ("fifo", "온 순서대로", dict(net="fifo", ai="fifo", admit=False)),
    ("edf_ai", "AI만 마감 순서", dict(net="fifo", ai="edf", admit=False)),
    ("edge_admit", "AI 마감 순서 + 미리 거르기 (엣지만)", dict(net="fifo", ai="edf", admit=True, edge_only=True)),
    ("edge_fallback", "AI 마감 순서 + 단계적 대응 (엣지만)", dict(net="fifo", ai="edf", admit=False, fallback=True, edge_only=True)),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=100)
    a = ap.parse_args()
    sweep = asq.load_sweep()
    p = dict(ds.PARAMS, lam=LAM)
    rows = []
    for cond in CONDS:
        for skey, sname in SIZES:
            r = sweep[(skey, cond)]
            q = float(r["incomplete_pct"]) / 100
            mu, sigma = asq.fit_lognormal(float(r["upload_p50_s"]), float(r["upload_mean_finished_s"]), q)
            dl_s = float(r["dl_p50_ms"]) / 1000
            pp = dict(p, dl=dl_s)
            res = {k: [] for k, _, _ in POLS}
            for seed in range(a.seeds):
                reqs = ds.attach_coarse(ds.make_requests(seed, pp), seed)
                sreqs, idx, failed = asq.shifted(reqs, seed, mu, sigma, q, dl_s)
                for k, _, fl in POLS:
                    done_s = ds.run(sreqs, pp, **fl) if sreqs else []
                    done = [None] * len(reqs)
                    for j, i in enumerate(idx):
                        done[i] = done_s[j]
                    for i in failed:
                        done[i] = (reqs[i]["dl"], True)
                    res[k].append(ds.evaluate(reqs, done, pp))
            print(f"{asq.COND_KO[cond]} · {sname} · 초당 {LAM:.0f}건 · 시드 {a.seeds}개")
            for k, label, _ in POLS:
                on, onci = ds.mean_ci([x["on_time_pct"] for x in res[k]])
                lo, loci = ds.mean_ci([x["lost_s_mean"] for x in res[k]])
                st, _ = ds.mean_ci([x["stopped_pct"] for x in res[k]])
                co, _ = ds.mean_ci([x["coarse_pct"] for x in res[k]])
                rows.append(dict(condition=cond, condition_ko=asq.COND_KO[cond], size=sname, lam=LAM,
                                 ai_util=round(LAM * p["ai_mean"], 2), policy=k, label=label, n_seeds=a.seeds,
                                 on_time_pct=round(on, 2), on_time_ci95=round(onci, 2),
                                 lost_s_mean=round(lo, 3), lost_s_ci95=round(loci, 3),
                                 stopped_pct=round(st, 2), coarse_pct=round(co, 2)))
                print(f"  {label:<28} 마감 내 {on:6.2f}% ± {onci:.2f}  손실 {lo:.3f} ± {loci:.3f}초  완전 정지 {st:5.2f}%  축약 {co:4.1f}%")
    with open(HERE / "results" / "overload_small_query.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    main()
