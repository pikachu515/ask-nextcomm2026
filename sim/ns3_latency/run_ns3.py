"""ns-3 5G-LENA 시나리오 일괄 실행

1) ask-ns3-latency.cc 를 ns-3 의 scratch/ 에 복사해 빌드한다.
2) L0 셀 용량: 배경 단말이 업링크·다운링크를 포화시켜 최대 처리량을 잰다 (시드 10개 평균).
3) 부하 조건(L0, L50, L80, L95, CROWD, CROWD+QoS)을 시드별로 돌린다.

시드별 원자료는 runs/ 에 쌓이며 저장소에 넣지 않는다 (.gitignore).

실행
  python run_ns3.py --ns3-dir ~/ns-3-dev --jobs 12
  python run_ns3.py --ns3-dir ~/ns-3-dev --only L50 --seeds 2   # 빠른 확인
  python run_ns3.py --ns3-dir ~/ns-3-dev --sizes-kb 30 --only L0 L50 L95 CROWD   # 사진 크기 30KB
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"

SIM_TIME = 32.0     # 측정 창 끝 [s]
WARMUP = 2.0        # 앞 2초 제외
DRAIN = 3.0         # 창이 끝난 뒤 남은 패킷을 받는 시간 [s]
NUM_BG = 20         # L 조건 배경 단말 수
CROWD_UE = 300      # 인파 밀집 배경 단말 수
CROWD_FACTOR = 1.3  # 인파 밀집 배경 업링크 요청 = L0 셀 업링크 용량 × 이 값
CROWD_DL_FRAC = 0.3 # 인파 밀집 배경 다운링크 = L0 셀 다운링크 용량 × 이 값 (업링크 위주)

LOADS = {"L0": 0.0, "L50": 0.5, "L80": 0.8, "L95": 0.95}
CONDITIONS = ["L0", "L50", "L80", "L95", "CROWD", "CROWD+QoS"]
# 대조 조건: QoS 스케줄러만 쓰고 ASK 는 배경과 같은 등급(5QI 9). 스케줄러 효과와 등급 효과를 나눠 보려고 둔다
CONTROLS = ["L0+QoSsched", "CROWD+QoSsched"]


def binary(ns3: Path) -> Path:
    cands = sorted((ns3 / "build" / "scratch").glob("ns3.*-ask-ns3-latency-*"))
    if not cands:
        raise SystemExit("빌드된 ask-ns3-latency 가 없습니다")
    return cands[0]


def build(ns3: Path):
    shutil.copy(HERE / "ask-ns3-latency.cc", ns3 / "scratch" / "ask-ns3-latency.cc")
    subprocess.run(["./ns3", "build", "scratch/ask-ns3-latency"], cwd=ns3, check=True)


def run_one(b: Path, tag: str, args: list[str]):
    meta = RUNS / f"{tag}_meta.csv"
    if meta.exists():
        return tag, "skip"
    cmd = [str(b), f"--tag={tag}", f"--outDir={RUNS}", f"--simTime={SIM_TIME}",
           f"--warmup={WARMUP}", *args]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return tag, f"FAIL {r.returncode} {r.stderr[-300:]}"
    return tag, r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "ok"


def read_meta(tag: str) -> dict:
    with open(RUNS / f"{tag}_meta.csv", encoding="utf-8") as f:
        return {row["key"]: row["value"] for row in csv.DictReader(f)}


def tag_of(cond: str, seed: int, sizes: str | None = None) -> str:
    pre = f"S{sizes.replace(',', '-')}_" if sizes else ""
    return f"{pre}{cond.replace('+', '_')}_s{seed}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ns3-dir", required=True, type=Path)
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--only", nargs="*", default=None, help="돌릴 조건만 (기본: 전부)")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--sizes-kb", default=None, help="사진 크기 [kB], 쉼표로 구분. 기본(없음)은 100,200,300")
    ap.add_argument("--binary", type=Path, default=None, help="빌드된 실행 파일을 직접 지정")
    a = ap.parse_args()
    ns3 = a.ns3_dir.expanduser().resolve()
    RUNS.mkdir(exist_ok=True)
    if not a.no_build:
        build(ns3)
    b = a.binary.resolve() if a.binary else binary(ns3)
    seeds = list(range(1, a.seeds + 1))

    with ThreadPoolExecutor(a.jobs) as ex:
        # 1) L0 셀 용량 (배경 단말 NUM_BG 대 포화)
        jobs = [ex.submit(run_one, b, f"cap_s{s}", ["--mode=capacity", f"--numBgUe={NUM_BG}",
                                                     "--drain=0", f"--seed={s}"]) for s in seeds]
        for j in jobs:
            print(*j.result())
        caps = [read_meta(f"cap_s{s}") for s in seeds]
        cap_ul = sum(float(m["bg_ul_rx_mbps"]) for m in caps) / len(caps)
        cap_dl = sum(float(m["bg_dl_rx_mbps"]) for m in caps) / len(caps)
        (RUNS / "capacity.json").write_text(json.dumps(
            {"cell_capacity_ul_mbps": cap_ul, "cell_capacity_dl_mbps": cap_dl, "seeds": seeds,
             "num_bg_ue": NUM_BG}, indent=2))
        print(f"셀 용량 (시드 {len(seeds)}개 평균): UL {cap_ul:.1f} Mbit/s, DL {cap_dl:.1f} Mbit/s")

        # 2) 부하 조건
        conds = a.only or (CONDITIONS + CONTROLS)
        conds = sorted(conds, key=lambda c: not c.startswith("CROWD"))  # 오래 걸리는 조건부터
        jobs = []
        for cond in conds:
            for s in seeds:
                base = cond.split("+")[0]
                if base in LOADS:
                    f = LOADS[base]
                    args = [f"--numBgUe={NUM_BG}", f"--bgUlMbps={f * cap_ul:.3f}",
                            f"--bgDlMbps={f * cap_dl:.3f}"]
                else:
                    args = [f"--numBgUe={CROWD_UE}", "--crowd=1",
                            f"--crowdUlMbps={CROWD_FACTOR * cap_ul:.3f}",
                            f"--bgDlMbps={CROWD_DL_FRAC * cap_dl:.3f}"]
                if cond.endswith("+QoS"):
                    args.append("--qos=1")
                elif cond.endswith("+QoSsched"):
                    args += ["--qos=1", "--dedicated=0"]
                args += [f"--drain={DRAIN}", f"--seed={s}"]
                if a.sizes_kb:
                    args.append(f"--sizesKb={a.sizes_kb}")
                jobs.append(ex.submit(run_one, b, tag_of(cond, s, a.sizes_kb), args))
        for j in jobs:
            print(*j.result(), flush=True)


if __name__ == "__main__":
    main()
