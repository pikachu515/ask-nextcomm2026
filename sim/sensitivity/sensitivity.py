"""가정값 민감도 분석 (요청 폭주 · 정전 사전 알림)

sim/surge 와 sim/blackout 의 모의실험 코드를 그대로 불러와, 가정값을 바꿨을 때
결론이 유지되는지 확인한다. 두 폴더의 파일은 고치지 않는다.

  1) 요청 폭주: 가정 하나만 낮은 값·높은 값으로 바꾸고 나머지는 기준값으로 둔다.
     '원격 관제사만' 대비 차로 점유 차량·분 감소율(+교차로 응답, +영상 품질 유지)을 본다.
  2) 요청 폭주: 관제사 수 × 요청 배수 × 교차로 응답 해결률을 함께 불리하게 둔 조합.
  3) 정전 사전 알림: p_settle × p_reach 를 바꾸고 '+교차로 응답' 대비 감소율을 본다.
     비상 전원 교차로 비율 p_power 0 / 50 / 100% 의 방식별 평균도 따로 저장한다.

모든 비교는 같은 시드끼리 짝을 지어 시드마다 감소율을 구한 뒤 평균한다.

실행
  python -X utf8 sensitivity.py                  # 요청 폭주 시드 30개, 정전 시드 100개
  python -X utf8 sensitivity.py --seeds 10 --blackout-seeds 20   # 빠른 확인
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager
from matplotlib.patches import Patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "surge"))
sys.path.insert(0, str(HERE.parent / "blackout"))
import surge_sim  # noqa: E402
import blackout_sim  # noqa: E402

BASE = surge_sim.PARAMS
FLAGS = {key: flags for key, _, flags in surge_sim.POLICIES}
COMPARED = ("human", "machine", "qos")

NAVY, SLATE, GRAY, LIGHT = "#14284b", "#6b7f99", "#9aa3ad", "#d5dae0"

# 한 번에 하나씩 바꾸는 가정: (키, 표시 이름, 단위, 표시 배율, (낮음, 기준, 높음))
# 키 lam_per_h, ev_min 은 surge_sim 의 PARAMS 로 바꿔 넣는다 (to_override 참고).
ONEWAY = [
    ("M", "원격 관제사 수", "명", 1, (3, 5, 10)),
    ("surge", "사건 중 요청 배수", "배", 1, (5, 10, 20)),
    ("lam_per_h", "평시 요청 빈도(대·시간당)", "회", 1, (0.25, 0.5, 1.0)),
    ("ev_min", "사건 지속 시간", "분", 1, (15, 30, 60)),
    ("p_confirm_event", "사건 중 확인형 질의 비율", "%", 100, (0.5, 0.7, 0.9)),
    ("p_block", "요청 차량의 차로 점유 확률", "%", 100, (0.4, 0.6, 0.8)),
    ("ai_resolve", "교차로 응답 해결률", "%", 100, (0.5, 0.8, 0.95)),
    ("ai_time", "교차로 응답 시간", "초", 1, (2, 4, 10)),
    ("svc_confirm", "확인형 질의 처리 시간", "초", 1, (10, 20, 40)),
    ("svc_complex", "복합 질의 처리 시간", "초", 1, (45, 90, 180)),
    ("q_congested", "혼잡 시 관제 영상 품질", "%", 100, (0.3, 0.5, 0.8)),
]

RECOVERY_S = BASE["T_end"] - BASE["ev_end"]  # 사건 뒤 회복 구간(50분)은 늘 같게 둔다


def to_override(key, value):
    """민감도 표의 키와 값을 surge_sim.simulate 의 인자로 바꾼다."""
    if key == "lam_per_h":
        return dict(lam_normal=value / 3600.0)
    if key == "ev_min":
        ev_end = BASE["ev_start"] + value * 60.0
        return dict(ev_end=ev_end, T_end=ev_end + RECOVERY_S)
    return {key: value}


def base_value(key):
    if key == "lam_per_h":
        return BASE["lam_normal"] * 3600.0
    if key == "ev_min":
        return (BASE["ev_end"] - BASE["ev_start"]) / 60.0
    return BASE[key]


def load_index(override):
    """사건 중 원격 관제사 부하율(근사): 관제사에게 오는 작업량 ÷ 관제사 처리 능력.

    모든 차량이 달리고 있다고 보고 계산한 '들어오는 부하'다. 1을 넘으면 사건 동안
    대기열이 쌓인다. 실제 모의실험에서는 멈춘 차량이 새 요청을 하지 않으므로 이보다 덜 쌓인다.
    """
    p = {**BASE, **override}
    lam = p["N"] * p["lam_normal"] * p["surge"]
    pc, sc, sx = p["p_confirm_event"], p["svc_confirm"], p["svc_complex"]
    human = lam * (pc * sc + (1 - pc) * sx) / p["q_congested"] / p["M"]
    qos = lam * ((1 - pc) * sx + pc * (1 - p["ai_resolve"]) * sc) / p["M"]
    return round(human, 2), round(qos, 2)


def t_crit(n):
    """t 분포 97.5% 분위수 (자유도 n-1). Cornish-Fisher 근사, n=30 에서 2.045."""
    nu, z = n - 1, 1.959964
    return z + (z**3 + z) / (4 * nu) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * nu**2)


def mean_ci(values):
    v = np.asarray(values, dtype=float)
    if v.size < 2:
        return float(v.mean()), 0.0
    return float(v.mean()), float(t_crit(v.size) * v.std(ddof=1) / math.sqrt(v.size))


class Counter:
    runs = 0


def run_surge(seeds, override):
    """같은 시드로 세 방식을 돌려 시드별 차로 점유 차량·분을 돌려준다."""
    out = {}
    for key in COMPARED:
        out[key] = np.array([surge_sim.simulate(s, **FLAGS[key], **override)["block_veh_min"] for s in seeds])
        Counter.runs += len(seeds)
    return out


def summarize_surge(res, override):
    h, m, q = res["human"], res["machine"], res["qos"]
    rho_h, rho_q = load_index(override)
    rm, rm_ci = mean_ci(100.0 * (1.0 - m / h))
    rq, rq_ci = mean_ci(100.0 * (1.0 - q / h))
    return dict(
        human_veh_min=round(float(h.mean()), 1),
        machine_veh_min=round(float(m.mean()), 1),
        qos_veh_min=round(float(q.mean()), 1),
        qos_saved_veh_min=round(float((h - q).mean()), 1),
        red_machine_pct=round(rm, 1), red_machine_ci95=round(rm_ci, 1),
        red_qos_pct=round(rq, 1), red_qos_ci95=round(rq_ci, 1),
        load_human=rho_h, load_qos=rho_q,
    )


def fmt_value(value, scale):
    v = value * scale
    return f"{v:g}"


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def set_font():
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for name in ("Malgun Gothic", "AppleGothic", "NanumGothic", "Noto Sans CJK KR"):
        if name in installed:
            plt.rcParams["font.family"] = name
            break
    plt.rcParams["axes.unicode_minus"] = False


# ---------------------------------------------------------------- 요청 폭주

def surge_oneway(seeds):
    base_res = run_surge(seeds, {})
    base = summarize_surge(base_res, {})
    rows = []
    for key, name, unit, scale, values in ONEWAY:
        assert math.isclose(values[1], base_value(key)), f"{key} 기준값이 PARAMS 와 다릅니다"
        for level, value in zip(("low", "base", "high"), values):
            ov = to_override(key, value)
            s = base if level == "base" else summarize_surge(run_surge(seeds, ov), ov)
            rows.append(dict(
                param=key, name=name, level=level, value=value, display=f"{fmt_value(value, scale)}{unit}",
                n_seeds=len(seeds), **s,
                delta_qos_pt=round(s["red_qos_pct"] - base["red_qos_pct"], 1),
                delta_machine_pt=round(s["red_machine_pct"] - base["red_machine_pct"], 1),
            ))
        lo, hi = rows[-3], rows[-1]
        print(f"  {name:<22} qos {lo['red_qos_pct']:5.1f} / {base['red_qos_pct']:5.1f} / {hi['red_qos_pct']:5.1f}%"
              f"   machine {lo['red_machine_pct']:5.1f} / {base['red_machine_pct']:5.1f} / {hi['red_machine_pct']:5.1f}%")
    return base, rows


def adverse_override(oneway_rows):
    """한 번에 하나씩 바꿨을 때 +영상 품질 유지의 감소율을 가장 낮춘 값을 모은다."""
    ov, picked = {}, []
    for key, name, unit, scale, _ in ONEWAY:
        cand = [r for r in oneway_rows if r["param"] == key]
        worst = min(cand, key=lambda r: r["red_qos_pct"])
        if worst["level"] != "base":
            ov.update(to_override(key, worst["value"]))
            picked.append(f"{name} {worst['display']}")
    return ov, picked


def surge_stress(seeds, oneway_rows):
    rows = []
    # (1) 관제사 수 × 요청 배수, 교차로 응답 해결률 80% / 50%
    for ai_resolve in (0.8, 0.5):
        for m in (3, 5, 10):
            for sg in (5, 10, 20):
                ov = dict(M=m, surge=sg, ai_resolve=ai_resolve)
                s = summarize_surge(run_surge(seeds, ov), ov)
                rows.append(dict(kind="grid", scenario=f"관제사 {m}명 · 요청 {sg}배 · 해결률 {ai_resolve:.0%}",
                                 M=m, surge=sg, ai_resolve=ai_resolve, q_congested=BASE["q_congested"],
                                 note="", n_seeds=len(seeds), **s))
        print(f"  격자 완료 (해결률 {ai_resolve:.0%})")

    # (2) 따로 보는 조합
    worst_load = dict(M=3, surge=20, ai_resolve=0.5)
    adv_ov, adv_names = adverse_override(oneway_rows)
    extra = [
        ("부하 최악 + 혼잡 영향 작음", {**worst_load, "q_congested": 0.8}, "관제사 3명, 요청 20배, 해결률 50%, 영상 품질 80%"),
        ("혼잡이 관제에 영향 없음", dict(q_congested=1.0), "영상 품질 저하가 없으면 '+영상 품질 유지'의 추가 효과는 정의상 0"),
        ("불리한 값 동시 적용", adv_ov, "; ".join(adv_names)),
    ]
    for name, ov, note in extra:
        s = summarize_surge(run_surge(seeds, ov), ov)
        rows.append(dict(kind="combo", scenario=name, M=ov.get("M", BASE["M"]), surge=ov.get("surge", BASE["surge"]),
                         ai_resolve=ov.get("ai_resolve", BASE["ai_resolve"]),
                         q_congested=ov.get("q_congested", BASE["q_congested"]),
                         note=note, n_seeds=len(seeds), **s))
        print(f"  {name}: qos {s['red_qos_pct']:.1f}% ± {s['red_qos_ci95']:.1f}, machine {s['red_machine_pct']:.1f}%")
    return rows


def plot_tornado(base, rows, n_seeds, path):
    params = []
    for key, name, unit, scale, values in ONEWAY:
        lo = next(r for r in rows if r["param"] == key and r["level"] == "low")
        hi = next(r for r in rows if r["param"] == key and r["level"] == "high")
        swing = max(abs(lo["delta_qos_pt"]), abs(hi["delta_qos_pt"]))
        label = f"{name}\n({' / '.join(fmt_value(v, scale) for v in values)}{unit})"
        params.append((swing, label, lo, hi))
    params.sort(key=lambda p: p[0])  # 가장 크게 움직이는 가정이 맨 위

    b = base["red_qos_pct"]
    fig, ax = plt.subplots(figsize=(9.6, 7.4))
    h = 0.36
    for i, (_, label, lo, hi) in enumerate(params):
        for row, dy, color in ((lo, +h / 2 + 0.02, GRAY), (hi, -h / 2 - 0.02, NAVY)):
            v = row["red_qos_pct"]
            ax.barh(i + dy, v - b, left=b, height=h, color=color, edgecolor="none")
            ax.errorbar(v, i + dy, xerr=row["red_qos_ci95"], fmt="none", ecolor="0.25", elinewidth=0.8, capsize=2)
            off = row["red_qos_ci95"] + 0.8
            ax.text(v + off if v >= b else v - off, i + dy, f"{v:.0f}%  ({row['display']})",
                    va="center", ha="left" if v >= b else "right", fontsize=8.3, color="0.15")
    ax.axvline(b, color="0.3", linewidth=1)
    ax.set_yticks(range(len(params)))
    ax.set_yticklabels([p[1] for p in params], fontsize=8.8)
    lows = [r["red_qos_pct"] - r["red_qos_ci95"] for _, _, lo, hi in params for r in (lo, hi)]
    highs = [r["red_qos_pct"] + r["red_qos_ci95"] for _, _, lo, hi in params for r in (lo, hi)]
    ax.set_xlim(min(lows) - 17, max(highs) + 17)
    ax.tick_params(axis="y", length=0)
    ax.set_ylim(-0.7, len(params) - 0.3)
    ax.set_xlabel("'원격 관제사만' 대비 차로 점유 차량·분 감소율 [%]")
    ax.set_title(f"가정 하나만 바꿨을 때 '+영상 품질 유지'의 감소율 (기준 {b:.1f}%)", fontsize=11.5, loc="left", pad=20)
    ax.text(0, 1.012, f"가정값 기반 모의실험 · 시드 {n_seeds}개 짝 비교 · 막대 끝 가는 선은 95% 신뢰구간",
            transform=ax.transAxes, fontsize=8.5, color="0.4", va="bottom")
    handles = [Patch(color=GRAY, label="가정을 낮은 값으로"), Patch(color=NAVY, label="가정을 높은 값으로")]
    ax.legend(handles=handles, frameon=False, loc="lower right", fontsize=9)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="x", color="0.92", linewidth=0.8)
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


# ---------------------------------------------------------------- 정전 사전 알림

P_SETTLE = (0.3, 0.5, 0.7, 0.9)
P_REACH = (0.7, 0.9, 1.0)


P_POWER = (0.0, 0.5, 1.0)


def blackout_machine(seeds):
    """'+교차로 응답'은 알림 가정과 무관하므로 시드마다 한 번만 돌려 두 분석이 함께 쓴다."""
    Counter.runs += len(seeds)
    return [blackout_sim.simulate(s, ai=True) for s in seeds]


def blackout_sweep(seeds, mach):
    p_power = blackout_sim.NOTIFY["p_power"]
    m_ask = np.array([r["asked"] for r in mach], float)
    m_hum = np.array([r["to_human"] for r in mach], float)
    m_blk = np.array([r["block_veh_min"] for r in mach])
    rows = []
    for reach in P_REACH:
        for settle in P_SETTLE:
            rs = [blackout_sim.simulate(s, ai=True, notify=True, p_power=p_power, p_reach=reach, p_settle=settle)
                  for s in seeds]
            Counter.runs += len(seeds)
            ask = np.array([r["asked"] for r in rs], float)
            hum = np.array([r["to_human"] for r in rs], float)
            blk = np.array([r["block_veh_min"] for r in rs])
            ra, ra_ci = mean_ci(100 * (1 - ask / m_ask))
            rh, rh_ci = mean_ci(100 * (1 - hum / m_hum))
            rb, rb_ci = mean_ci(100 * (1 - blk / m_blk))
            rows.append(dict(
                p_power=p_power, p_reach=reach, p_settle=settle,
                notice_share=round(p_power * reach * settle, 3), n_seeds=len(seeds),
                asked_machine=round(float(m_ask.mean()), 1), asked_notify=round(float(ask.mean()), 1),
                asked_red_pct=round(ra, 1), asked_red_ci95=round(ra_ci, 1),
                to_human_machine=round(float(m_hum.mean()), 1), to_human_notify=round(float(hum.mean()), 1),
                to_human_red_pct=round(rh, 1), to_human_red_ci95=round(rh_ci, 1),
                block_machine=round(float(m_blk.mean()), 1), block_notify=round(float(blk.mean()), 1),
                block_red_pct=round(rb, 1), block_red_ci95=round(rb_ci, 1),
            ))
            print(f"  p_reach {reach:.1f}  p_settle {settle:.1f}  질의 -{ra:4.1f}%  관제사 요청 -{rh:4.1f}%  차로 점유 -{rb:4.1f}%")
    return rows


def blackout_power_conditions(seeds, mach):
    """비상 전원 교차로 0 / 50 / 100% 에서 방식별 평균과 '+교차로 응답' 대비 감소율.

    p_reach, p_settle 은 기준값(0.9, 0.7)으로 둔다. 발표 자료의 조건 전환용 표다.
    """
    reach, settle = blackout_sim.NOTIFY["p_reach"], blackout_sim.NOTIFY["p_settle"]
    labels = {k: lb for k, lb, _ in blackout_sim.POLICIES}
    metrics = (("asked", "asked"), ("to_human", "to_human"), ("block_veh_min", "block"))
    m = {k: np.array([r[k] for r in mach], float) for k, _ in metrics}
    rows, identical_at_zero = [], None
    for pw in P_POWER:
        rs = [blackout_sim.simulate(s, ai=True, notify=True, p_power=pw, p_reach=reach, p_settle=settle) for s in seeds]
        Counter.runs += len(seeds)
        n = {k: np.array([r[k] for r in rs], float) for k, _ in metrics}
        if pw == 0.0:
            identical_at_zero = all(np.array_equal(m[k], n[k]) for k, _ in metrics)
        for policy, vals in (("machine", m), ("notify", n)):
            row = dict(p_power=pw, p_reach=reach, p_settle=settle, policy=policy, label=labels[policy],
                       n_seeds=len(seeds))
            for k, short in metrics:
                mean, ci = mean_ci(vals[k])
                row[f"{k}_mean"], row[f"{k}_ci95"] = round(mean, 1), round(ci, 1)
            for k, short in metrics:
                red, red_ci = mean_ci(100 * (1 - vals[k] / m[k]))  # 같은 시드끼리 비교
                row[f"{short}_red_vs_machine_pct"], row[f"{short}_red_ci95"] = round(red, 1), round(red_ci, 1)
            rows.append(row)
        nr = rows[-1]
        print(f"  비상 전원 {pw:.0%}  질의 {rows[-2]['asked_mean']:.1f} → {nr['asked_mean']:.1f}"
              f"  관제사 요청 {rows[-2]['to_human_mean']:.1f} → {nr['to_human_mean']:.1f}"
              f"  차로 점유 {rows[-2]['block_veh_min_mean']:.0f} → {nr['block_veh_min_mean']:.0f}"
              f"  (차로 점유 -{nr['block_red_vs_machine_pct']:.1f}% ± {nr['block_red_ci95']:.1f})")
    print(f"  비상 전원 0%에서 '+먼저 알림'이 '+교차로 응답'과 시드별로 같은가: {identical_at_zero}")
    return rows, identical_at_zero


def plot_blackout(rows, n_seeds, path):
    panels = [("asked_red", "발생 질의 감소율"), ("to_human_red", "원격 관제사 요청 감소율"), ("block_red", "차로 점유 차량·분 감소율")]
    colors = {0.7: GRAY, 0.9: SLATE, 1.0: NAVY}
    dodge = {0.7: -1.2, 0.9: 0.0, 1.0: 1.2}  # 같은 x의 오차 막대가 겹치지 않게 조금 비켜 그린다
    fig, axes = plt.subplots(1, 3, figsize=(11.5, 3.9), sharex=True)
    for ax, (k, title) in zip(axes, panels):
        for reach in P_REACH:
            rs = [r for r in rows if r["p_reach"] == reach]
            x = [r["p_settle"] * 100 + dodge[reach] for r in rs]
            ax.errorbar(x, [r[f"{k}_pct"] for r in rs], yerr=[r[f"{k}_ci95"] for r in rs], color=colors[reach],
                        marker="o", markersize=4.5, linewidth=1.6, capsize=2.5, label=f"알림 수신 {reach:.0%}")
        base = next(r for r in rows if r["p_reach"] == 0.9 and r["p_settle"] == 0.7)
        ax.plot(70, base[f"{k}_pct"], marker="o", markersize=11, markerfacecolor="none", markeredgecolor="0.2")
        ax.axhline(0, color="0.6", linewidth=0.8)
        ax.set_title(title, fontsize=10.5)
        ax.set_xticks([r * 100 for r in P_SETTLE])
        ax.set_xlabel("알림만으로 해소되는 확인형 질의 비율 [%]", fontsize=9)
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", color="0.92", linewidth=0.8)
        ax.set_axisbelow(True)
    axes[0].set_ylabel("'+교차로 응답' 대비 감소율 [%]")
    ymax = max(r[f"{k}_pct"] + r[f"{k}_ci95"] for r in rows for k, _ in panels)
    ymin = min(r[f"{k}_pct"] - r[f"{k}_ci95"] for r in rows for k, _ in panels)
    for ax in axes:
        ax.set_ylim(min(ymin, 0) - 1.5, ymax + 2)
    axes[0].legend(frameon=False, fontsize=8.5, loc="upper left")
    fig.suptitle(f"정전 사전 알림 가정을 바꿨을 때의 효과 (가정값 기반 모의실험 · 비상 전원 교차로 50% · 시드 {n_seeds}개 · 빈 원은 기준값)",
                 fontsize=10.5)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


# ---------------------------------------------------------------- 실행

def main():
    ap = argparse.ArgumentParser(description="ASK 모의실험 가정값 민감도 분석")
    ap.add_argument("--seeds", type=int, default=30, help="요청 폭주 각 조건의 시드 수 (기본 30)")
    ap.add_argument("--blackout-seeds", type=int, default=100, help="정전 사전 알림 각 조건의 시드 수 (기본 100)")
    args = ap.parse_args()
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    set_font()

    timing = []
    t_all = time.perf_counter()

    print(f"[1/3] 요청 폭주 · 한 가지씩 변경 (시드 {args.seeds}개)")
    t0, r0 = time.perf_counter(), Counter.runs
    seeds = range(args.seeds)
    base, oneway = surge_oneway(seeds)
    write_csv(out / "surge_oneway.csv", oneway)
    plot_tornado(base, oneway, args.seeds, out / "fig1_tornado_qos.png")
    timing.append(("surge_oneway", Counter.runs - r0, time.perf_counter() - t0))

    print(f"[2/3] 요청 폭주 · 불리한 조합 (시드 {args.seeds}개)")
    t0, r0 = time.perf_counter(), Counter.runs
    stress = surge_stress(seeds, oneway)
    write_csv(out / "surge_stress.csv", stress)
    timing.append(("surge_stress", Counter.runs - r0, time.perf_counter() - t0))

    print(f"[3/3] 정전 사전 알림 (시드 {args.blackout_seeds}개)")
    t0, r0 = time.perf_counter(), Counter.runs
    bseeds = range(args.blackout_seeds)
    mach = blackout_machine(bseeds)
    bo = blackout_sweep(bseeds, mach)
    write_csv(out / "blackout_sensitivity.csv", bo)
    plot_blackout(bo, args.blackout_seeds, out / "fig2_blackout_sensitivity.png")
    print(f"      비상 전원 교차로 0 / 50 / 100% (시드 {args.blackout_seeds}개)")
    power_rows, _ = blackout_power_conditions(bseeds, mach)
    write_csv(out / "blackout_power_conditions.csv", power_rows)
    timing.append(("blackout", Counter.runs - r0, time.perf_counter() - t0))

    total = time.perf_counter() - t_all
    info = [dict(section=s, n_runs=n, seconds=round(sec, 1), sec_per_run=round(sec / n, 3)) for s, n, sec in timing]
    info.append(dict(section="total", n_runs=Counter.runs, seconds=round(total, 1),
                     sec_per_run=round(total / Counter.runs, 3)))
    write_csv(out / "run_info.csv", info)
    print(f"\n모의실험 {Counter.runs:,}회 · {total:.0f}초 (1회 평균 {total / Counter.runs:.3f}초)")
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
