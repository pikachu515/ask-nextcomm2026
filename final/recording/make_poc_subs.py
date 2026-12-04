"""record_poc.py 로 녹화한 폴더에 자막을 입힌다.

자막 시각은 timing.json(영상 기준 시나리오 시작·결과 집계 시각)과 시나리오 구간에서 계산하고,
결과 숫자는 그 실행의 summary.json 에서 읽는다. 손으로 넣는 숫자는 없다.

사용법
  python make_poc_subs.py <녹화 폴더> <poc 폴더>
출력: 자막.ass, 자막.mp4
"""
import json, subprocess, sys
from pathlib import Path

OUT, POC = Path(sys.argv[1]), Path(sys.argv[2])
tm = json.loads((OUT / "timing.json").read_text(encoding="utf-8"))
res = Path(tm["results_dir"]); res = res if res.is_absolute() else POC / res
sm = json.loads((res / "summary.json").read_text(encoding="utf-8"))
tl = json.loads((res / "timeline_used.json").read_text(encoding="utf-8"))
scene = "scene" in (tm.get("timeline") or "")
b, a = sm["worlds"]["fifo"], sm["worlds"]["ask"]

INTRO = "동일한 차량 흐름과 통신 장애를 두 방식에 동시에 적용합니다\\N상단 왼쪽은 기존 방식, 오른쪽은 ASK의 측정값입니다"
NORMAL = "① 평상시  두 방식 모두 마감 안에 응답을 수신합니다\\N접근로의 초록 차량은 마감 안에 응답을 받은 차량입니다"
SURGE = ("요청 폭주·기지국 혼잡  기존 방식은 도착 순서로 처리하여 마감이 임박한 요청이 대기열에서 지연됩니다\\N"
         "ASK는 마감 순서로 처리하고, 마감을 넘길 응답은 직접통신 경로(B)로 함께 전송합니다")
RECOVER = "복구  통신이 정상화되었습니다\\N기존 방식은 누적된 요청을 처리하느라 지연이 이어집니다"
if scene:
    PHASES = [NORMAL,
              "② 보행자 횡단  교차로 센서가 보행자를 감지합니다\\N두 방식 모두 정지선에서 양보하며, 정상 판단이므로 '보행자 양보'로 별도 집계합니다",
              "③ " + SURGE,
              "④ 센서 가림 + 기지국 경로 단절  센서 판단이 불가하면 ASK는 축약 응답 후 AI 판단 결과를 추가로 전송합니다\\N"
              "기지국 경로가 단절되어도 직접통신 경로(B)로 응답을 수신합니다",
              "⑤ " + RECOVER]
else:
    PHASES = [NORMAL, "② " + SURGE,
              "③ 기지국 경로 단절  기존 방식은 응답을 받지 못한 차량이 정지선에 정차합니다\\N"
              "ASK는 경로 점검으로 약 0.5초 안에 단절을 감지하고 직접통신 경로(B)로 응답을 수신합니다",
              "④ 두 경로 모두 단절  ASK 차량은 자체 센서 시야 안에서 정지 가능한 속도로 서행 통과합니다\\N"
              "시야가 확보되지 않은 차량만 정지선에 정차합니다",
              "⑤ " + RECOVER]
assert len(PHASES) == len(tl["phases"]), "시나리오 구간 수와 자막 수가 다릅니다"

ped = f"   보행자 양보: {b['stop_ped']}대 / {a['stop_ped']}대" if scene else ""
RESULT = (f"결과  마감 안 응답: 기존 {b['ontime_pct']:.1f}% → ASK {a['ontime_pct']:.1f}%   "
          f"완전 정지: {b['full_stops']}대 → {a['full_stops']}대{ped}\\N"
          f"비용: 이중 경로 추가 전송 차량 1대당 {a['extra_per_veh']:.1f}건  |  실측 UDP 패킷 기준, 무선 구간은 링크 에뮬레이터로 재현 (5G·PC5 장비 미사용)")

def ts(x):
    x = max(0.0, x); h, r = divmod(x, 3600); m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"

t_run, t_done, end = tm["t_run"], tm["t_done"], tm["length"]
dur = tl["duration_s"]
cues = [(0, t_run, INTRO)]
for i, p in enumerate(tl["phases"]):
    nxt = tl["phases"][i + 1]["t"] if i + 1 < len(tl["phases"]) else dur
    cues.append((t_run + p["t"], t_run + nxt, PHASES[i]))
cues.append((t_run + dur, t_done, "시나리오 종료  마감이 남은 차량의 판정을 집계합니다"))
cues.append((t_done, end, RESULT))

head = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Malgun Gothic,34,&H00FFFFFF,&H00FFFFFF,&H20101418,&H20101418,1,0,0,0,100,100,0,0,3,14,0,2,40,40,90,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
lines = [f"Dialogue: 0,{ts(s)},{ts(e)},Default,,0,0,0,,{t}" for s, e, t in cues if e > s]
(OUT / "자막.ass").write_text(head + "\n".join(lines) + "\n", encoding="utf-8-sig")
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", "원본.mp4", "-vf", "ass=자막.ass",
                "-c:v", "libx264", "-crf", "20", "자막.mp4"], cwd=OUT, check=True)
print(f"{OUT}: 자막 {len(lines)}개, 기존 {b['ontime_pct']}% → ASK {a['ontime_pct']}%")
