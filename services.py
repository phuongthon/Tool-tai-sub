"""YouTube metadata, DownSub downloads, and subtitle conversion."""

import html
import json
import re
import time
import unicodedata
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path
import shlex
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{2,150}")
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
MAX_FILE = 2 * 1024 * 1024
YOUTUBE_API = "https://youtube.googleapis.com/youtube/v3/"


class AppError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP = build_opener(NoRedirect)


def api_key(value, service):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.~+/=-]{16,256}", value.strip()):
        raise AppError(f"Khóa API {service} bị thiếu hoặc sai định dạng.")
    return value.strip()


def youtube_url(video_id):
    return f"https://www.youtube.com/watch?v={video_id}"


def render_highlights(body):
    """Download one YouTube video and render titled highlight clips as a ZIP."""
    source = body.get("source", "")
    segments = body.get("segments")
    ffmpeg_args = body.get("ffmpeg_args", "-c:v libx264 -preset medium -crf 20 -c:a aac")
    if not isinstance(source, str) or not source.strip() or len(source) > 2048:
        raise AppError("Hãy nhập link hoặc ID YouTube hợp lệ.")
    if VIDEO_ID.fullmatch(source.strip()):
        source = youtube_url(source.strip())
    elif not source.startswith(("https://", "http://")) or "youtube.com" not in source and "youtu.be" not in source:
        raise AppError("Nguồn phải là link YouTube hoặc ID video.")
    if not isinstance(segments, list) or not 1 <= len(segments) <= 50:
        raise AppError("Hãy nhập từ 1 đến 50 đoạn highlight.")
    if not isinstance(ffmpeg_args, str) or len(ffmpeg_args) > 1000:
        raise AppError("Mã FFmpeg không hợp lệ.")
    try:
        extra = shlex.split(ffmpeg_args, posix=False)
    except ValueError as exc:
        raise AppError(f"Mã FFmpeg sai cú pháp: {exc}") from None
    if any(token.startswith(("-i", "-filter_complex", "-y")) for token in extra):
        raise AppError("Mã FFmpeg chỉ được chứa tham số render, không được thêm -i, -y hoặc filter_complex.")
    try:
        import yt_dlp
    except ImportError:
        raise AppError("Thiếu yt-dlp. Cài bằng: python -m pip install yt-dlp", 500) from None
    with tempfile.TemporaryDirectory(prefix="yt_highlight_") as temp:
        folder = Path(temp)
        source_file = folder / "source.mp4"
        opts = {"format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/best", "outtmpl": str(source_file),
                "merge_output_format": "mp4", "noplaylist": True, "quiet": True, "no_warnings": True}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([source])
        except Exception as exc:
            raise AppError(f"Không tải được video: {exc}", 502) from None
        candidates = list(folder.glob("source.*"))
        if not candidates:
            raise AppError("yt-dlp không tạo được file video.", 502)
        source_file = candidates[0]
        zip_path = folder / "highlights.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for index, item in enumerate(segments, 1):
                if not isinstance(item, dict):
                    raise AppError(f"Đoạn {index} không hợp lệ.")
                title = str(item.get("title", f"highlight_{index}"))[:100]
                title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip() or f"highlight_{index}"
                try:
                    start = float(item.get("start")); end = float(item.get("end"))
                except (TypeError, ValueError):
                    raise AppError(f"Đoạn {index}: mốc thời gian không hợp lệ.") from None
                if not 0 <= start < end or end - start > 86400:
                    raise AppError(f"Đoạn {index}: cần 0 ≤ bắt đầu < kết thúc.")
                output = folder / f"{index:02d} - {title}.mp4"
                command = ["ffmpeg", "-y", "-ss", str(start), "-i", str(source_file), "-t", str(end - start), *extra, str(output)]
                try:
                    result = subprocess.run(command, capture_output=True, text=True, timeout=3600)
                except FileNotFoundError:
                    raise AppError("Không tìm thấy FFmpeg. Hãy cài FFmpeg và thêm vào PATH.", 500) from None
                except subprocess.TimeoutExpired:
                    raise AppError(f"Render đoạn {index} quá thời gian cho phép.", 504) from None
                if result.returncode or not output.exists():
                    raise AppError(f"FFmpeg lỗi ở đoạn {index}: {result.stderr[-500:]}", 422)
                archive.write(output, output.name)
        return zip_path.read_bytes()


