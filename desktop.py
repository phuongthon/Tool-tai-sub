"""Tkinter entry point. Run with: python desktop.py"""

import json
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from downsub_web import fetch_web_subtitle
from services import AppError, fetch_direct_subtitle, filter_videos, sanitize_filename, youtube_url


LANGUAGES = {"Tự động": "", "Tiếng Việt": "vi", "Tiếng Anh": "en"}
DOWNLOAD_MODES = {
    "Trực tiếp YouTube": "youtube",
    "YouTube → DownSub": "auto",
    "DownSub web": "downsub",
}
CONFIG_FILE = Path(__file__).resolve().parent / "config.json"


def load_config():
    """Load saved desktop settings from disk, returning defaults on error."""
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(data):
    """Persist desktop settings atomically so interruptions never corrupt the file."""
    temp_file = CONFIG_FILE.with_suffix(".tmp")
    try:
        temp_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_file.replace(CONFIG_FILE)
    except OSError:
        try:
            temp_file.unlink(missing_ok=True)
        except OSError:
            pass


def save_transcript(folder, video, transcript):
    filename = Path(sanitize_filename(video["title"], video["id"]))
    for index in range(1000):
        name = filename.name if index == 0 else f"{filename.stem} ({index}){filename.suffix}"
        target = folder / name
        try:
            output = target.open("x", encoding="utf-8", newline="\n")
        except FileExistsError:
            continue
        except OSError as exc:
            raise AppError(f"Không tạo được tệp TXT ({exc.strerror}).") from None
        try:
            with output:
                output.write(transcript)
        except OSError as exc:
            try:
                target.unlink()
            except OSError as cleanup:
                raise AppError(f"Ghi thất bại và không xóa được tệp ghi dở ({cleanup.strerror}).") from None
            raise AppError(f"Không ghi được tệp TXT ({exc.strerror}).") from None
        return target
    raise AppError("Có quá nhiều tệp trùng tên trong thư mục đích.")


def _download_subtitle(video_id, language, mode, events):
    if mode == "downsub":
        events.put(("row", video_id, "Đang tải qua DownSub…"))
        return fetch_web_subtitle(video_id, language)
    events.put(("row", video_id, "Đang tải trực tiếp YouTube…"))
    try:
        return fetch_direct_subtitle(video_id, language)
    except AppError:
        if mode != "auto":
            raise
        events.put(("row", video_id, "Thử tải qua DownSub…"))
        return fetch_web_subtitle(video_id, language)


def subtitle_worker(jobs, events):
    previous_end = 0.0
    while True:
        task = jobs.get()
        if task is None:
            return
        video, language, folder, mode = task
        delay = 2.0
        time.sleep(max(0, previous_end + delay - time.monotonic()))
        try:
            transcript = _download_subtitle(video["id"], language, mode, events)
            path = save_transcript(folder, video, transcript)
            events.put(("saved", video["id"], path))
        except AppError as exc:
            events.put(("failed", video["id"], str(exc)))
        except Exception as exc:
            events.put(("failed", video["id"], f"Tải phụ đề thất bại ({type(exc).__name__})."))
        finally:
            previous_end = time.monotonic()


