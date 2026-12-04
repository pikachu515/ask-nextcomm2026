"""엣지 전송 허가 실험 평가

run_grant.py 의 원자료(runs/grant/<tag>_grant.csv)와 요청 목록으로 deadline_sim.evaluate() 를 부른다.

방식
  fifo, ai_edf, ai_edf_gate  immediate 모드의 업로드 끝 시각으로 deadline_sim.run() 의 AI 줄만 돌린다
                             (apply_small_query.shifted() 와 같은 방식: 업로드는 지연으로만 넣고 net="fifo").
                             ai_edf_gate 는 edge_only_check.py 의 edge_fallback 과 같은 규칙 (fallback + edge_only).
                             답 다운링크 시간은 같은 실행의 답 패킷 지연 표본(_dl.csv)에서 뽑는다.
  notify_gate                notify 모드 (ns-3 안에서 허가·AI 줄·답까지 돌림)
  grant_k4, grant_k2         grant_k4, grant_k2 모드

done[i]
  답 → (답 도착, False), 축약 → (축약 응답 도착, "coarse"), 업로드·답 미완료 → (마감, True)
  축약 응답은 모든 방식에서 "조회 0.02초 + 실제 다운링크 지연" 뒤 도착한다.

집계 대상 (모든 방식에 같게 적용)
  - 워밍업 2초 이후 요청 (t >= 2)
  - 마감 + v/a 가 시뮬레이션 끝(32 + 드레인 3 = 35초) 안인 요청. 드레인이 3초뿐이라 마감이 늦은 요청은
    결과가 잘려(답이 35초 뒤에 올 수 있음) 미완료로 잘못 셀 수 있기 때문이다. 요청 속성만으로 고르므로 방식과 무관하다.
  - deadline_sim.evaluate() 가 처음부터 마감이 거의 없는 차(D <= 0.1)를 따로 뺀다.
  모든 방식에서 35초 뒤에 도착하는 답은 미완료로 본다.

결과: results/grant_summary.csv, results/grant_check.csv (--check), results/fig5_grant.png

실행
  python analyze_grant.py --check   # 단계 2 확인표 (L50·L0, 10KB, 초당 13건, 시드 1)
  python analyze_grant.py           # 전체
  python analyze_grant.py --sim-time 122   # 긴 창 (120초). 결과 파일 이름 끝에 _w122
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

import numpy as np
from scipy.stats import t as tdist

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "deadline"))
import deadline_sim as ds  # noqa: E402
import run_grant as rg  # noqa: E402

SIM_T = rg.run_ns3.SIM_TIME                 # 측정 창 끝 [s]. --sim-time 으로 바꿈
T_END = SIM_T + rg.run_ns3.DRAIN            # 시뮬레이션 끝 [s]
WARMUP = 2.0
POLICIES = [("fifo", "온 순서대로", "immediate"),
            ("ai_edf", "AI만 마감 순서", "immediate"),
            ("ai_edf_gate", "AI 마감 순서 + 단계적 대응 (엣지가 AI 줄만 볼 때)", "immediate"),
            ("notify_gate", "사전 알림 + 미리 거르기 (허가 순서 없음)", "notify"),
            ("grant_k4", "전송 허가 (동시 업로드 4대)", "grant_k4"),
            ("grant_k2", "전송 허가 (동시 업로드 2대)", "grant_k2")]
IMM_FLAGS = {"fifo": dict(net="fifo", ai="fifo", admit=False),
             "ai_edf": dict(net="fifo", ai="edf", admit=False),
             "ai_edf_gate": dict(net="fifo", ai="edf", admit=False, fallback=True, edge_only=True)}
COND_KO = {"L0": "빈 셀", "L50": "평소 도심", "L95": "행사 혼잡", "CROWD": "인파 밀집"}


def read_csv(path: Path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fl(x):
    return float(x) if x not in ("", None) else -1.0


def load_reqs(lam, size, seed, p):
    reqs = []
    for r in read_csv(rg.req_path(lam, size, seed, SIM_T)):
        t, D = float(r["t"]), float(r["D"])
        reqs.append(dict(t=t, v=float(r["v"]), D=D, dl=t + D, s_ai=float(r["s_ai"]), ue=int(r["ue"])))
    return ds.attach_coarse(reqs, seed)


def population(reqs, p):
    return [i for i, r in enumerate(reqs) if r["t"] >= WARMUP and r["dl"] + r["v"] / p["a"] <= T_END]


def dl_samples(tag):
    """같은 실행의 답 패킷(300B) 지연 표본. 잃은 패킷은 NaN"""
    out = []
    for r in read_csv(rg.RUNS / f"{tag}_dl.csv"):
        out.append(float(r["t_rx"]) - float(r["t_tx"]) if float(r["t_rx"]) >= 0 else math.nan)
    return np.array(out)


def done_immediate(reqs, rec, samples, p, k, seed):
    p_dl = float(np.nanmedian(samples))
    pp = dict(p, dl=p_dl)
    rng = np.random.default_rng([seed, 5151])
    dlx = samples[rng.integers(0, len(samples), size=len(reqs))]
    sreqs, idx, done = [], [], [None] * len(reqs)
    for i, r in enumerate(reqs):
        te = fl(rec[i]["t_upl_end"])
        if te < 0:
            done[i] = (r["dl"], True)
            continue
        sreqs.append(dict(r, t=te, D=r["dl"] - te, s_ul=1e-6))
        idx.append(i)
    done_s = ds.run(sreqs, pp, **IMM_FLAGS[k]) if sreqs else []
    for j, i in enumerate(idx):
        t_done, ref = done_s[j]
        if ref is True:
            done[i] = (reqs[i]["dl"], True)
            continue
        # 답: AI 끝 + 뽑은 다운링크 지연. 축약: 판단 + 조회(coarse_lat) + 뽑은 다운링크 지연 (ns-3 모드와 같음)
        base = t_done if ref == "coarse" else t_done - p_dl
        x = dlx[i]
        if math.isnan(x) or base + x > T_END:
            done[i] = (reqs[i]["dl"], True)
        else:
            done[i] = (base + x, ref)
    return done


def done_ns3(reqs, rec):
    done = []
    for i, r in enumerate(reqs):
        o = rec[i]["outcome"]
        if o == "answer":
            done.append((float(rec[i]["t_reply_rx"]), False))
        elif o == "coarse":
            done.append((float(rec[i]["t_reply_rx"]), "coarse"))
        else:
            done.append((r["dl"], True))
    return done


def upload_unfinished(rec, sel, mode):
    """집계 대상 가운데 업로드가 끝나지 않은 비율 [%] (허가 전에 축약 응답으로 빠진 요청은 업로드할 일이 없으므로 뺌)"""
    n = bad = 0
    for i in sel:
        r = rec[i]
        if mode != "immediate" and r["coarse_at"] == "pregrant":
            continue
        n += 1
        bad += fl(r["t_upl_end"]) < 0
    return 100 * bad / max(1, n)


def grant_delays(rec, sel):
    """사전 알림 송신(요청 시각) → 허가 도착, 그리고 사전 알림·허가 각각의 무선 지연 [ms]"""
    tot, ntf, grt, wait = [], [], [], []
    for i in sel:
        r = rec[i]
        if fl(r["t_notify_rx"]) >= 0:
            ntf.append(fl(r["t_notify_rx"]) - fl(r["t_req"]))
        if fl(r["t_grant_rx"]) >= 0:
            tot.append(fl(r["t_grant_rx"]) - fl(r["t_req"]))
            grt.append(fl(r["t_grant_rx"]) - fl(r["t_grant_tx"]))
            wait.append(fl(r["t_grant_tx"]) - fl(r["t_notify_rx"]))
    pc = lambda a, q: float(np.percentile(a, q)) * 1000 if a else math.nan  # noqa: E731
    return dict(grant_p50_ms=pc(tot, 50), grant_p95_ms=pc(tot, 95), notify_p50_ms=pc(ntf, 50),
                notify_p95_ms=pc(ntf, 95), grant_dl_p50_ms=pc(grt, 50), grant_dl_p95_ms=pc(grt, 95),
                grant_wait_p50_ms=pc(wait, 50), grant_wait_p95_ms=pc(wait, 95))


def eval_run(cond, size, lam, seed, k, mode):
    p = dict(ds.PARAMS, lam=float(lam))
    reqs = load_reqs(lam, size, seed, p)
    tag = rg.tag_of(cond, size, lam, mode, seed, SIM_T)
    rec = read_csv(rg.RUNS / f"{tag}_grant.csv")
    assert len(rec) == len(reqs) and all(int(r["id"]) == i for i, r in enumerate(rec)), tag
    if mode == "immediate":
        done = done_immediate(reqs, rec, dl_samples(tag), p, k, seed)
    else:
        done = done_ns3(reqs, rec)
    sel = population(reqs, p)
    m = ds.evaluate([reqs[i] for i in sel], [done[i] for i in sel], p)
    m["upload_unfinished_pct"] = upload_unfinished(rec, sel, mode)
    m.update(grant_delays(rec, sel) if mode != "immediate" else {})
    m["n_eval"] = len(sel)
    m["n_total"] = len(reqs)
    return m, reqs, rec, done, sel


def mean_ci(v):
    v = np.asarray([x for x in v if not math.isnan(x)], float)
    if v.size == 0:
        return math.nan, math.nan
    if v.size == 1:
        return float(v.mean()), 0.0
    return float(v.mean()), float(tdist.ppf(0.975, v.size - 1) * v.std(ddof=1) / math.sqrt(v.size))


# ---------- 단계 2 확인 ----------
def max_concurrent(rec):
    ev = []
    for r in rec:
        g = fl(r["t_grant_tx"])
        if g < 0:
            continue
        ends = [x for x in (fl(r["t_upl_end"]), fl(r["t_slot_free"])) if x >= 0]
        e = min(ends) if ends else math.inf
        ev += [(g, 1), (e, -1)]
    ev.sort(key=lambda x: (x[0], x[1]))   # 같은 시각이면 끝(-1)을 먼저
    cur = best = 0
    for _, d in ev:
        cur += d
        best = max(best, cur)
    return best


def edf_violations(rec):
    """결정(허가 또는 허가 전 축약) 시점에 이미 사전 알림이 와서 기다리던 요청 가운데
    마감이 더 이른데도 나중에 결정된 요청이 있으면 위반으로 센다"""
    dec = [(fl(r["t_decide"]), float(r["dl"]), int(r["id"]), fl(r["t_notify_rx"])) for r in rec]
    viol = checked = 0
    for td, d, i, _ in dec:
        if td < 0:
            continue
        checked += 1
        for td2, d2, j, tn2 in dec:
            if j != i and 0 <= tn2 < td and (td2 < 0 or td2 > td) and d2 < d:
                viol += 1
                break
    return viol, checked


def check():
    rows = []
    sweep = {}
    with open(HERE / "results" / "size_sweep_summary.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            sweep[(r["size"], r["condition"])] = r
    for cond in ("L50", "L0"):
        size, lam, seed = 10, 13, 1
        imm = read_csv(rg.RUNS / f"{rg.tag_of(cond, size, lam, 'immediate', seed)}_grant.csv")
        up = [fl(r["t_upl_end"]) - fl(r["t_upl_start"]) for r in imm if fl(r["t_req"]) >= WARMUP and fl(r["t_upl_end"]) >= 0]
        ref = sweep[("10KB", cond)]
        print(f"\n[{cond} 10KB 초당 {lam}건 시드 {seed}]")
        print(f"  2) immediate 업로드 중앙값 {np.median(up):.4f}s  (size_sweep {cond} 10KB: "
              f"{float(ref['upload_p50_s']):.4f} ± {float(ref['upload_p50_s_ci95']):.4f}s)")
        rows.append(dict(cond=cond, item="immediate_upload_p50_s", value=round(float(np.median(up)), 4),
                         ref=f"{float(ref['upload_p50_s']):.4f}±{float(ref['upload_p50_s_ci95']):.4f}"))
        for mode in rg.MODES:
            rec = read_csv(rg.RUNS / f"{rg.tag_of(cond, size, lam, mode, seed)}_grant.csv")
            outs = [r["outcome"] for r in rec]
            ok_one = len(rec) == len({r["id"] for r in rec}) and all(
                o in ("answer", "coarse", "unfinished", "uploaded") for o in outs)
            line = f"  {mode:10s} 요청 {len(rec)}  결과 하나씩: {'예' if ok_one else '아니오'}"
            rows.append(dict(cond=cond, item=f"{mode}_one_outcome", value=ok_one, ref=""))
            if mode != "immediate":
                mc = max_concurrent(rec)
                v, n = edf_violations(rec)
                d = grant_delays(rec, [i for i, r in enumerate(rec) if fl(r["t_req"]) >= WARMUP])
                line += (f"  최대 동시 업로드 {mc}  마감 순 위반 {v}/{n}"
                         f"  알림 {d['notify_p50_ms']:.1f}/{d['notify_p95_ms']:.1f}ms"
                         f"  허가 무선 {d['grant_dl_p50_ms']:.1f}/{d['grant_dl_p95_ms']:.1f}ms"
                         f"  알림→허가 도착 {d['grant_p50_ms']:.1f}/{d['grant_p95_ms']:.1f}ms (p50/p95)")
                rows += [dict(cond=cond, item=f"{mode}_max_concurrent", value=mc, ref=""),
                         dict(cond=cond, item=f"{mode}_edf_violations", value=f"{v}/{n}", ref="")]
                rows += [dict(cond=cond, item=f"{mode}_{kk}", value=round(vv, 2), ref="") for kk, vv in d.items()]
            print(line)
        print("  방식별 (시드 1, 집계 대상 기준):")
        for k, label, mode in POLICIES:
            m, *_ = eval_run(cond, size, lam, seed, k, mode)
            print(f"    {k:12s} 마감 안 {m['on_time_pct']:6.2f}%  손실 {m['lost_s_mean']:6.3f}s  완전 정지 {m['stopped_pct']:5.2f}%"
                  f"  축약 {m['coarse_pct']:5.2f}%  업로드 미완료 {m['upload_unfinished_pct']:5.2f}%  (집계 {m['n_eval']}/{m['n_total']})")
            rows.append(dict(cond=cond, item=f"{k}_on_time_pct", value=round(m["on_time_pct"], 2), ref=""))
            rows.append(dict(cond=cond, item=f"{k}_lost_s_mean", value=round(m["lost_s_mean"], 3), ref=""))
    with open(HERE / "results" / "grant_check.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["cond", "item", "value", "ref"])
        w.writeheader()
        w.writerows(rows)


# ---------- 전체 ----------
METRICS = ["on_time_pct", "lost_s_mean", "stopped_pct", "coarse_pct", "upload_unfinished_pct",
           "grant_p50_ms", "grant_p95_ms", "notify_p50_ms", "notify_p95_ms", "grant_dl_p50_ms", "grant_dl_p95_ms",
           "grant_wait_p50_ms", "grant_wait_p95_ms"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--sim-time", type=float, default=rg.run_ns3.SIM_TIME)
    a = ap.parse_args()
    global SIM_T, T_END
    SIM_T, T_END = a.sim_time, a.sim_time + rg.run_ns3.DRAIN
    suffix = "" if SIM_T == rg.run_ns3.SIM_TIME else f"_w{SIM_T:g}"
    if a.check:
        check()
        return
    rows = []
    for cond in rg.CONDS:
        for size in rg.SIZES:
            for lam in rg.LAMS:
                for k, label, mode in POLICIES:
                    res, seeds = [], []
                    for seed in range(1, 11):
                        if not (rg.RUNS / f"{rg.tag_of(cond, size, lam, mode, seed, SIM_T)}_grant.csv").exists():
                            continue
                        res.append(eval_run(cond, size, lam, seed, k, mode)[0])
                        seeds.append(seed)
                    if not res:
                        continue
                    row = dict(condition=cond, condition_ko=COND_KO[cond], size_kb=size, lam=lam,
                               ai_util=round(lam * ds.PARAMS["ai_mean"], 2), policy=k, label=label,
                               n_seeds=len(res), seeds=" ".join(map(str, seeds)),
                               n_eval_mean=round(float(np.mean([x["n_eval"] for x in res])), 1))
                    for mname in METRICS:
                        mu, h = mean_ci([x.get(mname, math.nan) for x in res])
                        nd = 3 if mname == "lost_s_mean" else 2
                        row[mname] = round(mu, nd) if not math.isnan(mu) else ""
                        row[mname + "_ci95"] = round(h, nd) if not math.isnan(h) else ""
                    rows.append(row)
                    print(f"{cond:6s} {size:2d}KB 초당 {lam}건 {k:12s} 시드 {len(res)}  마감 안 {row['on_time_pct']:6.2f}±{row['on_time_pct_ci95']:<5}"
                          f" 손실 {row['lost_s_mean']:6.3f}±{row['lost_s_mean_ci95']:<6} 완전 정지 {row['stopped_pct']:5.2f}%"
                          f" 축약 {row['coarse_pct']:5.2f}% 미완료 {row['upload_unfinished_pct']:5.2f}%", flush=True)
    with open(HERE / "results" / f"grant_summary{suffix}.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    plot(rows, suffix)


def plot(rows, suffix=""):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ds.set_font()
    for fam in ("Noto Sans CJK KR", "NanumGothic"):
        if any(fam in f.name for f in matplotlib.font_manager.fontManager.ttflist) and \
                plt.rcParams["font.family"] == ["sans-serif"]:
            plt.rcParams["font.family"] = fam
    colors = {"fifo": "#9aa3ad", "ai_edf": "#7d8fa6", "ai_edf_gate": "#3f6c9b", "notify_gate": "#a8551b",
              "grant_k4": "#0f766e", "grant_k2": "#14284b"}
    conds = [c for c in rg.CONDS if any(r["condition"] == c for r in rows)]
    sizes = [z for z in rg.SIZES if any(r["size_kb"] == z for r in rows)]
    lams = sorted({r["lam"] for r in rows})
    lam_on = 11 if 11 in lams else lams[0]   # 마감 안 응답 비율은 초당 11건 기준 (없으면 있는 도착률)
    panels = [(m, t, l) for m, t, l in (
        ("lost_s_mean", "차량당 잃은 시간 [초] · 초당 13건 (AI 이용률 1.04)", 13),
        ("on_time_pct", f"마감 안에 답을 받은 비율 [%] · 초당 {lam_on}건 (AI 이용률 {lam_on * ds.PARAMS['ai_mean']:.2f})",
         lam_on)) if l in lams]
    fig, axes = plt.subplots(len(panels), len(sizes), figsize=(6.5 * len(sizes), 3.8 * len(panels)), squeeze=False)
    x = np.arange(len(conds))
    w = 0.13
    for col, size in enumerate(sizes):
        for row_i, (metric, title, lam) in enumerate(panels):
            ax = axes[row_i, col]
            for j, (k, label, _) in enumerate(POLICIES):
                ys, es = [], []
                for c in conds:
                    r = next((r for r in rows if r["condition"] == c and r["size_kb"] == size and r["lam"] == lam
                              and r["policy"] == k), None)
                    ys.append(r[metric] if r else np.nan)
                    es.append(r[metric + "_ci95"] if r else 0)
                ax.bar(x + (j - 2.5) * w, ys, w, yerr=es, color=colors[k], label=label, capsize=2,
                       error_kw=dict(lw=0.8))
            ax.set_xticks(x, [COND_KO[c] for c in conds])
            ax.set_title(f"질의 {size}KB · {title}", fontsize=10)
            ax.spines[["top", "right"]].set_visible(False)
            if metric == "on_time_pct":
                ax.set_ylim(0, 105)
    axes[0, 0].legend(frameon=False, fontsize=8, loc="upper left")
    win = f"요청 {SIM_T - WARMUP:g}초 집계"
    fig.suptitle(f"엣지 전송 허가 (ns-3 5G-LENA 단일 셀, {win})\n시드 평균 ± 95% 신뢰구간, 시뮬레이션 값 기준", fontsize=11)
    fig.tight_layout()
    fig.savefig(HERE / "results" / f"fig5_grant{suffix}.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    main()
