"""엣지 전송 허가 실험용 요청 목록 만들기

deadline_sim.make_requests() 로 요청(도착 시각, 속도, 마감, AI 처리 시간)을 만들어 CSV로 저장한다.
ns-3 시나리오(ask-ns3-latency.cc --reqFile)가 이 파일을 읽으므로, 모든 방식이 같은 요청을 받는다.

열: t, ue, bytes, v, D, s_ai
  - ue    차량 단말 번호 (0~29). 시드 고정 난수로 고른다 (요청 생성 난수와 따로 씀)
  - bytes 질의 크기 [byte] (1 kB = 1000 B)

실행
  python gen_requests.py --seed 1 --lam 13 --size-kb 10 --out reqs/r_lam13_10kb_s1.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "deadline"))
import deadline_sim as ds  # noqa: E402

T_REQ = 32.0     # 요청을 만드는 구간 끝 [s] (= 측정 창 끝, 드레인 앞)
NUM_ASK_UE = 30


def make(seed: int, lam: float, size_kb: float, t_req: float = T_REQ):
    p = {**ds.PARAMS, "lam": lam, "T_sim": t_req}
    reqs = ds.make_requests(seed, p)
    ues = np.random.default_rng([seed, 30]).integers(0, NUM_ASK_UE, size=len(reqs))
    nbytes = int(round(size_kb * 1000))
    return [dict(t=r["t"], ue=int(u), bytes=nbytes, v=r["v"], D=r["D"], s_ai=r["s_ai"]) for r, u in zip(reqs, ues)]


def write(rows, out: Path):
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["t", "ue", "bytes", "v", "D", "s_ai"])
        for r in rows:
            w.writerow([f"{r['t']:.9f}", r["ue"], r["bytes"], f"{r['v']:.9f}", f"{r['D']:.9f}", f"{r['s_ai']:.9f}"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--lam", type=float, required=True)
    ap.add_argument("--size-kb", type=float, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--t-req", type=float, default=T_REQ, help="요청을 만드는 구간 끝 [s]")
    a = ap.parse_args()
    rows = make(a.seed, a.lam, a.size_kb, a.t_req)
    write(rows, a.out)
    print(f"{a.out}: 요청 {len(rows)}건")


if __name__ == "__main__":
    main()
