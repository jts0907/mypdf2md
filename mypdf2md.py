import logging
import traceback

import streamlit as st
import io
import zipfile

import importlib

import converters

# Streamlit Cloud는 저장소가 바뀌어도 이미 불러온 모듈(converters)을 이전 판으로 쥐고 있는 경우가 있다.
# 화면 코드만 새 판이 되면 새 함수를 찾지 못해 ImportError가 나므로, 실행할 때마다 다시 읽는다.
importlib.reload(converters)

from converters import ConversionError, convert, count_image_markers  # noqa: E402

# ── 로깅 설정 ────────────────────────────────────────────────
# 상세 오류(traceback)는 서버 로그에만 기록하고, 사용자 화면에는 노출하지 않는다.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ── 페이지 설정 ──────────────────────────────────────────────
st.set_page_config(
    page_title="PDF/HWPX → 마크다운 변환기",
    page_icon="📄",
    layout="wide",
)

# ── 글로벌 스타일 ─────────────────────────────────────────────
st.markdown("""
<style>
@import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/static/pretendard.css');

/* 전체 폰트 */
html, body, [class*="css"], .stMarkdown, .stButton, .stDownloadButton {
    font-family: 'Pretendard', -apple-system, BlinkMacSystemFont, sans-serif;
}

/* 상단 햄버거 메뉴·기본 푸터 정리 */
#MainMenu { visibility: hidden; }
footer { visibility: hidden; }

/* 본문 폭 제한 + 여백 (wide 레이아웃에서 산만함 제거) */
.block-container {
    max-width: 1080px;
    padding-top: 2.2rem;
    padding-bottom: 3rem;
}

/* 헤더 밴드 */
.app-header {
    border-left: 5px solid #2b4c7e;
    padding: 6px 0 6px 18px;
    margin-bottom: 4px;
}
.app-title {
    font-size: 2.0rem;
    font-weight: 800;
    letter-spacing: -0.5px;
    color: #1a2740;
    line-height: 1.25;
}
.app-sub {
    font-size: 0.95rem;
    color: #6b7280;
    margin-top: 4px;
}

/* 카드 공통 */
.card {
    border-radius: 10px;
    padding: 16px 20px;
    margin: 14px 0;
    font-size: 0.92rem;
    line-height: 1.7;
}
.card-warn {
    background: #fff8e6;
    border: 1px solid #f0d18a;
    border-left: 4px solid #e0a800;
}
.card-warn b { color: #8a6d00; }

/* 결과 영역 소제목 */
.result-name {
    font-size: 1.05rem;
    font-weight: 700;
    color: #1a2740;
    margin: 4px 0 8px 0;
}

/* 다운로드 버튼 강조 */
.stDownloadButton button {
    background: #2b4c7e;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    font-weight: 600;
    padding: 8px 18px;
}
.stDownloadButton button:hover {
    background: #21395f;
    color: #ffffff;
}

/* 푸터 크레딧 */
.app-footer {
    text-align: right;
    color: #9aa1ab;
    font-size: 0.78rem;
    margin-top: 8px;
}
</style>
""", unsafe_allow_html=True)


# ── 변환 (파일 내용 기준 캐싱) ─────────────────────────────────
# 변환 로직은 converters.py에 있다. 같은 파일은 한 번만 변환하고 재실행 시 캐시를 쓴다.
# 캐시는 모든 세션이 함께 쓰는 서버 메모리에 남으므로 보관 시간을 10분으로 제한한다.
# (탭을 닫은 뒤에도 변환 결과가 오래 남지 않게 하기 위함)
@st.cache_data(show_spinner=False, max_entries=50, ttl=600)
def convert_cached(file_name: str, file_bytes: bytes) -> str:
    return convert(file_name, file_bytes)


# ── 헤더 ──────────────────────────────────────────────────────
st.markdown("""
<div class="app-header">
  <div class="app-title">📄 PDF/HWPX → 마크다운 변환기</div>
  <div class="app-sub">한글 문서(HWPX) 또는 PDF를 마크다운 텍스트로 변환합니다. 표가 많은 문서는 HWPX가 더 정확합니다.</div>
</div>
""", unsafe_allow_html=True)

# ── 보안 경고 (항상 노출) ─────────────────────────────────────
st.markdown("""
<div class="card card-warn">
<b>⚠️ 🔒 보안 안내 — 공개 자료 전용</b><br>
이 변환기는 외부 클라우드 서버(Streamlit)에서 동작하며, 업로드한 파일은 변환 처리 과정에서 외부 서버 메모리를 거칩니다.<br><br>
✅ <b>사용 가능</b>: 이미 공개된 자료 (의안정보시스템상 의안, 공포된 법령·고시, 판례, 헌재결정례, 보도자료, 공개 간행물 등)<br>
❌ <b>사용 금지</b>: 비공개·내부 검토 문서, 개인정보가 포함된 문서<br><br>
공개 자료 여부가 조금이라도 불확실하면 업로드하지 마십시오. 업로드 시 발생하는 책임은 사용자에게 있습니다.
</div>
""", unsafe_allow_html=True)

