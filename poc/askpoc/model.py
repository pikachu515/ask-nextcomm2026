"""차량 거동과 처리 시간 모델.

  정지거리   d_stop = v·τ + v²/(2a) + m
  응답 마감  D_net  = max(0, (L − d_stop)/v − T_verify)

D_net은 "지금부터 이 시간 안에 답이 와야 정지선 앞에 부드럽게 멈출 수 있다"는 뜻이다.
답이 없으면 차량은 D_net이 지난 시점에 제동을 시작한다.
"""
from __future__ import annotations

import math
import random
import zlib

TAU = 0.3          # 반응·작동 지연 [s]
A_DEC = 2.0        # 부드러운 감속도 [m/s²]
MARGIN = 2.0       # 안전 여유 거리 [m]
T_VERIFY = 0.05    # 차량이 답을 확인하는 시간 [s]
A_ACC = 1.5        # 다시 출발할 때 가속도 [m/s²]

D_MIN = 0.1        # 이보다 마감이 짧은 (v, L) 조합은 다시 뽑는다 (이미 멈출 수 없는 위치에서는 묻지 않음)
CREEP_MAX = 15 / 3.6   # 서행 통과 최고 속도 [m/s] (시속 15km)
CREEP_MIN = 2.5        # 이보다 느려야만 안전하면 서행하지 않고 정지 [m/s] (시속 9km)
EXIT_AFTER_M = 25.0    # 정지선을 지나 이 거리만큼 가면 화면에서 뺀다 [m]
STOPPED_WAIT_S = 1.5   # 마감이 지난 뒤(정지·서행 중) 다시 물을 때 쓰는 여유 시간 [s]


def stopping_distance(v: float) -> float:
    return v * TAU + v * v / (2 * A_DEC) + MARGIN


def response_deadline(v: float, L: float) -> float:
    return max(0.0, (L - stopping_distance(v)) / v - T_VERIFY)


def creep_speed(sight_m: float) -> float:
    """자기 센서로 보이는 거리(sight) 안에서 멈출 수 있는 가장 빠른 속도 (시속 15km 상한)."""
    room = sight_m - MARGIN
    if room <= 0:
        return 0.0
    vc = A_DEC * (-TAU + math.sqrt(TAU * TAU + 2 * room / A_DEC))
    return min(vc, CREEP_MAX)


def can_creep(sight_m: float) -> bool:
    return creep_speed(sight_m) >= CREEP_MIN


def ai_service_time(seed: int, qid: str, mean_s: float, cv: float) -> float:
    """질의마다 정해지는 AI 처리 시간 (로그정규).

    같은 시드면 두 방식이 같은 질의에 같은 처리 시간을 쓰도록 질의 번호로 난수를 정한다.
    """
    rng = random.Random(zlib.crc32(f"{seed}:{qid}".encode()))
    sig = math.sqrt(math.log(1 + cv * cv))
    mu = math.log(mean_s) - sig * sig / 2
    return rng.lognormvariate(mu, sig)
