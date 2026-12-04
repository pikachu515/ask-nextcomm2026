"""그림 10 (본선 v3): 저장소 결과 CSV에서 값을 읽는다. 실행: python fig10_v3.py"""
import csv
from pathlib import Path
import numpy as np
import make_figures as mf
plt = mf.plt
REPO = Path(__file__).resolve().parents[2] / "sim"   # 저장소의 sim/
rd = lambda p: list(csv.DictReader(open(p, encoding="utf-8-sig")))
sel = {r["policy"]: float(r["miss_pct"]) for r in rd(REPO / "selection/results/selection_summary.csv")}
sq = rd(REPO / "ns3_latency/results/deadline_small_query.csv")
su = rd(REPO / "ns3_latency/results/overload_sumo.csv")
fig, axes = plt.subplots(1, 3, figsize=(12, 3.3), gridspec_kw={"width_ratios": [0.8, 1.2, 1.0]})
ax = axes[0]
vals = [sel["bcast_all"], sel["ask"]]
b = ax.bar(["모두 방송", "ASK"], vals, color=[mf.GRAY, mf.NAVY], width=0.55)
for r, v in zip(b, vals):
    ax.text(r.get_x() + r.get_width() / 2, v + 1, f"{v:.1f}%", ha="center", fontsize=10, fontweight="bold")
ax.set_ylim(0, 45); ax.set_title("(가) 가려진 차가 꼭 받아야 할\n정보를 놓친 비율", fontsize=10)
ax = axes[1]
conds = [("L50", "평소 도심"), ("L95", "행사 혼잡"), ("CROWD", "인파 밀집")]
x = np.arange(3); w = 0.36
for i, (k, lb, c) in enumerate([("fifo", "온 순서", mf.GRAY), ("edf_both", "AI 마감 순서", mf.NAVY)]):
    ys = [float(next(r["on_time_pct"] for r in sq if r["condition"] == cd and r["size"] == "10KB" and r["policy"] == k)) for cd, _ in conds]
    bars = ax.bar(x + (i - 0.5) * w, ys, w, color=c, label=lb)
    for r, v in zip(bars, ys):
        ax.text(r.get_x() + r.get_width() / 2, v + 0.3, f"{v:.1f}", ha="center", fontsize=8.5)
ax.set_xticks(x); ax.set_xticklabels([n for _, n in conds], fontsize=9); ax.set_ylim(80, 100)
ax.set_title("(나) 마감 안에 답을 받은 비율 [%]\n(10KB 질의, ns-3 업로드 시간)", fontsize=10)
ax.legend(frameon=False, fontsize=8.5, loc="upper right")
ax = axes[2]
conds = [("L95", "행사 혼잡"), ("CROWD", "인파 밀집")]
x = np.arange(2)
for i, (k, lb, c) in enumerate([("fifo", "온 순서", mf.GRAY), ("edge_fallback", "엣지 단계적 대응", mf.NAVY)]):
    ys = [float(next(r["extra_loss_veh_min"] for r in su if r["condition"] == cd and r["policy"] == k)) for cd, _ in conds]
    bars = ax.bar(x + (i - 0.5) * w, ys, w, color=c, label=lb)
    for r, v in zip(bars, ys):
        ax.text(r.get_x() + r.get_width() / 2, v + 0.08, f"{v:.1f}", ha="center", fontsize=8.5)
ax.set_xticks(x); ax.set_xticklabels([n for _, n in conds], fontsize=9); ax.set_ylim(0, 4.3)
ax.set_title("(다) SUMO: AI 처리량 초과 시 늦은 답으로\n늘어난 교통 손실 [차량·분]", fontsize=10)
ax.legend(frameon=False, fontsize=8.5, loc="upper right")
for a in axes:
    a.spines[["top", "right"]].set_visible(False)
fig.tight_layout()
mf.save(fig, "fig10_sim_summary.png")
print("ok")
