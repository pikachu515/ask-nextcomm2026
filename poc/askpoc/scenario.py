"""시나리오(시간표) 읽기와 차량 생성 일정.

시나리오 파일(JSON)은 구간마다 다음을 정한다.
  - 차량 도착률(대/초)
  - 경로 A(기지국 경유)와 경로 B(직접통신)의 손상 상태: 지연, 흔들림, 손실, 끊김
  - 서버의 경로별 하향 전송 용량(건/초): 기지국이 이 서비스에 내주는 무선 자원을 흉내낸다

같은 시드와 같은 시나리오면 두 방식(기존·ASK)이 똑같은 차량(번호, 속도, 거리, 시야)을 받는다.
"""
from __future__ import annotations

import copy
import json
import random
from pathlib import Path

from . import model

POC_DIR = Path(__file__).resolve().parent.parent
DEFAULT_TIMELINE = POC_DIR / "config" / "timeline_default.json"

LINK_DEFAULTS = {"delay_ms": 10.0, "jitter_ms": 0.0, "loss": 0.0, "down": False, "dl_rate": 0.0}


def _resolve_link(spec, presets, path_name):
    if isinstance(spec, str):
        if spec not in presets:
            raise ValueError(f"시나리오: 경로 {path_name}의 프리셋 '{spec}'이 presets에 없습니다")
        spec = presets[spec]
    out = dict(LINK_DEFAULTS)
    out.update(spec or {})
    return out


def load_timeline(path=None) -> dict:
    """시나리오 파일을 읽고 프리셋 이름을 실제 값으로 풀어 둔다."""
    path = Path(path) if path else DEFAULT_TIMELINE
    with open(path, encoding="utf-8") as f:
        tl = json.load(f)
    return normalize_timeline(tl)


def normalize_timeline(tl: dict) -> dict:
    tl = copy.deepcopy(tl)
    presets = tl.get("presets", {})
    phases = sorted(tl["phases"], key=lambda p: p["t"])
    if not phases or phases[0]["t"] != 0:
        raise ValueError("시나리오: 첫 구간은 t=0에서 시작해야 합니다")
    for ph in phases:
        ph["A"] = _resolve_link(ph.get("A"), presets, "A")
        ph["B"] = _resolve_link(ph.get("B"), presets, "B")
        ph.setdefault("rate", 4.0)
        ph.setdefault("label", ph.get("key", ""))
        ph.setdefault("scene", "clear")
    tl["phases"] = phases
    tl.setdefault("seed", 20261204)
    tl.setdefault("duration_s", phases[-1]["t"] + 5)
    tl.setdefault("spawn_until_s", tl["duration_s"] - 1)
    tl.setdefault("grace_s", 6)
    tl.setdefault("server", {})
    tl["server"].setdefault("ai_mean_ms", 80)
    tl["server"].setdefault("ai_cv", 0.5)
    tl.setdefault("vehicle", {})
    tl["vehicle"].setdefault("sight_m", [2.0, 12.0])
    tl["vehicle"].setdefault("v_kmh", [30.0, 60.0])
    tl["vehicle"].setdefault("L_m", [40.0, 140.0])
    tl["vehicle"].setdefault("lanes", 6)
    return tl


def phase_index(tl: dict, t: float) -> int:
    idx = 0
    for i, ph in enumerate(tl["phases"]):
        if t >= ph["t"]:
            idx = i
    return idx


def phase_end(tl: dict, i: int) -> float:
    phases = tl["phases"]
    return phases[i + 1]["t"] if i + 1 < len(phases) else tl["duration_s"]


def generate_vehicles(tl: dict, seed: int | None = None) -> list[dict]:
    """구간별 도착률을 따르는 포아송 도착으로 차량 목록을 만든다."""
    seed = tl["seed"] if seed is None else seed
    rng = random.Random(seed)
    vcfg = tl["vehicle"]
    out = []
    t = 0.0
    n = 0
    until = tl["spawn_until_s"]
    for i, ph in enumerate(tl["phases"]):
        t_end = min(phase_end(tl, i), until)
        t = max(t, ph["t"])
        rate = float(ph["rate"])
        if rate <= 0 or t >= t_end:
            t = max(t, t_end)
            continue
        while True:
            t += rng.expovariate(rate)
            if t >= t_end:
                t = t_end  # 지수분포의 무기억성: 다음 구간은 경계에서 새로 시작
                break
            while True:
                v = rng.uniform(*vcfg["v_kmh"]) / 3.6
                L = rng.uniform(*vcfg["L_m"])
                D = model.response_deadline(v, L)
                if D >= model.D_MIN:
                    break
            n += 1
            out.append({
                "vid": f"V{n:03d}",
                "t": round(t, 4),
                "v": v,
                "L": L,
                "D": D,
                "sight": rng.uniform(*vcfg["sight_m"]),
                "lane": rng.randrange(int(vcfg["lanes"])),
                "phase": i,
            })
    return out
