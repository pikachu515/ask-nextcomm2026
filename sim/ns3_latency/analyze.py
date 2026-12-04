"""ns-3 실행 결과 분석

runs/ 의 시드별 원자료를 읽어 아래를 만든다 (results/).
  ns3_runs.csv           조건·시드별 통계
  ns3_summary.csv        조건별 평균과 95% 신뢰구간
  ns3_fitted_params.json 기존 가정값을 대체할 값
  fig1_upload_time.png   부하별 업로드 완료 시간 분포 (상자그림)
  fig2_dl_latency.png    부하별 답 지연 CDF

정의
  업로드 완료 시간  질의 발생(애플리케이션이 사진을 쓰기 시작한 시각) → 서버가 마지막 바이트를 받은 시각
                    측정 창(2~32초)에 발생한 질의만 센다. 끝나기 전에 실행이 끝난 질의는 '미완료'로,
                    분위수 계산에서 무한대로 둔다 (그래서 분위수가 inf 일 수 있다).
  실효 업링크 속도  질의마다 크기×8 / (완료 시간 − 같은 시드의 작은 패킷 지연 중앙값)
                    의 중앙값 [Mbit/s]. 미완료 질의는 0 으로 넣는다.
                    deadline 모의실험의 s_ul = air + size/ul_mbps 와 같은 꼴로 맞춘 값이다.
  고정 지연(air)    작은 패킷(40바이트) 업링크 지연의 중앙값. 최솟값도 함께 기록한다.
  답 지연(dl)       300바이트 답의 단방향 지연 중앙값. 실행 종료 때까지 오지 않은 답은 손실로 센다.
  PoC jitter_ms     PoC 는 ±jitter 균등분포를 쓰므로 (p95 − p5)/2 로 근사한다.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
OUT = HERE / "results"
CONDITIONS = ["L0", "L50", "L80", "L95", "CROWD", "CROWD+QoS", "L0+QoSsched", "CROWD+QoSsched"]
# QoS 스케줄러를 쓴 조건은 빈 셀에서도 작은 패킷 대부분이 오지 않아(README "QoS 조건") 대체값으로 쓰지 않는다
UNUSABLE = {c: "5G-LENA TDMA QoS 스케줄러가 빈 셀(L0+QoSsched)에서도 작은 패킷의 약 73%를 전달하지 못해 "
               "우선순위 효과를 판단할 수 없음 (README 참고)" for c in ("CROWD+QoS", "L0+QoSsched", "CROWD+QoSsched")}
SIZES = [100000, 200000, 300000]
T95 = {2: 12.706, 3: 4.303, 4: 3.182, 5: 2.776, 6: 2.571, 7: 2.447, 8: 2.365, 9: 2.306, 10: 2.262}
VERSIONS = {"ns3": "ns-3.49", "nr": "5G-LENA v5.3"}


def tag_of(cond, seed):
    return f"{cond.replace('+', '_')}_s{seed}"


def read_csv(p):
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def q(x, p):
    """무한대(미완료·손실)를 포함한 분위수. 분위수가 무한대에 걸리면 inf."""
    x = np.sort(np.asarray(x, dtype=float))
    if x.size == 0:
        return float("nan")
    k = (x.size - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    if not np.isfinite(x[hi]):
        return float("inf")
    return float(x[lo] + (x[hi] - x[lo]) * (k - lo))


def one_run(tag):
    meta = {r["key"]: r["value"] for r in read_csv(RUNS / f"{tag}_meta.csv")}
    upl = read_csv(RUNS / f"{tag}_upl.csv")
    probe = read_csv(RUNS / f"{tag}_probe.csv")
    dl = read_csv(RUNS / f"{tag}_dl.csv")

    pd_ = np.array([float(r["t_rx"]) - float(r["t_tx"]) if float(r["t_rx"]) >= 0 else np.inf for r in probe])
    air = q(pd_, 50)
    row = dict(n_probe=len(pd_), probe_min_ms=1e3 * float(np.min(pd_)), probe_p50_ms=1e3 * air,
               probe_p95_ms=1e3 * q(pd_, 95), probe_loss=float(np.mean(~np.isfinite(pd_))))

    t_all, rates = {}, []
    for r in upl:
        b, t0, t1 = int(r["bytes"]), float(r["t_start"]), float(r["t_end"])
        t = t1 - t0 if t1 >= 0 else np.inf
        t_all.setdefault(b, []).append(t)
        rates.append(b * 8 / 1e6 / max(t - air, 1e-6) if np.isfinite(t) else 0.0)
    if not np.isfinite(air):
        rates = []  # 작은 패킷이 절반 넘게 오지 않으면 고정 지연을 정할 수 없어 실효 속도도 계산하지 않는다
    row["n_upload"] = len(upl)
    row["upload_incomplete"] = float(np.mean([r["t_end"].startswith("-") for r in upl])) if upl else float("nan")
    for b in SIZES:
        t = t_all.get(b, [])
        k = b // 1000
        row[f"up{k}_n"] = len(t)
        row[f"up{k}_p50_s"] = q(t, 50)
        row[f"up{k}_p95_s"] = q(t, 95)
        row[f"up{k}_p99_s"] = q(t, 99)
    row["ul_eff_mbps"] = float(np.median(rates)) if rates else float("nan")

    dd = np.array([float(r["t_rx"]) - float(r["t_tx"]) if float(r["t_rx"]) >= 0 else np.inf for r in dl])
    fin = dd[np.isfinite(dd)]
    row.update(n_answer=len(dd), dl_loss=float(np.mean(~np.isfinite(dd))) if dd.size else float("nan"),
               dl_p5_ms=1e3 * q(fin, 5), dl_p50_ms=1e3 * q(fin, 50), dl_p95_ms=1e3 * q(fin, 95),
               dl_p99_ms=1e3 * q(fin, 99))
    row["bg_ul_offered_mbps"] = float(meta["crowd_ul_mbps"]) if meta["crowd"] == "1" else float(meta["bg_ul_mbps"])
    row["bg_dl_offered_mbps"] = float(meta["bg_dl_mbps"])
    row["crowd_ul_tx_mbps"] = float(meta.get("crowd_ul_tx_mbps", 0))
    row["bg_ul_rx_mbps"] = float(meta["bg_ul_rx_mbps"])
    row["bg_dl_rx_mbps"] = float(meta["bg_dl_rx_mbps"])
    row["num_bg_ue"] = int(meta["num_bg_ue"])
    return row, t_all, fin


def mean_ci(v):
    v = np.asarray(v, dtype=float)
    if np.any(np.isinf(v)):
        return float("inf"), float("nan")
    v = v[np.isfinite(v)]
    if v.size == 0:
        return float("nan"), float("nan")
    if v.size == 1:
        return float(v[0]), float("nan")
    return float(v.mean()), float(T95.get(v.size, 1.96) * v.std(ddof=1) / math.sqrt(v.size))


def set_font():
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for name in ("Malgun Gothic", "AppleGothic", "NanumGothic", "Noto Sans CJK KR", "Noto Sans CJK JP",
                 "Noto Serif CJK KR"):
        if name in installed:
            plt.rcParams["font.family"] = name
            break
    plt.rcParams["axes.unicode_minus"] = False


def fmt(x, nd=4):
    if isinstance(x, float):
        if math.isinf(x):
            return "inf"
        if math.isnan(x):
            return ""
        return round(x, nd)
    return x


def main():
    OUT.mkdir(exist_ok=True)
    set_font()
    cap = json.loads((RUNS / "capacity.json").read_text())
    rows, pooled_up, pooled_dl = [], {}, {}
    for cond in CONDITIONS:
        seeds = sorted(int(p.name.split("_s")[-1].split("_")[0])
                       for p in RUNS.glob(f"{cond.replace('+', '_')}_s*_meta.csv"))
        for s in seeds:
            r, t_all, fin = one_run(tag_of(cond, s))
            rows.append({"condition": cond, "seed": s, **r})
            pooled_up.setdefault(cond, []).extend(t_all.get(200000, []))
            pooled_dl.setdefault(cond, []).extend(list(fin))
    conds = [c for c in CONDITIONS if any(r["condition"] == c for r in rows)]
    keys = [k for k in rows[0] if k not in ("condition", "seed")]

    with open(OUT / "ns3_runs.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["condition", "seed", *keys])
        w.writeheader()
        for r in rows:
            w.writerow({k: fmt(v) for k, v in r.items()})

    summary = {}
    with open(OUT / "ns3_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["condition", "n_seeds", *[x for k in keys for x in (k, k + "_ci95")]])
        for c in conds:
            rs = [r for r in rows if r["condition"] == c]
            summary[c] = {k: mean_ci([r[k] for r in rs]) for k in keys}
            w.writerow([c, len(rs), *[fmt(x) for k in keys for x in summary[c][k]]])

    # 기존 가정값 대체
    fitted = {"versions": VERSIONS,
              "cell_capacity_ul_mbps": round(cap["cell_capacity_ul_mbps"], 2),
              "cell_capacity_dl_mbps": round(cap["cell_capacity_dl_mbps"], 2),
              "deadline": {}, "poc_A": {},
              "crowd_ul_request_factor": None,
              "notes": {"ul_mbps": "질의별 실효 속도 중앙값의 시드 평균",
                        "air": "작은 패킷 업링크 지연 중앙값의 시드 평균 [s]",
                        "dl": "300바이트 답 단방향 지연 중앙값의 시드 평균 [s]",
                        "jitter_ms": "(p95 - p5)/2 로 근사",
                        "dl_rate": "이번 측정으로 정하지 않음 (README 참고)"}}
    for c in conds:
        s = summary[c]
        if c in UNUSABLE:
            if c == "CROWD+QoS":
                fitted["deadline"][c] = {"unusable": UNUSABLE[c]}
                fitted["poc_A"][c] = {"unusable": UNUSABLE[c]}
            continue
        fitted["deadline"][c] = {"ul_mbps": round(s["ul_eff_mbps"][0], 3),
                                 "air": round(s["probe_p50_ms"][0] / 1e3, 4),
                                 "dl": round(s["dl_p50_ms"][0] / 1e3, 4)}
        if c not in ("L50", "L95", "CROWD"):
            continue
        fitted["poc_A"][c] = {"delay_ms": round(s["dl_p50_ms"][0], 1),
                              "jitter_ms": round((s["dl_p95_ms"][0] - s["dl_p5_ms"][0]) / 2, 1),
                              "loss": round(s["dl_loss"][0], 4)}
    (OUT / "ns3_fitted_params.json").write_text(json.dumps(fitted, ensure_ascii=False, indent=2), encoding="utf-8")

    if "CROWD" in summary:
        fitted["crowd_ul_request_factor"] = round(summary["CROWD"]["crowd_ul_tx_mbps"][0] / cap["cell_capacity_ul_mbps"], 3)

    # 그림 1: 200KB 업로드 완료 시간 상자그림 (미완료는 그림 위쪽 끝에 표시)
    fig, ax = plt.subplots(figsize=(8, 4.5))
    data, labels = [], []
    fig_conds = [c for c in conds if c not in UNUSABLE]
    for c in fig_conds:
        t = np.asarray(pooled_up[c], dtype=float)
        fin = t[np.isfinite(t)]
        data.append(fin * 1e3)
        inc = 100 * np.mean(~np.isfinite(t)) if t.size else 0
        labels.append(f"{c}\n(미완료 {inc:.1f}%)")
    ax.boxplot(data, whis=(5, 95), showfliers=False)
    ax.set_xticks(range(1, len(fig_conds) + 1), labels)
    ax.set_yscale("log")
    ax.set_ylabel("200KB 사진 업로드 완료 시간 [ms] (로그 축)")
    ax.set_title("부하별 업로드 완료 시간 (ns-3 5G-LENA 시뮬레이션 값, 수염 p5–p95)")
    ax.axhline(83, color="gray", ls="--", lw=1)
    ax.text(len(fig_conds) + 0.45, 83, "기존 가정 83ms", va="bottom", ha="right", fontsize=8, color="gray")
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(OUT / "fig1_upload_time.png", dpi=150)
    plt.close(fig)

    # 그림 2: 답 지연 CDF
    fig, ax = plt.subplots(figsize=(8, 4.5))
    for c in fig_conds:
        d = np.sort(np.asarray(pooled_dl[c])) * 1e3
        if d.size:
            ax.plot(d, np.arange(1, d.size + 1) / d.size, label=c)
    ax.axvline(10, color="gray", ls="--", lw=1)
    ax.text(10, 0.02, " 기존 가정 dl=10ms", fontsize=8, color="gray")
    ax.set_xscale("log")
    ax.set_xlabel("300바이트 답 단방향 지연 [ms] (로그 축)")
    ax.set_ylabel("누적 비율")
    ax.set_title("부하별 답 지연 CDF (ns-3 5G-LENA 시뮬레이션 값, 받은 답만)")
    ax.legend()
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(OUT / "fig2_dl_latency.png", dpi=150)
    plt.close(fig)

    print(json.dumps(fitted, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
