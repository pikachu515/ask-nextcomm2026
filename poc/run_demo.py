"""한 명령으로 PoC를 띄운다.

단일 PC (기본): 두 비교 세계(기존 방식, ASK)를 한 PC에서 동시에 실행한다.
  python run_demo.py                 화면을 열고 5초 뒤 자동 시나리오 시작
  python run_demo.py --headless      화면 없이 실행하고 결과만 저장 (검증용)
  python run_demo.py --interactive   시나리오 없이 버튼으로만 조작
  python run_demo.py --only ask      ASK 세계만 실행

다중 기기: 설정 파일(config/multi_device.example.json 참고)에 IP를 적고 기기마다 역할을 정한다.
  노트북 1:  python run_demo.py --multi config/multi_device.json --role server
  노트북 2:  python run_demo.py --multi config/multi_device.json --role vehicle

프로세스 구성 (세계마다):
  vehicle.py ─A→ link_emulator.py(A) ─→ server.py
             ─B→ link_emulator.py(B) ─→
  모든 프로세스 ─상태(UDP)→ dashboard/app.py ─HTTP/SSE→ 브라우저
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

POC = Path(__file__).resolve().parent
WORLDS = ["fifo", "ask"]
VERBOSE = False


def ports(base, i):
    """세계 i(0=fifo, 1=ask)의 포트 계획."""
    b = base + 100 * (i + 1)
    return {"srv_a": b + 1, "srv_b": b + 2, "srv_c": b + 3, "rel_a": b + 11, "rel_a_c": b + 13,
            "rel_b": b + 21, "rel_b_c": b + 23, "fleet_c": b + 31}


def build_plan(args, cfg):
    """(이름, 역할, 인자 목록)의 목록을 만든다. 역할: server | vehicle."""
    worlds = cfg.get("worlds", WORLDS) if args.only is None else [args.only]
    base = int(cfg.get("base_port", args.base_port))
    tel_port = base + 900
    sh = cfg.get("server_host", {"A": "127.0.0.1", "B": "127.0.0.1"})
    vh = cfg.get("vehicle_host", {"A": "127.0.0.1", "B": "127.0.0.1"})
    dash_host = cfg.get("dashboard_host", "127.0.0.1")
    emu = cfg.get("use_emulator", not args.no_emulator)
    multi = bool(args.multi)
    tl = ["--timeline", args.timeline] if args.timeline else []
    seed = ["--seed", str(args.seed)] if args.seed is not None else []
    plan, expect = [], []
    for w in worlds:
        i = WORLDS.index(w)
        p = ports(base, i)
        if emu:
            srv_bind_a, srv_bind_b = f"127.0.0.1:{p['srv_a']}", f"127.0.0.1:{p['srv_b']}"
            dest_a, dest_b = f"{sh['A']}:{p['rel_a']}", f"{sh['B']}:{p['rel_b']}"
        else:
            srv_bind_a, srv_bind_b = f"{sh['A']}:{p['srv_a']}", f"{sh['B']}:{p['srv_b']}"
            dest_a, dest_b = f"{sh['A']}:{p['srv_a']}", f"{sh['B']}:{p['srv_b']}"
        tel_local = f"127.0.0.1:{tel_port}"
        plan.append((f"server-{w}", "server", ["server.py", "--world", w, "--policy", w,
                                               "--bind-a", srv_bind_a, "--bind-b", srv_bind_b,
                                               "--ctrl", f"127.0.0.1:{p['srv_c']}", "--telemetry", tel_local]))
        expect.append(f"server:{w}")
        if emu:
            for name, lp, cp, sp in (("A", p["rel_a"], p["rel_a_c"], p["srv_a"]), ("B", p["rel_b"], p["rel_b_c"], p["srv_b"])):
                plan.append((f"relay-{w}-{name}", "server", [
                    "link_emulator.py", "--world", w, "--name", name, "--listen", f"{sh[name]}:{lp}",
                    "--target", f"127.0.0.1:{sp}", "--ctrl", f"127.0.0.1:{cp}", "--telemetry", tel_local]))
                expect.append(f"relay:{w}:{name}")
        plan.append((f"fleet-{w}", "vehicle", [
            "vehicle.py", "--world", w, "--policy", w, "--path-a", dest_a, "--path-b", dest_b,
            "--bind-a", vh["A"], "--bind-b", vh["B"], "--ctrl", f"{vh['B']}:{p['fleet_c']}",
            "--telemetry", f"{dash_host}:{tel_port}" if multi else tel_local]))
        expect.append(f"fleet:{w}")
    dash = ["dashboard/app.py", "--http", f"127.0.0.1:{args.http_port}",
            "--telemetry", f"{'0.0.0.0' if multi else '127.0.0.1'}:{tel_port}",
            "--worlds", ",".join(worlds), "--expect", ",".join(expect),
            "--countdown", str(args.countdown), "--mode", "multi" if multi else "single", *tl, *seed]
    if args.headless:
        dash.append("--exit-when-done")
    if args.interactive:
        dash.append("--interactive")
    if args.manual_start:
        dash.append("--manual-start")
    plan.insert(0, ("dashboard", "server", dash))
    return plan


def port_free(port, host="127.0.0.1"):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def launch(plan, logdir):
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    procs = []
    for name, _, argv in plan:
        logf = open(logdir / f"{name}.log", "w", encoding="utf-8")
        extra = ["--verbose"] if VERBOSE else []
        p = subprocess.Popen([sys.executable, *argv, "--watch-stdin", *extra], cwd=POC, env=env,
                             stdin=subprocess.PIPE, stdout=logf, stderr=subprocess.STDOUT, creationflags=flags)
        procs.append((name, p, logf))
        if name == "dashboard":
            time.sleep(0.6)  # 상태 수집 포트가 먼저 열리도록
    return procs


def stop_all(procs):
    for name, p, logf in procs:
        if p.poll() is None:
            try:
                p.stdin.close()
            except Exception:
                pass
    deadline = time.time() + 3
    for name, p, logf in procs:
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()
        logf.close()


def newest_result(since):
    root = POC / "results"
    if not root.exists():
        return None
    dirs = [d for d in root.iterdir() if d.is_dir() and d.stat().st_mtime >= since - 1]
    return max(dirs, key=lambda d: d.stat().st_mtime) if dirs else None


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="ASK 실통신 PoC 실행기")
    ap.add_argument("--headless", action="store_true", help="화면 없이 실행하고 결과 저장 후 종료")
    ap.add_argument("--interactive", action="store_true", help="자동 시나리오 없이 버튼으로만 조작")
    ap.add_argument("--manual-start", action="store_true", help="화면에서 시작 버튼을 눌러야 시작")
    ap.add_argument("--only", choices=WORLDS, default=None, help="한 세계만 실행")
    ap.add_argument("--timeline", default=None, help="시나리오 JSON 경로")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--countdown", type=float, default=5.0)
    ap.add_argument("--no-emulator", action="store_true", help="링크 에뮬레이터 없이 직접 연결")
    ap.add_argument("--base-port", type=int, default=47000)
    ap.add_argument("--http-port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--multi", default=None, help="다중 기기 설정 JSON 경로")
    ap.add_argument("--role", choices=["server", "vehicle", "all"], default="all", help="다중 기기에서 이 기기의 역할")
    ap.add_argument("--verbose", action="store_true", help="자세한 로그")
    args = ap.parse_args()
    global VERBOSE
    VERBOSE = args.verbose

    cfg = {}
    if args.multi:
        with open(args.multi, encoding="utf-8") as f:
            cfg = json.load(f)
    plan = build_plan(args, cfg)
    if args.role != "all":
        plan = [x for x in plan if x[1] == args.role]
    has_dash = any(n == "dashboard" for n, _, _ in plan)
    if has_dash and not port_free(args.http_port):
        print(f"[오류] 포트 {args.http_port}을 이미 쓰고 있습니다. 이전 실행이 남아 있는지 확인하세요.")
        return 1

    stamp = time.strftime("%Y%m%d-%H%M%S")
    logdir = POC / "logs" / stamp
    logdir.mkdir(parents=True, exist_ok=True)
    t_launch = time.time()
    procs = launch(plan, logdir)
    url = f"http://127.0.0.1:{args.http_port}/"
    print(f"프로세스 {len(procs)}개 실행: " + ", ".join(n for n, _, _ in procs))
    print(f"로그: {logdir}")
    if has_dash:
        print(f"대시보드: {url}  (브라우저에서 F11로 전체 화면, 1920×1080 권장)")
        if not args.headless and not args.no_browser:
            webbrowser.open(url)
    print("끝내려면 Ctrl+C" if not args.headless else "화면 없이 시나리오 실행 중…")
    rc = 0
    try:
        while True:
            time.sleep(0.5)
            dead = [(n, p.returncode) for n, p, _ in procs if p.poll() is not None]
            if args.headless and any(n == "dashboard" for n, _ in dead):
                break
            bad = [(n, c) for n, c in dead if n != "dashboard" or not args.headless]
            if bad:
                print(f"[오류] 프로세스가 멈췄습니다: {bad}. 로그를 확인하세요: {logdir}")
                rc = 1
                break
    except KeyboardInterrupt:
        print("\n종료합니다…")
    finally:
        stop_all(procs)
    res = newest_result(t_launch)
    if res and (res / "summary.md").exists():
        print("\n" + (res / "summary.md").read_text(encoding="utf-8"))
        print(f"결과 폴더: {res}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
