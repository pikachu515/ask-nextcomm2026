"""대시보드: 상태 수집 + 시나리오 진행(지휘) + 웹 화면(HTTP, Server-Sent Events).

- 상태 수집: 서버·차량 묶음·중계기가 0.1~0.25초마다 보내는 상태(JSON, UDP)를 받는다.
  각 프로세스는 자기 제어 포트에서 상태를 보내므로, 대시보드는 보낸 주소로 명령을 돌려보낸다.
- 지휘: 시나리오 시간표에 따라 중계기(지연·손실·끊김)와 서버(하향 용량)를 바꾼다.
  화면의 버튼으로도 바로 바꿀 수 있다.
- 웹 화면: http://127.0.0.1:8765 . 0.1초마다 전체 상태를 SSE로 보낸다.
- 결과: 시나리오가 끝나면 poc/results/<시각>/ 에 요약(JSON·MD), 시계열(CSV), 구간별 화면 상태(JSON)를 저장한다.
  화면의 숫자는 모두 이번 실행에서 수집한 값이다.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import socket
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

POC_DIR = Path(__file__).resolve().parent.parent
if str(POC_DIR) not in sys.path:
    sys.path.insert(0, str(POC_DIR))

from askpoc import LABEL, util  # noqa: E402
from askpoc.net import decode, encode, parse_addr  # noqa: E402
from askpoc.scenario import load_timeline, phase_index  # noqa: E402

log = logging.getLogger("dashboard")
STATIC = Path(__file__).resolve().parent / "static"

WORLD_INFO = {
    "fifo": {"label": "기존 방식", "title": "도착 순서 처리 · 기지국 경로만 · 답이 없으면 정지"},
    "ask": {"label": "ASK", "title": "마감 순서 처리 · SafeLink 이중 경로 · 사전 알림·축약 응답·서행"},
}
MODE_KO = {"normal": "정상 통과", "coarse": "축약 응답", "creep": "서행 통과", "stop": "정지선 정지"}

# 시나리오 파일에 프리셋이 없을 때 버튼이 쓰는 기본값
FALLBACK_PRESETS = {
    "A_normal": {"delay_ms": 15, "jitter_ms": 5, "loss": 0.005, "down": False, "dl_rate": 30},
    "A_congested": {"delay_ms": 70, "jitter_ms": 50, "loss": 0.08, "down": False, "dl_rate": 9},
    "A_down": {"delay_ms": 15, "jitter_ms": 5, "loss": 0.005, "down": True, "dl_rate": 30},
    "B_normal": {"delay_ms": 6, "jitter_ms": 3, "loss": 0.01, "down": False, "dl_rate": 30},
    "B_down": {"delay_ms": 6, "jitter_ms": 3, "loss": 0.01, "down": True, "dl_rate": 30},
}
BUTTONS = {
    "congest_A": {"A": "A_congested"},
    "down_A": {"A": "A_down"},
    "down_B": {"B": "B_down"},
    "normal": {"A": "A_normal", "B": "B_normal"},
}


def link_state(p: dict) -> str:
    if p.get("down"):
        return "단절"
    if p.get("loss", 0) >= 0.05 or p.get("delay_ms", 0) >= 50 or 0 < p.get("dl_rate", 0) < 15:
        return "혼잡"
    return "정상"


class Hub:
    def __init__(self, args):
        self.args = args
        self.lock = threading.RLock()
        self.tl = load_timeline(args.timeline)
        if args.seed is not None:
            self.tl["seed"] = args.seed
        self.presets = dict(FALLBACK_PRESETS)
        self.presets.update({k: v for k, v in self.tl.get("presets", {}).items()})
        self.worlds = [w for w in args.worlds.split(",") if w]
        self.expect = [e for e in (args.expect or "").split(",") if e]
        self.comp: dict[str, dict] = {}
        self.status = "waiting"
        self.countdown_end = 0.0
        self.t_start = 0.0
        self.run = 0
        self.cur_phase = -1
        ph0 = self.tl["phases"][0]
        self.link = {"A": dict(ph0["A"]), "B": dict(ph0["B"])}
        self.manual = False
        self.scripted = not args.interactive
        self.summary = None
        self.series: list[dict] = []
        self.results_dir: Path | None = None
        self.snap_times = [float(x) for x in args.snap_at.split(",") if x]
        self.snaps_done: set = set()
        self.last_push = 0.0
        self.start_resend_until = 0.0
        self.last_series = 0.0
        self.done_event = threading.Event()
        th, tp = parse_addr(args.telemetry)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 22)
        self.sock.bind((th, tp))
        self.sock.settimeout(0.2)

    # ------------------------------------------------------------------ 상태 수집
    def recv_loop(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except ConnectionResetError:
                continue
            except OSError:
                time.sleep(0.05)
                continue
            msg = decode(data)
            if not msg or "src" not in msg:
                continue
            key = f"{msg['src']}:{msg.get('world', '')}:{msg.get('name', '')}"
            with self.lock:
                self.comp[key] = {"addr": addr, "last": time.monotonic(), "snap": msg}

    def send(self, addr, msg):
        try:
            self.sock.sendto(encode(msg), addr)
        except OSError:
            pass

    def comps(self, src):
        with self.lock:
            return [(k, c) for k, c in self.comp.items() if k.startswith(src + ":")]

    def registered(self):
        with self.lock:
            now = time.monotonic()
            return {k for k, c in self.comp.items() if now - c["last"] < 3.0}

    # ------------------------------------------------------------------ 지휘
    def push_link(self):
        for key, c in self.comps("relay"):
            p = c["snap"].get("name")
            if p in self.link:
                lk = self.link[p]
                self.send(c["addr"], {"cmd": "set", "delay_ms": lk["delay_ms"], "jitter_ms": lk["jitter_ms"],
                                      "loss": lk["loss"], "down": lk["down"]})
        for key, c in self.comps("server"):
            self.send(c["addr"], {"cmd": "set", "dl_rate": {"A": self.link["A"].get("dl_rate", 0),
                                                            "B": self.link["B"].get("dl_rate", 0)}})
        self.last_push = time.monotonic()

    def apply_phase(self, i):
        ph = self.tl["phases"][i]
        self.cur_phase = i
        self.link = {"A": dict(ph["A"]), "B": dict(ph["B"])}
        self.manual = False
        self.push_link()
        if ph.get("scene") and ph["scene"] != "clear":
            for _, c in self.comps("server"):
                self.send(c["addr"], {"cmd": "scene", "state": ph["scene"], "dur": ph.get("scene_dur", 5)})
        log.info("구간 %d 시작: %s", i, ph["label"])

    def send_start(self):
        msg = {"cmd": "start", "run": self.run, "timeline": self.tl, "seed": self.tl["seed"]}
        for _, c in self.comps("fleet") + self.comps("server"):
            self.send(c["addr"], msg)
        for _, c in self.comps("relay"):
            self.send(c["addr"], {"cmd": "reset", "run": self.run})

    def do_start(self):
        with self.lock:
            self.run += 1
            self.status = "running"
            self.t_start = time.monotonic()
            self.summary = None
            self.series = []
            self.snaps_done = set()
            self.cur_phase = -1
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.results_dir = Path(self.args.results) / f"{stamp}-run{self.run}"
            self.results_dir.mkdir(parents=True, exist_ok=True)
            self.send_start()
            self.start_resend_until = time.monotonic() + 0.4
            self.apply_phase(0)
        log.info("시나리오 시작 run=%d, 결과 폴더 %s", self.run, self.results_dir)

    def scen_time(self):
        if self.status in ("running", "grace", "done"):
            return time.monotonic() - self.t_start
        return None

    def director_loop(self):
        t_wait0 = time.monotonic()
        while True:
            time.sleep(0.05)
            now = time.monotonic()
            st = self.status
            if st == "waiting":
                reg = self.registered()
                ready = all(any(r.startswith(e) for r in reg) for e in self.expect) if self.expect else \
                    (any(r.startswith("fleet") for r in reg) and any(r.startswith("server") for r in reg))
                if not self.args.manual_start and ready and now - t_wait0 > 0.5:
                    self.status = "countdown"
                    self.countdown_end = now + self.args.countdown
                    self.push_link()
            elif st == "countdown":
                if now >= self.countdown_end:
                    self.do_start()
            elif st in ("running", "grace"):
                t = now - self.t_start
                if now < self.start_resend_until:
                    self.send_start()
                if self.scripted:
                    i = phase_index(self.tl, min(t, self.tl["duration_s"] - 1e-6))
                    if i != self.cur_phase:
                        self.apply_phase(i)
                if st == "running" and t >= self.tl["duration_s"]:
                    self.status = "grace"
                    log.info("시나리오 시간 종료, 남은 차량 판정 대기 %.0f초", self.tl["grace_s"])
                if st == "grace" and t >= self.tl["duration_s"] + self.tl["grace_s"]:
                    self.finish()
                if now - self.last_series >= 0.5:
                    self.last_series = now
                    self.record_series(t)
                for ts in self.snap_times:
                    if ts not in self.snaps_done and t >= ts:
                        self.snaps_done.add(ts)
                        self.dump_state(f"state_t{ts:04.1f}.json")
            if now - self.last_push >= 1.0 and st != "waiting":
                self.push_link()  # 명령이 UDP로 가므로 1초마다 같은 설정을 다시 보낸다

    # ------------------------------------------------------------------ 수동 조작
    def control(self, body: dict) -> dict:
        action = body.get("action")
        with self.lock:
            if action == "preset":
                spec = BUTTONS.get(body.get("name"))
                if not spec:
                    return {"ok": False, "error": "unknown preset"}
                for p, pname in spec.items():
                    self.link[p] = dict(self.presets[pname])
                self.manual = True
                self.push_link()
            elif action == "set":
                p = body.get("path")
                if p not in self.link:
                    return {"ok": False, "error": "unknown path"}
                for k in ("delay_ms", "jitter_ms", "loss", "dl_rate"):
                    if k in body:
                        self.link[p][k] = float(body[k])
                if "down" in body:
                    self.link[p]["down"] = bool(body["down"])
                self.manual = True
                self.push_link()
            elif action == "scene":
                for _, c in self.comps("server"):
                    self.send(c["addr"], {"cmd": "scene", "state": body.get("state", "clear"),
                                          "dur": float(body.get("dur", 5))})
            elif action == "restart":
                self.status = "countdown"
                self.countdown_end = time.monotonic() + float(body.get("countdown", 3))
            elif action == "start":
                if self.status == "waiting":
                    self.status = "countdown"
                    self.countdown_end = time.monotonic() + float(body.get("countdown", 3))
            elif action == "script":
                self.scripted = bool(body.get("on", True))
                if self.scripted and self.status in ("running", "grace"):
                    self.cur_phase = -1
            else:
                return {"ok": False, "error": "unknown action"}
        return {"ok": True}

    # ------------------------------------------------------------------ 화면 상태
    def world_state(self, w):
        out = {"key": w, **WORLD_INFO.get(w, {"label": w, "title": ""}), "fleet": None, "server": None,
               "relays": {}}
        now = time.monotonic()
        with self.lock:
            for key, c in self.comp.items():
                src, world, name = key.split(":", 2)
                if world != w:
                    continue
                snap = dict(c["snap"])
                snap["age"] = round(now - c["last"], 2)
                if src == "fleet":
                    out["fleet"] = snap
                elif src == "server":
                    out["server"] = snap
                elif src == "relay":
                    out["relays"][name] = snap
        return out

    def state(self) -> dict:
        now = time.monotonic()
        t = self.scen_time()
        tl = self.tl
        return {
            "status": self.status,
            "countdown": round(max(0.0, self.countdown_end - now), 1) if self.status == "countdown" else None,
            "t": None if t is None else round(t, 2),
            "duration": tl["duration_s"], "grace": tl["grace_s"],
            "timeline": {"name": tl.get("name", ""), "seed": tl["seed"],
                         "phases": [{"t": p["t"], "key": p.get("key", ""), "label": p["label"],
                                     "rate": p["rate"]} for p in tl["phases"]]},
            "phase": self.cur_phase, "scripted": self.scripted, "manual": self.manual,
            "link": self.link, "link_state": {p: link_state(v) for p, v in self.link.items()},
            "worlds": {w: self.world_state(w) for w in self.worlds}, "order": self.worlds,
            "summary": self.summary, "label": LABEL, "run": self.run,
            "results_dir": str(self.results_dir) if self.results_dir else None,
            "mode": self.args.mode,
        }

    # ------------------------------------------------------------------ 기록·요약
    def record_series(self, t):
        row = {"t": round(t, 2), "phase": self.cur_phase, "A": link_state(self.link["A"]),
               "B": link_state(self.link["B"])}
        for w in self.worlds:
            ws = self.world_state(w)
            f, s = ws["fleet"] or {}, ws["server"] or {}
            st = f.get("stats") or {}
            row[f"{w}_judged"] = st.get("judged", 0)
            row[f"{w}_ontime"] = st.get("ontime", 0)
            row[f"{w}_active"] = sum(1 for v in f.get("vehicles", []) if not v.get("ex"))
            row[f"{w}_waiting"] = sum(1 for v in f.get("vehicles", []) if v.get("m") == "wait")
            for m in ("normal", "coarse", "creep", "stop"):
                row[f"{w}_{m}"] = (st.get("modes") or {}).get(m, 0)
            row[f"{w}_aiq"] = s.get("aiq_len", 0)
            row[f"{w}_sqA"] = (s.get("sq") or {}).get("A", {}).get("len", 0)
            row[f"{w}_sqB"] = (s.get("sq") or {}).get("B", {}).get("len", 0)
            mon = f.get("mon") or {}
            row[f"{w}_A_bad"] = int(bool((mon.get("A") or {}).get("bad")))
            row[f"{w}_dual_q"] = (st.get("sends") or {}).get("q_extra", 0)
        self.series.append(row)

    def dump_state(self, name):
        if not self.results_dir:
            return
        try:
            with open(self.results_dir / name, "w", encoding="utf-8") as f:
                json.dump(self.state(), f, ensure_ascii=False, indent=1)
        except OSError as e:
            log.warning("상태 저장 실패: %s", e)

    def world_summary(self, w):
        ws = self.world_state(w)
        f, s = ws["fleet"] or {}, ws["server"] or {}
        st = f.get("stats") or {}
        sends = st.get("sends") or {}
        sc = s.get("counters") or {}
        judged = st.get("judged", 0)
        ontime = st.get("ontime", 0)
        modes = st.get("modes") or {}
        base = sends.get("q_attempts", 0) + sc.get("ans_msgs", 0)
        extra = sends.get("q_extra", 0) + sc.get("ans_extra", 0)
        phases = []
        for i, pp in enumerate(st.get("per_phase") or []):
            j = pp.get("judged", 0)
            phases.append({"label": self.tl["phases"][i]["label"], "judged": j, "ontime": pp.get("ontime", 0),
                           "ontime_pct": round(100 * pp.get("ontime", 0) / j, 1) if j else None,
                           **{m: pp.get(m, 0) for m in MODE_KO}})
        return {
            "world": w, "label": ws["label"], "title": ws["title"], "policy": f.get("policy"),
            "spawned": st.get("spawned", 0), "judged": judged, "pending": st.get("pending", 0),
            "ontime": ontime, "ontime_pct": st.get("ontime_pct"),
            "modes": {m: modes.get(m, 0) for m in MODE_KO}, "stop_ped": modes.get("stop_ped", 0),
            "src": st.get("src") or {}, "full_stops": st.get("full_stops", 0),
            "delay_avg_s": st.get("delay_avg_s", 0.0), "resp_med_ms": st.get("resp_med_ms"),
            "msgs_base": base, "extra_copies": extra,
            "extra_pct": round(100 * extra / base, 1) if base else 0.0,
            # 차량 1대당 두 경로 사본 수. 재전송이 줄면 분모도 줄어 흔들리는 extra_pct 대신 발표·화면에 쓴다
            "extra_per_veh": round(extra / st.get("spawned", 0), 2) if st.get("spawned", 0) else 0.0,
            "retries": sends.get("retries", 0), "switch_resends": sends.get("switch_resends", 0), "rechecks": sends.get("rechecks", 0),
            "beacons": sends.get("beacons", 0), "probes": sends.get("probes", 0),
            "dup_dropped_vehicle": sends.get("dup_rx", 0), "dup_dropped_server": sc.get("dup_copies", 0),
            "server": {k: sc.get(k, 0) for k in ("queries", "ai_done", "full", "coarse", "push",
                                                 "ans_msgs", "ans_extra", "sent_A", "sent_B",
                                                 "late_sends", "resent", "followups", "clear_push")},
            "max_aiq": s.get("max_aiq", 0), "max_sq": s.get("max_sq", {}),
            "per_phase": phases,
        }

    def finish(self):
        with self.lock:
            self.status = "done"
            self.summary = {"worlds": {w: self.world_summary(w) for w in self.worlds},
                            "timeline": self.tl.get("name", ""), "seed": self.tl["seed"],
                            "run": self.run, "finished_at": datetime.now().isoformat(timespec="seconds")}
        self.write_results()
        log.info("시나리오 완료. 결과: %s", self.results_dir)
        if self.args.exit_when_done:
            self.done_event.set()

    def write_results(self):
        d = self.results_dir
        if not d:
            return
        with open(d / "summary.json", "w", encoding="utf-8") as f:
            json.dump(self.summary, f, ensure_ascii=False, indent=2)
        if self.series:
            with open(d / "timeseries.csv", "w", encoding="utf-8-sig", newline="") as f:
                wr = csv.DictWriter(f, fieldnames=list(self.series[-1].keys()))
                wr.writeheader()
                wr.writerows(self.series)
        self.dump_state("state_final.json")
        with open(d / "summary.md", "w", encoding="utf-8") as f:
            f.write(summary_markdown(self.summary, self.tl))
        with open(d / "timeline_used.json", "w", encoding="utf-8") as f:
            json.dump(self.tl, f, ensure_ascii=False, indent=2)


def summary_markdown(summary, tl) -> str:
    ws = summary["worlds"]
    keys = list(ws.keys())
    head = "| 항목 | " + " | ".join(ws[k]["label"] for k in keys) + " |\n|---|" + "--:|" * len(keys) + "\n"

    def row(name, fn):
        return f"| {name} | " + " | ".join(str(fn(ws[k])) for k in keys) + " |\n"

    pct = lambda x: "-" if x is None else f"{x:.1f}%"  # noqa: E731
    out = [f"# PoC 실행 결과 (run {summary['run']}, 시드 {summary['seed']})\n\n",
           f"시나리오: {summary['timeline']} · 완료 시각 {summary['finished_at']}\n\n",
           "모든 값은 이번 실행에서 실제 UDP로 주고받은 결과를 집계한 것입니다.\n\n", head,
           row("판정된 차량", lambda s: f"{s['judged']}대 (판정 대기 {s['pending']})"),
           row("마감 안 응답 도착률", lambda s: pct(s["ontime_pct"])),
           row("정상 통과", lambda s: s["modes"]["normal"]),
           row("축약 응답 (사전 알림 포함)", lambda s: f"{s['modes']['coarse']} (사전 알림 {s['src'].get('push', 0)})"),
           row("서행 통과", lambda s: s["modes"]["creep"]),
           row("정지선 정지", lambda s: s["modes"]["stop"]),
           row("완전 정지 횟수", lambda s: s["full_stops"]),
           row("평균 지체 [초/대]", lambda s: f"{s['delay_avg_s']:.2f}"),
           row("응답까지 걸린 시간 중앙값 [ms]", lambda s: s["resp_med_ms"]),
           row("질의·응답 메시지 (사본 제외)", lambda s: s["msgs_base"]),
           row("추가 전송 (두 경로 사본)", lambda s: f"1대당 {s['extra_per_veh']:.1f}건 ({s['extra_copies']}건, 기본 메시지 대비 +{s['extra_pct']:.1f}%)"),
           row("재전송", lambda s: s["retries"]),
           row("상태 알림 / 경로 점검", lambda s: f"{s['beacons']} / {s['probes']}"),
           row("서버: AI 처리 / 축약 / 사전 알림", lambda s: f"{s['server']['ai_done']} / {s['server']['coarse']} / {s['server']['push']}"),
           row("AI 대기열 최대 길이", lambda s: s["max_aiq"]),
           "\n## 구간별 마감 안 응답 도착률\n\n",
           "| 구간 | " + " | ".join(ws[k]["label"] for k in keys) + " |\n|---|" + "--:|" * len(keys) + "\n"]
    for i, ph in enumerate(tl["phases"]):
        cells = []
        for k in keys:
            pp = ws[k]["per_phase"][i] if i < len(ws[k]["per_phase"]) else {}
            cells.append(f"{pct(pp.get('ontime_pct'))} ({pp.get('ontime', 0)}/{pp.get('judged', 0)})")
        out.append(f"| {ph['t']}초~ {ph['label']} | " + " | ".join(cells) + " |\n")
    out.append("\n구간은 차량이 질의를 시작한 시각 기준입니다.\n")
    return "".join(out)


class Handler(BaseHTTPRequestHandler):
    hub: Hub = None
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        pages = {"/": "index.html", "/index.html": "index.html", "/old": "legacy.html"}
        if path in pages or path in ("/common.js",):
            name = pages.get(path, path.lstrip("/"))
            f = STATIC / name
            if not f.exists():
                self._json({"error": "not found"}, 404)
                return
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ("application/javascript" if name.endswith(".js") else "text/html") + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        elif path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                while True:
                    data = json.dumps(self.hub.state(), ensure_ascii=False, separators=(",", ":"))
                    self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    time.sleep(0.1)
            except (ConnectionError, OSError):
                return
        elif path == "/api/state":
            self._json(self.hub.state())
        elif path == "/api/summary":
            self._json(self.hub.summary or {})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except ValueError:
            body = {}
        if path == "/api/control":
            self._json(self.hub.control(body))
        else:
            self._json({"error": "not found"}, 404)


class QuietServer(ThreadingHTTPServer):
    """브라우저가 연결을 끊을 때 나는 오류(새로고침 등)는 로그에 남기지 않는다."""
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def build_parser():
    ap = argparse.ArgumentParser(description="ASK PoC 대시보드와 시나리오 진행")
    ap.add_argument("--http", default="127.0.0.1:8765", help="웹 화면 주소")
    ap.add_argument("--timeline", default=None, help="시나리오 JSON (기본: config/timeline_default.json)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--worlds", default="fifo,ask", help="화면에 나란히 보일 세계 (쉼표 구분)")
    ap.add_argument("--expect", default="", help="시작 전 기다릴 구성 요소 (예: fleet:fifo,server:ask)")
    ap.add_argument("--countdown", type=float, default=5.0, help="시작 전 카운트다운 [s]")
    ap.add_argument("--manual-start", action="store_true", help="화면의 시작 버튼을 눌러야 시작")
    ap.add_argument("--interactive", action="store_true", help="시나리오 없이 버튼으로만 조작")
    ap.add_argument("--exit-when-done", action="store_true", help="결과 저장 후 종료 (검증용)")
    ap.add_argument("--results", default=str(POC_DIR / "results"))
    ap.add_argument("--snap-at", default="8,18,22.5,27.5,33", help="화면 상태를 저장할 시나리오 시각들")
    ap.add_argument("--mode", default="single", help="single | multi (화면 표시용)")
    util.common_args(ap)
    return ap


def main():
    args = build_parser().parse_args()
    util.setup_logging("dashboard", args.verbose)
    if args.watch_stdin:
        util.watch_parent_stdin()
    util.enable_high_res_timer()
    hub = Hub(args)
    Handler.hub = hub
    hh, hp = parse_addr(args.http)
    httpd = QuietServer((hh, hp), Handler)
    for fn, name in ((hub.recv_loop, "recv"), (hub.director_loop, "director"), (httpd.serve_forever, "http")):
        threading.Thread(target=fn, name=name, daemon=True).start()
    log.info("대시보드: http://%s:%d  (상태 수집 %s)", hh, hp, args.telemetry)
    try:
        while not hub.done_event.wait(0.5):
            pass
        time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    httpd.shutdown()


if __name__ == "__main__":
    main()
