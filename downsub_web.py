"""Download from the public DownSub page in a visible browser."""

import re
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

from services import (AppError, MAX_FILE, VIDEO_ID, clean_subtitle, read_remote,
                      valid_download_url, youtube_url)


HOME = "https://downsub.com/"
FORMAT = re.compile(r"^(SRT|VTT|TXT)$", re.I)
FORMAT_TEXT = re.compile(r"^\s*(?:SRT|VTT|TXT)\s*$", re.I)
NO_SUB = re.compile(r"no subtitles|subtitles? (?:not found|unavailable)|could not find subtitles|has no subtitles", re.I)
CHALLENGE = re.compile(r"verify (?:that )?you are human|checking your browser|just a moment|access denied|complete the captcha", re.I)
LANG_NAMES = {
    "vi": re.compile(r"\bVietnamese\b|Tiếng Việt", re.I),
    "en": re.compile(r"\bEnglish\b|Tiếng Anh", re.I),
}


def track_language(control):
    # Read the nearest displayed track group without using DownSub's internal API.
    labels = control.evaluate("""node => {
        const labels = [];
        const format = node.innerText.trim().toUpperCase();
        let current = node.parentElement;
        for (let depth = 0; current && depth < 7; depth++, current = current.parentElement) {
            const text = current.innerText.trim();
            const matching = [...current.querySelectorAll('button,a,[role="button"]')]
                .filter(item => item.getClientRects().length && item.innerText.trim().toUpperCase() === format);
            if (matching.length > 1 || text.length > 350) break;
            if (text) labels.push(text);
        }
        return labels;
    }""")
    return next((language for label in labels for language, pattern in LANG_NAMES.items()
                 if pattern.search(label)), "")


def open_tracks(page, video_id):
    url = HOME + "?" + urlencode({"url": youtube_url(video_id)})
    response = page.goto(url, wait_until="commit", timeout=20000)
    if response and response.status >= 400:
        if response.status == 429:
            raise AppError("DownSub web đang giới hạn tần suất. Hãy thử lại sau.", 429)
        if response.status == 403:
            raise AppError("DownSub web từ chối truy cập từ trình duyệt (HTTP 403).", 403)
        raise AppError(f"DownSub web từ chối hoặc lỗi tải trang (HTTP {response.status}).", 502)
    if not valid_download_url(page.url):
        raise AppError("Trang DownSub chuyển hướng ra ngoài miền cho phép.", 502)
    if CHALLENGE.search(page.title()):
        raise AppError("DownSub yêu cầu xác minh trong trình duyệt. Hãy thử lại sau hoặc dùng API DownSub.", 403)
    controls = page.locator("button, a, [role='button']").filter(has_text=FORMAT_TEXT).filter(visible=True)
    missing = page.get_by_text(NO_SUB).filter(visible=True)
    challenge = page.get_by_text(CHALLENGE).filter(visible=True)
    controls.or_(missing).or_(challenge).first.wait_for(state="visible", timeout=45000)
    if not valid_download_url(page.url):
        raise AppError("Trang DownSub chuyển hướng ra ngoài miền cho phép.", 502)
    if controls.count():
        return controls
    if missing.count():
        raise AppError("DownSub web không tìm thấy phụ đề cho video này.", 404)
    raise AppError("DownSub web yêu cầu xác minh hoặc từ chối truy cập.", 403)


def select_track(controls, language):
    available = []
    for control in controls.all():
        if control.is_visible():
            match = FORMAT.fullmatch(control.inner_text().strip())
            if match:
                available.append((match[1].lower(), control))
    if not available:
        raise AppError("DownSub web không hiển thị nút tải SRT, VTT hoặc TXT.", 404)
    if language:
        available = [(file_type, control) for file_type, control in available
                     if track_language(control) == language]
        if not available:
            raise AppError(f"DownSub web không tìm thấy track ngôn ngữ {language}. Có thể thử chế độ Tự động.", 404)
        return min(available, key=lambda track: ("txt", "srt", "vtt").index(track[0]))
    # In automatic mode, use the first track on the page before translations.
    return available[0]


def read_track(page, control, file_type):
    href = control.get_attribute("href")
    if valid_download_url(href) and urlsplit(href).path not in {"", "/"}:
        return clean_subtitle(read_remote(Request(href), "DownSub", retry_get=True, redirects=2), file_type)
    with page.expect_download(timeout=12000) as event:
        control.click(timeout=5000)
    download = event.value
    if not download.url.startswith("blob:") and not valid_download_url(download.url):
        download.cancel()
        raise AppError("DownSub trả link tải ngoài miền cho phép.", 502)
    with Path(download.path()).open("rb") as file:
        raw = file.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise AppError("Phụ đề vượt quá 2 MB.", 413)
    return clean_subtitle(raw, file_type)


def fetch_web_subtitle(video_id, language="en"):
    if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id) or language not in ("", "vi", "en"):
        raise AppError("ID video hoặc ngôn ngữ phụ đề không hợp lệ.")
    try:
        from playwright.sync_api import Error, TimeoutError, sync_playwright
    except ImportError:
        raise AppError("Thiếu Playwright. Cài bằng lệnh: python -m pip install playwright") from None

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="msedge", headless=False, timeout=12000)
        except Error:
            try:
                browser = playwright.chromium.launch(headless=False, timeout=12000)
            except Error:
                raise AppError("Không mở được trình duyệt. Cài Microsoft Edge hoặc chạy: python -m playwright install chromium") from None
        with browser:
            try:
                page = browser.new_page(accept_downloads=True)
                file_type, control = select_track(open_tracks(page, video_id), language)
                return read_track(page, control, file_type)
            except TimeoutError:
                raise AppError("DownSub web hết thời gian chờ hoặc chưa hiển thị phụ đề. Hãy thử lại sau.", 504) from None
            except Error:
                raise AppError("Không thể đọc trang hoặc tải tệp từ DownSub web. Hãy thử lại sau.", 502) from None
            except OSError as exc:
                raise AppError(f"Không đọc được tệp tải tạm của DownSub ({exc.strerror}).", 500) from None