def _parse_highlight_input(text):
    rows = []
    for line_no, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        match = re.match(r"^(https?://(?:www\.)?(?:youtube\.com|youtu\.be)/\S+)\s*\|\s*([0-9:.]+)\s*-\s*([0-9:.]+)\s*\|\s*(.+)$", line)
        if not match:
            raise AppError(f"Dòng {line_no} sai định dạng. Cần: link | bắt đầu-kết thúc | tiêu đề.")
        def seconds(value):
            parts = [float(part) for part in value.split(":")]
            return parts[0] if len(parts) == 1 else parts[-1] + 60 * parts[-2] + (3600 * parts[-3] if len(parts) == 3 else 0)
        start, end = seconds(match.group(2)), seconds(match.group(3))
        if not 0 <= start < end:
            raise AppError(f"Dòng {line_no}: mốc thời gian không hợp lệ.")
        rows.append({"source": match.group(1), "start": start, "end": end, "title": match.group(4).strip()})
    if not rows:
        raise AppError("Nội dung input không có dòng hợp lệ.")
    return rows


def render_preview(body):
    sample_root = Path(__file__).resolve().parent / "video_samples"
    name = body.get("filename")
    if not isinstance(name, str) or Path(name).name != name:
        raise AppError("Hãy nhập tên file video trong video_samples.")
    source = sample_root / name
    if not source.is_file():
        raise AppError("Không tìm thấy video mẫu trong video_samples.")
    try:
        start, end = float(body.get("start", 0)), float(body.get("end", 10))
    except (TypeError, ValueError):
        raise AppError("Mốc thời gian không hợp lệ.") from None
    args = body.get("ffmpeg_args", "-c:v libx264 -preset ultrafast -crf 28 -c:a aac")
    if not 0 <= start < end or end - start > 300 or not isinstance(args, str) or len(args) > 1000:
        raise AppError("Preview cần mốc hợp lệ và tối đa 5 phút.")
    try:
        extra = shlex.split(args, posix=False)
    except ValueError as exc:
        raise AppError(f"Mã FFmpeg sai cú pháp: {exc}") from None
    if any(token.startswith(("-i", "-y", "-filter_complex")) for token in extra):
        raise AppError("Không nhập -i, -y hoặc filter_complex.")
    target_dir = Path(__file__).resolve().parent / "output" / "preview"
    target_dir.mkdir(parents=True, exist_ok=True)
    output = target_dir / f"preview_{int(time.time())}.mp4"
    command = ["ffmpeg", "-y", "-ss", str(start), "-i", str(source), "-t", str(end - start), *extra, str(output)]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=600)
    except FileNotFoundError:
        raise AppError("Không tìm thấy FFmpeg trong PATH.", 500) from None
    if proc.returncode or not output.exists():
        raise AppError(f"FFmpeg preview lỗi: {proc.stderr[-500:]}", 422)
    return {"message": "Preview đã render xong.", "file": str(output), "command": " ".join(command)}


