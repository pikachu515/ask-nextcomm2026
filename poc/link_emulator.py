"""링크 에뮬레이터: 경로 하나를 흉내내는 UDP 중계 프로세스.

Windows에는 Linux의 tc netem이 없으므로, 차량과 서버 사이에 이 중계기를 두고
지나가는 데이터그램에 지연·흔들림(지터)·손실·끊김을 소프트웨어로 준다.

  차량 ──UDP──▶ [중계기 listen] ──(손상 적용)──▶ 서버
  차량 ◀──UDP── [중계기 listen] ◀──(손상 적용)── 서버

- 차량 주소마다 서버 쪽 소켓을 하나씩 만들어, 서버 응답을 원래 차량에게 돌려준다.
- 손상 값은 제어 포트로 실시간 변경한다 (대시보드 버튼·시나리오).
- 패킷은 실제 운영체제 UDP 스택을 지난다. 무선 구간 자체는 흉내낸 것이다.

예)
  python link_emulator.py --world ask --name A --listen 127.0.0.1:47211 \
         --target 127.0.0.1:47201 --ctrl 127.0.0.1:47213
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import random
import time

from askpoc import util
from askpoc.net import UdpSock, decode, encode, parse_addr

log = logging.getLogger("relay")

PARAM_KEYS = ("delay_ms", "jitter_ms", "loss", "down", "rate_kbps", "qlimit_ms")


class DirStats:
    """한 방향(up: 차량→서버, dn: 서버→차량) 통계."""

    def __init__(self):
        self.rx = 0
        self.fwd = 0
        self.drop_loss = 0
        self.drop_down = 0
        self.drop_queue = 0

    def as_dict(self):
        return {"rx": self.rx, "fwd": self.fwd, "drop_loss": self.drop_loss,
                "drop_down": self.drop_down, "drop_queue": self.drop_queue}


class LinkEmulator:
    def __init__(self, args):
        self.args = args
        self.loop = asyncio.get_running_loop()
        self.world = args.world
        self.name = args.name
        self.target = parse_addr(args.target)
        self.telemetry = parse_addr(args.telemetry)
        self.rng = random.Random(f"{args.seed}:{args.name}")
        self.params = {"delay_ms": args.delay_ms, "jitter_ms": args.jitter_ms, "loss": args.loss,
                       "down": False, "rate_kbps": args.rate_kbps, "qlimit_ms": args.qlimit_ms}
        self.stats = {"up": DirStats(), "dn": DirStats()}
        self.busy_until = {"up": 0.0, "dn": 0.0}
        self.clients: dict[tuple, UdpSock] = {}
        self.client_seen: dict[tuple, float] = {}
        self.run = 0
        # 서버 쪽 소켓은 대상 주소와 같은 종류로 묶는다 (127.0.0.1이면 방화벽 경고가 뜨지 않는다)
        self.up_bind = args.up_bind or ("127.0.0.1" if self.target[0].startswith("127.") else "0.0.0.0")
        lh, lp = parse_addr(args.listen)
        self.listen = UdpSock(self.loop, lh, lp, self.on_client_packet, name=f"relay-{self.name}-listen")
        ch, cp = parse_addr(args.ctrl)
        self.ctrl = UdpSock(self.loop, ch, cp, self.on_ctrl, name=f"relay-{self.name}-ctrl")
        self._last_rate = (time.monotonic(), self._totals())
        self._rates = {}
        log.info("경로 %s 중계 시작: %s → %s", self.name, self.listen.addr, self.target)

    # ---------- 데이터 경로 ----------
    def on_client_packet(self, data: bytes, addr):
        up = self.clients.get(addr)
        if up is None:
            up = UdpSock(self.loop, self.up_bind, 0,
                         lambda d, a, c=addr: self.on_server_packet(d, c),
                         name=f"relay-{self.name}-up")
            self.clients[addr] = up
        self.client_seen[addr] = self.loop.time()
        self.impair("up", data, lambda: up.sendto(data, self.target))

    def on_server_packet(self, data: bytes, client):
        self.impair("dn", data, lambda: self.listen.sendto(data, client))

    def impair(self, direction: str, data: bytes, deliver):
        st = self.stats[direction]
        st.rx += 1
        p = self.params
        if p["down"]:
            st.drop_down += 1
            return
        if p["loss"] > 0 and self.rng.random() < p["loss"]:
            st.drop_loss += 1
            return
        now = self.loop.time()
        depart = now
        if p["rate_kbps"] and p["rate_kbps"] > 0:
            # 선택 기능: 대역폭 제한(전송 시간) + 대기열 길이 제한(꼬리 버림)
            start = max(now, self.busy_until[direction])
            if (start - now) * 1000 > p["qlimit_ms"]:
                st.drop_queue += 1
                return
            depart = start + len(data) * 8 / (p["rate_kbps"] * 1000)
            self.busy_until[direction] = depart
        jitter = p["jitter_ms"] * (2 * self.rng.random() - 1)
        delay = max(0.0, p["delay_ms"] + jitter) / 1000
        self.loop.call_at(depart + delay, self._deliver, st, deliver)

    @staticmethod
    def _deliver(st: DirStats, deliver):
        if deliver():
            st.fwd += 1

    # ---------- 제어 ----------
    def on_ctrl(self, data: bytes, addr):
        msg = decode(data)
        if not msg:
            return
        cmd = msg.get("cmd")
        if cmd == "set":
            changed = {}
            for k in PARAM_KEYS:
                if k in msg and msg[k] is not None:
                    val = bool(msg[k]) if k == "down" else float(msg[k])
                    if self.params.get(k) != val:
                        changed[k] = val
                    self.params[k] = val
            if changed:
                log.info("경로 %s 설정 변경: %s", self.name, changed)
        elif cmd in ("start", "reset"):
            self.run = int(msg.get("run", self.run))
            self.stats = {"up": DirStats(), "dn": DirStats()}
            self.busy_until = {"up": 0.0, "dn": 0.0}
            self._last_rate = (time.monotonic(), self._totals())
            log.info("경로 %s 통계 초기화 (run %s)", self.name, self.run)

    # ---------- 상태 보고 ----------
    def _totals(self):
        return {d: s.as_dict() for d, s in self.stats.items()}

    def _update_rates(self):
        now = time.monotonic()
        t0, old = self._last_rate
        if now - t0 < 0.9:
            return
        cur = self._totals()
        dt = now - t0
        rates = {}
        for d in ("up", "dn"):
            for k in ("fwd", "drop_loss", "drop_down", "drop_queue"):
                rates[f"{d}_{k}"] = round((cur[d][k] - old[d][k]) / dt, 1)
        self._rates = rates
        self._last_rate = (now, cur)

    async def telemetry_loop(self):
        while True:
            self._update_rates()
            # 오래 조용한 차량 주소의 서버 쪽 소켓은 닫는다
            now = self.loop.time()
            for addr, seen in list(self.client_seen.items()):
                if now - seen > 120:
                    self.clients.pop(addr).close()
                    del self.client_seen[addr]
            snap = {"src": "relay", "world": self.world, "name": self.name, "run": self.run,
                    "params": self.params, "stats": self._totals(), "rates": self._rates,
                    "clients": len(self.clients), "listen": list(self.listen.addr)}
            self.ctrl.sendto(encode(snap), self.telemetry)
            await asyncio.sleep(0.25)


async def main(args):
    emu = LinkEmulator(args)
    await emu.telemetry_loop()


def build_parser():
    ap = argparse.ArgumentParser(description="경로 하나를 흉내내는 UDP 링크 에뮬레이터")
    ap.add_argument("--world", default="ask", help="이 중계기가 속한 비교 세계 이름 (fifo|ask)")
    ap.add_argument("--name", required=True, help="경로 이름 (A|B)")
    ap.add_argument("--listen", required=True, help="차량 쪽 수신 주소 host:port")
    ap.add_argument("--target", required=True, help="서버 주소 host:port")
    ap.add_argument("--ctrl", default="127.0.0.1:0", help="제어 포트 host:port")
    ap.add_argument("--up-bind", default=None, help="서버 쪽 소켓을 묶을 IP (기본: 자동)")
    ap.add_argument("--seed", type=int, default=20261204)
    ap.add_argument("--delay-ms", type=float, default=10.0)
    ap.add_argument("--jitter-ms", type=float, default=0.0)
    ap.add_argument("--loss", type=float, default=0.0)
    ap.add_argument("--rate-kbps", type=float, default=0.0, help="0이면 대역폭 제한 없음")
    ap.add_argument("--qlimit-ms", type=float, default=300.0)
    util.common_args(ap)
    return ap


if __name__ == "__main__":
    a = build_parser().parse_args()
    util.setup_logging(f"relay-{a.world}-{a.name}", a.verbose)
    if a.watch_stdin:
        util.watch_parent_stdin()
    util.run_async(main(a))
