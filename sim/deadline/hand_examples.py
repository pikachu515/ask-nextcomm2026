"""손계산 예시: 작은 입력으로 각 방식의 차이를 확인한다

손으로 계산할 수 있는 작은 요청 묶음을 만들고, 본 모의실험과 같은 run()·evaluate() 함수로 결과를 확인한다.
손계산 결과(README의 표)와 코드 결과가 다르면 assert 에서 멈춘다.

  예시 1  통신 줄의 순서만 결과를 바꾸는 경우 (AI만 마감 순서로는 부족)
  예시 2  AI 줄의 순서만 결과를 바꾸는 경우 (통신만 마감 순서로는 부족)
  예시 3  처리 용량을 넘으면 마감 순서만으로는 오히려 늦는 차가 늘어나는 경우
  예시 4  같은 사건으로 60대가 한꺼번에 물을 때 단계적 대응의 효과

실행
  python hand_examples.py
"""
from __future__ import annotations

import csv
from pathlib import Path

import deadline_sim as ds

HERE = Path(__file__).resolve().parent
V = 30 / 3.6                       # 예시 1~3의 차 속도: 시속 30km
P = {**ds.PARAMS}                  # 내려 보내는 시간 dl = 0.01초 등 본 실험과 같은 값

COMPARE = ["fifo", "edf_net", "edf_ai", "edf_both"]


def req(name, t, s_ul, s_ai, deadline, v=V, u_coarse=0.0):
    return dict(name=name, t=t, v=v, D=deadline - t, dl=deadline, s_ul=s_ul, s_ai=s_ai, u_coarse=u_coarse)


def answers(reqs, policy):
    fl = dict(next(f for k, _, f in ds.POLICIES if k == policy))
    done = ds.run(reqs, P, **fl)
    return {r["name"]: (round(done[i][0], 3), done[i][1]) for i, r in enumerate(reqs)}


def example_1():
    # A가 통신을 쓰는 동안 여유 있는 C와 급한 B가 차례로 도착한다.
    return [req("A", 0.00, 0.10, 0.15, 2.00),
            req("C", 0.02, 0.10, 0.20, 2.02),
            req("B", 0.04, 0.10, 0.10, 0.50)]


def example_2():
    # A의 AI 처리가 길어 C와 B가 AI 줄에서 함께 기다린다. C가 먼저 물었다.
    return [req("A", 3.00, 0.10, 0.40, 5.00),
            req("C", 3.12, 0.10, 0.20, 5.12),
            req("B", 3.15, 0.10, 0.10, 3.70)]


def example_3():
    # AI가 A를 처리하는 동안 Z, Y, X가 도착한다. 늦게 물은 차일수록 마감이 급하다.
    return [req("A", 6.00, 0.01, 0.30, 8.00),
            req("Z", 6.02, 0.01, 0.15, 6.66),
            req("Y", 6.035, 0.01, 0.15, 6.51),
            req("X", 6.05, 0.01, 0.15, 6.31)]


def example_4(n=60):
    # 같은 사건으로 시속 45km 차 60대가 동시에 묻는다. 마감은 모두 1초 뒤.
    # 통신 0.02초, AI 0.08초로 같다. 축약 응답 결과는 차 번호로 정한다(10대 중 3대 "모름").
    v = 45 / 3.6
    return [req(f"Q{k:02d}", 0.0, 0.02, 0.08, 1.0, v=v, u_coarse=0.95 if k % 10 in (3, 6, 9) else 0.1)
            for k in range(1, n + 1)]


def table(reqs, policies):
    rows = []
    for pol in policies:
        ans = answers(reqs, pol)
        for r in reqs:
            t_ans, kind = ans[r["name"]]
            rows.append(dict(policy=pol, car=r["name"], deadline=r["dl"], answer=t_ans,
                             on_time=(kind is False and t_ans <= r["dl"]), kind=str(kind)))
    return rows


