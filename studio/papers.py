"""The script as documents a crew can use: a narration to record from and a two-column shooting script."""
import io
import zipfile
from xml.sax.saxutils import escape

from . import lint
from .core import StudioError
from .lint import clock

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
KINDS = {"narration": "narration", "shooting": "shooting_script"}
CUE = {"visual": "Picture", "text": "On screen", "archival": "Archive", "asset": "Asset"}


def _run(text, bold=False, size=None, colour=None):
    look = ("<w:b/>" if bold else "") + (f'<w:color w:val="{colour}"/>' if colour else "") + (
        f'<w:sz w:val="{size * 2}"/>' if size else "")
    clean = "".join(c for c in str(text) if c >= " " or c == "\t")
    return f'<w:r><w:rPr>{look}</w:rPr><w:t xml:space="preserve">{escape(clean)}</w:t></w:r>'


def _par(*runs, style=None, after=120, keep=False):
    look = (f'<w:pStyle w:val="{style}"/>' if style else "") + ("<w:keepNext/>" if keep else "") + (
        f'<w:spacing w:after="{after}"/>')
    return f"<w:p><w:pPr>{look}</w:pPr>{''.join(runs)}</w:p>"


def _row(cells, widths, head=False):
    tr = "<w:trPr><w:tblHeader/></w:trPr>" if head else "<w:trPr><w:cantSplit/></w:trPr>"
    return f"<w:tr>{tr}" + "".join(
        f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/></w:tcPr>{c or _par()}</w:tc>' for c, w in zip(cells, widths)) + "</w:tr>"


def _table(rows, widths):
    line = "".join(f'<w:{s} w:val="single" w:sz="4" w:color="B8C2C0"/>' for s in ("top", "bottom", "insideH", "insideV"))
    return (f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblBorders>{line}</w:tblBorders>'
            '<w:tblLayout w:type="fixed"/><w:tblCellMar><w:top w:w="80" w:type="dxa"/><w:left w:w="110" w:type="dxa"/>'
            '<w:bottom w:w="40" w:type="dxa"/><w:right w:w="110" w:type="dxa"/></w:tblCellMar></w:tblPr><w:tblGrid>'
            + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths) + "</w:tblGrid>" + "".join(rows) + "</w:tbl>")


def _docx(body, footer, wide=False):
    page = 'w:w="16838" w:h="11906" w:orient="landscape"' if wide else 'w:w="11906" w:h="16838"'
    font = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri" w:eastAsia="Calibri"/>'
    title = lambda n, name, size, before: (
        f'<w:style w:type="paragraph" w:styleId="{n}"><w:name w:val="{name}"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/>'
        f'<w:spacing w:before="{before}" w:after="120"/>' + ('<w:outlineLvl w:val="0"/>' if n == "Heading1" else "")
        + f'</w:pPr><w:rPr><w:b/><w:color w:val="0B4650"/><w:sz w:val="{size * 2}"/></w:rPr></w:style>')
    files = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        + "".join(f'<Override PartName="/word/{f}.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                  f'wordprocessingml.{t}+xml"/>' for f, t in (("document", "document.main"), ("styles", "styles"),
                                                              ("footer1", "footer"))) + "</Types>",
        "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship '
        'Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(f'<Relationship Id="{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{t}" '
                  f'Target="{f}"/>' for i, t, f in (("rId1", "styles", "styles.xml"), ("rId2", "footer", "footer1.xml")))
        + "</Relationships>",
        "word/styles.xml": f'<w:styles {W}><w:docDefaults><w:rPrDefault><w:rPr>{font}<w:sz w:val="22"/></w:rPr></w:rPrDefault>'
        '</w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        + title("Title", "Title", 24, 0) + title("Heading1", "heading 1", 15, 320) + "</w:styles>",
        "word/footer1.xml": f'<w:ftr {W}><w:p>{_run(footer + "   Page ", size=9, colour="5A6865")}<w:fldSimple w:instr=" PAGE ">'
        f'{_run("1", size=9, colour="5A6865")}</w:fldSimple></w:p></w:ftr>',
        "word/document.xml": f'<w:document {W} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<w:body>{body}<w:sectPr><w:footerReference w:type="default" r:id="rId2"/><w:pgSz {page}/><w:pgMar w:top="1100" '
        'w:bottom="1000" w:left="1100" w:right="1100" w:header="500" w:footer="500"/></w:sectPr></w:body></w:document>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(zipfile.ZipInfo(name, (2000, 1, 1, 0, 0, 0)), '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + text,
                       zipfile.ZIP_DEFLATED)
    return out.getvalue()


