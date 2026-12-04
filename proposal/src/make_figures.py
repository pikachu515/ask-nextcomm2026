"""제안서 고침본에 넣을 그림을 그린다. 실행: python make_figures.py"""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle, Circle, Polygon, FancyArrowPatch

plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False

OUT = Path(__file__).parent / "figures"
OUT.mkdir(exist_ok=True)

# 포멀 테마: 남색과 회색을 바탕으로, 강조는 차분한 청색 하나만 쓴다
NAVY, ORANGE, GRAY, LIGHT, GREEN, RED = "#14284b", "#3f6c9b", "#6b7280", "#f1f3f5", "#5f7f73", "#8b2e2e"
ACCENT_TEXT = "#2f5377"


def box(ax, x, y, w, h, text, fc=LIGHT, ec=NAVY, tc="black", fs=10, bold=False):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="square,pad=0.02",
                                fc=fc, ec=ec, lw=1.0))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fs, color=tc,
            fontweight="bold" if bold else "normal", linespacing=1.4)


def arrow(ax, x1, y1, x2, y2, color=NAVY, ls="-", lw=1.6):
    ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=14,
                                 color=color, lw=lw, ls=ls))


def save(fig, name):
    fig.savefig(OUT / name, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def fig_flow():
    fig, ax = plt.subplots(figsize=(10, 2.9))
    ax.set_xlim(0, 10); ax.set_ylim(0, 2.9); ax.axis("off")
    items = [
        ("① 차량 자체 판단", "자체 센서로\n판단 가능 시 통과", LIGHT, "black"),
        ("② 교차로 장치", "노변 센서·신호제어기\n사전 알림 및 응답", NAVY, "white"),
        ("③ 원격 관제사", "운영사 관제센터\n복잡 상황 판단", LIGHT, "black"),
        ("④ 응답 부재 시", "정지선 정지 또는\n갓길 대피", LIGHT, "black"),
    ]
    w, gap, x0 = 1.9, 0.75, 0.07
    for i, (t, s, fc, tc) in enumerate(items):
        x = x0 + i * (w + gap)
        box(ax, x, 0.95, w, 1.5, "", fc=fc)
        ax.text(x + w / 2, 2.1, t, ha="center", va="center", fontsize=12, fontweight="bold", color=tc)
        ax.text(x + w / 2, 1.47, s, ha="center", va="center", fontsize=9, color=tc, linespacing=1.5)
        if i < 3:
            arrow(ax, x + w + 0.08, 1.6, x + w + gap - 0.08, 1.6)
            ax.text(x + w + gap / 2, 1.82, "미해결 시", ha="center", fontsize=8, color=GRAY)
    ax.text(x0 + w / 2, 0.42, "통신 불필요", ha="center", va="center", fontsize=9, color=GRAY)
    ax.text(x0 + (w + gap) + w / 2, 0.42, "소형 메시지\n마감 순서·선택적 이중 경로", ha="center", va="center", fontsize=9, color=NAVY, linespacing=1.4)
    ax.text(x0 + 2 * (w + gap) + w / 2, 0.42, "관제 영상\n차로 점유 차량 우선", ha="center", va="center", fontsize=9, color=GRAY, linespacing=1.4)
    ax.text(x0 + 3 * (w + gap) + w / 2, 0.42, "차량 자체 안전 동작", ha="center", va="center", fontsize=9, color=GRAY)
    save(fig, "fig1_flow.png")


def fig_incident():
    fig, ax = plt.subplots(figsize=(10, 2.5))
    ax.set_xlim(0, 10); ax.set_ylim(0, 2.5); ax.axis("off")
    items = [
        ("정전으로\n신호등이 꺼짐", LIGHT, "black"),
        ("차량 자체 통과\n(당일 7,000회 이상)", LIGHT, "black"),
        ("일부 차량이\n원격 관제사에게\n통과 확인 요청", LIGHT, "black"),
        ("동일 유형 요청이\n운영사 관제센터에\n동시 집중", "#e3e7ec", "black"),
        ("응답 대기 차량의\n차로 점유", "#d5dbe3", "black"),
    ]
    w, gap = 1.72, 0.32
    for i, (t, fc, tc) in enumerate(items):
        x = 0.05 + i * (w + gap)
        box(ax, x, 0.7, w, 1.45, t, fc=fc, fs=9.5)
        if i < 4:
            arrow(ax, x + w + 0.03, 1.42, x + w + gap - 0.03, 1.42)
    ax.text(0.05 + (w + gap) + w / 2, 0.33, "차량 자체 판단은 정상 동작", ha="center", fontsize=9, color=GREEN)
    ax.text(0.05 + 3.5 * (w + gap) + w / 2 - 0.15, 0.33, "병목 지점: 원격 관제사 대기열", ha="center", fontsize=9.5,
            color=RED, fontweight="bold")
    save(fig, "fig2_incident.png")


def fig_delay():
    """식 (1) T_E2E = Ts + Tp + Tq + Tn + Tv 의 항을 막대로 나눠 보인다."""
    fig, ax = plt.subplots(figsize=(10, 2.3))
    parts = [(r"센서·AI 처리 $T_s+T_p$", 180, NAVY), (r"대기열 $T_q$", 100, ORANGE), (r"무선 전송 $T_n$", 15, GREEN)]
    rows = [("지금", [180, 100, 15]), (r"$T_n$만" + "\n3배 빠르게", [180, 100, 5])]
    for r, (label, vals) in enumerate(rows):
        left = 0
        for (name, _, c), v in zip(parts, vals):
            ax.barh(1 - r, v, left=left, color=c, height=0.55, label=name if r == 0 else None)
            if v >= 30:
                ax.text(left + v / 2, 1 - r, f"{v}", ha="center", va="center", color="white", fontsize=10, fontweight="bold")
            left += v
        ax.text(left + 6, 1 - r, r"$T_{\mathrm{E2E}}$" + f" = {left}ms + " + r"$T_v$", va="center", fontsize=10.5, fontweight="bold")
    ax.set_yticks([1, 0]); ax.set_yticklabels([r[0] for r in rows], fontsize=10)
    ax.set_xlim(0, 400); ax.set_xlabel("식 (1)의 각 항 [ms] (설명용 예시 값)", fontsize=9.5)
    for s in ["top", "right"]:
        ax.spines[s].set_visible(False)
    ax.legend(ncol=3, loc="upper center", bbox_to_anchor=(0.45, 1.32), frameon=False, fontsize=9.5)
    save(fig, "fig4_delay.png")


def car(ax, x, y, w, h, color, label):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.01,rounding_size=0.06", fc=color, ec="black", lw=1))
    ax.text(x + w / 2, y + h / 2, label, ha="center", va="center", color="white", fontsize=11, fontweight="bold")


def fig_intersection():
    fig, ax = plt.subplots(figsize=(6.2, 5.2))
    ax.set_xlim(0, 10); ax.set_ylim(0, 8.4); ax.axis("off"); ax.set_aspect("equal")
    ax.add_patch(Rectangle((0, 0), 10, 8.4, fc="#f1f3f5", ec="none"))
    ax.add_patch(Rectangle((0, 3.0), 10, 2.4, fc="#c9ccd1", ec="none"))      # 가로 도로
    ax.add_patch(Rectangle((4.0, 0), 2.4, 8.4, fc="#c9ccd1", ec="none"))      # 세로 도로
    ax.plot([0, 4.0], [4.2, 4.2], color="white", ls="--", lw=1.2)
    ax.plot([6.4, 10], [4.2, 4.2], color="white", ls="--", lw=1.2)
    ax.plot([5.2, 5.2], [0, 3.0], color="white", ls="--", lw=1.2)
    ax.plot([5.2, 5.2], [5.4, 8.4], color="white", ls="--", lw=1.2)
    for i in range(6):                                                       # 횡단보도 (동쪽)
        ax.add_patch(Rectangle((6.65, 3.1 + i * 0.39), 0.75, 0.22, fc="white", ec="none"))
    # 도로변 센서와 시야
    ax.add_patch(Polygon([(7.9, 6.1), (6.3, 2.9), (8.6, 2.9)], fc=ORANGE, alpha=0.18, ec=ORANGE, lw=1, ls="--"))
    ax.add_patch(Circle((7.9, 6.1), 0.2, fc=ORANGE, ec="black"))
    ax.text(7.9, 6.95, "노변 센서\n" + r"관측 시각 $u_{ij}(t)$", fontsize=9.5, color=ACCENT_TEXT, va="center", ha="center", linespacing=1.3)
    # 대형 차량, 보행자
    ax.add_patch(Rectangle((4.7, 3.15), 1.7, 0.9, fc="#4b5563", ec="black"))
    ax.text(5.55, 3.6, "대형 차량", color="white", ha="center", va="center", fontsize=9.5, fontweight="bold")
    ax.add_patch(Circle((7.0, 3.45), 0.17, fc=RED, ec="black"))
    ax.text(7.3, 3.2, "보행자", fontsize=10, color=RED, fontweight="bold", va="center")
    # 차량
    car(ax, 2.3, 3.2, 1.15, 0.75, NAVY, "A"); arrow(ax, 3.5, 3.58, 4.5, 3.58, color=NAVY)
    ax.plot([3.45, 6.85], [3.75, 3.5], color=NAVY, ls=":", lw=1.3)
    ax.text(4.1, 4.3, "대형 차량에 의한 시야 차단", fontsize=8.5, color=NAVY, ha="center")
    # 충돌 구역까지 거리 d (식 3)
    ax.annotate("", xy=(6.65, 2.8), xytext=(3.45, 2.8), arrowprops=dict(arrowstyle="<->", color=NAVY, lw=1))
    ax.text(5.05, 2.45, r"$d$ : 충돌 구역까지 거리", fontsize=8.5, color=NAVY, ha="center")
    ax.text(1.75, 1.55, "A: 가려짐 → " + r"$O$" + " 큼\nTTC 2초 → " + r"$V$" + " 높음", fontsize=9.5, color=NAVY,
            ha="center", linespacing=1.4)
    car(ax, 8.6, 4.45, 1.15, 0.75, GREEN, "B"); arrow(ax, 8.55, 4.82, 7.6, 4.82, color=GREEN)
    ax.text(8.5, 1.55, "B: 직접 관측 → " + r"$N$" + " 작음\nTTC 1.5초", fontsize=9.5, color=GREEN, ha="center", linespacing=1.4)
    car(ax, 4.2, 6.6, 0.75, 1.15, GRAY, "C")
    ax.add_patch(FancyArrowPatch((4.55, 6.55), (2.9, 4.85), connectionstyle="arc3,rad=-0.35", arrowstyle="-|>",
                                 mutation_scale=14, color=GRAY, lw=1.6))
    ax.text(2.2, 7.25, "C: 경로 안 겹침\n→ " + r"$R \approx 0$", fontsize=9.5, color="#374151", ha="center", linespacing=1.4)
    save(fig, "fig5_intersection.png")


def fig_timebar():
    """식 (6)·(7)을 그대로 그린다: L/v = D_net + T_verify + d_stop/v."""
    fig, ax = plt.subplots(figsize=(10, 3.0))
    ax.set_xlim(0, 10); ax.set_ylim(0, 3.0); ax.axis("off")
    ax.annotate("", xy=(9.8, 2.6), xytext=(0.2, 2.6), arrowprops=dict(arrowstyle="<->", color="black", lw=1.2))
    ax.text(5, 2.75, r"$L\,/\,v$" + " : 현재 위치에서 정지선까지 도달 시간", ha="center", fontsize=10.5)
    segs = [(r"$D_{\mathrm{net}}$" + "\n응답 마감시각", 4.1, ORANGE, "white"),
            (r"$T_{\mathrm{verify}}$" + "\n차량 검증", 1.3, LIGHT, "black"),
            (r"$d_{\mathrm{stop}}\,/\,v$" + "\n" + r"반응 $v\tau$ + 제동 $v^2/2a$ + 여유 $m$", 4.2, NAVY, "white")]
    x = 0.2
    xs = []
    for t, w, fc, tc in segs:
        ax.add_patch(Rectangle((x, 1.45), w, 0.9, fc=fc, ec="black", lw=1))
        ax.text(x + w / 2, 1.9, t, ha="center", va="center", fontsize=10, color=tc, linespacing=1.45,
                fontweight="bold" if fc == ORANGE else "normal")
        xs.append(x); x += w
    # D_net 안에서 쓰이는 시간 = 식 (1)의 항
    ax.annotate("", xy=(0.2 + 4.1, 1.25), xytext=(0.2, 1.25), arrowprops=dict(arrowstyle="<->", color=ACCENT_TEXT, lw=1))
    ax.text(2.25, 0.95, r"$D_{\mathrm{net}}$ 내 소요 시간: $T_s+T_p+T_q+T_n$ (식 1)", ha="center", fontsize=9.5, color=ACCENT_TEXT)
    ax.text(5.0, 0.38, "속도가 높거나 정지선이 가까울수록 " + r"$D_{\mathrm{net}}$" + " 감소 → 마감 우선 처리, 기한 내 처리 불가 시 '확인 불가' 사전 회신",
            ha="center", va="center", fontsize=9.5, color=ACCENT_TEXT)
    save(fig, "fig6_timebar.png")


def fig_safelink():
    names = ["온 순서대로", "급한 순서대로", "막히면\n갈아타기", "항상 두 길", "ASK:\n나쁠 때만 두 길"]
    rate = [53.9, 92.1, 92.1, 98.1, 96.2]
    extra = [0, 0, 41.8, 436.4, 108.0]
    colors = [GRAY, GRAY, GRAY, GRAY, ORANGE]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(10, 2.9), gridspec_kw={"width_ratios": [1.15, 1]})
    b = a1.bar(names, rate, color=colors, width=0.62)
    for r, v in zip(b, rate):
        a1.text(r.get_x() + r.get_width() / 2, v + 1.5, f"{v}%", ha="center", fontsize=10, fontweight="bold")
    a1.set_ylim(0, 115); a1.set_title("급한 정보가 제때, 쓸 수 있게 도착한 비율", fontsize=10.5)
    b = a2.bar(names, extra, color=colors, width=0.62)
    for r, v in zip(b, extra):
        a2.text(r.get_x() + r.get_width() / 2, v + 10, f"{v:g}", ha="center", fontsize=10, fontweight="bold")
    a2.set_ylim(0, 520); a2.set_title("더 보낸 횟수 (한 번 실험에서, 평균)", fontsize=10.5)
    for a in (a1, a2):
        a.tick_params(axis="x", labelsize=8.5)
        for s in ["top", "right"]:
            a.spines[s].set_visible(False)
    fig.tight_layout()
    save(fig, "fig7_safelink.png")


