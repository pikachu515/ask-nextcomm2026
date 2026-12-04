# 제안서

| 파일 | 내용 |
|---|---|
| `ASK_아이디어_제안서.pdf` | 현재 제안서 (본선 반영본, 10쪽) |
| `ASK_아이디어_제안서.docx` | 위 PDF의 Word 원본. 손으로 고칠 때는 이 파일이 아니라 `src/teammate_content.py`를 고치고 다시 만듭니다 |
| `src/` | Word 문서를 만드는 스크립트와 그림 |

## 다시 만들기

python-docx, matplotlib, numpy가 필요합니다. 본문 글꼴은 함초롬바탕입니다.

```powershell
cd proposal\src
python -X utf8 fig10_v3.py          # 그림 10을 sim/ 결과 CSV에서 다시 그림 (sim 결과가 바뀐 경우만)
python -X utf8 build_teammate.py    # ..\ASK_아이디어_제안서.docx 생성
```

만들어진 Word 파일을 열어 PDF로 저장한 뒤 `ASK_아이디어_제안서.pdf`를 바꿉니다. 그림 10을 다시 그렸다면 `src/figures/fig10_sim_summary.png`를 `assets/`에도 복사합니다 (저장소 첫 화면 README가 씁니다).

| 파일 | 역할 |
|---|---|
| `teammate_content.py` | 본문 내용 (쪽마다 제목, 문단, 표, 그림 위치) |
| `build_teammate.py` | 표지와 저장 경로를 붙여 Word 문서를 만듦 |
| `build_docx.py` | 양식 함수 (제목 칸, 쪽 테두리, 표 모양). `build_teammate.py`가 앞부분만 가져다 씀 |
| `make_figures.py` | 그림 0~9와 수식 그림 생성 함수 |
| `fig10_v3.py` | 그림 10 (정보 선택, 마감시각 순서, SUMO 교통 영향) |
| `figures/` | 본문에 들어가는 그림 |
