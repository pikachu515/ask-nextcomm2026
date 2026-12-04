"""엣지 전송 허가 실험 일괄 실행 (ns-3 5G-LENA)

조건(L50, L95, CROWD) × 질의 크기(10KB, 30KB) × 도착률(초당 11·13건) × 네트워크 모드 × 시드를 돌린다.
네트워크 모드: immediate(질의 즉시 업로드), notify(사전 알림 후 바로 허가), grant_k4, grant_k2(마감 순 허가, 동시 업로드 상한).

1) gen_requests.py 로 요청 목록을 만든다 (시드·도착률·크기별 하나, 모든 모드가 같은 파일을 씀).
2) ask-ns3-latency.cc 를 ns-3 의 scratch/ 에 복사해 빌드한다.
3) 배경 부하는 run_ns3.py 와 같다. 셀 용량은 기존 측정값(results/ns3_fitted_params.json)을 쓴다.
4) 엣지의 예상 업로드 시간 처음 값과 예상 답 시간은 results/size_sweep_summary.csv 의 같은 조건·크기 중앙값이다.

원자료는 runs/grant/ 에 쌓이며 저장소에 넣지 않는다 (.gitignore).

실행
  python run_grant.py --ns3-dir ~/ns-3-dev --jobs 12
  python run_grant.py --ns3-dir ~/ns-3-dev --only L50 --sizes 10 --lams 13 --seeds 1   # 짧은 확인
  python run_grant.py --ns3-dir ~/ns-3-dev --sim-time 122 --only L95 CROWD --sizes 10 --lams 13   # 긴 창 (120초)

긴 창(--sim-time 이 32가 아님)은 파일 이름 앞에 W<sim-time>_ 을 붙여 기본 실행과 섞이지 않게 한다.
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gen_requests
import run_ns3

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs" / "grant"
REQS = RUNS / "reqs"

CONDS = ["L50", "L95", "CROWD"]
SIZES = [10, 30]
LAMS = [11, 13]
MODES = ["immediate", "notify", "grant_k4", "grant_k2"]
SIZE_KEY = {10: "10KB", 30: "30KB"}


def win_prefix(sim_time: float) -> str:
    return "" if sim_time == run_ns3.SIM_TIME else f"W{sim_time:g}_"


def req_path(lam: int, size: int, seed: int, sim_time: float = run_ns3.SIM_TIME) -> Path:
    return REQS / f"{win_prefix(sim_time)}lam{lam}_{size}kb_s{seed}.csv"


def tag_of(cond: str, size: int, lam: int, mode: str, seed: int, sim_time: float = run_ns3.SIM_TIME) -> str:
    return f"{win_prefix(sim_time)}G_{cond}_{size}kb_lam{lam}_{mode}_s{seed}"


def estimates():
    rows = {}
    with open(HERE / "results" / "size_sweep_summary.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows[(r["size"], r["condition"])] = (float(r["upload_p50_s"]), float(r["dl_p50_ms"]) / 1000)
    return rows


def run_one(b: Path, tag: str, args: list[str], sim_time: float = run_ns3.SIM_TIME):
    if (RUNS / f"{tag}_grant.csv").exists():
        return tag, "skip"
    cmd = [str(b), f"--tag={tag}", f"--outDir={RUNS}", f"--simTime={sim_time}",
           f"--warmup={run_ns3.WARMUP}", f"--drain={run_ns3.DRAIN}", *args]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return tag, f"FAIL {r.returncode} {r.stderr[-300:]}"
    return tag, r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "ok"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ns3-dir", required=True, type=Path)
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--only", nargs="*", default=CONDS, help="셀 상태 (L0 은 확인용)")
    ap.add_argument("--sizes", nargs="*", type=int, default=SIZES)
    ap.add_argument("--lams", nargs="*", type=int, default=LAMS)
    ap.add_argument("--modes", nargs="*", default=MODES)
    ap.add_argument("--seeds", nargs="*", type=int, default=[1, 2, 3, 4, 5])
    ap.add_argument("--crowd-seeds", nargs="*", type=int, default=None, help="CROWD 만 시드를 따로 줄 때")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--sim-time", type=float, default=run_ns3.SIM_TIME, help="측정 창 끝 [s] (요청도 이때까지 만듦)")
    a = ap.parse_args()
    T = a.sim_time
    ns3 = a.ns3_dir.expanduser().resolve()
    RUNS.mkdir(parents=True, exist_ok=True)
    if not a.no_build:
        run_ns3.build(ns3)
    b = run_ns3.binary(ns3)
    fit = json.loads((HERE / "results" / "ns3_fitted_params.json").read_text(encoding="utf-8"))
    cap_ul, cap_dl = fit["cell_capacity_ul_mbps"], fit["cell_capacity_dl_mbps"]
    est = estimates()

    for lam in a.lams:
        for size in a.sizes:
            for seed in sorted(set(a.seeds) | set(a.crowd_seeds or [])):
                p = req_path(lam, size, seed, T)
                if not p.exists():
                    gen_requests.write(gen_requests.make(seed, lam, size, T), p)

    jobs = []
    conds = sorted(a.only, key=lambda c: not c.startswith("CROWD"))  # 오래 걸리는 조건부터
    with ThreadPoolExecutor(a.jobs) as ex:
        for cond in conds:
            seeds = a.crowd_seeds if (cond == "CROWD" and a.crowd_seeds) else a.seeds
            if cond in run_ns3.LOADS:
                f = run_ns3.LOADS[cond]
                bg = [f"--numBgUe={run_ns3.NUM_BG}", f"--bgUlMbps={f * cap_ul:.3f}", f"--bgDlMbps={f * cap_dl:.3f}"]
            else:
                bg = [f"--numBgUe={run_ns3.CROWD_UE}", "--crowd=1",
                      f"--crowdUlMbps={run_ns3.CROWD_FACTOR * cap_ul:.3f}",
                      f"--bgDlMbps={run_ns3.CROWD_DL_FRAC * cap_dl:.3f}"]
            for size in a.sizes:
                ul0, dl0 = est[(SIZE_KEY[size], cond)]
                for lam in a.lams:
                    for mode in a.modes:
                        for seed in seeds:
                            args = [*bg, f"--seed={seed}", f"--lam={lam}", f"--netMode={mode}",
                                    f"--reqFile={req_path(lam, size, seed, T)}", f"--estUl0={ul0}", f"--estDl={dl0}"]
                            jobs.append(ex.submit(run_one, b, tag_of(cond, size, lam, mode, seed, T), args, T))
        for j in jobs:
            print(*j.result(), flush=True)


if __name__ == "__main__":
    main()
