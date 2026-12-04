"""차량 단말 묶음(fleet): 교차로로 다가오는 무인 차량 여러 대를 한 프로세스에서 모사한다.

차량마다 정지선까지 거리 L과 속도 v로 응답 마감 D_net을 계산하고, 질의(Q)를 보낸다.
차량 묶음은 경로마다 UDP 소켓 하나를 쓴다 (경로 A = 기지국 경유, 경로 B = 직접통신).
메시지에는 차량 번호가 들어 있어 서버와 대시보드가 차량을 구분한다.

방식(--policy)
  fifo  기존 방식: 경로 A로만 묻고, 0.5초마다 다시 묻는다. 마감까지 답이 없으면 정지선에 선다.
  ask   ASK 방식:
        - SafeLink: 경로 점검(ping)으로 A의 손실·지연을 재고, A가 나쁘거나 마감이 0.2초 미만이면
          같은 질의를 A와 B 두 경로로 보낸다. 받는 쪽은 메시지 번호로 사본 하나를 버린다.
          A가 나빠지는 순간, 답을 못 받은 질의를 바로 두 경로로 다시 보낸다.
        - 상태 알림(비콘): 답을 받기 전까지 0.3초마다 B로 "여기 있음, 마감까지 x초"를 알린다.
          서버는 이것으로 ① 사전 알림을 보낼 수 있다.
        - 마감까지 유효한 응답이 없으면 ③ 서행 통과(자기 시야 안에서 멈출 수 있는 속도),
          시야가 너무 짧으면 ④ 정지선 정지.

차량 화면 상태: 대기 중 → 정상 통과 | 축약 응답 | 서행 통과 | 정지선 정지
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from collections import Counter, deque

from askpoc import model, util
from askpoc.net import UdpSock, decode, encode, parse_addr
from askpoc.scenario import generate_vehicles, normalize_timeline

log = logging.getLogger("vehicle")
PATHS = ("A", "B")
PATH_KO = {"A": "A 기지국", "B": "B 직접통신"}
INFO_KO = {"clear": "사람 없음", "ped": "사람 있음", "unknown": "모름"}


class PathMonitor:
    """경로 하나의 품질 추정 (ASK 방식). 0.1초마다 보내는 ping의 왕복 시간과 손실로 판단한다."""

    def __init__(self, name, now):
        self.name = name
        self.rtt = None
        self.bad = False
        self.pending: dict[int, float] = {}
        self.hist: list[tuple[float, bool]] = []
        self.last_pong = now
        self.loss = 0.0

    def sent(self, seq, now):
        self.pending[seq] = now

    def pong(self, seq, now):
        t = self.pending.pop(seq, None)
        if t is None:
            return
        r = now - t
        self.rtt = r if self.rtt is None else 0.8 * self.rtt + 0.2 * r
        self.hist.append((t, True))
        self.last_pong = now

    def update(self, now):
        """상태가 바뀌면 'bad' 또는 'good'을 돌려준다 (되돌림 기준을 달리 둔 이력 판단)."""
        for seq, t in list(self.pending.items()):
            if now - t > 0.5:
                del self.pending[seq]
                self.hist.append((t, False))
        self.hist = [h for h in self.hist if h[0] >= now - 2.0]
        n = len(self.hist)
        ok = sum(1 for _, o in self.hist if o)
        self.loss = (1 - ok / n) if n else 0.0
        silence = now - self.last_pong
        rtt = self.rtt or 0.0
        if not self.bad:
            if silence > 0.45 or (n >= 6 and self.loss >= 0.35) or rtt > 0.25:
                self.bad = True
                return "bad"
        elif silence < 0.25 and self.loss < 0.2 and rtt < 0.2:
            self.bad = False
            return "good"
        return None

    def view(self):
        return {"rtt": None if self.rtt is None else round(self.rtt * 1000),
                "loss": round(self.loss * 100), "bad": self.bad}


class Vehicle:
    def __init__(self, spec, now):
        self.id = spec["vid"]
        self.lane = spec["lane"]
        self.phase = spec["phase"]
        self.v0 = spec["v"]
        self.L = spec["L"]
        self.D = spec["D"]
        self.sight = spec["sight"]
        self.t_spawn = now
        self.deadline = now + self.D
        self.x = self.L            # 정지선까지 남은 거리 [m] (지나가면 음수)
        self.speed = self.v0
        self.kin = "cruise"        # cruise | react | brake | slow | stopped | resume
        self.next_kin = None
        self.brake_at = 0.0
        self.vc = 0.0
        # 질의 상태
        self.qn = 0
        self.qid = None
        self.att = 0
        self.q_answered = True
        self.next_retry = 0.0
        self.next_recheck = 0.0    # '사람 있음/모름'을 받은 뒤 새로 물어볼 수 있는 시각
        self.next_beacon = 0.0
        self.qpaths: set[str] = set()
        # 받은 정보
        self.seen: set[str] = set()
        self.info = None           # clear | ped | unknown
        self.info_kind = None
        self.info_t = None
        self.src = None            # 마감 전에 받은 유효 정보의 출처: full | coarse | push
        self.apath = ""            # 그 정보를 먼저 배달한 경로
        self.dup_dropped = ""      # 버린 사본이 지나온 경로
        self.resolved_t = None
        self.ped_t = None          # 마감 전에 '사람 있음'을 처음 받은 시각 (양보 정지의 응답 시간)
        # 판정
        self.decided = False
        self.mode = "wait"         # wait | normal | coarse | creep | stop
        self.reason = ""
        self.ontime = None
        self.stopped_once = False
        self.stop_s = 0.0
        self.exit_t = None

    def answer_t(self):
        """판단에 쓴 답이 도착한 시각. 양보 정지는 '사람 있음' 도착 시각"""
        if self.reason == "ped":
            return self.ped_t
        return self.resolved_t

    def provisional_mode(self):
        if self.decided:
            return self.mode
        if self.resolved_t is not None and self.info == "clear":
            return "normal" if self.src == "full" else "coarse"
        return "wait"

    def start_slowdown(self, now, target):
        """마감 지점 이후: 확인 시간 + 반응 시간 뒤 감속 시작."""
        self.kin = "react"
        self.next_kin = target
        self.brake_at = now + model.T_VERIFY + model.TAU

    def resume(self):
        self.kin = "cruise" if self.speed >= self.v0 else "resume"

    def move(self, now, dt):
        k = self.kin
        if k == "react" and now >= self.brake_at:
            self.kin = k = self.next_kin
        if k == "brake":
            room = self.x - 0.5
            need = self.speed * self.speed / (2 * room) if room > 0.05 else 99.0
            self.speed = max(0.0, self.speed - max(model.A_DEC, need) * dt)
            if self.speed <= 0.0:
                self.speed = 0.0
                self.kin = "stopped"
                self.stopped_once = True
        elif k == "slow":
            self.speed = max(self.vc, self.speed - model.A_DEC * dt)
        elif k == "stopped":
            self.speed = 0.0
            self.stop_s += dt
        elif k == "resume":
            self.speed = min(self.v0, self.speed + model.A_ACC * dt)
            if self.speed >= self.v0:
                self.kin = "cruise"
        self.x -= self.speed * dt


class Fleet:
    def __init__(self, args):
        self.args = args
        self.loop = asyncio.get_running_loop()
        self.world = args.world
        self.policy = args.policy
        self.ask = args.policy == "ask"
        self.fid = args.fid or f"{args.world}-fleet"
        self.dest = {"A": parse_addr(args.path_a), "B": parse_addr(args.path_b)}
        self.socks = {
            "A": UdpSock(self.loop, args.bind_a, 0, lambda d, a: self.on_packet("A", d), name="fleet-A"),
            "B": UdpSock(self.loop, args.bind_b, 0, lambda d, a: self.on_packet("B", d), name="fleet-B"),
        }
        ch, cp = parse_addr(args.ctrl)
        self.ctrl = UdpSock(self.loop, ch, cp, self.on_ctrl, name="fleet-ctrl")
        self.telemetry = parse_addr(args.telemetry)
        self.retry_s = args.retry_ms / 1000
        self.recheck_s = args.recheck_ms / 1000
        self.recheck_unknown_s = args.recheck_unknown_ms / 1000
        self.urgent_s = args.urgent_ms / 1000
        self.probe_s = args.probe_ms / 1000
        self.beacon_s = args.beacon_ms / 1000
        self.state = "idle"
        self.run = 0
        self.t0 = 0.0
        self.tl = None
        self.n_phases = 0
        self._reset_run_state()
        log.info("차량 묶음 시작 (%s, %s): A %s→%s, B %s→%s", self.world, self.policy,
                 self.socks["A"].addr, self.dest["A"], self.socks["B"].addr, self.dest["B"])

    def _reset_run_state(self):
        now = self.loop.time()
        self.schedule = []
        self.next_idx = 0
        self.active: dict[str, Vehicle] = {}
        self.records: list[Vehicle] = []
        self.by_id: dict[str, Vehicle] = {}
        self.events = deque(maxlen=40)
        self.ev_seq = 0
        self.pk = deque(maxlen=60)  # 실제로 보내고 받은 질의·응답 패킷 (시각, 방향, 경로, 종류, 번호, 바이트)
        self.pk_seq = 0
        self.mon = {p: PathMonitor(p, now) for p in PATHS}
        self.probe_seq = 0
        self.c = Counter()

    # ------------------------------------------------------------------ 제어
    def on_ctrl(self, data, addr):
        msg = decode(data)
        if not msg:
            return
        cmd = msg.get("cmd")
        if cmd == "start":
            run = int(msg.get("run", 0))
            if run == self.run and self.state == "running":
                return  # 같은 시작 명령의 재전송
            self.tl = normalize_timeline(msg["timeline"])
            seed = int(msg.get("seed", self.tl["seed"]))
            self._reset_run_state()
            self.schedule = generate_vehicles(self.tl, seed)
            self.n_phases = len(self.tl["phases"])
            self.run = run
            self.t0 = self.loop.time()
            self.state = "running"
            log.info("시나리오 시작 run=%s: 차량 %d대 예정", run, len(self.schedule))
        elif cmd == "reset":
            self._reset_run_state()
            self.state = "idle"
            self.run = int(msg.get("run", self.run))

    def event(self, kind, vid, text):
        self.ev_seq += 1
        self.events.append([self.ev_seq, round(self.loop.time() - self.t0, 2), kind, vid, text])

    # ------------------------------------------------------------------ 보내기
    def rtt_ms(self, paths):
        if not self.ask:
            return 0
        vals = [self.mon[p].rtt for p in paths if self.mon[p].rtt is not None and not self.mon[p].bad]
        return round(min(vals) * 1000) if vals else 0

    def send_query(self, veh: Vehicle, now: float, reason: str = ""):
        if veh.q_answered:
            veh.qn += 1
            veh.qid = f"{veh.id}-{veh.qn}"
            veh.att = 0
            veh.q_answered = False
        veh.att += 1
        rem = veh.deadline - now
        if rem <= 0:
            rem = model.STOPPED_WAIT_S  # 이미 마감이 지나 정지·서행 중: 여유 있게 다시 묻는다
        paths = ["A"]
        if self.ask and (rem < self.urgent_s or self.mon["A"].bad):
            paths = ["A", "B"]
        msg = {"t": "Q", "run": self.run, "fid": self.fid, "vid": veh.id, "qid": veh.qid,
               "att": veh.att, "rem": round(rem * 1000), "rtt": self.rtt_ms(paths),
               "dual": len(paths) > 1, "v": round(veh.v0, 2), "d": round(veh.x, 1)}
        for p in paths:
            msg["path"] = p
            data = encode(msg)
            self.socks[p].sendto(data, self.dest[p])
            self.log_pkt(now, "up", p, "질의" if veh.att == 1 else "질의 재전송", veh.qid, len(data))
            self.c[f"q_sent_{p}"] += 1
        self.c["q_attempts"] += 1
        if veh.att > 1:
            self.c["retries"] += 1
        if len(paths) > 1:
            self.c["q_extra"] += 1
        if reason == "switch":
            self.c["switch_resends"] += 1
        if reason == "recheck":
            self.c["rechecks"] += 1
        veh.qpaths.update(paths)
        veh.next_retry = now + self.retry_s

    def send_beacon(self, veh: Vehicle, now: float):
        rem = None if veh.decided else round((veh.deadline - now) * 1000)
        msg = {"t": "BC", "run": self.run, "fid": self.fid, "vid": veh.id, "rem": rem,
               "rtt": self.rtt_ms(["B"]), "done": veh.info == "clear"}
        self.socks["B"].sendto(encode(msg), self.dest["B"])
        self.c["beacons"] += 1
        veh.next_beacon = now + self.beacon_s

    async def probe_loop(self):
        while True:
            await asyncio.sleep(self.probe_s)
            if not self.ask or self.state != "running":
                continue
            now = self.loop.time()
            for p in PATHS:
                self.probe_seq += 1
                self.mon[p].sent(self.probe_seq, now)
                self.socks[p].sendto(encode({"t": "PI", "run": self.run, "fid": self.fid,
                                             "seq": self.probe_seq, "path": p}), self.dest[p])
                self.c["probes"] += 1

    # ------------------------------------------------------------------ 받기
    def log_pkt(self, now, d, path, kind, ref, nbytes):
        self.pk_seq += 1
        self.pk.append([self.pk_seq, round(now - self.t0, 3), d, path, kind, ref, nbytes])

    def on_packet(self, path, data):
        msg = decode(data)
        if not msg or self.state != "running":
            return
        now = self.loop.time()
        t = msg.get("t")
        if t == "AN" and msg.get("run") == self.run:
            k = {"full": "AI 응답", "coarse": "축약 응답", "push": "사전 알림"}.get(msg.get("kind"), "응답")
            self.log_pkt(now, "down", path, f"{k}({INFO_KO.get(msg.get('info'), '-')})", msg.get("mid"), len(data))
        if t == "PO":
            if self.ask:
                self.mon[path].pong(msg.get("seq"), now)
            return
        if t == "AN" and msg.get("run") == self.run:
            self.on_answer(path, msg, now)

    def on_answer(self, path, msg, now):
        veh = self.by_id.get(msg.get("vid"))
        if veh is None or veh.exit_t is not None:
            self.c["stray"] += 1
            return
        mid = msg.get("mid")
        if mid in veh.seen:  # 다른 경로로 이미 받은 메시지의 사본
            self.c["dup_rx"] += 1
            veh.dup_dropped = path
            return
        veh.seen.add(mid)
        self.c[f"rx_{path}"] += 1
        kind, info = msg.get("kind"), msg.get("info")
        self.c[f"rx_{kind}"] += 1
        if msg.get("qid") == veh.qid:
            veh.q_answered = True
        if info != "clear":
            # 답을 받았으므로 같은 질의는 다시 보내지 않는다. 상황이 바뀌었는지는 천천히 다시 묻는다
            # (ASK 는 서버가 '사람 없음'으로 바뀌면 사전 알림으로 먼저 알려 준다. '모름'은 AI 전체 응답이 뒤따른다)
            veh.next_recheck = now + (self.recheck_unknown_s if info == "unknown" else self.recheck_s)
        if veh.x <= 0 or (veh.decided and veh.mode in ("normal", "coarse")):
            return  # 이미 정지선을 지났거나 통과를 확정함
        if veh.info == "clear" and veh.info_kind == "full" and kind != "full":
            return  # 전체 응답을 이미 받았으면 축약 정보로 덮어쓰지 않는다
        veh.info, veh.info_kind, veh.info_t = info, kind, now
        srv = msg.get("srv", 0)
        if info == "clear":
            if not veh.decided:
                if now <= veh.deadline:
                    first = veh.resolved_t is None
                    if first:
                        veh.resolved_t = now
                    if veh.src != "full":
                        veh.src = kind
                        veh.apath = path
                    veh.ontime = True
                    if kind == "push":
                        self.event("push", veh.id, f"사전 알림 수신 ({INFO_KO[info]}) ← {PATH_KO[path]}")
                    elif kind == "coarse":
                        self.event("coarse", veh.id, f"축약 응답: {INFO_KO[info]} ← {PATH_KO[path]}")
                    elif path == "B":
                        self.event("pathB", veh.id, f"전체 응답 ← {PATH_KO[path]} (서버 대기 {srv} ms)")
            else:
                if veh.kin in ("react", "brake", "stopped", "slow"):
                    veh.resume()
                    self.event("resume", veh.id, f"늦은 응답 도착 → 다시 출발 ({PATH_KO[path]})")
        elif info == "ped" and not veh.decided:
            if veh.ped_t is None and now <= veh.deadline:
                veh.ped_t = now
            self.event("ped", veh.id, f"{'축약 응답' if kind != 'full' else '전체 응답'}: 사람 있음 → 정지 예정")
        elif info == "unknown" and not veh.decided:
            self.event("unknown", veh.id, f"축약 응답: 모름 ← {PATH_KO[path]}")

    # ------------------------------------------------------------------ 판정·주행
    def decide(self, veh: Vehicle, now: float):
        veh.decided = True
        if veh.info == "ped" and veh.info_t is not None and veh.info_t <= veh.deadline:
            veh.mode, veh.reason, veh.ontime = "stop", "ped", True
            veh.start_slowdown(now, "brake")
            self.event("stop", veh.id, "사람 있음 → 정지선 정지 (양보)")
            return
        if veh.info == "clear" and veh.resolved_t is not None:
            veh.mode = "normal" if veh.src == "full" else "coarse"
            veh.ontime = True
            return
        veh.ontime = False
        if self.ask and model.can_creep(veh.sight):
            veh.mode = "creep"
            veh.vc = model.creep_speed(veh.sight)
            veh.start_slowdown(now, "slow")
            self.event("creep", veh.id, f"마감 초과 → 서행 통과 (시야 {veh.sight:.0f} m, 시속 {veh.vc * 3.6:.0f} km)")
        else:
            veh.mode = "stop"
            veh.start_slowdown(now, "brake")
            why = f"시야 {veh.sight:.0f} m로 서행 불가 → " if self.ask else ""
            self.event("stop", veh.id, f"마감 초과 → {why}정지선 정지")
        if veh.info == "clear":  # 판정 직전 틱 사이에 늦게 도착한 답
            veh.resume()

    def on_a_bad(self, now):
        """SafeLink: A가 나빠진 순간, 답을 못 받은 질의를 두 경로로 바로 다시 보낸다."""
        n = 0
        for veh in self.active.values():
            if veh.x > 0 and veh.info != "clear" and not veh.q_answered:
                self.send_query(veh, now, reason="switch")
                n += 1
        return n

    def spawn(self, spec, now):
        veh = Vehicle(spec, now)
        self.active[veh.id] = veh
        self.records.append(veh)
        self.by_id[veh.id] = veh
        if self.ask:
            self.send_beacon(veh, now)
        self.send_query(veh, now)

    async def tick_loop(self):
        last = self.loop.time()
        while True:
            await asyncio.sleep(0.02)
            now = self.loop.time()
            dt, last = now - last, now
            if self.state != "running":
                continue
            ts = now - self.t0
            while self.next_idx < len(self.schedule) and self.schedule[self.next_idx]["t"] <= ts:
                self.spawn(self.schedule[self.next_idx], now)
                self.next_idx += 1
            if self.ask:
                for p in PATHS:
                    ch = self.mon[p].update(now)
                    if ch == "bad":
                        n = self.on_a_bad(now) if p == "A" else 0
                        extra = f" → 대기 중 질의 {n}건을 두 경로로 다시 보냄" if p == "A" else ""
                        self.event("path", "", f"{PATH_KO[p]} 경로 이상 감지{extra}")
                    elif ch == "good":
                        self.event("path", "", f"{PATH_KO[p]} 경로 회복")
            for veh in list(self.active.values()):
                if not veh.decided and now >= veh.deadline:
                    self.decide(veh, now)
                if veh.x > 0 and veh.info != "clear":
                    if not veh.q_answered and now >= veh.next_retry:
                        self.send_query(veh, now)          # 답이 없는 질의: 같은 질의 번호로 다시 보냄
                    elif veh.q_answered and now >= veh.next_recheck:
                        self.send_query(veh, now, reason="recheck")  # '사람 있음/모름' 뒤 새 질의
                if self.ask and veh.x > 0 and veh.info != "clear" and now >= veh.next_beacon:
                    self.send_beacon(veh, now)
                veh.move(now, dt)
                if veh.x < -model.EXIT_AFTER_M:
                    veh.exit_t = now
                    del self.active[veh.id]

    # ------------------------------------------------------------------ 보고
    def stats(self, now):
        judged = 0
        ontime = 0
        modes = Counter()
        src = Counter()
        per_phase = [Counter() for _ in range(self.n_phases)]
        loss_sum, loss_n, resp = 0.0, 0, []
        for v in self.records:
            m = v.provisional_mode()
            if m == "wait":
                continue
            judged += 1
            modes[m] += 1
            pp = per_phase[v.phase] if v.phase < len(per_phase) else Counter()
            pp["judged"] += 1
            pp[m] += 1
            if v.ontime:
                ontime += 1
                pp["ontime"] += 1
                if v.src:
                    src[v.src] += 1
                if v.answer_t() is not None:
                    resp.append(v.answer_t() - v.t_spawn)
            if v.reason == "ped":
                modes["stop_ped"] += 1
            if v.exit_t is not None:
                loss_sum += (v.exit_t - v.t_spawn) - (v.L + model.EXIT_AFTER_M) / v.v0
                loss_n += 1
        resp.sort()
        return {
            "spawned": len(self.records), "scheduled": len(self.schedule), "judged": judged,
            "ontime": ontime, "ontime_pct": round(100 * ontime / judged, 1) if judged else None,
            "late": judged - ontime, "pending": len(self.records) - judged,
            "modes": dict(modes), "src": dict(src),
            "full_stops": sum(1 for v in self.records if v.stopped_once),
            "delay_avg_s": round(loss_sum / loss_n, 3) if loss_n else 0.0, "exited": loss_n,
            "resp_med_ms": round(resp[len(resp) // 2] * 1000) if resp else None,
            "per_phase": [dict(p) for p in per_phase],
            "sends": dict(self.c),
        }

    def snapshot(self):
        now = self.loop.time()
        snap = {"src": "fleet", "world": self.world, "policy": self.policy, "fid": self.fid,
                "state": self.state, "run": self.run}
        if self.state != "running":
            return snap
        vs = []
        recent = [v for v in self.records[-400:] if v.exit_t is None or now - v.exit_t < 2.5]
        for v in recent[-170:]:
            vs.append({
                "id": v.id, "ln": v.lane, "x": round(v.x, 1), "sp": round(v.speed * 3.6),
                "D": round(v.D, 2), "rem": round(v.deadline - now, 2),
                "m": v.provisional_mode(), "ok": v.ontime, "src": v.src or "",
                "qp": "+".join(p for p in PATHS if p in v.qpaths), "ap": v.apath, "dd": v.dup_dropped,
                "rt": None if v.answer_t() is None else round(v.answer_t() - v.t_spawn, 2),
                "kin": v.kin, "ex": v.exit_t is not None, "rs": v.reason,
                "inf": v.info or "", "sg": round(v.sight, 1), "age": round(now - v.t_spawn, 2),
            })
        snap.update({
            "t": round(now - self.t0, 2), "vehicles": vs, "stats": self.stats(now),
            "mon": {p: self.mon[p].view() for p in PATHS} if self.ask else None,
            "events": list(self.events)[-14:],
            "pk": list(self.pk)[-16:],
        })
        return snap

    async def telemetry_loop(self):
        while True:
            data = encode(self.snapshot())
            if len(data) > 60000:
                log.warning("상태 보고가 너무 큼 (%d B)", len(data))
            self.ctrl.sendto(data, self.telemetry)
            await asyncio.sleep(0.1)


async def main(args):
    fleet = Fleet(args)
    await asyncio.gather(fleet.tick_loop(), fleet.probe_loop(), fleet.telemetry_loop())


def build_parser():
    ap = argparse.ArgumentParser(description="교차로 접근 차량 묶음 (질의·SafeLink·단계적 대응)")
    ap.add_argument("--world", default="ask")
    ap.add_argument("--policy", choices=["fifo", "ask"], default="ask")
    ap.add_argument("--fid", default=None, help="차량 묶음 이름 (기본: <world>-fleet)")
    ap.add_argument("--path-a", default="127.0.0.1:47211", help="경로 A로 보낼 주소 (중계기 또는 서버)")
    ap.add_argument("--path-b", default="127.0.0.1:47221", help="경로 B로 보낼 주소 (중계기 또는 서버)")
    ap.add_argument("--bind-a", default="127.0.0.1", help="경로 A에 쓸 내 IP (다중 기기: 휴대폰 핫스팟 쪽 IP)")
    ap.add_argument("--bind-b", default="127.0.0.1", help="경로 B에 쓸 내 IP (다중 기기: Wi-Fi/LAN 쪽 IP)")
    ap.add_argument("--ctrl", default="127.0.0.1:0", help="제어 수신 주소 (상태 보고도 여기서 보냄)")
    ap.add_argument("--retry-ms", type=float, default=500.0, help="답이 없을 때 다시 묻는 간격")
    ap.add_argument("--recheck-ms", type=float, default=1500.0, help="'사람 있음' 답을 받은 뒤 새로 묻는 간격")
    ap.add_argument("--recheck-unknown-ms", type=float, default=3000.0, help="'모름' 답을 받은 뒤 새로 묻는 간격 (ASK는 AI 전체 응답이 뒤따름)")
    ap.add_argument("--urgent-ms", type=float, default=200.0, help="ASK: 마감이 이보다 짧으면 두 경로")
    ap.add_argument("--probe-ms", type=float, default=100.0, help="ASK: 경로 점검 간격")
    ap.add_argument("--beacon-ms", type=float, default=300.0, help="ASK: 상태 알림 간격")
    util.common_args(ap)
    return ap


if __name__ == "__main__":
    a = build_parser().parse_args()
    util.setup_logging(f"fleet-{a.world}", a.verbose)
    if a.watch_stdin:
        util.watch_parent_stdin()
    util.run_async(main(a))