class Desktop:
    def __init__(self, root):
        self.root = root
        self.root.title("Lọc video YouTube · DownSub")
        self.root.geometry("1080x680")
        self.root.minsize(760, 530)
        self.jobs = Queue()
        self.events = Queue()
        self.videos = {}
        self.pending = set()
        self.details = {}
        self.minimum = tk.StringVar(value="0")
        self.key = tk.StringVar()
        self.language = tk.StringVar(value="Tiếng Anh")
        self.download_mode = tk.StringVar(value="Trực tiếp YouTube")
        self.folder = tk.StringVar()
        self.notice = tk.StringVar(value="Nhập nguồn để bắt đầu lọc video.")
        self._save_job = None
        self.build()
        self.load_settings()
        self.bind_auto_save()
        Thread(target=subtitle_worker, args=(self.jobs, self.events), daemon=True).start()
        self.root.after(80, self.receive_events)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def build(self):
        style = ttk.Style(self.root)
        style.configure("Heading.TLabel", font=("Segoe UI", 20, "bold"))
        style.configure("Treeview", rowheight=30, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"))
        frame = ttk.Frame(self.root, padding=18)
        frame.pack(expand=True, fill="both")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(3, weight=1)
        ttk.Label(frame, text="Lọc video YouTube", style="Heading.TLabel").grid(row=0, column=0, sticky="w")

        inputs = ttk.Frame(frame)
        inputs.grid(row=1, column=0, sticky="ew", pady=(10, 12))
        inputs.columnconfigure(0, weight=3)
        inputs.columnconfigure(1, weight=2)
        source = ttk.LabelFrame(inputs, text="Nguồn YouTube · một link hoặc ID mỗi dòng", padding=10)
        source.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.sources = tk.Text(source, height=7, wrap="none", font=("Consolas", 10))
        self.sources.pack(fill="both", expand=True, pady=(1, 7))
        ttk.Button(source, text="Nhập danh sách TXT", command=self.load_sources).pack(anchor="w")

        options = ttk.LabelFrame(inputs, text="Thiết lập", padding=10)
        options.grid(row=0, column=1, sticky="nsew")
        options.columnconfigure(1, weight=1)
        ttk.Label(options, text="Khóa API YouTube").grid(row=0, column=0, sticky="w", padx=(0, 9))
        ttk.Entry(options, textvariable=self.key, show="•").grid(row=0, column=1, sticky="ew")
        ttk.Label(options, text="Lượt xem lớn hơn").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(options, textvariable=self.minimum).grid(row=1, column=1, sticky="ew")
        ttk.Label(options, text="Ngôn ngữ phụ đề").grid(row=2, column=0, sticky="w")
        ttk.Combobox(options, values=tuple(LANGUAGES), textvariable=self.language,
                     state="readonly").grid(row=2, column=1, sticky="ew")
        ttk.Label(options, text="Nguồn tải phụ đề").grid(row=3, column=0, sticky="w", pady=(6, 0))
        ttk.Combobox(options, values=tuple(DOWNLOAD_MODES), textvariable=self.download_mode,
                     state="readonly").grid(row=3, column=1, sticky="ew", pady=(6, 0))
        self.filter_button = ttk.Button(options, text="Lọc video", command=self.start_filter)
        self.filter_button.grid(row=4, column=1, sticky="e", pady=(9, 0))

        destination = ttk.Frame(frame)
        destination.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        destination.columnconfigure(1, weight=1)
        ttk.Label(destination, text="Thư mục lưu TXT").grid(row=0, column=0, padx=(0, 8))
        ttk.Entry(destination, textvariable=self.folder, state="readonly").grid(row=0, column=1, sticky="ew")
        ttk.Button(destination, text="Chọn thư mục", command=self.choose_folder).grid(row=0, column=2, padx=(8, 0))

        results = ttk.Frame(frame)
        results.grid(row=3, column=0, sticky="nsew")
        results.columnconfigure(0, weight=1)
        results.rowconfigure(0, weight=1)
        columns = ("title", "views", "date", "channel", "download", "status")
        self.table = ttk.Treeview(results, columns=columns, show="headings", selectmode="extended")
        self.table.grid(row=0, column=0, sticky="nsew")
        for column, title, width in zip(columns, ("Video", "Lượt xem", "Ngày đăng", "Kênh", "Phụ đề", "Trạng thái"),
                                        (300, 95, 85, 125, 115, 160)):
            self.table.heading(column, text=title)
            self.table.column(column, width=width, minwidth=60, stretch=column in {"title", "status"})
        scrollbar = ttk.Scrollbar(results, orient="vertical", command=self.table.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(results, orient="horizontal", command=self.table.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.table.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        self.table.tag_configure("error", foreground="#9c291c")
        self.table.bind("<ButtonRelease-1>", self.click_row)
        self.table.bind("<Button-3>", self.show_row_menu)
        self.table.bind("<<TreeviewSelect>>", self.show_details)
        self.table.bind("<Return>", lambda _event: self.download_selected())
        self.table.bind("<space>", lambda _event: self.download_selected())
        self.row_menu = tk.Menu(self.table, tearoff=False)
        self.row_menu.add_command(label="Sao chép link YouTube", command=self.copy_selected_links)
        self.row_menu.add_command(label="Xóa dòng đã chọn", command=self.delete_selected_rows)

        bottom = ttk.Frame(frame)
        bottom.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Label(bottom, textvariable=self.notice, wraplength=720).grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Button(bottom, text="Tải phụ đề dòng chọn", command=self.download_selected).grid(row=0, column=1, sticky="e")

    def load_sources(self):
        selected = filedialog.askopenfilename(parent=self.root, filetypes=[("Danh sách TXT", "*.txt")])
        if not selected:
            return
        try:
            source = Path(selected)
            if source.suffix.lower() != ".txt":
                raise AppError("Danh sách nguồn phải là tệp .txt.")
            with source.open("rb") as file:
                content = file.read(400004).decode("utf-8-sig")
            if not content.strip() or len(content) > 100000:
                raise AppError("Danh sách nguồn rỗng hoặc vượt quá 100.000 ký tự.")
        except (OSError, UnicodeError, AppError) as exc:
            self.notice.set(f"Không nhập được danh sách TXT. {exc}")
            return
        self.sources.delete("1.0", "end")
        self.sources.insert("1.0", content)
        self.save_settings()
        self.notice.set(f"Đã nhập {source.name}.")

    def choose_folder(self):
        selected = filedialog.askdirectory(parent=self.root, mustexist=True)
        if selected:
            self.folder.set(selected)
            self.save_settings()

    def load_settings(self):
        data = load_config()
        if isinstance(data.get("youtube_key"), str):
            self.key.set(data["youtube_key"])
        if isinstance(data.get("min_views"), str) and data["min_views"] != "":
            self.minimum.set(data["min_views"])
        if data.get("language") in LANGUAGES:
            self.language.set(data["language"])
        if data.get("download_mode") in DOWNLOAD_MODES:
            self.download_mode.set(data["download_mode"])
        if isinstance(data.get("folder"), str):
            self.folder.set(data["folder"])
        if isinstance(data.get("sources"), str) and data["sources"]:
            self.sources.delete("1.0", "end")
            self.sources.insert("1.0", data["sources"])

    def save_settings(self):
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
            self._save_job = None
        save_config({
            "youtube_key": self.key.get(),
            "min_views": self.minimum.get(),
            "language": self.language.get(),
            "download_mode": self.download_mode.get(),
            "folder": self.folder.get(),
            "sources": self.sources.get("1.0", "end-1c"),
        })

    def schedule_save(self, *_args):
        if self._save_job is not None:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(400, self.save_settings)

    def bind_auto_save(self):
        for var in (self.key, self.minimum, self.language, self.download_mode, self.folder):
            var.trace_add("write", self.schedule_save)
        self.sources.bind("<KeyRelease>", self.schedule_save)
        self.sources.bind("<FocusOut>", lambda _event: self.save_settings())

    def start_filter(self):
        if self.pending:
            self.notice.set("Hãy đợi hàng tải hiện tại xử lý xong trước khi lọc lại.")
            return
        self.save_settings()
        body = {"youtube_key": self.key.get(), "min_views": self.minimum.get(),
                "sources": self.sources.get("1.0", "end-1c")}
        self.filter_button.state(["disabled"])
        self.notice.set("Đang đọc danh sách video và lượt xem từ YouTube…")
        Thread(target=self.run_filter, args=(body,), daemon=True).start()

    def run_filter(self, body):
        try:
            self.events.put(("results", "", filter_videos(body)))
        except AppError as exc:
            self.events.put(("filter_error", "", str(exc)))
        except Exception as exc:
            self.events.put(("filter_error", "", f"Không lọc được video ({type(exc).__name__})."))

    def show_results(self, data):
        existing = self.table.get_children()
        if existing:
            self.table.delete(*existing)
        self.details.clear()
        self.videos = {video["id"]: video for video in data["videos"]}
        for video_id, video in self.videos.items():
            views = f'{int(video["views"]):,}'.replace(",", ".")
            self.table.insert("", "end", iid=video_id,
                              values=(video["title"], views, video["published"][:10] or "—",
                                      video["channel"], "Tải Sub (.TXT)", "Sẵn sàng"))
        skipped = f' Bỏ qua {data["unavailable"]} video thiếu lượt xem hoặc không truy cập được.' if data["unavailable"] else ""
        self.notice.set(f'{len(self.videos)} video vượt ngưỡng {data["minimum"]} trong {data["total"]} video.' + skipped)

    def receive_events(self):
        while True:
            try:
                kind, video_id, data = self.events.get_nowait()
            except Empty:
                break
            if kind in {"results", "filter_error"}:
                self.filter_button.state(["!disabled"])
                if kind == "results":
                    self.show_results(data)
                else:
                    self.notice.set(data)
                continue
            if kind in {"saved", "failed"}:
                self.pending.discard(video_id)
            if not self.table.exists(video_id):
                continue
            if kind == "saved":
                self.details[video_id] = f"Đã lưu {data}"
                self.table.set(video_id, "status", "Đã lưu TXT")
            elif kind == "failed":
                self.details[video_id] = data
                self.table.item(video_id, tags=("error",))
                self.table.set(video_id, "status", "Lỗi tải phụ đề")
            else:
                self.details[video_id] = data
                self.table.set(video_id, "status", data)
            self.notice.set(self.details[video_id])
        self.root.after(80, self.receive_events)

    def click_row(self, event):
        # Ctrl and Shift select rows even when the click lands in the download column.
        if event.state & (0x0001 | 0x0004):
            return
        if self.table.identify_region(event.x, event.y) == "cell" and self.table.identify_column(event.x) == "#5":
            video_id = self.table.identify_row(event.y)
            if video_id:
                self.enqueue(video_id)

    def show_row_menu(self, event):
        video_id = self.table.identify_row(event.y)
        if not video_id:
            return
        if video_id not in self.table.selection():
            self.table.selection_set(video_id)
        self.table.focus(video_id)
        try:
            self.row_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.row_menu.grab_release()

    def copy_selected_links(self):
        selected = sorted(self.table.selection(), key=self.table.index)
        if not selected:
            return
        links = "\n".join(youtube_url(video_id) for video_id in selected)
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(links)
        except tk.TclError:
            self.notice.set("Không sao chép được link vào bộ nhớ tạm.")
            return
        self.notice.set(f"Đã sao chép {len(selected)} link YouTube.")

    def delete_selected_rows(self):
        selected = self.table.selection()
        if not selected:
            return
        self.table.delete(*selected)
        for video_id in selected:
            self.videos.pop(video_id, None)
            self.details.pop(video_id, None)
        self.notice.set(f"Đã xóa {len(selected)} dòng khỏi bảng. Còn {len(self.videos)} video.")

    def download_selected(self):
        selected = self.table.selection()
        if selected:
            focused = self.table.focus()
            self.enqueue(focused if focused in selected else selected[0])
        else:
            self.notice.set("Chọn một dòng video để tải phụ đề.")

    def show_details(self, _event):
        selected = self.table.selection()
        if selected and selected[0] in self.details:
            self.notice.set(self.details[selected[0]])

    def enqueue(self, video_id):
        if self.filter_button.instate(["disabled"]):
            self.notice.set("Đang lọc video. Hãy đợi kết quả mới.")
            return
        if video_id in self.pending:
            self.notice.set("Video này đã nằm trong hàng đợi.")
            return
        if not self.folder.get():
            self.choose_folder()
        if not self.folder.get():
            return
        folder = Path(self.folder.get())
        if not folder.is_dir():
            self.notice.set("Thư mục lưu không còn tồn tại. Hãy chọn lại thư mục.")
            return
        self.table.item(video_id, tags=())
        self.table.set(video_id, "status", "Đang chờ")
        mode = DOWNLOAD_MODES.get(self.download_mode.get(), "youtube")
        self.details[video_id] = "Đang chờ tải phụ đề."
        self.notice.set(self.details[video_id])
        self.pending.add(video_id)
        self.jobs.put((self.videos[video_id], LANGUAGES[self.language.get()], folder, mode))

    def close(self):
        if self.pending:
            messagebox.showinfo("Đang tải phụ đề", "Hãy đợi hàng tải kết thúc trước khi đóng công cụ.", parent=self.root)
            return
        self.save_settings()
        self.jobs.put(None)
        self.root.destroy()


if __name__ == "__main__":
    window = tk.Tk()
    Desktop(window)
    window.mainloop()
