"""질의 크기별 ns-3 업로드 시간을 deadline 모의실험에 넣어 보기 (지연 모델)

apply_to_deadline.py 는 ns-3 의 실효 업링크 속도를 deadline 의 업링크 줄(서버 하나)에 넣었다.
그런데 ns-3 업로드 시간에는 이미 여러 차가 셀을 나눠 쓰며 기다린 시간이 들어 있으므로,
줄에서 기다리는 시간이 두 번 들어가 비관적이었다 (README 6장).

이 스크립트는 업링크를 줄로 두지 않고 ns-3 에서 잰 업로드 시간을 "지연"으로만 넣는다.
  1. size_sweep_summary.csv 의 조건·크기별 값(중앙값, 0.5초 안 완료 비율, 미완료 비율)으로
     끝난 업로드의 시간을 로그정규분포로 맞춘다.
  2. 요청마다 업로드 시간을 뽑아 AI 줄 도착 시각을 늦춘다. 미완료로 뽑힌 요청은 답을 받지 못하고
     정지선에서 서서 스스로 확인한다 ("확인 불가"와 같게 처리).
  3. 업링크 줄이 없으므로 "통신만 마감 순서"는 의미가 없다. ASK 는 기지국 스케줄러를 제어하지 않으므로
     마감 순서는 AI 줄에만 적용된다 (edf_ai = edf_both).
  4. 답 다운링크 시간은 ns-3 답 지연 중앙값을 쓴다.

deadline_sim.py 와 기존 결과는 바꾸지 않는다. 시드 100개.

결과: results/deadline_small_query.csv, results/fig4_small_query.png

실행
  python apply_small_query.py
  python apply_small_query.py --seeds 20   # 빠른 확인
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

import numpy as np
from scipy.stats import norm

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "deadline"))
import deadline_sim as ds  # noqa: E402

CONDS = ["L0", "L50", "L95", "CROWD"]
SIZES = [("기본 (100~300KB)", "200KB"), ("30KB", "30KB"), ("10KB", "10KB")]
POLS = ["fifo", "edf_both", "edf_admit", "edf_fallback"]
COND_KO = {"L0": "빈 셀", "L50": "평소 도심", "L95": "행사 혼잡", "CROWD": "인파 밀집"}


def load_sweep():
    rows = {}
    with open(HERE / "results" / "size_sweep_summary.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows[(r["size"], r["condition"])] = r
    return rows


def fit_lognormal(p50_all, mean_fin, q):
    """미완료 비율 q 를 뺀 '끝난 업로드'의 로그정규 (mu, sigma).
    전체 중앙값(p50_all)을 끝난 업로드 기준 분위 a 로 바꾸고, 끝난 업로드의 평균(mean_fin)과 함께 맞춘다.
      ln m = mu + sigma*z,  ln mean = mu + sigma^2/2  →  sigma^2/2 - z*sigma + ln(m/mean) = 0
    0.5초 안 완료 비율은 맞추는 데 쓰지 않고 검증에 쓴다."""
    a = min(max(0.5 / (1.0 - q), 1e-3), 1 - 1e-3)
    z = norm.ppf(a)
    disc = z * z - 2 * math.log(p50_all / mean_fin)
    if disc < 0:                       # 맞는 해가 없으면 중앙값만 맞추고 sigma=1
        sigma = 1.0
    else:
        roots = [z - math.sqrt(disc), z + math.sqrt(disc)]
        pos = [s for s in roots if s > 0.05]
        sigma = min(pos) if pos else 1.0
    mu = math.log(p50_all) - sigma * z
    return mu, sigma


def check_within(mu, sigma, q, t=0.5):
    """맞춘 분포에서 전체 중 t초 안에 끝나는 비율 (ns-3 값과 비교용)"""
    return (1 - q) * norm.cdf((math.log(t) - mu) / sigma)


def shifted(reqs, seed, mu, sigma, q, dl_s):
    """업로드 시간을 더한 사본. 미완료 요청의 번호 집합도 돌려준다."""
    rng = np.random.default_rng([seed, 4242])
    up = rng.lognormal(mu, sigma, size=len(reqs))
    lost = rng.uniform(size=len(reqs)) < q
    out, idx, failed = [], [], set()
    for i, r in enumerate(reqs):
        if lost[i]:
            failed.add(i)
            continue
        t2 = r["t"] + float(up[i])
        out.append(dict(r, t=t2, D=r["dl"] - t2, s_ul=1e-6))
        idx.append(i)
    return out, idx, failed


def run_cond(seeds, mu, sigma, q, dl_s):
    p = dict(ds.PARAMS, dl=dl_s)
    res = {k: [] for k in POLS}
    for seed in seeds:
        reqs = ds.attach_coarse(ds.make_requests(seed, p), seed)
        sreqs, idx, failed = shifted(reqs, seed, mu, sigma, q, dl_s)
        for k in POLS:
            fl = dict(next(f for kk, _, f in ds.POLICIES if kk == k))
            done_s = ds.run(sreqs, p, **fl) if sreqs else []
            done = [None] * len(reqs)
            for j, i in enumerate(idx):
                done[i] = done_s[j]
            for i in failed:
                done[i] = (reqs[i]["dl"], True)       # 답 없음 → 정지선에서 서서 스스로 확인
            res[k].append(ds.evaluate(reqs, done, p))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=100)
    a = ap.parse_args()
    sweep = load_sweep()
    seeds = range(a.seeds)
    label = {k: lab for k, lab, _ in ds.POLICIES}
    rows = []
    for cond in CONDS:
        for skey, sname in SIZES:
            r = sweep[(skey, cond)]
            q = float(r["incomplete_pct"]) / 100
            mu, sigma = fit_lognormal(float(r["upload_p50_s"]), float(r["upload_mean_finished_s"]), q)
            w_fit, w_ns3 = 100 * check_within(mu, sigma, q), float(r["within_0_5s_pct"])
            dl_s = float(r["dl_p50_ms"]) / 1000
            fit_mean = math.exp(mu + sigma * sigma / 2)
            res = run_cond(seeds, mu, sigma, q, dl_s)
            print(f"{COND_KO[cond]:6s} {sname:6s} 미완료 {q*100:4.1f}%  맞춘 평균 {fit_mean:.3f}s"
                  f" (ns-3 {float(r['upload_mean_finished_s']):.3f}s)  0.5초 안: 맞춘 값 {w_fit:.1f}% / ns-3 {w_ns3:.1f}%"
                  f"  ns-3 직접 마감 안 완료 {float(r['on_time_pct']):.1f}%")
            for k in POLS:
                on, onci = ds.mean_ci([x["on_time_pct"] for x in res[k]])
                lo, loci = ds.mean_ci([x["lost_s_mean"] for x in res[k]])
                st, stci = ds.mean_ci([x["stopped_pct"] for x in res[k]])
                co, _ = ds.mean_ci([x["coarse_pct"] for x in res[k]])
                cr, _ = ds.mean_ci([x["creep_pct"] for x in res[k]])
                rows.append(dict(condition=cond, condition_ko=COND_KO[cond], size=sname, policy=k,
                                 label=label[k], n_seeds=a.seeds, incomplete_pct=round(q * 100, 2),
                                 fit_mu=round(mu, 4), fit_sigma=round(sigma, 4), fit_mean_s=round(fit_mean, 4),
                                 ns3_mean_finished_s=float(r["upload_mean_finished_s"]), within05_fit_pct=round(w_fit, 2),
                                 within05_ns3_pct=w_ns3, ns3_direct_on_time_pct=float(r["on_time_pct"]), dl_s=dl_s,
                                 on_time_pct=round(on, 2), on_time_ci95=round(onci, 2),
                                 lost_s_mean=round(lo, 3), lost_s_ci95=round(loci, 3),
                                 stopped_pct=round(st, 2), stopped_ci95=round(stci, 2),
                                 coarse_pct=round(co, 2), creep_pct=round(cr, 2)))
                print(f"    {k:13s} 마감 내 {on:6.2f}%  손실 {lo:6.3f}s  완전 정지 {st:5.2f}%  축약 {co:5.1f}%")
    with open(HERE / "results" / "deadline_small_query.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    plot(rows, a.seeds)


def plot(rows, n):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    for fam in ("Malgun Gothic", "Noto Sans CJK KR", "NanumGothic", "AppleGothic"):
        if any(fam in f.name for f in matplotlib.font_manager.fontManager.ttflist):
            plt.rcParams["font.family"] = fam
            break
    plt.rcParams["axes.unicode_minus"] = False
    fig, axes = plt.subplots(1, 2, figsize=(12.5, 4.4))
    cols = {"200KB": "#d6127e", "30KB": "#a8551b", "10KB": "#1f7a52"}
    x = np.arange(len(CONDS))
    w = 0.26
    for ax, pol, title in ((axes[0], "edf_both", "AI 줄 마감 순서: 마감 안에 답을 받은 비율 [%]"),
                           (axes[1], "edf_fallback", "차량당 잃은 시간 [초] (마감 순서 + 단계적 대응)")):
        key = "on_time_pct" if pol == "edf_both" else "lost_s_mean"
        for j, (_, sname) in enumerate(SIZES):
            ys = [next(r[key] for r in rows if r["condition"] == c and r["size"] == sname and r["policy"] == pol)
                  for c in CONDS]
            b = ax.bar(x + (j - 1) * w, ys, w, color=cols[sname], label=sname)
            for rect, y in zip(b, ys):
                ax.text(rect.get_x() + rect.get_width() / 2, y, f"{y:.1f}" if key == "on_time_pct" else f"{y:.2f}",
                        ha="center", va="bottom", fontsize=8.5)
        ax.set_xticks(x, [COND_KO[c] for c in CONDS])
        ax.set_title(title, fontsize=10.5)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].set_ylim(0, 105)
    axes[1].legend(frameon=False, fontsize=9, title="질의 크기", title_fontsize=9, loc="upper left")
    fig.suptitle(f"질의를 작게 하면 혼잡해도 마감을 지킵니다 (ns-3 업로드 시간 + deadline 모의실험, 시드 {n}개, 시뮬레이션 값 기준)",
                 fontsize=11)
    fig.tight_layout()
    fig.savefig(HERE / "results" / "fig4_small_query.png", dpi=150)


if __name__ == "__main__":
    main()