# ── 사용 방법 (접이식) ────────────────────────────────────────
with st.expander("📌 사용 방법", expanded=False):
    st.markdown("""
- **HWPX 파일**: 그대로 업로드 (표가 셀 단위로 정확히 변환됨)
- **구형 HWP 파일**: 한컴오피스에서 열기 → 다른 이름으로 저장 → **HWPX**로 저장 후 업로드 (PDF로 저장하는 것보다 표 변환이 정확함)
- **PDF 파일**: 아래 업로드 버튼으로 바로 업로드
- **복수 파일**: Ctrl(또는 Shift)을 누른 상태로 여러 파일 동시 선택 가능 *(파일당 최대 200MB, 한 번에 10개 이내 권장)*, **복수파일 업로드시 개별 변환 마크다운 파일 외 전체파일 ZIP 제공**
""")

# ── 업로더 ────────────────────────────────────────────────────
uploaded_files = st.file_uploader(
    "PDF 또는 HWPX 파일을 업로드하세요 (여러 파일 동시 선택 가능)",
    type=["pdf", "hwpx"],
    accept_multiple_files=True,
    help="PDF는 텍스트 기반만 지원합니다(스캔 이미지 PDF 불가). 2단으로 편집된 PDF는 좌우 칸이 섞일 수 있습니다.",
)

if uploaded_files:
    st.info(f"📂 {len(uploaded_files)}개 파일 선택됨")
    results = []  # (download_name, md_text) — ZIP 일괄 다운로드용 누적
    for idx, uploaded_file in enumerate(uploaded_files):
        st.divider()
        st.markdown(f'<div class="result-name">📄 {uploaded_file.name}</div>', unsafe_allow_html=True)
        with st.spinner(f"{uploaded_file.name} 변환 중..."):
            try:
                md_text = convert_cached(uploaded_file.name, uploaded_file.getvalue())

                if not md_text.strip():
                    st.error("텍스트를 추출할 수 없습니다. 스캔 이미지 PDF이거나 텍스트가 없는 파일일 수 있습니다.")
                else:
                    st.success(f"변환 완료 ({len(md_text):,}자)")
                    n_img = count_image_markers(md_text)
                    if n_img:
                        st.warning(f"텍스트로 변환되지 않은 그림 {n_img}개가 있습니다. "
                                   "표가 그림으로 들어 있을 수 있으니 결과의 \"[그림 …]\" 표시 위치를 원본과 대조하세요.")

                    col1, col2 = st.columns(2)

                    with col1:
                        st.subheader("미리보기")
                        st.markdown(md_text[:3000] + ("..." if len(md_text) > 3000 else ""))

                    with col2:
                        st.subheader("원문 텍스트")
                        st.text_area(
                            label="마크다운 원문",
                            value=md_text,
                            height=500,
                            label_visibility="collapsed",
                            key=f"textarea_{idx}",
                        )

                    # 파일명 설정 (원본 PDF 파일명 그대로 사용)
                    original_name = uploaded_file.name.rsplit(".", 1)[0]
                    download_name = f"{original_name}.md"

                    st.download_button(
                        label=f"📥 {download_name} 다운로드",
                        data=md_text.encode("utf-8"),
                        file_name=download_name,
                        mime="text/markdown",
                        key=f"download_{idx}",
                    )

                    results.append((download_name, md_text))
            except ConversionError as e:
                # 원인을 알 수 있는 오류는 그 내용을 그대로 보여 준다
                st.error(str(e))
            except Exception as e:
                # 서버 로그에는 오류 종류와 코드 위치만 남긴다.
                # 파일명과 오류 메시지는 문서 제목이나 내용 일부를 담을 수 있어 기록하지 않는다.
                logger.error(
                    "변환 실패(%s)\n%s",
                    type(e).__name__,
                    "".join(traceback.format_tb(e.__traceback__)),
                )
                st.error("변환 중 오류가 발생했습니다. 텍스트 기반 PDF이거나 정상적인 HWPX 파일인지 확인 후 다시 시도해 주세요.")

    # ── ZIP 일괄 다운로드 (성공 2건 이상일 때만 노출) ──────────────
    if len(results) >= 2:
        used_names = set()

        def _unique_name(name: str) -> str:
            # ZIP 내부 파일명 충돌 방지 (동일 파일명 입력 시 _2, _3 ... 부여)
            if name not in used_names:
                used_names.add(name)
                return name
            base = name[:-3] if name.endswith(".md") else name
            i = 2
            while f"{base}_{i}.md" in used_names:
                i += 1
            new_name = f"{base}_{i}.md"
            used_names.add(new_name)
            return new_name

        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, text in results:
                zf.writestr(_unique_name(name), text.encode("utf-8"))

        st.divider()
        st.download_button(
            label=f"📦 전체 Markdown ZIP 다운로드 ({len(results)}개)",
            data=zip_buffer.getvalue(),
            file_name="converted_markdown.zip",
            mime="application/zip",
            key="download_zip_all",
        )

st.divider()
st.markdown("""
<div class="app-footer">
오픈소스 도구 <b>pdfplumber</b> 활용 &nbsp;|&nbsp; 제작: <b>eonow687</b> &nbsp;|&nbsp; 2026.12.15 업데이트
</div>
""", unsafe_allow_html=True)