def render_highlight_input(body):
    """Process the user's one-line input, persist separate output folders, and zip them."""
    text = body.get("input_text")
    if not isinstance(text, str) or len(text) > 500_000:
        raise AppError("Input highlight trống hoặc quá lớn.")
    rows = _parse_highlight_input(text)
    output_root = Path(__file__).resolve().parent / "output"
    output_root.mkdir(exist_ok=True)
    result_zip = output_root / "highlights_export.zip"
    grouped = {}
    for row in rows:
        parsed = urlsplit(row["source"])
        video_id = parse_qs(parsed.query).get("v", [""])[0] if "youtu.be" not in (parsed.hostname or "") else parsed.path.strip("/")
        if not VIDEO_ID.fullmatch(video_id):
            raise AppError(f"Link YouTube không có video ID hợp lệ: {row['source']}")
        grouped.setdefault(video_id, {"source": youtube_url(video_id), "items": []})["items"].append(row)
    with tempfile.TemporaryDirectory(prefix="yt_batch_") as temp:
        temp = Path(temp)
        with zipfile.ZipFile(result_zip, "w", zipfile.ZIP_DEFLATED) as archive:
            for video_no, group in enumerate(grouped.values(), 1):
                source, items = group["source"], group["items"]
                folder = output_root / f"{video_no:02d} - video_{video_no}"
                folder.mkdir(parents=True, exist_ok=True)
                source_file = temp / f"source_{video_no}.mp4"
                try:
                    import yt_dlp
                    with yt_dlp.YoutubeDL({"format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/best", "outtmpl": str(source_file), "merge_output_format": "mp4", "noplaylist": True, "quiet": True}) as ydl:
                        info = ydl.extract_info(source, download=True)
                except ImportError:
                    raise AppError("Thiếu yt-dlp. Cài bằng: python -m pip install yt-dlp", 500) from None
                except Exception as exc:
                    raise AppError(f"Không tải được video: {exc}", 502) from None
                real_source = next(iter(temp.glob(f"source_{video_no}.*")), source_file)
                folder_name = sanitize_filename((info or {}).get("title", f"video_{video_no}"), f"{video_no:02d}")[:-4]
                folder = output_root / f"{video_no:02d} - {folder_name}"
                folder.mkdir(parents=True, exist_ok=True)
                for clip_no, item in enumerate(items, 1):
                    safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", item["title"]).strip()[:140] or f"highlight_{clip_no}"
                    out = folder / f"{clip_no:02d} - {safe_title}.mp4"
                    cmd = ["ffmpeg", "-y", "-ss", str(item["start"]), "-i", str(real_source), "-t", str(item["end"] - item["start"]), "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac", str(out)]
                    try:
                        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
                    except FileNotFoundError:
                        raise AppError("Không tìm thấy FFmpeg trong PATH.", 500) from None
                    if proc.returncode or not out.exists():
                        raise AppError(f"FFmpeg lỗi ở đoạn {clip_no}: {proc.stderr[-500:]}", 422)
                    txt = out.with_suffix(".txt")
                    txt.write_text(item["title"] + "\n", encoding="utf-8")
                    archive.write(out, str(out.relative_to(output_root)))
                    archive.write(txt, str(txt.relative_to(output_root)))
    result_zip.unlink(missing_ok=True)
    return {"message": "Đã render xong các highlight.", "output": str(output_root), "videos": len(grouped), "clips": len(rows)}


def parse_source(value):
    if VIDEO_ID.fullmatch(value):
        return "video", value
    if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", value):
        return "id", value
    if re.fullmatch(r"@[^\s/?#@]{3,100}", value):
        return "forHandle", value

    if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value):
        value = "https://" + value
    try:
        url = urlsplit(value)
    except ValueError:
        raise AppError("Link YouTube sai định dạng.") from None
    if url.scheme not in {"https", "http"} or url.netloc.lower() not in YOUTUBE_HOSTS | {"youtu.be", "www.youtu.be"}:
        raise AppError("Nguồn phải là link hoặc ID YouTube hợp lệ.")

    parts = unquote(url.path).strip("/").split("/")
    params = parse_qs(url.query)
    target = parts[0]
    if url.hostname in {"youtu.be", "www.youtu.be"}:
        kind, item = "video", target if len(parts) == 1 else ""
    elif target == "playlist" and len(parts) == 1:
        kind, item = "playlist", params.get("list", [""])[0]
    elif target == "watch" and len(parts) == 1:
        kind, item = "video", params.get("v", [""])[0]
    elif target in {"shorts", "live", "embed"} and len(parts) == 2:
        kind, item = "video", parts[1]
    elif target == "channel" and len(parts) >= 2 and re.fullmatch(r"UC[A-Za-z0-9_-]{22}", parts[1]):
        return "id", parts[1]
    elif target == "user" and len(parts) >= 2 and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", parts[1]):
        return "forUsername", parts[1]
    elif re.fullmatch(r"@[^\s/?#@]{3,100}", target):
        return "forHandle", target
    else:
        raise AppError("Dùng link video, playlist hoặc kênh YouTube dạng @handle, /channel/ hoặc /user/.")

    pattern = VIDEO_ID if kind == "video" else PLAYLIST_ID
    if not pattern.fullmatch(item):
        raise AppError("ID video hoặc playlist trong link không hợp lệ.")
    return kind, item


