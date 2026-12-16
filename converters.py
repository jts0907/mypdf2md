"""PDF / HWPX → 마크다운 변환 로직.

Streamlit 화면 코드(mypdf2md.py)와 분리해 두어, 화면 없이도 시험할 수 있게 한다.
"""

import contextvars
import io
import re
import zipfile
import xml.etree.ElementTree as ET

import pdfplumber


class ConversionError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 변환 오류."""


# ── 공통: 변환되지 않은 그림 표시 ─────────────────────────────
# 그림은 글자로 바꿀 수 없으므로 조용히 건너뛰지 않고 그 자리에 표시를 남긴다.
# 표가 그림으로 들어 있는 문서(고시 별표 등)에서 내용이 없는 것처럼 보이는 일을 막기 위함이다.
IMAGE_MARKER_PREFIX = "[그림 "

_images = contextvars.ContextVar("images")


def _image_marker(label: str) -> str:
    found = _images.get()
    found.append(label)
    return f"{IMAGE_MARKER_PREFIX}{len(found)}: {label}. 텍스트로 변환되지 않음, 원본에서 확인 필요]"


def _image_warning(n: int) -> str:
    return (f"> ⚠️ 이 문서에는 텍스트로 변환되지 않은 그림 {n}개가 있습니다. "
            "표가 그림으로 들어 있을 수 있으니 \"[그림 …]\" 표시 위치의 내용은 원본에서 확인하세요.\n\n")


def count_image_markers(md_text: str) -> int:
    return len(re.findall(r"\[그림 \d+: ", md_text))


# ── 공통: 표 → 마크다운 ───────────────────────────────────────
def _cell_md(text) -> str:
    """셀 안의 줄바꿈은 <br>로 보존하고, 표를 깨는 '|'는 이스케이프한다."""
    if not text:
        return ""
    lines = [ln.strip() for ln in str(text).split("\n")]
    lines = [ln for ln in lines if ln]
    return "<br>".join(lines).replace("|", "\\|")


def table_to_markdown(table: list) -> str:
    if not table or not table[0]:
        return ""

    rows = [[_cell_md(cell) for cell in row] for row in table]
    col_count = max(len(row) for row in rows)
    rows = [row + [""] * (col_count - len(row)) for row in rows]

    header = rows[0]
    lines = ["| " + " | ".join(header) + " |",
             "| " + " | ".join(["---"] * col_count) + " |"]
    for row in rows[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


# ── PDF ──────────────────────────────────────────────────────
# 로고나 작은 아이콘은 표시하지 않는다(가로 100pt 이상, 세로 50pt 이상만)
_MIN_IMG_W, _MIN_IMG_H = 100, 50


def pdf_to_markdown(file_bytes: bytes) -> str:
    """쪽마다 본문 줄과 표를 세로 위치 순서대로 섞어 출력한다(읽는 순서 보존)."""
    token = _images.set([])
    try:
        md = _pdf_to_markdown(file_bytes)
        n = len(_images.get())
    finally:
        _images.reset(token)
    return (_image_warning(n) + md) if n else md


def _pdf_to_markdown(file_bytes: bytes) -> str:
    md_blocks = []

    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        total_pages = len(pdf.pages)

        for page_num, page in enumerate(pdf.pages, start=1):
            tables = page.find_tables()
            table_bboxes = [t.bbox for t in tables]
            big_images = [im for im in page.images
                          if (im["x1"] - im["x0"]) >= _MIN_IMG_W and (im["bottom"] - im["top"]) >= _MIN_IMG_H]

            if not table_bboxes and not big_images:
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    md_blocks.append(page_text)
            else:
                def is_in_table(x0, top, x1, bottom):
                    for tb in table_bboxes:
                        if (x0 >= tb[0] - 2 and top >= tb[1] - 2
                                and x1 <= tb[2] + 2 and bottom <= tb[3] + 2):
                            return True
                    return False

                # (세로 위치, 순번, 내용) 목록을 만들어 위치순으로 정렬
                items = []
                lines_dict = {}
                for w in page.extract_words():
                    if is_in_table(w["x0"], w["top"], w["x1"], w["bottom"]):
                        continue
                    lines_dict.setdefault(round(w["top"]), []).append(w)
                for top, words in lines_dict.items():
                    words.sort(key=lambda w: w["x0"])
                    items.append((top, 0, " ".join(w["text"] for w in words)))

                for t in tables:
                    data = t.extract()
                    if data:
                        md = table_to_markdown(data)
                        if md:
                            items.append((t.bbox[1], 1, "\n" + md + "\n"))

                for im in big_images:
                    items.append((im["top"], 2, _image_marker(f"{page_num}쪽 그림")))

                items.sort(key=lambda it: (it[0], it[1]))
                page_md = "\n".join(it[2] for it in items).strip()
                if page_md:
                    md_blocks.append(page_md)

            if page_num < total_pages:
                md_blocks.append("\n---\n")

    return "\n".join(md_blocks)


# ── HWPX ─────────────────────────────────────────────────────
# HWPX는 ZIP 안에 XML(Contents/section*.xml)로 본문을 담는다.
# 이름공간 접두어는 버전마다 다를 수 있으므로 태그는 로컬 이름으로만 판별한다.
_MAX_XML_BYTES = 100 * 1024 * 1024  # 압축 해제 크기 상한(압축 폭탄 방지)


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _run_text(t_el) -> str:
    """<hp:t> 안의 글자와 탭/줄바꿈 요소를 텍스트로 옮긴다."""
    parts = [t_el.text or ""]
    for child in t_el:
        name = _local(child.tag)
        if name == "tab":
            parts.append("\t")
        elif name in ("lineBreak", "linebreak"):
            parts.append("\n")
        parts.append(child.tail or "")
    return "".join(parts)


def _paragraph_parts(p_el):
    """문단 하나를 ('text', 문자열), ('table', 표요소), ('image', 그림참조) 조각 목록으로 나눈다.

    표와 그림은 문단의 run 안에 들어 있으므로, 앞뒤 글자를 따로 떼어 순서를 지킨다.
    머리말과 꼬리말(ctrl 안의 그림, 예: 기관 로고)은 본문이 아니므로 보지 않는다.
    """
    parts, buf = [], []

    def flush():
        if "".join(buf).strip():
            parts.append(("text", "".join(buf)))
        buf.clear()

    def pics(el):
        # 묶음 개체(container) 안의 그림까지 찾는다
        name = _local(el.tag)
        if name == "pic":
            img = next((d for d in el.iter() if _local(d.tag) == "img"), None)
            yield img.get("binaryItemIDRef", "") if img is not None else ""
        elif name == "container":
            for c in el:
                yield from pics(c)

    for run in p_el:
        if _local(run.tag) != "run":
            continue
        for child in run:
            name = _local(child.tag)
            if name == "t":
                buf.append(_run_text(child))
            elif name == "tbl":
                flush()
                parts.append(("table", child))
            elif name in ("pic", "container"):
                for ref in pics(child):
                    flush()
                    parts.append(("image", ref))
    if "".join(buf).strip():
        parts.append(("text", "".join(buf)))
    return parts


def _cell_text(tc_el) -> str:
    """셀 안의 문단을 줄 단위로 모은다. 셀 안의 표(중첩 표)는 행마다 ' / '로 이어 한 덩어리로 넣는다."""
    lines = []
    for sub in tc_el:
        if _local(sub.tag) != "subList":
            continue
        for p in sub:
            if _local(p.tag) != "p":
                continue
            for kind, val in _paragraph_parts(p):
                if kind == "text":
                    lines.append(val)
                elif kind == "image":
                    lines.append(_image_marker(_bin_name(val)))
                else:
                    for row in _table_grid(val):
                        cells = [c.replace("\n", " ").strip() for c in row]
                        cells = [c for c in cells if c]
                        if cells:
                            lines.append(" / ".join(cells))
    return "\n".join(lines)


def _int_attr(el, name, default):
    try:
        return int(el.get(name, default))
    except (TypeError, ValueError):
        return default


def _table_grid(tbl_el) -> list:
    """표를 2차원 목록으로 만든다.

    가로 병합 셀은 병합된 칸마다 같은 글자를 넣는다. 신구조문 요약표에서 "1안과 2안 공통"을
    가로 병합으로 표시하는 경우가 있어, 비워 두면 "해당 없음"으로 잘못 읽힐 수 있기 때문이다.
    세로 병합 셀은 첫 칸에만 글자를 넣고 아래 칸은 비운다(표의 관례적 표기).
    """
    cells = []
    for tr in tbl_el:
        if _local(tr.tag) != "tr":
            continue
        for tc in tr:
            if _local(tc.tag) != "tc":
                continue
            addr = next((c for c in tc if _local(c.tag) == "cellAddr"), None)
            span = next((c for c in tc if _local(c.tag) == "cellSpan"), None)
            if addr is None:
                raise ConversionError("HWPX 표에서 셀 위치 정보(cellAddr)를 찾지 못했습니다. 지원하지 않는 HWPX 형식일 수 있습니다.")
            cells.append((
                _int_attr(addr, "rowAddr", 0),
                _int_attr(addr, "colAddr", 0),
                _int_attr(span, "rowSpan", 1) if span is not None else 1,
                _int_attr(span, "colSpan", 1) if span is not None else 1,
                _cell_text(tc),
            ))

    if not cells:
        return []
    n_rows = max(r + rs for r, c, rs, cs, _ in cells)
    n_cols = max(c + cs for r, c, rs, cs, _ in cells)
    grid = [[""] * n_cols for _ in range(n_rows)]
    for r, c, rs, cs, text in cells:
        for k in range(cs):
            grid[r][c + k] = text
    return grid


_bin_names = contextvars.ContextVar("bin_names")


def _bin_name(ref: str) -> str:
    """그림 참조 ID를 BinData 파일 이름으로 바꾼다. 못 찾으면 ID를 그대로 쓴다."""
    href = _bin_names.get({}).get(ref, "")
    return href.rsplit("/", 1)[-1] if href else (ref or "이름 없음")


def _manifest(zf: zipfile.ZipFile) -> dict:
    try:
        hpf = ET.fromstring(zf.read("Contents/content.hpf"))
    except (KeyError, ET.ParseError):
        return {}
    return {it.get("id"): it.get("href", "") for it in hpf.iter() if _local(it.tag) == "item"}


def _section_paths(zf: zipfile.ZipFile) -> list:
    """본문 순서: content.hpf의 spine을 따르고, 없으면 section 번호순."""
    names = zf.namelist()
    sections = [n for n in names if re.fullmatch(r"Contents/section\d+\.xml", n)]
    if not sections:
        raise ConversionError("HWPX 본문(Contents/section*.xml)을 찾지 못했습니다. 손상되었거나 HWPX가 아닌 파일일 수 있습니다.")

    try:
        hpf = ET.fromstring(zf.read("Contents/content.hpf"))
        items = {it.get("id"): it.get("href") for it in hpf.iter() if _local(it.tag) == "item"}
        ordered = []
        for ref in hpf.iter():
            if _local(ref.tag) == "itemref":
                href = items.get(ref.get("idref"), "")
                path = href if href.startswith("Contents/") else "Contents/" + href
                if path in sections and path not in ordered:
                    ordered.append(path)
        if ordered:
            # spine에 빠진 section이 있으면 뒤에 붙이고 그 사실을 숨기지 않는다
            missing = [s for s in sections if s not in ordered]
            return ordered + sorted(missing, key=lambda s: int(re.findall(r"\d+", s)[-1]))
    except (KeyError, ET.ParseError):
        pass
    return sorted(sections, key=lambda s: int(re.findall(r"\d+", s)[-1]))


def hwpx_to_markdown(file_bytes: bytes) -> str:
    t_img = _images.set([])
    try:
        md = _hwpx_to_markdown(file_bytes)
        n = len(_images.get())
    finally:
        _images.reset(t_img)
    return (_image_warning(n) + md) if n else md


def _hwpx_to_markdown(file_bytes: bytes):
    try:
        zf = zipfile.ZipFile(io.BytesIO(file_bytes))
    except zipfile.BadZipFile:
        raise ConversionError("HWPX 파일을 열 수 없습니다. 구형 HWP(바이너리) 파일이면 한컴오피스에서 HWPX로 다시 저장해 주세요.")

    with zf:
        total = sum(i.file_size for i in zf.infolist())
        if total > _MAX_XML_BYTES:
            raise ConversionError("압축을 푼 크기가 너무 커서 변환하지 않았습니다.")

        _bin_names.set(_manifest(zf))
        md_blocks = []
        for path in _section_paths(zf):
            try:
                root = ET.fromstring(zf.read(path))
            except ET.ParseError as e:
                raise ConversionError(f"{path}를 읽는 중 XML 오류가 났습니다: {e}")

            for p in root:  # 본문 최상위 문단만 순서대로(셀 안 문단은 표에서 처리)
                if _local(p.tag) != "p":
                    continue
                for kind, val in _paragraph_parts(p):
                    if kind == "text":
                        # 문단 안의 줄바꿈(Shift+Enter)도 마크다운에서는 한 줄로 붙으므로 줄마다 따로 둔다.
                        # 앞 공백은 지운다: 빈 줄 뒤에 4칸 이상 들여 쓴 줄은 마크다운에서 코드 블록이 된다.
                        # 공백뿐인 줄(전각 공백 포함)은 빈 줄로 이미 구분되므로 버린다.
                        for line in val.split("\n"):
                            line = line.strip()
                            if line:
                                md_blocks.append(line)
                    elif kind == "image":
                        md_blocks.append(_image_marker(_bin_name(val)))
                    else:
                        md = table_to_markdown(_table_grid(val))
                        if md:
                            md_blocks.append(md)

    # 문단(표, 그림 표시 포함)마다 빈 줄을 넣어, 마크다운 뷰어에서 문단이 붙어 보이지 않게 한다.
    return "\n\n".join(md_blocks).strip()


def convert(file_name: str, file_bytes: bytes) -> str:
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if ext == "pdf":
        return pdf_to_markdown(file_bytes)
    if ext == "hwpx":
        return hwpx_to_markdown(file_bytes)
    raise ConversionError(f"지원하지 않는 파일 형식입니다: .{ext}")
