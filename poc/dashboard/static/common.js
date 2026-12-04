/* ASK PoC 화면 공통 모듈: 상태 받기, 차량별 기록 모으기, 논문 형식 그래프(누적분포·시간축), 패킷 기록, 그림 저장.
   design_a/b/c.html 이 같은 모듈을 쓰고 배치와 색만 다르게 한다. 외부 라이브러리 없이 동작한다 (발표장 인터넷 없음 대비). */
(function () {
  const ASK = (window.ASK = {});
  ASK.S = null;
  ASK.rec = {};          // world → Map(id → {spawn, D, rt, ok, m, rs})
  ASK.run = null;
  const listeners = [];
  ASK.onState = (fn) => listeners.push(fn);
  ASK.$ = (s) => document.querySelector(s);

  ASK.MODE_KO = { normal: "정상 통과", coarse: "축약 응답", creep: "서행 통과", stop: "정지선 정지" };
  ASK.PATH_KO = { A: "A 기지국", B: "B 직접통신" };

  ASK.post = (body) => fetch("/api/control", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  ASK.bindControls = (root = document) => {
    root.querySelectorAll("[data-preset]").forEach(b => b.onclick = () => ASK.post({ action: "preset", name: b.dataset.preset }));
    root.querySelectorAll("[data-scene]").forEach(b => b.onclick = () => ASK.post({ action: "scene", state: b.dataset.scene, dur: 5 }));
    root.querySelectorAll("[data-restart]").forEach(b => b.onclick = () => ASK.post({ action: "restart", countdown: 3 }));
    root.querySelectorAll("[data-start]").forEach(b => b.onclick = () => ASK.post({ action: "start" }));
  };

  function absorb(S) {
    if (S.run !== ASK.run) { ASK.run = S.run; ASK.rec = {}; }
    for (const w of S.order) {
      const f = S.worlds[w] && S.worlds[w].fleet;
      if (!ASK.rec[w]) ASK.rec[w] = new Map();
      if (!f || !f.vehicles) continue;
      const m = ASK.rec[w];
      for (const v of f.vehicles) {
        const r = m.get(v.id) || { spawn: f.t - v.age };
        r.D = v.D; r.m = v.m; r.ok = v.ok; r.rs = v.rs;
        if (v.rt != null) r.rt = v.rt;
        m.set(v.id, r);
      }
    }
  }

  ASK.connect = () => {
    const es = new EventSource("/events");
    es.onmessage = (e) => {
      ASK.S = JSON.parse(e.data);
      absorb(ASK.S);
      for (const fn of listeners) fn(ASK.S);
    };
    es.onerror = () => { const c = ASK.$("#conn"); if (c) c.style.display = "block"; };
    es.onopen = () => { const c = ASK.$("#conn"); if (c) c.style.display = "none"; };
  };

  /* ---------- 숫자 ---------- */
  ASK.kpi = (S, w) => {
    const ws = S.worlds[w] || {};
    const f = ws.fleet || {}, s = ws.server || {};
    const st = f.stats || {}, sends = st.sends || {}, sc = s.counters || {};
    const modes = st.modes || {};
    const base = (sends.q_attempts || 0) + (sc.ans_msgs || 0);
    const extra = (sends.q_extra || 0) + (sc.ans_extra || 0);
    return {
      label: ws.label || w, title: ws.title || "",
      judged: st.judged || 0, ontime: st.ontime || 0, pending: st.pending || 0,
      ontime_pct: st.ontime_pct ?? null,
      normal: modes.normal || 0, coarse: modes.coarse || 0, creep: modes.creep || 0,
      stop: modes.stop || 0, stop_ped: modes.stop_ped || 0,
      full_stops: st.full_stops || 0,
      extra_pct: base ? 100 * extra / base : 0, extra_copies: extra,
      extra_per_veh: (st.judged || 0) + (st.pending || 0) ? extra / ((st.judged || 0) + (st.pending || 0)) : 0,
      resp_med_ms: st.resp_med_ms, aiq: s.aiq_len || 0,
    };
  };
  ASK.pct = (x, d = 1) => (x == null ? "–" : x.toFixed(d) + "%");

  /* ---------- 누적분포 자료 ---------- */
  ASK.cdfData = (w) => {
    const m = ASK.rec[w]; if (!m) return { n: 0, xs: [] };
    const judged = [...m.values()].filter(r => r.m && r.m !== "wait");
    const xs = judged.filter(r => r.ok && r.rt != null).map(r => r.rt).sort((a, b) => a - b);
    return { n: judged.length, xs };
  };
  ASK.quantile = (d, q) => {
    if (!d.n) return null;
    const k = Math.ceil(q * d.n) - 1;
    return k < d.xs.length ? d.xs[Math.max(0, k)] : Infinity;   // 마감 안에 못 받은 차는 무한대로 센다
  };
  /* 1초 단위(차량 등장 시각 기준) 마감 안 응답 비율 */
  ASK.seriesData = (w, dur) => {
    const m = ASK.rec[w]; const bins = Array.from({ length: Math.ceil(dur) }, () => [0, 0]);
    if (!m) return bins;
    for (const r of m.values()) {
      if (!r.m || r.m === "wait") continue;
      const i = Math.floor(r.spawn); if (i < 0 || i >= bins.length) continue;
      bins[i][0] += 1; if (r.ok) bins[i][1] += 1;
    }
    return bins;
  };

  /* ---------- 그래프 공통 ---------- */
  function css(name, el) { return getComputedStyle(el || document.documentElement).getPropertyValue(name).trim(); }
  function setup(cv) {
    const dpr = window.devicePixelRatio || 1;
    // 화면 전체를 transform 으로 줄이므로 getBoundingClientRect(줄어든 크기) 대신 배치 크기를 쓴다
    const r = { width: cv.clientWidth, height: cv.clientHeight };
    if (cv.width !== Math.round(r.width * dpr) || cv.height !== Math.round(r.height * dpr)) {
      cv.width = Math.round(r.width * dpr); cv.height = Math.round(r.height * dpr);
    }
    const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { g, W: r.width, H: r.height };
  }
  function theme(cv) {
    return {
      ink: css("--plot-ink", cv) || "#1b2430", muted: css("--plot-muted", cv) || "#6b7280",
      grid: css("--plot-grid", cv) || "#e3e7ec", bg: css("--plot-bg", cv) || "#ffffff",
      base: css("--c-base", cv) || "#7b8594", ask: css("--c-ask", cv) || "#14284b",
      font: css("--plot-font", cv) || "'Malgun Gothic', sans-serif",
      fs: parseFloat(css("--plot-fs", cv)) || 13, lw: parseFloat(css("--plot-lw", cv)) || 2.2,
      shade: css("--phase-shade", cv) || "rgba(20,40,75,0.06)",
    };
  }
  function axes(g, T, x0, y0, x1, y1, xt, yt, xl, yl, fx, fy) {
    g.font = `${T.fs}px ${T.font}`; g.fillStyle = T.muted; g.strokeStyle = T.grid; g.lineWidth = 1;
    for (const v of yt) { const y = fy(v); g.beginPath(); g.moveTo(x0, y); g.lineTo(x1, y); g.stroke();
      g.textAlign = "right"; g.textBaseline = "middle"; g.fillText(v, x0 - 6, y); }
    for (const v of xt) { const x = fx(v); g.beginPath(); g.moveTo(x, y0); g.lineTo(x, y1); g.stroke();
      g.textAlign = "center"; g.textBaseline = "top"; g.fillText(v, x, y0 + 5); }
    g.strokeStyle = T.ink; g.lineWidth = 1.2; g.beginPath(); g.moveTo(x0, y1); g.lineTo(x0, y0); g.lineTo(x1, y0); g.stroke();
    g.fillStyle = T.ink; g.textAlign = "center"; g.textBaseline = "bottom";
    g.fillText(xl, (x0 + x1) / 2, y0 + T.fs * 2.6 + 4);
    g.save(); g.translate(x0 - T.fs * 3.0, (y0 + y1) / 2); g.rotate(-Math.PI / 2); g.textBaseline = "middle"; g.fillText(yl, 0, 0); g.restore();
  }

  /* 응답 시간 누적분포 (CDF). 끝 높이 = 마감 안 응답 비율 */
  ASK.drawCDF = (cv, S, opt = {}) => {
    if (!cv || !S) return;
    const { g, W, H } = setup(cv); const T = theme(cv);
    g.fillStyle = T.bg; g.fillRect(0, 0, W, H);
    const xmax = opt.xmax || 6;
    const L = T.fs * 4.2, R = 14, Tp = opt.legendTop ? T.fs * 2.4 : 10, B = T.fs * 3.4;
    const x0 = L, x1 = W - R, y1 = Tp, y0 = H - B;
    const fx = v => x0 + (x1 - x0) * Math.min(v, xmax) / xmax, fy = v => y0 - (y0 - y1) * v / 100;
    const xt = []; const step = xmax <= 1.5 ? 0.25 : xmax <= 3 ? 0.5 : 1; for (let v = 0; v <= xmax + 1e-9; v += step) xt.push(+v.toFixed(2));
    axes(g, T, x0, y0, x1, y1, xt, [0, 20, 40, 60, 80, 100], opt.xlabel || "응답 시간 [초] (질의 → 유효 응답 수신)", opt.ylabel || "누적 비율 [%]", fx, fy);
    const keys = S.order; const legend = [];
    keys.forEach((w, i) => {
      const d = ASK.cdfData(w); if (!d.n) return;
      const col = i === 0 ? T.base : T.ask;
      g.strokeStyle = col; g.lineWidth = T.lw; g.setLineDash(i === 0 ? (opt.dashBase ? [6, 4] : []) : []);
      g.beginPath(); g.moveTo(fx(0), fy(0));
      d.xs.forEach((x, k) => { const yPrev = 100 * k / d.n, y = 100 * (k + 1) / d.n; g.lineTo(fx(x), fy(yPrev)); g.lineTo(fx(x), fy(y)); });
      g.lineTo(fx(xmax), fy(100 * d.xs.length / d.n)); g.stroke(); g.setLineDash([]);
      const end = 100 * d.xs.length / d.n;
      g.fillStyle = col; g.font = `600 ${T.fs}px ${T.font}`; g.textAlign = "right"; g.textBaseline = "bottom";
      g.fillText(`${end.toFixed(1)}%`, x1 - 2, fy(end) - 3);
      const p50 = ASK.quantile(d, 0.5), p95 = ASK.quantile(d, 0.95);
      const f = v => v === Infinity ? "마감 초과" : v == null ? "–" : `${Math.round(v * 1000)} ms`;
      legend.push([col, `${S.worlds[w].label}  p50 ${f(p50)} · p95 ${f(p95)}`, i === 0 && opt.dashBase]);
    });
    g.font = `${T.fs}px ${T.font}`; g.textBaseline = "middle"; g.textAlign = "left";
    legend.forEach(([c, t, dash], i) => {
      const lw = Math.max(...legend.map(l => g.measureText(l[1]).width)) + 40;
      // legendTop: 그림 위 여백에 가로로 / 기본: 곡선이 잘 지나지 않는 오른쪽 아래
      const y = opt.legendTop ? T.fs * 1.1 : y0 - 16 - (legend.length - 1 - i) * (T.fs + 10);
      const x = opt.legendTop ? x0 + i * lw : x1 - lw;
      g.strokeStyle = c; g.lineWidth = T.lw; g.setLineDash(dash ? [6, 4] : []); g.beginPath(); g.moveTo(x, y); g.lineTo(x + 22, y); g.stroke(); g.setLineDash([]);
      g.fillStyle = T.ink; g.fillText(t, x + 28, y);
    });
  };

  /* 시간축: 1초마다 마감 안 응답 비율 + 장애 구간 음영 */
  ASK.drawSeries = (cv, S, opt = {}) => {
    if (!cv || !S) return;
    const { g, W, H } = setup(cv); const T = theme(cv);
    g.fillStyle = T.bg; g.fillRect(0, 0, W, H);
    const dur = S.duration || 35;
    const L = T.fs * 4.2, R = 14, Tp = T.fs * 2.2, B = T.fs * 3.4;
    const x0 = L, x1 = W - R, y1 = Tp, y0 = H - B;
    const fx = v => x0 + (x1 - x0) * v / dur, fy = v => y0 - (y0 - y1) * v / 100;
    const ph = S.timeline.phases;
    ph.forEach((p, i) => {
      const end = i + 1 < ph.length ? ph[i + 1].t : dur;
      if (i % 2 === 1 || (p.key && p.key !== "normal" && p.key !== "recover")) {
        g.fillStyle = p.key === "normal" || p.key === "recover" ? "transparent" : T.shade;
        g.fillRect(fx(p.t), y1, fx(end) - fx(p.t), y0 - y1);
      }
      if (i > 0) { g.strokeStyle = T.muted; g.lineWidth = 1; g.setLineDash([2, 3]); g.beginPath(); g.moveTo(fx(p.t), y1 - 4); g.lineTo(fx(p.t), y0); g.stroke(); g.setLineDash([]); }
      g.fillStyle = T.muted; g.font = `${T.fs * 0.92}px ${T.font}`; g.textAlign = "left"; g.textBaseline = "top";
      const lab = `${i + 1}. ` + (g.measureText(p.label).width > fx(end) - fx(p.t) - 22 ? p.label.split(/[ ·+]/)[0] : p.label);
      g.save(); g.beginPath(); g.rect(fx(p.t), 0, fx(end) - fx(p.t) - 2, H); g.clip();
      g.fillText(lab, fx(p.t) + 4, 2); g.restore();
    });
    const xt = []; for (let v = 0; v <= dur; v += 5) xt.push(v);
    axes(g, T, x0, y0, x1, y1, xt, [0, 25, 50, 75, 100], opt.xlabel || "시나리오 시각 [초] (차량 등장 기준)", opt.ylabel || "마감 안 응답 [%]", fx, fy);
    if (S.t != null) { g.strokeStyle = T.muted; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(fx(Math.min(S.t, dur)), y1); g.lineTo(fx(Math.min(S.t, dur)), y0); g.stroke(); g.setLineDash([]); }
    S.order.forEach((w, i) => {
      const bins = ASK.seriesData(w, dur); const col = i === 0 ? T.base : T.ask;
      g.strokeStyle = col; g.fillStyle = col; g.lineWidth = T.lw; g.setLineDash(i === 0 && opt.dashBase ? [6, 4] : []);
      g.beginPath(); let started = false;
      bins.forEach(([n, ok], k) => { if (!n) { started = false; return; } const x = fx(k + 0.5), y = fy(100 * ok / n);
        if (!started) { g.moveTo(x, y); started = true; } else g.lineTo(x, y); });
      g.stroke(); g.setLineDash([]);
      bins.forEach(([n, ok], k) => { if (n) { g.beginPath(); g.arc(fx(k + 0.5), fy(100 * ok / n), 2.6, 0, 7); g.fill(); } });
    });
  };

  /* 패킷 기록 (Wireshark 형식 표) */
  ASK.packetRows = (S, w, n = 10) => {
    const f = S.worlds[w] && S.worlds[w].fleet; const pk = (f && f.pk) || [];
    return pk.slice(-n).reverse().map(p => {
      const [no, t, d, path, kind, ref, len] = p;
      const src = d === "up" ? "차량" : "엣지", dst = d === "up" ? "엣지" : "차량";
      return { no, t: t.toFixed(3), src, dst, path: ASK.PATH_KO[path] || path, kind, ref: ref || "", len };
    });
  };
  ASK.renderPackets = (el, S, w, n = 10) => {
    if (!el || !S) return;
    const rows = ASK.packetRows(S, w, n);
    el.innerHTML = `<table class="pk"><thead><tr><th>No.</th><th>시각[s]</th><th>출발</th><th>도착</th><th>경로</th><th>종류</th><th>번호</th><th>바이트</th></tr></thead><tbody>` +
      rows.map(r => `<tr class="${r.src === "차량" ? "up" : "down"}"><td>${r.no}</td><td>${r.t}</td><td>${r.src}</td><td>${r.dst}</td><td>${r.path}</td><td class="${/재전송/.test(r.kind) ? "k-re" : /축약|사전/.test(r.kind) ? "k-co" : /응답/.test(r.kind) ? "k-ans" : ""}">${r.kind}</td><td>${r.ref}</td><td>${r.len}</td></tr>`).join("") +
      `</tbody></table>`;
  };

  /* 그림 저장 (발표·제안서용 PNG). 흰 바탕으로 다시 그린다 */
  ASK.savePNG = (cv, name) => {
    const a = document.createElement("a"); a.download = name; a.href = cv.toDataURL("image/png"); a.click();
  };

  /* 접근로 그림 (밝은 바탕). 차 색 = 판단 결과, 대기 중이면 남은 마감 시간으로 */
  ASK.MODE_C = { normal: "#00d84a", coarse: "#ff4fd8", creep: "#ff9500", stop: "#ff2d2d" };   // 정상 초록 · 축약 자홍 · 서행 주황 · 정지 빨강
  ASK.drawRoad = (cv, S, w, opt = {}) => {
    if (!cv || !S) return;
    const { g, W, H } = setup(cv); const T = theme(cv);
    g.fillStyle = css("--road-bg", cv) || "#f6f7f9"; g.fillRect(0, 0, W, H);
    const f = S.worlds[w] && S.worlds[w].fleet;
    const FAR = 150, NEAR = -25, x0 = 10, x1 = W - 10, top = opt.top ?? T.fs * 1.9, lanes = 6, lh = (H - top - 6) / lanes;
    const px = d => x0 + (FAR - d) / (FAR - NEAR) * (x1 - x0);
    g.fillStyle = "rgba(20,40,75,0.05)"; g.fillRect(px(0), top, px(-14) - px(0), H - top - 6);
    for (let i = 0; i <= lanes; i++) {
      g.strokeStyle = i === 0 || i === lanes ? T.muted : T.grid; g.lineWidth = 1; g.setLineDash(i === 0 || i === lanes ? [] : [7, 7]);
      g.beginPath(); g.moveTo(x0, top + i * lh); g.lineTo(x1, top + i * lh); g.stroke();
    }
    g.setLineDash([]); g.strokeStyle = T.ink; g.lineWidth = 3; g.beginPath(); g.moveTo(px(0), top); g.lineTo(px(0), H - 6); g.stroke();
    g.font = `${T.fs * 0.9}px ${T.font}`; g.fillStyle = T.muted; g.textBaseline = "middle"; g.textAlign = "center";
    for (const d of [150, 100, 50]) g.fillText(d + " m", px(d), top / 2);
    g.fillStyle = T.ink; g.textAlign = "right"; g.fillText("정지선 ▸", px(0) - 4, top / 2); g.textAlign = "center";
    if (!f || !f.vehicles) return;
    const vw = Math.min(20, Math.max(12, lh * 1.25)), vh = Math.min(11, Math.max(7, lh * 0.62));
    for (const v of f.vehicles) {
      if (v.ex || v.x < NEAR || v.x > FAR) continue;
      const cx = px(v.x), cy = top + (v.ln + 0.5) * lh;
      let c = ASK.MODE_C[v.m];
      if (v.m === "wait") c = v.rem < 0.3 ? "#ff2d2d" : v.rem < 1 ? "#ff9500" : "#8c8c8c";
      g.fillStyle = c; g.beginPath(); g.roundRect(cx - vw / 2, cy - vh / 2, vw, vh, 2); g.fill();
      if (v.kin === "stopped") { g.strokeStyle = T.ink; g.lineWidth = 1.6; g.strokeRect(cx - vw / 2 - 2, cy - vh / 2 - 2, vw + 4, vh + 4); }
    }
  };

  /* 응답 시간 분포 막대 (계측 장비의 히스토그램 형식). 마지막 칸 = 마감 안에 못 받음 */
  ASK.drawHist = (cv, S, opt = {}) => {
    if (!cv || !S) return;
    const { g, W, H } = setup(cv); const T = theme(cv);
    g.fillStyle = T.bg; g.fillRect(0, 0, W, H);
    const bw = opt.bin || 0.5, xmax = opt.xmax || 5, nb = Math.round(xmax / bw);
    const L = T.fs * 4.2, R = 14, Tp = 10, B = T.fs * 3.4;
    const x0 = L, x1 = W - R, y1 = Tp, y0 = H - B;
    const cols = nb + 2, cw = (x1 - x0) / cols;               // 마지막 칸 앞에 한 칸 띄움
    const data = S.order.map(w => {
      const d = ASK.cdfData(w), h = Array(nb).fill(0);
      d.xs.forEach(x => h[Math.min(nb - 1, Math.floor(x / bw))]++);
      return { h: h.map(c => d.n ? 100 * c / d.n : 0), miss: d.n ? 100 * (d.n - d.xs.length) / d.n : 0 };
    });
    const ymax = Math.max(20, Math.ceil(Math.max(...data.flatMap(d => [...d.h, d.miss])) / 20) * 20);
    const fy = v => y0 - (y0 - y1) * v / ymax;
    const yt = []; for (let v = 0; v <= ymax; v += ymax > 60 ? 20 : 10) yt.push(v);
    g.font = `${T.fs}px ${T.font}`; g.strokeStyle = T.grid; g.fillStyle = T.muted; g.lineWidth = 1;
    for (const v of yt) { g.beginPath(); g.moveTo(x0, fy(v)); g.lineTo(x1, fy(v)); g.stroke(); g.textAlign = "right"; g.textBaseline = "middle"; g.fillText(v, x0 - 6, fy(v)); }
    data.forEach((d, i) => {
      const col = i === 0 ? T.base : T.ask, off = cw * (0.12 + i * 0.38);
      g.fillStyle = col;
      d.h.forEach((v, k) => { if (v) g.fillRect(x0 + k * cw + off, fy(v), cw * 0.36, y0 - fy(v)); });
      g.fillStyle = i === 0 ? T.base : (css("--bad", cv) || "#b23b3b");
      if (d.miss) g.fillRect(x0 + (cols - 1) * cw + off, fy(d.miss), cw * 0.36, y0 - fy(d.miss));
    });
    g.fillStyle = T.muted; g.textAlign = "center"; g.textBaseline = "top";
    for (let k = 0; k <= nb; k += Math.max(1, Math.round(1 / bw))) g.fillText((k * bw).toFixed(0), x0 + k * cw, y0 + 5);
    g.fillText("마감 초과", x0 + (cols - 0.5) * cw, y0 + 5);
    g.strokeStyle = T.ink; g.lineWidth = 1.2; g.beginPath(); g.moveTo(x0, y1); g.lineTo(x0, y0); g.lineTo(x1, y0); g.stroke();
    g.fillStyle = T.ink; g.textBaseline = "bottom"; g.fillText(opt.xlabel || `응답 시간 [초] (${bw}초 간격)`, (x0 + x1) / 2, H - 2);
    g.save(); g.translate(x0 - T.fs * 3.0, (y0 + y1) / 2); g.rotate(-Math.PI / 2); g.textBaseline = "middle"; g.fillText("차량 비율 [%]", 0, 0); g.restore();
  };

  ASK.linkInfo = (S, p) => {
    const l = (S.link && S.link[p]) || {};
    return { state: (S.link_state && S.link_state[p]) || "-", down: !!l.down,
      delay: Math.round(l.delay_ms || 0), jitter: Math.round(l.jitter_ms || 0), loss: ((l.loss || 0) * 100).toFixed(1), rate: Math.round(l.dl_rate || 0) };
  };

  ASK.phaseNow = (S) => {
    if (!S || S.t == null) return null;
    const ph = S.timeline.phases; let i = 0;
    for (let k = 0; k < ph.length; k++) if (S.t >= ph[k].t) i = k;
    const end = i + 1 < ph.length ? ph[i + 1].t : S.duration;
    return { i, p: ph[i], end };
  };
})();
