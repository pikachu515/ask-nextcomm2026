"""교차로 장치 + 기지국 옆 엣지 AI 서버.

차량이 "지나가도 되나요?"(Q)를 보내면 서버는 두 줄을 차례로 거쳐 답한다.

  ① AI 처리 줄   : AI가 차량 질의를 하나씩 처리한다 (처리 시간은 모사: 평균 80ms, 로그정규)
  ② 하향 전송 줄 : 경로마다 초당 보낼 수 있는 건수가 정해져 있다 (기지국 무선 자원 모사)

방식(--policy)
  fifo  기존 방식. 두 줄 모두 도착 순서. 질의가 들어온 경로(기지국 A)로만 답한다.
  ask   ASK 방식.
        - 두 줄 모두 마감시각 순서(EDF, 마감이 가장 빠른 것부터)
        - ② 축약 응답: AI를 거치면 마감을 넘길 질의는 AI를 건너뛰고 교차로 센서 값
          ("사람 없음/있음/모름")으로 바로 답한다
        - ① 사전 알림: 상태 알림(비콘)으로 알게 된 차량의 마감이 다가오는데 질의가
          도착하지 않았으면, 묻기를 기다리지 않고 알고 있는 정보를 먼저 보낸다
        - SafeLink: 차량이 두 경로를 요청했거나, 기지국 경로로는 늦을 것 같거나,
          마감이 0.2초 미만이면 두 경로(A, B)로 같은 메시지를 보낸다

예)
  python server.py --world ask --policy ask --bind-a 127.0.0.1:47201 --bind-b 127.0.0.1:47202
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from askpoc import model, util
from askpoc.net import UdpSock, decode, encode, parse_addr

log = logging.getLogger("server")
PATHS = ("A", "B")


class Job:
    """AI 처리를 기다리는 질의 하나."""
    __slots__ = ("qid", "vid", "fid", "t_rx", "send_by", "dual", "paths", "seq", "svc", "first_path", "run", "t_done",
                 "followup")

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class VehInfo:
    """서버가 알고 있는 접근 차량 (질의 또는 상태 알림으로 알게 됨)."""
    __slots__ = ("vid", "fid", "last", "send_by", "has_query", "answered", "pushes", "last_push", "need_clear")

    def __init__(self, vid, fid, now):
        self.vid, self.fid, self.last = vid, fid, now
        self.send_by = None
        self.has_query = False
        self.answered = False
        self.pushes = 0
        self.last_push = -1e9
        self.need_clear = False   # '사람 있음/모름'을 알려 준 차: 사람 없음으로 바뀌면 먼저 알려 준다


class SendItem:
    __slots__ = ("prio", "seq", "msg", "fid", "vid", "t_ref", "send_by")

    def __init__(self, prio, seq, msg, fid, vid, t_ref, send_by):
        self.prio, self.seq, self.msg, self.fid = prio, seq, msg, fid
        self.vid, self.t_ref, self.send_by = vid, t_ref, send_by


class EdgeServer:
    def __init__(self, args):
        self.args = args
        self.loop = asyncio.get_running_loop()
        self.world = args.world
        self.policy = args.policy
        self.ask = args.policy == "ask"
        self.ai_mean = args.ai_mean_ms / 1000
        self.ai_cv = args.ai_cv
        self.seed = args.seed
        self.push_horizon = args.push_horizon
        self.urgent_s = args.urgent_ms / 1000
        self.dl_rate = {"A": args.dl_rate_a, "B": args.dl_rate_b}
        self.telemetry = parse_addr(args.telemetry)
        self.socks = {}
        for p, bind in (("A", args.bind_a), ("B", args.bind_b)):
            h, port = parse_addr(bind)
            self.socks[p] = UdpSock(self.loop, h, port,
                                    lambda d, a, path=p: self.on_packet(path, d, a), name=f"server-{p}")
        ch, cp = parse_addr(args.ctrl)
        self.ctrl = UdpSock(self.loop, ch, cp, self.on_ctrl, name="server-ctrl")
        self.ai_wake = asyncio.Event()
        self.send_wake = {p: asyncio.Event() for p in PATHS}
        self.reset_state(0)
        log.info("서버 시작 (%s, %s): A=%s B=%s", self.world, self.policy,
                 self.socks["A"].addr, self.socks["B"].addr)

    def reset_state(self, run: int):
        self.run = run
        self.fleets: dict[str, dict] = {}
        self.jobs: dict[str, Job] = {}
        self.aiq: list[Job] = []
        self.answers: dict[str, tuple] = {}
        self.copies: set = set()
        self.vehicles: dict[str, VehInfo] = {}
        self.sendq = {p: [] for p in PATHS}
        self.seq = 0
        self.ai_cur = None
        self.ai_cur_start = 0.0
        self.scene = "clear"
        self.scene_until = 0.0
        self.max_aiq = 0
        self.max_sq = {p: 0 for p in PATHS}
        self.c = {k: 0 for k in (
            "queries", "dup_copies", "retries_rx", "resent", "ai_done", "full", "coarse", "push",
            "ans_msgs", "ans_extra", "sent_A", "sent_B", "late_sends", "beacons", "pings", "no_addr",
            "followups", "clear_push")}
        self.c["coarse_info"] = {"clear": 0, "ped": 0, "unknown": 0}
        self.ai_wake.set()

    # ------------------------------------------------------------------ 수신
    def on_packet(self, path: str, data: bytes, addr):
        msg = decode(data)
        if not msg:
            return
        t = msg.get("t")
        if t == "PI":  # 경로 점검: 대기열을 거치지 않고 같은 경로로 바로 돌려준다
            self.c["pings"] += 1
            self.socks[path].send_msg({"t": "PO", "seq": msg.get("seq"), "path": path}, addr)
            fid = msg.get("fid")
            if fid and msg.get("run") == self.run:
                self.fleets.setdefault(fid, {})[path] = addr
            return
        if msg.get("run") != self.run or self.run == 0:
            return
        fid = msg.get("fid")
        if fid:
            self.fleets.setdefault(fid, {})[path] = addr
        if t == "Q":
            self.on_query(path, msg)
        elif t == "BC":
            self.on_beacon(msg)

    def _veh(self, vid, fid, now) -> VehInfo:
        v = self.vehicles.get(vid)
        if v is None:
            v = self.vehicles[vid] = VehInfo(vid, fid, now)
        v.fid, v.last = fid, now
        return v

    def on_query(self, path: str, msg: dict):
        now = self.loop.time()
        qid, att = msg["qid"], int(msg.get("att", 1))
        vid, fid = msg["vid"], msg["fid"]
        if (qid, att) in self.copies:  # 다른 경로로 먼저 도착한 같은 질의의 사본
            self.c["dup_copies"] += 1
            job = self.jobs.get(qid)
            if job:
                job.paths.add(path)
            return
        self.copies.add((qid, att))
        if att > 1:
            self.c["retries_rx"] += 1
        v = self._veh(vid, fid, now)
        v.has_query = True
        dual = bool(msg.get("dual"))
        if qid in self.answers:  # 이미 답한 질의의 재전송: 답이 오는 길에 사라졌을 수 있으므로 다시 보낸다
            amsg, send_by, t_ref = self.answers[qid]
            paths = [path]
            if self.ask and dual:
                paths = [p for p in PATHS if p in self.fleets.get(fid, {})]
            for p in paths:
                self.enqueue_send(p, amsg, send_by, fid, vid, t_ref)
            self.c["resent"] += 1
            return
        job = self.jobs.get(qid)
        if job:  # 아직 처리 중인 질의의 재전송
            job.dual = job.dual or dual
            job.paths.add(path)
            return
        rem = float(msg.get("rem", 0)) / 1000
        rtt = float(msg.get("rtt", 0)) / 1000
        self.seq += 1
        job = Job(qid=qid, vid=vid, fid=fid, t_rx=now, send_by=now + rem - rtt, dual=dual,
                  paths={path}, seq=self.seq, svc=None, first_path=path, run=self.run, t_done=None,
                  followup=False)
        self.jobs[qid] = job
        self.aiq.append(job)
        self.c["queries"] += 1
        self.max_aiq = max(self.max_aiq, len(self.aiq))
        if self.ask:
            self.admission_sweep()
        self.ai_wake.set()

    def on_beacon(self, msg: dict):
        now = self.loop.time()
        self.c["beacons"] += 1
        v = self._veh(msg["vid"], msg["fid"], now)
        if msg.get("done"):
            v.answered = True
        rem = msg.get("rem")
        if rem is not None:
            v.send_by = now + (float(rem) - float(msg.get("rtt", 0))) / 1000

    # ------------------------------------------------------------------ 교차로 센서
    def sensor(self) -> str:
        """교차로 센서가 지금 아는 값: clear(사람 없음) | ped(사람 있음) | unknown(모름)."""
        if self.loop.time() < self.scene_until:
            return self.scene
        return "clear"

    def ai_info(self) -> str:
        """AI 전체 응답: 사람이 있으면 정지, 없으면 통과 가능 (센서가 가려져도 AI는 판단한다고 가정)."""
        return "ped" if self.sensor() == "ped" else "clear"

    # ------------------------------------------------------------------ AI 처리 줄
    def _ai_order(self):
        if self.ask:
            return sorted(self.aiq, key=lambda j: (j.followup, j.send_by, j.seq))
        return list(self.aiq)

    def _cur_remaining_est(self, now):
        if self.ai_cur is None:
            return 0.0
        return max(0.0, self.ai_mean - (now - self.ai_cur_start))

    def admission_sweep(self):
        """ASK ② 축약 응답 결정: 마감 순서대로 줄을 세웠을 때 마감 안에 못 끝날 질의는
        AI를 건너뛰고 센서 값으로 즉시 답한다 (줄도 짧아져 뒤 차량에게도 이득)."""
        if not self.aiq:
            return
        now = self.loop.time()
        t = now + self._cur_remaining_est(now)
        for j in self._ai_order():
            if j.followup:
                continue
            if t + self.ai_mean > j.send_by:
                self.aiq.remove(j)
                self.send_coarse(j)
            else:
                t += self.ai_mean

    def pop_ai(self):
        if not self.aiq:
            return None
        if self.ask:
            j = min(self.aiq, key=lambda x: (x.followup, x.send_by, x.seq))
            self.aiq.remove(j)
            return j
        return self.aiq.pop(0)

    async def ai_worker(self):
        while True:
            job = self.pop_ai()
            if job is None:
                self.ai_wake.clear()
                await self.ai_wake.wait()
                continue
            now = self.loop.time()
            if self.ask and not job.followup and now + self.ai_mean > job.send_by:
                self.send_coarse(job)
                continue
            job.svc = model.ai_service_time(self.seed, job.qid, self.ai_mean, self.ai_cv)
            self.ai_cur, self.ai_cur_start = job, now
            await asyncio.sleep(job.svc)
            self.ai_cur = None
            if job.run != self.run:
                continue  # 처리 중에 초기화됨
            self.c["ai_done"] += 1
            self.send_answer(job, "full", self.ai_info())

    # ------------------------------------------------------------------ 응답 만들기
    def choose_paths(self, fid, send_by, dual, first_path):
        addrs = self.fleets.get(fid, {})
        if not self.ask:
            return [first_path] if first_path in addrs else []
        now = self.loop.time()
        if "A" not in addrs:
            return ["B"] if "B" in addrs else []
        paths = ["A"]
        late_on_a = now + self.predict_wait("A", send_by) > send_by - self.b_margin(send_by)
        if (dual or late_on_a or send_by - now < self.urgent_s) and "B" in addrs:
            paths.append("B")
        return paths

    def send_answer(self, job: Job, kind: str, info: str):
        self.jobs.pop(job.qid, None)
        mid = f"{job.qid}/{'F' if kind == 'full' else 'C'}"
        msg = {"t": "AN", "run": self.run, "vid": job.vid, "qid": job.qid, "kind": kind,
               "info": info, "mid": mid}
        paths = self.choose_paths(job.fid, job.send_by, job.dual, job.first_path)
        for p in paths:
            self.enqueue_send(p, msg, job.send_by, job.fid, job.vid, job.t_rx)
        self.answers[job.qid] = (msg, job.send_by, job.t_rx)
        job.t_done = self.loop.time()
        log.debug("답 %s %s: AI까지 %.0fms, 남은 여유 %.0fms, 경로 %s, A줄 %d B줄 %d", job.qid, kind,
                  (job.t_done - job.t_rx) * 1000, (job.send_by - job.t_done) * 1000, paths,
                  len(self.sendq['A']), len(self.sendq['B']))
        self.c["ans_msgs"] += 1
        self.c["ans_extra"] += max(0, len(paths) - 1)
        self.c[kind] += 1
        v = self.vehicles.get(job.vid)
        if v:
            v.answered = True
            v.need_clear = info != "clear"

    def send_coarse(self, job: Job):
        info = self.sensor()
        self.c["coarse_info"][info] += 1
        self.send_answer(job, "coarse", info)
        if info == "unknown" and job.run == self.run:
            # '모름'으로 답한 질의는 AI 작업을 남겨 전체 응답이 뒤따르게 한다. 차는 새 질의 대신 이 답을 기다린다.
            # 급한 작업 뒤에 처리한다 (followup)
            job.followup = True
            self.jobs[job.qid] = job
            self.aiq.append(job)
            self.c["followups"] += 1
            self.ai_wake.set()

    def send_push(self, v: VehInfo, now: float):
        """ASK ① 사전 알림: 질의가 오기 전에 교차로가 아는 정보를 먼저 보낸다."""
        v.pushes += 1
        v.last_push = now
        msg = {"t": "AN", "run": self.run, "vid": v.vid, "qid": None, "kind": "push",
               "info": self.sensor(), "mid": f"{v.vid}/P{v.pushes}"}
        paths = [p for p in PATHS if p in self.fleets.get(v.fid, {})]
        for p in paths:
            self.enqueue_send(p, msg, v.send_by, v.fid, v.vid, now)
        self.c["push"] += 1
        self.c["ans_extra"] += max(0, len(paths) - 1)
        v.need_clear = msg["info"] != "clear"

    async def push_loop(self):
        while True:
            await asyncio.sleep(0.02)
            if not self.ask or self.run == 0:
                continue
            now = self.loop.time()
            for vid, v in list(self.vehicles.items()):
                if now - v.last > 20:
                    del self.vehicles[vid]
                    continue
                if v.need_clear and now - v.last < 1.0 and now - v.last_push >= 0.3 and self.sensor() == "clear":
                    self.send_push(v, now)   # 보행자가 지나감 → 묻기 전에 '사람 없음'을 먼저 보냄
                    self.c["clear_push"] += 1
                    continue
                if v.answered or v.has_query or v.send_by is None or v.pushes >= 3:
                    continue
                if v.send_by - now <= self.push_horizon and now - v.last_push >= 0.4:
                    self.send_push(v, now)
            if self.aiq:
                self.admission_sweep()
            self.reroute_sweep(now)

    def reroute_sweep(self, now):
        """SafeLink(서버 쪽): A 전송 줄에서 마감 안에 못 나갈 것으로 보이는 답은 B로도 보낸다."""
        rate = self.dl_rate["A"]
        if not rate or rate <= 0 or not self.sendq["A"]:
            return
        t = now
        for it in self._send_order("A"):
            t += 1.0 / rate
            # B 줄에서 기다릴 시간과 여유 0.2초를 미리 빼고 판단한다
            if t > it.send_by - self.b_margin(it.send_by) and "B" in self.fleets.get(it.fid, {}):
                before = len(self.sendq["B"])
                self.enqueue_send("B", it.msg, it.send_by, it.fid, it.vid, it.t_ref)
                if len(self.sendq["B"]) > before:
                    self.c["ans_extra"] += 1

    # ------------------------------------------------------------------ 하향 전송 줄
    def enqueue_send(self, p, msg, send_by, fid, vid, t_ref):
        mid = msg.get("mid")
        if any(it.msg.get("mid") == mid for it in self.sendq[p]):
            return  # 같은 답이 이미 이 경로의 전송 줄에 있다 (재질의마다 쌓이지 않게)
        self.seq += 1
        prio = send_by if self.ask else self.seq
        self.sendq[p].append(SendItem(prio, self.seq, msg, fid, vid, t_ref, send_by))
        self.max_sq[p] = max(self.max_sq[p], len(self.sendq[p]))
        self.send_wake[p].set()

    def _edf_key(self, it, now):
        """마감 순서. 단, 이미 마감을 넘긴 답은 제시간에 갈 수 있는 답 뒤로 미룬다
        (과부하에서 늦은 답이 앞자리를 차지해 다른 답까지 늦어지는 연쇄를 막는다)."""
        return (0 if it.send_by >= now else 1, it.prio, it.seq)

    def _send_order(self, p):
        q = self.sendq[p]
        if not self.ask:
            return list(q)
        now = self.loop.time()
        return sorted(q, key=lambda it: self._edf_key(it, now))

    def b_margin(self, send_by) -> float:
        return self.predict_wait("B", send_by) + 0.2

    def predict_wait(self, p, send_by) -> float:
        rate = self.dl_rate[p]
        if not rate or rate <= 0:
            return 0.0
        now = self.loop.time()
        ahead = sum(1 for it in self.sendq[p]
                    if (not self.ask) or (it.send_by >= now and it.prio <= send_by))
        return (ahead + 1) / rate

    def pop_send(self, p):
        q = self.sendq[p]
        if not q:
            return None
        if self.ask:
            now = self.loop.time()
            it = min(q, key=lambda x: self._edf_key(x, now))
            q.remove(it)
            return it
        return q.pop(0)

    async def sender(self, p):
        next_t = 0.0
        while True:
            if not self.sendq[p]:
                self.send_wake[p].clear()
                await self.send_wake[p].wait()
                continue
            now = self.loop.time()
            if now < next_t:
                await asyncio.sleep(next_t - now)
                continue
            it = self.pop_send(p)
            if it is None or it.msg.get("run") != self.run:
                continue
            addr = self.fleets.get(it.fid, {}).get(p)
            if addr is None:
                self.c["no_addr"] += 1
                continue
            out = dict(it.msg)
            out["path"] = p
            out["srv"] = round((now - it.t_ref) * 1000)
            self.socks[p].send_msg(out, addr)
            self.c[f"sent_{p}"] += 1
            if now > it.send_by:
                self.c["late_sends"] += 1
                # 늦은 답은 사본 하나면 충분하다: 다른 경로 줄에 남은 같은 답은 지운다
                other = "B" if p == "A" else "A"
                self.sendq[other] = [x for x in self.sendq[other] if x.msg.get("mid") != it.msg.get("mid")]
            rate = self.dl_rate[p]
            next_t = now + (1.0 / rate if rate and rate > 0 else 0.0)

    # ------------------------------------------------------------------ 제어·보고
    def on_ctrl(self, data: bytes, addr):
        msg = decode(data)
        if not msg:
            return
        cmd = msg.get("cmd")
        if cmd in ("start", "reset"):
            run = int(msg.get("run", 0))
            if run != self.run or cmd == "reset":
                self.reset_state(run)
                srv = (msg.get("timeline") or {}).get("server") or {}
                if "ai_mean_ms" in srv:
                    self.ai_mean = float(srv["ai_mean_ms"]) / 1000
                if "ai_cv" in srv:
                    self.ai_cv = float(srv["ai_cv"])
                if msg.get("seed") is not None:
                    self.seed = int(msg["seed"])
                log.info("새 실행 run=%s (AI 평균 %.0fms)", run, self.ai_mean * 1000)
        elif cmd == "set":
            for p, r in (msg.get("dl_rate") or {}).items():
                if p in self.dl_rate and r is not None and self.dl_rate[p] != float(r):
                    self.dl_rate[p] = float(r)
                    log.info("경로 %s 하향 용량 %.1f건/초", p, self.dl_rate[p])
                    self.send_wake[p].set()
        elif cmd == "scene":
            state = msg.get("state", "clear")
            self.scene = state
            self.scene_until = self.loop.time() + float(msg.get("dur", 5.0)) if state != "clear" else 0.0
            log.info("교차로 상황: %s (%.1fs)", state, float(msg.get("dur", 0)))

    def snapshot(self) -> dict:
        now = self.loop.time()
        cur = self.ai_cur
        t = now + (max(0.0, cur.svc - (now - self.ai_cur_start)) if cur else 0.0)
        aiq = []
        for j in self._ai_order()[:60]:
            t += self.ai_mean
            aiq.append([j.vid, round((j.send_by - t) * 1000)])
        sq = {}
        for p in PATHS:
            rate = self.dl_rate[p]
            step = 1.0 / rate if rate and rate > 0 else 0.0
            tt = now
            items = []
            for it in self._send_order(p)[:60]:
                tt += step
                items.append([it.vid, round((it.send_by - tt) * 1000), it.msg.get("kind", "")[:1]])
            sq[p] = {"len": len(self.sendq[p]), "items": items}
        ai_cur = None
        if cur:
            ai_cur = [cur.vid, round(min(1.0, (now - self.ai_cur_start) / cur.svc), 2),
                      round((cur.send_by - now) * 1000)]
        return {"src": "server", "world": self.world, "policy": self.policy, "run": self.run,
                "counters": self.c, "aiq_len": len(self.aiq), "aiq": aiq, "ai_cur": ai_cur,
                "sq": sq, "dl_rate": self.dl_rate, "scene": self.sensor(), "max_aiq": self.max_aiq,
                "max_sq": self.max_sq, "known": len(self.vehicles), "ai_mean_ms": self.ai_mean * 1000}

    async def telemetry_loop(self):
        while True:
            self.ctrl.sendto(encode(self.snapshot()), self.telemetry)
            await asyncio.sleep(0.1)


async def main(args):
    srv = EdgeServer(args)
    await asyncio.gather(srv.ai_worker(), srv.sender("A"), srv.sender("B"),
                         srv.push_loop(), srv.telemetry_loop())


def build_parser():
    ap = argparse.ArgumentParser(description="교차로 장치 + 엣지 AI 서버")
    ap.add_argument("--world", default="ask")
    ap.add_argument("--policy", choices=["fifo", "ask"], default="ask")
    ap.add_argument("--bind-a", default="127.0.0.1:47201", help="경로 A(기지국 경유) 수신 주소")
    ap.add_argument("--bind-b", default="127.0.0.1:47202", help="경로 B(직접통신) 수신 주소")
    ap.add_argument("--ctrl", default="127.0.0.1:47203")
    ap.add_argument("--ai-mean-ms", type=float, default=80.0, help="AI 처리 시간 평균 [ms]")
    ap.add_argument("--ai-cv", type=float, default=0.5, help="AI 처리 시간 변동계수")
    ap.add_argument("--dl-rate-a", type=float, default=30.0, help="경로 A 하향 전송 용량 [건/초], 0=무제한")
    ap.add_argument("--dl-rate-b", type=float, default=30.0, help="경로 B 하향 전송 용량 [건/초], 0=무제한")
    ap.add_argument("--push-horizon", type=float, default=1.0, help="사전 알림을 보내는 마감 임박 기준 [s]")
    ap.add_argument("--urgent-ms", type=float, default=200.0, help="이보다 마감이 짧으면 두 경로로 보냄 [ms]")
    ap.add_argument("--seed", type=int, default=20261204)
    util.common_args(ap)
    return ap


if __name__ == "__main__":
    a = build_parser().parse_args()
    util.setup_logging(f"server-{a.world}", a.verbose)
    if a.watch_stdin:
        util.watch_parent_stdin()
    util.run_async(main(a))