def status(st, p):
    """What the first line of a document says about its checks. A draft never looks finished."""
    if st.passed(p, "FACT_CHECK"):
        g = next(g for g in st.gates(p) if g["gate"] == "FACT_CHECK")
        return "Fact-checked" + (", passed with qualifications" if g["status"] == "APPROVED_WITH_QUALIFICATIONS" else "")
    return "DRAFT. This version has not passed its fact-check"


def paper(st, p, kind):
    """(file name, bytes) of one document for the current script."""
    if kind not in KINDS:
        raise StudioError("There is no such document")
    s = st.script(p)
    if not s:
        raise StudioError("There is no script yet")
    pr, size, ok = st.project(p), st.length(p), status(st, p)
    parsed = lint.parse_script(s["body"])
    cut = lint.cut(parsed, float(pr["words_per_minute"]))
    line = f"Version {s['version']}. {size['words']:,} words, about {size['estimated_minutes']} minutes. {ok}."
    top = [_par(_run(pr["title"]), style="Title"),
           _par(_run(line, bold=not st.passed(p, "FACT_CHECK"), colour="5A6865" if st.passed(p, "FACT_CHECK") else "A3271F"))]
    text = [x["text"] for x in parsed["sentences"]]
    if kind == "narration":
        for sec in cut["sections"]:
            top.append(_par(_run(sec["title"]), _run(f"   {clock(sec['start'])}", size=11, colour="5A6865"), style="Heading1"))
            top += [_par(_run(text[i], size=14), after=200) for b in sec["beats"] for i in b["sentences"]]
    else:
        assets = {a["id"]: a for a in st.list(p, "asset", True)}
        widths = (900, 6000, 7700)
        head = _row([_par(_run(x, bold=True), after=40) for x in ("Time", "Picture", "Narration")], widths, True)
        for sec in cut["sections"]:
            rows = [head]
            for b in sec["beats"]:
                left = []
                for c in b["cues"]:
                    if c["cue"] == "duration":
                        continue
                    left.append(_par(_run(CUE.get(c["cue"], c["cue"].capitalize()) + ": ", bold=True), _run(c["value"]), after=60))
                    for a in (assets.get(x) for x in lint.ASSET.findall(c["value"])):
                        if a:
                            clear = a["verification_status"] in ("CLEARED", "USER_ACCEPTED_RISK")
                            left.append(_par(_run(a["description"], colour="5A6865"), _run(
                                "" if clear else "  Rights not cleared", bold=True, colour="A3271F"), after=60))
                            if a["on_screen_label"]:
                                left.append(_par(_run("Label on screen: ", bold=True), _run(a["on_screen_label"]), after=60))
                rows.append(_row(["" if b["start"] is None else _par(_run(clock(b["start"]), colour="5A6865")), "".join(left),
                                  "".join(_par(_run(text[i]), after=80) for i in b["sentences"])], widths))
            top += [_par(_run(sec["title"]), style="Heading1"), _table(rows, widths)]
        top.append(_par())
    name = f"{p}_{KINDS[kind]}_v{s['version']}.docx"
    return name, _docx("".join(top), f"{pr['title']}, version {s['version']}. {ok}.", kind == "shooting")