def error_reasons(raw):
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        return set()
    if not isinstance(data, dict):
        return set()
    error = data.get("error")
    if not isinstance(error, dict):
        return set()
    return {str(item.get("reason")) for field in ("errors", "details")
            for item in (error.get(field) or []) if isinstance(item, dict)}


def upstream_error(service, status, raw):
    reasons = error_reasons(raw)
    if reasons & {"quotaExceeded", "dailyLimitExceeded", "dailyLimitExceededUnreg", "QUOTA_EXCEEDED"}:
        return AppError(f"{service} đã hết hạn mức API.", 429)
    if status == 429 or reasons & {"rateLimitExceeded", "userRateLimitExceeded", "RATE_LIMIT_EXCEEDED"}:
        return AppError(f"{service} đang giới hạn tần suất. Hãy thử lại sau.", 429)
    if status == 401 or reasons & {"keyInvalid", "API_KEY_INVALID"}:
        return AppError(f"Khóa API {service} không hợp lệ.", 401)
    if status == 402:
        return AppError(f"Tài khoản {service} đã hết tín dụng hoặc cần kích hoạt quyền API.", 402)
    if status == 403:
        return AppError(f"{service} từ chối truy cập. Hãy kiểm tra quyền API, giới hạn khóa và hạn mức tài khoản.", 403)
    if status == 404:
        message = "DownSub không tìm thấy video hoặc phụ đề." if service == "DownSub" else "Không tìm thấy nguồn YouTube hoặc nguồn không công khai."
        return AppError(message, 404)
    if status >= 500:
        return AppError(f"{service} đang gặp lỗi máy chủ (HTTP {status}). Hãy thử lại sau.", 502)
    if status == 400:
        return AppError(f"{service} từ chối dữ liệu đầu vào (HTTP 400). Hãy kiểm tra nguồn và khóa API.", 400)
    return AppError(f"{service} trả về HTTP {status}.", 502)


