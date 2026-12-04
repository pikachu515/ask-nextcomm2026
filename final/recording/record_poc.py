"""PoC 대시보드를 1920x1080으로 자동 녹화한다 (Edge headless + CDP 화면 전송).

사용법
  python record_poc.py <poc 폴더> <출력 폴더> [끝난 뒤 머무는 초=10] [시나리오 json]

출력 폴더에 남는 것
  frames/, frames.txt   프레임과 ffmpeg concat 목록
  원본.mp4               자막 없는 영상
  timing.json           영상 기준 시각: 시나리오 시작(t_run), 끝(t_done), 결과 폴더
  final.png             마지막 화면
"""
import base64, json, socket, subprocess, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

POC = Path(sys.argv[1])
OUT = Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
HOLD = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0
TL = sys.argv[4] if len(sys.argv) > 4 else None

def up(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close(); return True
    except OSError:
        return False

cmd = [sys.executable, "-X", "utf8", "run_demo.py", "--no-browser", "--countdown", "14"]   # Edge 를 처음 켜는 시간을 빼도 카운트다운이 몇 초 남도록
if TL:
    cmd += ["--timeline", TL]
demo = subprocess.Popen(cmd, cwd=POC, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                        stdout=open(OUT / "demo_stdout.txt", "w", encoding="utf-8"), stderr=subprocess.STDOUT)
t0 = time.time()
try:
    while not up(8765):
        if time.time() - t0 > 20: raise SystemExit("dashboard not up")
        time.sleep(0.1)
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 1920, "height": 1080})
        page = ctx.new_page()
        cdp = ctx.new_cdp_session(page)
        frames = []
        FR = OUT / "frames"; FR.mkdir(exist_ok=True)
        def on_frame(ev):
            i = len(frames)
            (FR / f"f{i:05d}.jpg").write_bytes(base64.b64decode(ev["data"]))
            frames.append(ev["metadata"]["timestamp"])
            try:
                cdp.send("Page.screencastFrameAck", {"sessionId": ev["sessionId"]})
            except Exception:
                pass  # 녹화를 멈춘 뒤 도착한 프레임
        cdp.on("Page.screencastFrame", on_frame)
        page.goto("http://127.0.0.1:8765/")
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 90, "maxWidth": 1920, "maxHeight": 1080, "everyNthFrame": 1})
        # 시나리오 시작과 결과 집계 완료 시각을 잰다 (영상 첫 프레임 기준으로 바꿔 저장)
        page.wait_for_function("() => window.ASK && ASK.S && ASK.S.status === 'running'", timeout=60000, polling=50)
        t_run = time.time()
        page.wait_for_function("() => window.ASK && ASK.S && ASK.S.summary", timeout=120000, polling=100)
        t_done = time.time()
        res_dir = page.evaluate("() => ASK.S.results_dir")
        page.wait_for_timeout(HOLD * 1000)
        page.screenshot(path=str(OUT / "final.png"))
        cdp.send("Page.stopScreencast")
        ctx.close(); b.close()
    with open(OUT / "frames.txt", "w", encoding="utf-8") as f:
        for i, ts in enumerate(frames):
            nxt = frames[i + 1] if i + 1 < len(frames) else ts + 0.04
            f.write(f"file 'frames/f{i:05d}.jpg'\nduration {max(nxt - ts, 0.001):.4f}\n")
        f.write(f"file 'frames/f{len(frames)-1:05d}.jpg'\n")
    f0 = frames[0]
    timing = {"t_run": round(t_run - f0, 2), "t_done": round(t_done - f0, 2), "length": round(frames[-1] - f0, 2),
              "frames": len(frames), "results_dir": res_dir, "timeline": TL}
    (OUT / "timing.json").write_text(json.dumps(timing, ensure_ascii=False, indent=2), encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "frames.txt",
                    "-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-crf", "20", "원본.mp4"], cwd=OUT, check=True)
    print(json.dumps(timing, ensure_ascii=False))
finally:
    subprocess.run(["taskkill", "/PID", str(demo.pid), "/T", "/F"], capture_output=True)