def fig_start():
    fig, ax = plt.subplots(figsize=(10, 1.25))
    ax.set_xlim(0, 10); ax.set_ylim(0, 1.25); ax.axis("off")
    items = ["① 기지국 엣지 AI로\n서비스 개시", "② 질의 다발\n교차로 데이터 축적", "③ 질의 밀집 교차로\n우선 센서 설치", "④ 배송 로봇·무인 이송\n차량으로 확장"]
    w, gap = 2.15, 0.45
    for i, t in enumerate(items):
        x = 0.05 + i * (w + gap)
        box(ax, x, 0.15, w, 0.95, t, fc=NAVY if i == 0 else LIGHT, tc="white" if i == 0 else "black", fs=9.5)
        if i < 3:
            arrow(ax, x + w + 0.04, 0.62, x + w + gap - 0.04, 0.62)
    save(fig, "fig9_start.png")


def fig_sim_summary():
    """새 모의실험 세 가지를 한 그림에. 값은 sim/*/results 의 CSV에서 읽는다."""
    import csv
    sim = Path(__file__).resolve().parents[2] / "sim"
    rd = lambda p: list(csv.DictReader(open(p, encoding="utf-8-sig")))
    sel = {r["policy"]: float(r["miss_pct"]) for r in rd(sim / "selection/results/selection_summary.csv")}
    dl = {r["policy"]: float(r["on_time_pct"]) for r in rd(sim / "deadline/results/deadline_summary.csv")}
    su = rd(sim / "sumo_crossing/results/sumo_summary.csv")
    fig, axes = plt.subplots(1, 3, figsize=(12, 3.3), gridspec_kw={"width_ratios": [0.8, 1, 1.25]})
    # (가) 정보 고르기
    ax = axes[0]
    names, vals = ["모두 방송", "ASK"], [sel["bcast_all"], sel["ask"]]
    b = ax.bar(names, vals, color=[GRAY, NAVY], width=0.55)
    for r, v in zip(b, vals):
        ax.text(r.get_x() + r.get_width() / 2, v + 1, f"{v:.1f}%", ha="center", fontsize=10, fontweight="bold")
    ax.set_ylim(0, 45); ax.set_title("(가) 가려진 차가 꼭 받아야 할\n정보를 놓친 비율", fontsize=10)
    # (나) 마감시각
    ax = axes[1]
    keys = [("fifo", "온 순서"), ("edf_net", "통신만"), ("edf_ai", "AI만"), ("edf_both", "둘 다")]
    vals = [dl[k] for k, _ in keys]
    b = ax.bar([n for _, n in keys], vals, color=[GRAY, LIGHT_B, LIGHT_B, NAVY], width=0.6, edgecolor=GRAY, lw=0.5)
    for r, v in zip(b, vals):
        ax.text(r.get_x() + r.get_width() / 2, v + 0.3, f"{v:.1f}%", ha="center", fontsize=9.5, fontweight="bold")
    ax.set_ylim(88, 100); ax.set_title("(나) 마감 안에 답을 받은 비율\n(통신·AI 둘 다 붐빌 때)", fontsize=10)
    # (다) SUMO
    ax = axes[2]
    pol = [("fifo", "온 순서"), ("edf_both", "둘 다 마감 순서"), ("edf_admit", "+ 미리 거르기")]
    cols = [GRAY, ORANGE, NAVY]
    import numpy as _np
    x = _np.arange(2); w = 0.26
    for i, (k, lb) in enumerate(pol):
        ys = [float(next(r["extra_loss_veh_min"] for r in su if r["policy"] == k and r["ai_util"] == u)) for u in ("0.96", "1.04")]
        bars = ax.bar(x + (i - 1) * w, ys, w, color=cols[i], label=lb)
        for r, v in zip(bars, ys):
            ax.text(r.get_x() + r.get_width() / 2, v + 0.4, f"{v:.1f}", ha="center", fontsize=8.5)
    ax.set_xticks(x); ax.set_xticklabels(["처리량 가까이\n(이용률 0.96)", "처리량 넘음\n(이용률 1.04)"], fontsize=9)
    ax.set_title("(다) SUMO: 늦은 답으로 늘어난\n교통 손실 [차량·분]", fontsize=10)
    ax.legend(frameon=False, fontsize=8.5, loc="upper left")
    for a in axes:
        a.spines[["top", "right"]].set_visible(False)
        a.tick_params(axis="x", labelsize=9)
    fig.tight_layout()
    save(fig, "fig10_sim_summary.png")