def read_remote(request, service, limit=MAX_FILE, retry_get=False, deadline=None, redirects=0):
    deadline = deadline if deadline is not None else time.monotonic() + 35
    attempts = 2 if retry_get else 1
    for attempt in range(attempts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AppError(f"Đã hết thời gian chờ {service}.", 504)
        try:
            with HTTP.open(request, timeout=min(remaining, 12)) as response:
                chunks = bytearray()
                while len(chunks) <= limit:
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    chunk = response.read1(min(65536, limit + 1 - len(chunks)))
                    if not chunk:
                        return bytes(chunks)
                    chunks.extend(chunk)
                raise AppError(f"Phản hồi từ {service} vượt quá kích thước cho phép.", 502)
        except HTTPError as exc:
            with exc:
                status = exc.code
                retry_after = exc.headers.get("Retry-After")
                location = exc.headers.get("Location")
                raw = exc.read1(8192)
            if 300 <= status < 400 and redirects and valid_download_url(location):
                return read_remote(Request(location), service, limit, retry_get, deadline, redirects - 1)
            failure = upstream_error(service, status, raw)
            retryable = status in {429, 500, 502, 503, 504}
            delay = int(retry_after) if retry_after and re.fullmatch(r"[0-9]{1,8}", retry_after) else 2
            if retry_after and not retry_after.isascii():
                retryable = False
            elif retry_after and not retry_after.isdecimal():
                retryable = False  # Let the user honor a provider-supplied HTTP date.
        except (URLError, OSError, HTTPException) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(reason, TimeoutError):
                failure = AppError(f"{service} phản hồi quá chậm. Hãy thử lại sau.", 504)
            else:
                failure = AppError(f"Không kết nối được với {service}. Hãy kiểm tra mạng.", 502)
            retryable, delay = True, 2
        if not retryable or attempt + 1 == attempts or delay > 5 or time.monotonic() + delay >= deadline:
            raise failure
        time.sleep(delay)
    raise RuntimeError("Số lần gửi yêu cầu phải lớn hơn 0.")


def json_response(raw, service):
    try:
        response = json.loads(raw)
    except (ValueError, UnicodeError):
        raise AppError(f"{service} trả dữ liệu JSON không hợp lệ.", 502) from None
    if not isinstance(response, dict):
        raise AppError(f"Cấu trúc phản hồi {service} không hợp lệ.", 502)
    return response


def youtube_request(endpoint, key, deadline, **params):
    request = Request(YOUTUBE_API + endpoint + "?" + urlencode(params), headers={"X-Goog-Api-Key": key})
    return json_response(read_remote(request, "YouTube", retry_get=True, deadline=deadline), "YouTube")


def youtube_items(response):
    items = response.get("items")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise AppError("YouTube trả danh sách video hoặc kênh không hợp lệ.", 502)
    return items


def playlist_videos(playlist, request):
    token, seen_tokens = "", set()
    while True:
        params = {"pageToken": token} if token else {}
        page = request("playlistItems", part="contentDetails", playlistId=playlist, maxResults=50,
                       fields="nextPageToken,items(contentDetails/videoId)", **params)
        for entry in youtube_items(page):
            video_id = (entry.get("contentDetails") or {}).get("videoId")
            if isinstance(video_id, str) and VIDEO_ID.fullmatch(video_id):
                yield video_id
        # Only an absent nextPageToken signals that the playlist is complete.
        token = page.get("nextPageToken")
        if not token:
            return
        if not isinstance(token, str) or token in seen_tokens:
            raise AppError("YouTube trả mã phân trang không hợp lệ.", 502)
        seen_tokens.add(token)


def nonnegative_integer(value):
    if type(value) is int and 0 <= value <= 10**19 - 1:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        return int(value)
    return None


def filter_videos(body):
    key = api_key(body.get("youtube_key"), "YouTube")
    minimum = nonnegative_integer(body.get("min_views"))
    if minimum is None:
        raise AppError("Ngưỡng lượt xem phải là số nguyên không âm, tối đa 19 chữ số.")
    value = body.get("sources")
    if not isinstance(value, str) or not value.strip() or len(value) > 100_000:
        raise AppError("Hãy nhập nguồn YouTube hợp lệ, tối đa 100.000 ký tự.")

    sources = {}
    for line_number, line in enumerate(value.splitlines(), 1):
        if line.strip():
            try:
                sources.setdefault(parse_source(line.strip()), line_number)
            except AppError as exc:
                raise AppError(f"Dòng {line_number}: {exc}") from None

    deadline = time.monotonic() + 120

    def request(endpoint, **params):
        return youtube_request(endpoint, key, deadline, **params)

    videos, playlists = {}, set()
    for (kind, identifier), line_number in sources.items():
        if kind == "video":
            videos[identifier] = None
            continue
        playlist = identifier
        if kind != "playlist":
            channels = request("channels", part="contentDetails",
                               fields="items(contentDetails/relatedPlaylists/uploads)", **{kind: identifier})
            items = youtube_items(channels)
            playlist = (items[0].get("contentDetails") or {}).get("relatedPlaylists", {}).get("uploads") if items else None
            if not playlist:
                raise AppError(f"Dòng {line_number}: Không tìm thấy kênh hoặc danh sách video tải lên.", 404)
        if playlist not in playlists:
            try:
                videos.update(dict.fromkeys(playlist_videos(playlist, request)))
            except AppError as exc:
                raise AppError(f"Dòng {line_number}: {exc}", exc.status) from None
            playlists.add(playlist)

    ids = list(videos)
    result, with_views = [], 0
    for start in range(0, len(ids), 50):
        batch = ids[start:start + 50]
        data = request("videos", id=",".join(batch), part="snippet,statistics",
                       fields="items(id,snippet(title,channelTitle,publishedAt),statistics/viewCount)")
        for item in youtube_items(data):
            count = nonnegative_integer((item.get("statistics") or {}).get("viewCount"))
            video_id = item.get("id")
            if video_id not in batch or count is None:
                continue
            with_views += 1
            if count > minimum:
                snippet = item.get("snippet") or {}
                result.append({"id": video_id, "title": snippet.get("title") or video_id,
                               "channel": snippet.get("channelTitle") or "—",
                               "published": snippet.get("publishedAt") or "", "views": str(count)})
    result.sort(key=lambda entry: int(entry["views"]), reverse=True)
    return {"videos": result, "total": len(ids), "unavailable": len(ids) - with_views, "minimum": str(minimum)}


TIMECODE = r"(?:\d{1,3}:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?"
CUE = re.compile(rf"^{TIMECODE}\s+-->\s+{TIMECODE}(?:\s.*)?$")
TAG = re.compile(r"</?[A-Za-z][^<>]*>|<" + TIMECODE + r">|<!--[\s\S]*?-->")
INLINE_TIME = re.compile(rf"^(?:\[{TIMECODE}\]|\({TIMECODE}\)|{TIMECODE})(?:\s+|$)")


def clean_subtitle(raw, file_format):
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeError:
        raise AppError("Phụ đề phải dùng mã hóa UTF-8 hoặc UTF-8 BOM.", 422) from None
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", content):
        raise AppError("File phụ đề chứa dữ liệu nhị phân hoặc ký tự điều khiển.", 422)
    if re.match(r"\s*(?:<!DOCTYPE\b|<html\b|<head\b|<body\b|\{\s*\"(?:error|message)\")", content, re.I):
        raise AppError("Dữ liệu tải về là trang lỗi hoặc JSON, không phải phụ đề.", 422)
    lines = [line.strip() for line in content.splitlines()]
    output = []
    vtt_metadata = False
    for index, line in enumerate(lines):
        if not line:
            vtt_metadata = False
            continue
        if line.startswith("WEBVTT") and index == 0:
            vtt_metadata = True
            continue
        if file_format == "vtt" and (line in {"NOTE", "STYLE", "REGION"} or line.startswith(("NOTE ", "NOTE\t"))):
            vtt_metadata = True
            continue
        if CUE.fullmatch(line):
            vtt_metadata = False
            continue
        if vtt_metadata or (file_format == "vtt" and line.startswith(("X-TIMESTAMP-MAP=", "Kind:", "Language:"))):
            continue
        if index + 1 < len(lines) and CUE.fullmatch(lines[index + 1]):
            if file_format == "vtt" or line.isdecimal():
                continue
        line = re.sub(r"<br\s*/?>", " ", line, flags=re.I)
        line = INLINE_TIME.sub("", " ".join(html.unescape(TAG.sub("", line)).split()))
        if line and (not output or output[-1] != line):
            output.append(line)
    if not output:
        raise AppError("Phụ đề rỗng hoặc không có nội dung văn bản.", 422)
    return "\n".join(output) + "\n"


def sanitize_filename(title, video_id):
    title = unicodedata.normalize("NFC", title)
    title = re.sub(r'[<>:"/\\|?*]|[\x00-\x1f\x7f]', " ", title)
    title = "".join(char for char in title if unicodedata.category(char) not in {"Cf", "Cs"})
    # Leave room for the ID, extension, and multibyte Vietnamese characters.
    title = " ".join(title.split()).encode("utf-8")[:165].decode("utf-8", errors="ignore").strip(". ")
    if not title:
        title = "phu-de"
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", title.split(".")[0], re.I):
        title = "_" + title
    return f"{title} [{video_id}].txt"


def valid_download_url(value):
    if not isinstance(value, str) or any(ord(char) < 33 for char in value):
        return False
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    host = url.netloc.lower()
    return url.scheme == "https" and bool(re.fullmatch(r"(?:[a-z0-9-]+\.)*downsub\.com", host))


def downsub_tracks(response):
    """Extract safe SRT/VTT/TXT links from DownSub track records."""
    tracks = []
    format_order = {"srt": 0, "vtt": 1, "txt": 2}

    def visit(value, language="", file_format=""):
        if isinstance(value, list):
            for item in value:
                visit(item, language, file_format)
        elif isinstance(value, dict):
            language = next((value[field] for field in ("lang", "language", "languageCode", "code")
                             if isinstance(value.get(field), str)), language)
            file_format = next((value[field].lower() for field in ("format", "ext", "type")
                                if isinstance(value.get(field), str)
                                and value[field].lower() in format_order), file_format)
            for field, child in value.items():
                name = field.lower()
                hint = next((fmt for fmt in format_order if name in {fmt, fmt + "url", fmt + "_url"}), file_format)
                visit(child, language, hint)
        elif valid_download_url(value):
            url = urlsplit(value)
            path = url.path.lower()
            detected = re.search(r"(?:/|\.)(srt|vtt|txt)(?:/|$)", path)
            query_format = parse_qs(url.query).get("format", [""])[0].lower()
            kind = file_format or (detected[1] if detected else query_format)
            if kind in format_order:
                tracks.append((language.lower(), kind, value))

    visit(response)
    return list(dict.fromkeys(tracks))


def fetch_subtitle(key, video_id, preference):
    request = Request(
        "https://api.downsub.com/download",
        data=json.dumps({"url": youtube_url(video_id)}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    deadline = time.monotonic() + 40
    # Avoid replaying a potentially billable POST after an uncertain failure.
    response = json_response(read_remote(request, "DownSub", deadline=deadline), "DownSub")
    tracks = downsub_tracks(response)
    if not tracks:
        raise AppError("DownSub không cung cấp link phụ đề SRT, VTT hoặc TXT cho video này.", 404)
    matching = [track for track in tracks if track[0].split("-")[0] == preference] if preference else tracks
    if not matching:
        raise AppError(f"DownSub không có phụ đề theo mã ngôn ngữ {preference}. Hãy chọn Tự động hoặc dùng DownSub web.", 404)
    best_language = preference if any(track[0] == preference for track in matching) else matching[0][0]
    _, file_format, url = min((track for track in matching if track[0] == best_language),
                              key=lambda track: ("srt", "vtt", "txt").index(track[1]))
    raw = read_remote(Request(url), "DownSub", retry_get=True, deadline=deadline, redirects=2)
    return clean_subtitle(raw, file_format)


def _valid_youtube_track_url(value):
    if not isinstance(value, str) or any(ord(char) < 33 for char in value):
        return False
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    host = (url.hostname or "").lower()
    return url.scheme == "https" and (host in YOUTUBE_HOSTS or host.endswith(".youtube.com") or host == "video.google.com")


def _find_lang_tracks(catalog, preference):
    if not isinstance(catalog, dict) or not catalog:
        return None
    if preference:
        for candidate in (preference, f"{preference}-orig"):
            if catalog.get(candidate):
                return catalog[candidate]
        for key, tracks in catalog.items():
            if isinstance(key, str) and key.lower().split("-")[0] == preference and tracks:
                return tracks
        return None
    for key, tracks in catalog.items():
        if isinstance(key, str) and key.lower().endswith("-orig") and tracks:
            return tracks
    return next((tracks for tracks in catalog.values() if tracks), None)


def _pick_youtube_track(info, preference):
    subtitles = info.get("subtitles") or {}
    automatic = info.get("automatic_captions") or {}
    video_lang = (info.get("language") or "").split("-")[0].lower()
    effective = preference or (video_lang if video_lang in {"en", "vi"} else "")
    tracks = _find_lang_tracks(subtitles, preference)
    if not tracks and not preference and video_lang:
        tracks = _find_lang_tracks(subtitles, video_lang) or _find_lang_tracks(subtitles, "")
    if not tracks:
        tracks = _find_lang_tracks(automatic, effective)
        if not tracks and not preference:
            tracks = _find_lang_tracks(automatic, "")
    if not tracks:
        if preference and (subtitles or automatic):
            raise AppError(f"YouTube không có phụ đề ngôn ngữ {preference} cho video này.", 404)
        raise AppError("Video này không có phụ đề trên YouTube.", 404)
    for fmt in ("srt", "vtt"):
        for track in tracks:
            if isinstance(track, dict) and track.get("ext") == fmt and _valid_youtube_track_url(track.get("url")):
                return fmt, track["url"]
    raise AppError("YouTube không cung cấp phụ đề định dạng SRT hoặc VTT cho video này.", 404)


def fetch_direct_subtitle(video_id, preference="en"):
    """Fetch and clean YouTube subtitles directly without DownSub."""
    if not isinstance(video_id, str) or not VIDEO_ID.fullmatch(video_id) or preference not in ("", "vi", "en"):
        raise AppError("ID video hoặc ngôn ngữ phụ đề không hợp lệ.")
    try:
        import yt_dlp
    except ImportError:
        yt_dlp = None

    if yt_dlp is not None:
        opts = {"skip_download": True, "quiet": True, "no_warnings": True, "socket_timeout": 15}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(youtube_url(video_id), download=False)
        except Exception as exc:
            message = str(exc)
            if "429" in message or "Too Many Requests" in message:
                raise AppError("YouTube đang giới hạn tần suất tải phụ đề. Hãy thử lại sau.", 429) from None
            if "Private video" in message or "Video unavailable" in message:
                raise AppError("Video riêng tư hoặc không khả dụng trên YouTube.", 404) from None
            raise AppError("Không đọc được thông tin phụ đề trực tiếp từ YouTube.", 502) from None
        if not isinstance(info, dict):
            raise AppError("Không lấy được dữ liệu video từ YouTube.", 502)
        fmt, url = _pick_youtube_track(info, preference)
        request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = read_remote(request, "YouTube", retry_get=True, deadline=time.monotonic() + 30)
        return clean_subtitle(raw, fmt)

    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        raise AppError("Thiếu yt-dlp để tải phụ đề trực tiếp. Cài bằng lệnh: python -m pip install yt-dlp") from None

    try:
        transcript_list = YouTubeTranscriptApi().list(video_id)
        if preference:
            transcript = transcript_list.find_transcript([preference])
        else:
            transcript = next(iter(transcript_list), None)
            if transcript is None:
                raise AppError("Video này không có phụ đề trên YouTube.", 404)
        lines = []
        for item in transcript.fetch():
            text = " ".join(str(getattr(item, "text", "")).split())
            if text and (not lines or lines[-1] != text):
                lines.append(text)
    except AppError:
        raise
    except Exception:
        raise AppError("Không tải được phụ đề trực tiếp từ YouTube.", 502) from None
    if not lines:
        raise AppError("Phụ đề rỗng hoặc không có nội dung văn bản.", 422)
    return "\n".join(lines) + "\n"
