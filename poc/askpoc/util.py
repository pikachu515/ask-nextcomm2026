"""실행 보조 함수."""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading


def enable_high_res_timer():
    """Windows 기본 타이머 간격(약 15.6ms)을 1ms로 줄인다. 관리자 권한은 필요 없다.

    지연 에뮬레이션과 AI 처리 시간 흉내가 ms 단위로 맞도록 하기 위함이다.
    """
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass


def watch_parent_stdin():
    """부모(run_demo.py)가 끝나 표준입력 파이프가 닫히면 이 프로세스도 끝낸다.

    run_demo.py가 강제 종료되어도 자식 프로세스가 포트를 잡은 채 남지 않게 한다.
    """
    def _watch():
        try:
            while sys.stdin.read(1024):
                pass
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=_watch, name="parent-watch", daemon=True).start()


def setup_logging(name: str, verbose: bool = False):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format=f"%(asctime)s.%(msecs)03d [{name}] %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )


def run_async(main_coro):
    """선택자 기반 이벤트 루프로 실행한다 (Windows에서도 UDP 처리가 안정적)."""
    enable_high_res_timer()
    try:
        asyncio.run(main_coro, loop_factory=asyncio.SelectorEventLoop)
    except KeyboardInterrupt:
        pass


def common_args(parser):
    parser.add_argument("--telemetry", default="127.0.0.1:47900",
                        help="대시보드 상태 수집 주소 host:port")
    parser.add_argument("--watch-stdin", action="store_true",
                        help="부모 프로세스가 끝나면 함께 종료 (run_demo.py가 사용)")
    parser.add_argument("--verbose", action="store_true")
    return parser
