"""사진 크기를 줄였을 때의 효과 분석

같은 셀·같은 부하에서 질의마다 올리는 사진 크기만 바꾼 실행을 비교한다.
  기본   100·200·300KB 균등 (평균 200KB)  runs/<조건>_s*
  S30    30KB                             runs/S30_<조건>_s*
  S10    10KB                             runs/S10_<조건>_s*

결과 (results/)
  size_sweep_summary.csv  크기·조건별 업로드 완료 시간, 미완료 비율, 마감 안 완료 비율 (시드 평균 ± 95% CI)
  fig3_size_sweep.png     크기·조건별 마감 안 완료 비율과 업로드 중앙값

'마감 안 완료 비율'
  deadline 모의실험과 같은 방법으로 차마다 통신 가용 시간 D를 만든다 (속도 30~60km/h, 정지선 40~140m).
  질의 하나가 '업로드 + AI 처리(평균 80ms, 기다림 없음) + 답'을 D 안에 끝낼 확률을
  ns-3 업로드 시간 표본과 답 지연 표본으로 계산한다. 미완료 업로드는 마감을 넘긴 것으로 센다.
  AI 서버의 대기는 넣지 않았으므로 낙관적인 값이다. 처음부터 D가 0.1초 이하인 차는 deadline 과 같이 뺀다.
"""
from __future__ import annotations

import csv
import math
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
OUT = HERE / "results"
sys.path.insert(0, str(HERE.parent / "deadline"))
import deadline_sim as ds  # noqa: E402
from analyze import mean_ci, q, set_font  # noqa: E402

CONDS = ["L0", "L50", "L95", "CROWD"]
QOS_CONDS = ["CROWD+QoSsched", "CROWD+QoS"]  # 기본 크기에서만 돌림. 같은 지표로 망 우선순위 효과를 본다
SIZES = [("기본 (100~300KB)", ""), ("30KB", "S30_"), ("10KB", "S10_")]


def deadlines(n=200000, seed=2026):
    """deadline_sim.make_requests 와 같은 식으로 통신 가용 시간 D [s] 표본을 만든다."""
    p = ds.PARAMS
    rng = np.random.default_rng(seed)
    v = rng.uniform(*p["v_kmh"], n) / 3.6
    L = rng.uniform(*p["L"], n)
    d_stop = v * p["tau"] + v * v / (2 * p["a"]) + p["margin"]
    D = np.maximum(0.0, (L - d_stop) / v - p["t_verify"])
    return D[D > 0.1]


def read(p):
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def one(pre, cond, seed, D):
    c = cond.replace("+", "_")
    upl = read(RUNS / f"{pre}{c}_s{seed}_upl.csv")
    dl = read(RUNS / f"{pre}{c}_s{seed}_dl.csv")
    probe = read(RUNS / f"{pre}{c}_s{seed}_probe.csv")
    t = np.array([float(r["t_end"]) - float(r["t_start"]) if float(r["t_end"]) >= 0 else np.inf for r in upl])
    d = np.array([float(r["t_rx"]) - float(r["t_tx"]) for r in dl if float(r["t_rx"]) >= 0])
    pr = np.array([float(r["t_rx"]) - float(r["t_tx"]) for r in probe if float(r["t_rx"]) >= 0])
    ai = ds.PARAMS["ai_mean"]
    # 질의 하나의 총 시간 = 업로드 + AI + 답. 답 지연은 표본에서 무작위로 짝지음
    rng = np.random.default_rng(seed)
    total = t + ai + rng.choice(d, size=t.size) if d.size else t + np.inf
    Ds = np.sort(D)
    # P(total <= D): 질의마다 D가 total 이상일 확률의 평균
    on_time = np.mean([1 - np.searchsorted(Ds, x, side="left") / Ds.size if np.isfinite(x) else 0.0 for x in total])
    fin = t[np.isfinite(t)]
    return dict(n_upload=t.size, upload_p50_s=q(t, 50),
                upload_mean_finished_s=float(fin.mean()) if fin.size else math.nan,
                incomplete_pct=100 * float(np.mean(~np.isfinite(t))),
                within_0_5s_pct=100 * float(np.mean(t <= 0.5)),
                on_time_pct=100 * float(on_time),
                probe_p50_ms=1e3 * float(np.median(pr)) if pr.size else math.nan,
                dl_p50_ms=1e3 * float(np.median(d)) if d.size else math.nan)


def main():
    set_font()
    D = deadlines()
    print(f"통신 가용 시간 D: 중앙값 {np.median(D):.2f}s, 10% {np.quantile(D, 0.1):.2f}s")
    rows, table = [], {}
    for label, pre in SIZES:
        for c in CONDS + (QOS_CONDS if pre == "" else []):
            fc = c.replace("+", "_")
            seeds = sorted(int(p.name[len(pre) + len(fc) + 2:].split("_")[0])
                           for p in RUNS.glob(f"{pre}{fc}_s*_meta.csv"))
            if not seeds:
                continue
            rs = [one(pre, c, s, D) for s in seeds]
            row = {"size": label, "condition": c, "n_seeds": len(seeds)}
            for k in rs[0]:
                m, h = mean_ci([r[k] for r in rs])
                row[k], row[k + "_ci95"] = m, h
            rows.append(row)
            table[(label, c)] = row
            print(f"{label:16s} {c:6s} p50 {row['upload_p50_s']:.3f}s  미완료 {row['incomplete_pct']:.1f}%  "
                  f"0.5초 안 {row['within_0_5s_pct']:.1f}%  마감 안 {row['on_time_pct']:.1f}%")

    def fmt(v):
        if isinstance(v, float):
            return "inf" if math.isinf(v) else ("" if math.isnan(v) else round(v, 4))
        return v

    with open(OUT / "size_sweep_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        for r in rows:
            w.writerow({k: fmt(v) for k, v in r.items()})

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.3))
    x = np.arange(len(CONDS))
    wdt = 0.26
    for i, (label, _) in enumerate(SIZES):
        on = [table.get((label, c), {}).get("on_time_pct", np.nan) for c in CONDS]
        ci = [table.get((label, c), {}).get("on_time_pct_ci95", 0) for c in CONDS]
        axes[0].bar(x + (i - 1) * wdt, on, wdt, yerr=ci, capsize=2, label=label)
        p50 = [table.get((label, c), {}).get("upload_p50_s", np.nan) for c in CONDS]
        p50 = [v * 1e3 if np.isfinite(v) else np.nan for v in p50]
        axes[1].bar(x + (i - 1) * wdt, p50, wdt, label=label)
    for ax in axes:
        ax.set_xticks(x, CONDS)
        ax.grid(axis="y", alpha=0.3)
    axes[0].set_ylabel("마감 안에 답까지 받은 질의 [%]")
    axes[0].set_ylim(0, 100)
    axes[0].set_title("사진 크기별 마감 안 완료 비율")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="lower center", ncol=3, fontsize=9)
    axes[1].set_yscale("log")
    axes[1].set_ylabel("업로드 완료 시간 중앙값 [ms] (로그 축)")
    axes[1].set_title("사진 크기별 업로드 시간")
    fig.suptitle("ns-3 5G-LENA 시뮬레이션 값 (AI 대기 미포함, 낙관적)", fontsize=9)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    fig.savefig(OUT / "fig3_size_sweep.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    main()