def main():
    out_rows = []

    # 예시 1 ─ 손계산 기대값
    #   도착 순서: 통신 A 0~0.10, C 0.10~0.20, B 0.20~0.30 / AI A 0.10~0.25, C 0.25~0.45, B 0.45~0.55 → B 0.56초 (마감 0.50, 늦음)
    #   통신만 마감 순서: 통신 B 0.10~0.20 → AI B 0.25~0.35 → B 0.36초 (제때)
    rows = table(example_1(), COMPARE)
    b = {r["policy"]: r["answer"] for r in rows if r["car"] == "B"}
    assert b == {"fifo": 0.56, "edf_net": 0.36, "edf_ai": 0.56, "edf_both": 0.36}, b
    out_rows += [dict(example=1, **r) for r in rows]

    # 예시 2 ─ 손계산 기대값
    #   AI가 3.50초에 비면 C(먼저 물음)와 B가 함께 기다리고 있다.
    #   도착 순서로 C를 먼저 처리하면 B는 3.70~3.80 → 3.81초 (마감 3.70, 늦음). 마감 순서면 B 3.50~3.60 → 3.61초
    rows = table(example_2(), COMPARE)
    b = {r["policy"]: r["answer"] for r in rows if r["car"] == "B"}
    assert b == {"fifo": 3.81, "edf_net": 3.81, "edf_ai": 3.61, "edf_both": 3.61}, b
    out_rows += [dict(example=2, **r) for r in rows]

    # 예시 3 ─ 손계산 기대값 (AI가 6.31초에 빔. 각 0.15초)
    #   도착 순서 Z→Y→X: Z 6.47(제때), Y 6.62(늦음), X 6.77(늦음) → 2대 늦음
    #   마감 순서 X→Y→Z: X 6.47(늦음), Y 6.62(늦음), Z 6.77(늦음) → 3대 늦음
    rows = table(example_3(), ["fifo", "edf_both"])
    late = {pol: sum(1 for r in rows if r["policy"] == pol and r["car"] != "A" and not r["on_time"])
            for pol in ("fifo", "edf_both")}
    assert late == {"fifo": 2, "edf_both": 3}, late
    out_rows += [dict(example=3, **r) for r in rows]

    # 예시 4 ─ 60대 동시 질의
    reqs = example_4()
    summary4 = {}
    for pol in ("fifo", "edf_both", "edf_admit", "edf_fallback"):
        fl = dict(next(f for k, _, f in ds.POLICIES if k == pol))
        done = ds.run(reqs, P, **fl)
        ev = ds.evaluate(reqs, done, P)
        n = len(reqs)
        summary4[pol] = dict(on_time=round(ev["on_time_pct"] * n / 100), stopped=round(ev["stopped_pct"] * n / 100),
                             coarse=round(ev["coarse_pct"] * n / 100), creep=round(ev["creep_pct"] * n / 100),
                             lost_total_s=round(ev["lost_s_mean"] * n, 1))
        for i, r in enumerate(reqs):
            out_rows.append(dict(example=4, policy=pol, car=r["name"], deadline=r["dl"], answer=round(done[i][0], 3),
                                 on_time=(done[i][1] is False and done[i][0] <= r["dl"]), kind=str(done[i][1])))

    with (HERE / "results" / "hand_examples.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0]))
        w.writeheader(); w.writerows(out_rows)

    print("예시 1·2: 급한 차 B의 응답 시각 [초]")
    for ex, reqs_ in ((1, example_1()), (2, example_2())):
        rows = table(reqs_, COMPARE)
        print(f"  예시 {ex}:", {r['policy']: (r['answer'], '제때' if r['on_time'] else '늦음') for r in rows if r['car'] == 'B'})
    print("예시 3: 늦은 차 수", late)
    print("예시 4: 60대 동시 질의 (가정값 기준)")
    for pol, s in summary4.items():
        print(f"  {pol:<13} 제때 {s['on_time']:>2}대 · 완전 정지 {s['stopped']:>2}대 · 축약 응답 {s['coarse']:>2}대"
              f"(서행 {s['creep']}대) · 잃은 시간 합계 {s['lost_total_s']}초")
    vc = ds.creep_speed(P)
    v45 = 45 / 3.6
    print(f"서행 속도 (가시거리 {P['d_vis']:.0f}m): {vc * 3.6:.1f} km/h · 시속 45km 차의 서행 손실 {ds.creep_loss(v45, P):.2f}초,"
          f" 완전 정지·재출발 손실 {v45 / (2 * P['a']) + v45 / (2 * P['a_acc']):.2f}초")


if __name__ == "__main__":
    main()
