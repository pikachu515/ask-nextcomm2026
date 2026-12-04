"""UDP 소켓과 메시지 형식.

모든 메시지는 JSON 한 덩어리를 UDP 데이터그램 하나에 담는다.
주요 메시지 종류(필드 "t")는 다음과 같다.

  Q   차량 → 서버   질의 "지나가도 되나요?" (vid, qid, att, rem=남은 마감 ms, dual=두 경로 여부)
  BC  차량 → 서버   상태 알림(비콘). 서버가 접근 차량을 미리 알게 한다 (ASK 방식만)
  PI  차량 → 서버   경로 점검(ping). 서버는 같은 경로로 PO를 돌려준다
  AN  서버 → 차량   응답. kind = full(AI 전체 응답) | coarse(축약 응답) | push(사전 알림)
                    info = clear(사람 없음·통과 가능) | ped(사람 있음) | unknown(모름)
                    mid  = 메시지 번호. 두 경로로 보낸 사본은 같은 mid를 가지며 받는 쪽이 하나만 쓴다

제어용 메시지(필드 "cmd")는 대시보드가 각 프로세스의 제어 포트로 보낸다.
"""
from __future__ import annotations

import json
import logging
import socket
from typing import Callable

log = logging.getLogger("askpoc.net")

MAX_DGRAM = 65507


def parse_addr(text, default_host: str = "127.0.0.1"):
    """'host:port' 문자열을 (host, port)로 바꾼다. None이면 None."""
    if text is None:
        return None
    if isinstance(text, (tuple, list)):
        return (str(text[0]), int(text[1]))
    host, _, port = str(text).rpartition(":")
    return (host or default_host, int(port))


def fmt_addr(addr) -> str:
    return f"{addr[0]}:{addr[1]}"


def encode(msg: dict) -> bytes:
    return json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def decode(data: bytes):
    try:
        msg = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return msg if isinstance(msg, dict) else None


class UdpSock:
    """asyncio 선택자 루프에 붙는 논블로킹 UDP 소켓.

    Windows에서는 닫힌 포트로 보낸 뒤 recvfrom이 ConnectionResetError를 내는 일이 있다
    (ICMP 포트 닿지 않음 통지). 이 오류는 무시하고 계속 받는다.
    """

    def __init__(self, loop, host: str, port: int, on_packet: Callable[[bytes, tuple], None],
                 name: str = "udp", rcvbuf: int = 1 << 20):
        self.loop = loop
        self.name = name
        self.on_packet = on_packet
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, rcvbuf)
        except OSError:
            pass
        self.sock.bind((host, int(port)))
        self.sock.setblocking(False)
        self.addr = self.sock.getsockname()
        self.closed = False
        self.send_errors = 0
        loop.add_reader(self.sock.fileno(), self._readable)

    def _readable(self):
        for _ in range(512):
            try:
                data, addr = self.sock.recvfrom(MAX_DGRAM)
            except (BlockingIOError, InterruptedError):
                return
            except ConnectionResetError:
                continue
            except OSError:
                return
            try:
                self.on_packet(data, addr)
            except Exception:  # 수신 처리 오류가 소켓을 멈추지 않게 한다
                log.exception("%s: 수신 처리 중 오류", self.name)

    def sendto(self, data: bytes, addr) -> bool:
        if self.closed or addr is None:
            return False
        try:
            self.sock.sendto(data, addr)
            return True
        except (BlockingIOError, InterruptedError, ConnectionResetError, OSError):
            self.send_errors += 1
            return False

    def send_msg(self, msg: dict, addr) -> bool:
        return self.sendto(encode(msg), addr)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.loop.remove_reader(self.sock.fileno())
        except Exception:
            pass
        self.sock.close()
