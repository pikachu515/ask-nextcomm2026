"""팀원 제안서를 바탕으로 한 최종본을 Word로 만든다. 실행: python build_teammate.py

양식 함수는 build_docx.py 앞부분을 쓰고, 내용은 teammate_content.py 에 있다.
"""
from pathlib import Path

HERE = Path(__file__).parent
src = (HERE / "build_docx.py").read_text(encoding="utf-8-sig")
end = src.index('title_box("2026. 11. 18.")')
title = '''
t = doc.add_table(rows=1, cols=1)
t.style = "Table Grid"
t.alignment = WD_TABLE_ALIGNMENT.CENTER
c = t.cell(0, 0)
shade(c, "FFF2CC")
p = c.paragraphs[0]
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_before = Pt(6); p.paragraph_format.space_after = Pt(6)
run(p, "아이디어 제안서", bold=True, size=20)
para("ASK(Ask · Schedule · Know): 차세대 V2X 통신 병목 해결", size=8.5, color=GRAY, align=WD_ALIGN_PARAGRAPH.RIGHT, after=0)

GITHUB = "https://github.com/pikachu515/ask-nextcomm2026"


def link(p, url, text, size=8.5):
    """누르면 열리는 하이퍼링크를 문단에 붙인다."""
    rid = p.part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True)
    h = OxmlElement("w:hyperlink"); h.set(qn("r:id"), rid)
    r = OxmlElement("w:r"); rPr = OxmlElement("w:rPr")
    f = OxmlElement("w:rFonts"); f.set(qn("w:ascii"), FONT); f.set(qn("w:eastAsia"), FONT); f.set(qn("w:hAnsi"), FONT); rPr.append(f)
    c = OxmlElement("w:color"); c.set(qn("w:val"), "1F4E8C"); rPr.append(c)
    u = OxmlElement("w:u"); u.set(qn("w:val"), "single"); rPr.append(u)
    sz = OxmlElement("w:sz"); sz.set(qn("w:val"), str(int(size * 2))); rPr.append(sz)
    r.append(rPr); t = OxmlElement("w:t"); t.text = text; r.append(t); h.append(r)
    p._p.append(h)


p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.RIGHT; p.paragraph_format.space_after = Pt(0)
run(p, "코드·모의실험: ", size=8.5, color=GRAY)
link(p, GITHUB, "github.com/pikachu515/ask-nextcomm2026")
'''
content = (HERE / "teammate_content.py").read_text(encoding="utf-8")
footer = '\nout = HERE.parent / "ASK_아이디어_제안서.docx"\ndoc.save(out)\nprint("saved", out.name)\n'
ns = {"__file__": str(HERE / "build_docx.py"), "__name__": "build_teammate"}
exec(compile(src[:end] + title + content + footer, "build_teammate", "exec"), ns)