LIGHT_B = "#c9d3df"

def fig_pipeline():
    """팀원 제안서 [그림1]과 같은 모양·색. '혼잡 예측' 칸만 '마감시각 계산'으로 바꿨다."""
    FB, FG, EC, AR = "#e9f2f8", "#e4f3ef", "#a9c3cf", "#2f6f7e"
    fig, ax = plt.subplots(figsize=(10, 2.55))
    ax.set_xlim(0, 10); ax.set_ylim(0, 2.55); ax.axis("off")
    items = [("현장 관측", "교차로 센서·차량", FB), ("정보 유효성", "AoI · 폐색 · TTC", FG),
             ("마감시각 계산", "제동 여유 → 답 시한", FB), ("전송 정책", "방송·개별·SafeLink", FG),
             ("차량 안전 판단", "검증 후 감속·정지", FB)]
    w, gap, x0 = 1.62, 0.43, 0.02
    for i, (t, s2, fc) in enumerate(items):
        x = x0 + i * (w + gap)
        ax.add_patch(FancyBboxPatch((x, 1.05), w, 1.2, boxstyle="round,pad=0.02,rounding_size=0.12", fc=fc, ec=EC, lw=1.2))
        ax.text(x + w / 2, 1.85, t, ha="center", va="center", fontsize=12)
        ax.text(x + w / 2, 1.38, s2, ha="center", va="center", fontsize=9, color="#444444")
        if i < 4:
            ax.add_patch(FancyArrowPatch((x + w + 0.05, 1.65), (x + w + gap - 0.05, 1.65), arrowstyle="-|>",
                                         mutation_scale=16, color=AR, lw=2.6))
    ax.add_patch(FancyBboxPatch((0.3, 0.12), 9.4, 0.58, boxstyle="round,pad=0.02,rounding_size=0.1", fc="#f6f9fb", ec="#cfdde5", lw=1))
    ax.text(5.0, 0.41, "원칙 : 관측 정보가 충분하면 직접 방송  |  셀룰러 필요 시 마감시각 기반 자원 배분  |  최종 판단은 차량",
            ha="center", va="center", fontsize=10)
    save(fig, "fig0_pipeline.png")


EQUATIONS = {
    "eq_e2e": r"$T_{\mathrm{E2E}} = T_s + T_p + T_q + T_n + T_v$",
    "eq_aoi": r"$\Delta_{ij}(t) = t - u_{ij}(t)$",
    "eq_ttc": r"$\mathrm{TTC} \approx \dfrac{d}{v_{\mathrm{rel}}} \quad (v_{\mathrm{rel}} > 0)$",
    "eq_valid": r"$\mathrm{Valid}_{ij} = S_j \wedge C_{ij} \wedge (\Delta_{ij} \leq \mathrm{TTL}_j)$",
    "eq_value": r"$V_{ij} = R_{ij}\,[\,\eta + (1-\eta)\,O_{ij}\,]\,N_{ij}\,U_{ij}$",
    "eq_dstop": r"$d_{\mathrm{stop}} = v\tau + \dfrac{v^2}{2a} + m$",
    "eq_dnet": r"$D_{\mathrm{net}} \approx \max\left(0,\ \dfrac{L - d_{\mathrm{stop}}}{v} - T_{\mathrm{verify}}\right)$",
    "eq_obj": r"$\min_{\pi}\ \ \alpha \sum_i P(T_i > D_i) + \gamma\, C(\pi)$",
}


def fig_equations():
    """수식을 그림으로 그린다. 문서에서 가운데에 놓는다."""
    plt.rcParams["mathtext.fontset"] = "stix"
    for name, tex in EQUATIONS.items():
        fig = plt.figure(figsize=(0.01, 0.01))
        fig.text(0, 0, tex, fontsize=15)
        fig.savefig(OUT / f"{name}.png", dpi=300, bbox_inches="tight", pad_inches=0.04, facecolor="white")
        plt.close(fig)
    plt.rcParams["mathtext.fontset"] = "dejavusans"


if __name__ == "__main__":
    fig_flow(); fig_incident(); fig_delay(); fig_intersection(); fig_timebar(); fig_safelink(); fig_start()
    fig_equations()
    fig_pipeline()
    fig_sim_summary()
    print("ok", sorted(p.name for p in OUT.glob("*.png")))
