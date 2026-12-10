"use strict";

const field = (id) => document.getElementById(id);
const number = new Intl.NumberFormat("vi-VN");
const date = new Intl.DateTimeFormat("vi-VN", { dateStyle: "medium", timeZone: "Asia/Ho_Chi_Minh" });
const maxFile = 2 * 1024 * 1024;
const STORAGE_KEY = "yt_sub_tool_settings_v1";
const SETTING_FIELDS = [
  ["youtubeKey", "youtube-key"],
  ["downsubKey", "downsub-key"],
  ["minimum", "minimum"],
  ["language", "language"],
  ["sources", "sources"],
];
const queue = [];
let draining = false;
let manualJob = null;

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

function status(node, message, error = false) {
  node.textContent = message;
  node.classList.toggle("error", error);
  node.hidden = !message;
}

async function post(path, body, timeout) {
  let response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(timeout),
    });
  } catch (error) {
    if (error.name === "TimeoutError") {
      throw new Error("Đã hết thời gian chờ. Hãy thử lại sau.");
    }
    throw new Error("Không kết nối được với công cụ. Hãy kiểm tra cửa sổ đang chạy Python.");
  }
  if (!response.ok) {
    const contentType = response.headers.get("Content-Type") || "";
    const payload = contentType.startsWith("application/json") ? await response.json() : {};
    throw new Error(payload.error || "Ứng dụng trả về lỗi HTTP " + response.status + ".");
  }
  return response;
}

function videoLink(id) {
  return "https://www.youtube.com/watch?v=" + encodeURIComponent(id);
}

function publishedDate(value) {
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? "—" : date.format(parsed);
}

function openManual(job) {
  manualJob = job;
  field("manual-video").textContent = job.video.title;
  field("manual-link").href = "https://subtitle.to/" + videoLink(job.video.id);
  field("manual-file").value = "";
  status(field("manual-status"), "");
  field("manual-dialog").showModal();
  field("manual-link").focus();
}

function renderVideo(video) {
  const row = element("tr");
  const details = element("td");
  const link = element("a", "video-title", video.title);
  link.href = videoLink(video.id);
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  details.append(link, element("p", "video-channel", video.channel));
  const actions = element("td");
  const button = element("button", "download", "Tải Sub (.TXT)");
  button.type = "button";
  const manual = element("button", "manual-button", "Dùng DownSub web");
  manual.type = "button";
  const rowStatus = element("p", "row-status");
  rowStatus.setAttribute("role", "status");
  rowStatus.hidden = true;
  const job = { video, button, manual, rowStatus };
  button.addEventListener("click", () => {
    const key = field("downsub-key").value.trim();
    if (key && !validKey(key)) {
      status(rowStatus, "Khóa API DownSub sai định dạng.", true);
      field("downsub-key").focus();
      return;
    }
    button.disabled = manual.disabled = true;
    status(rowStatus, "Đang chờ trong hàng đợi…");
    queue.push({ job, key, language: field("language").value });
    void drainQueue();
  });
  manual.addEventListener("click", () => openManual(job));
  actions.append(button, manual, rowStatus);
  row.append(details, element("td", "views", number.format(BigInt(video.views))),
    element("td", "published", publishedDate(video.published)), actions);
  return row;
}

function renderResults(data) {
  const rows = document.createDocumentFragment();
  for (const video of data.videos) rows.append(renderVideo(video));
  field("rows").replaceChildren(rows);
  field("results-count").textContent = number.format(data.videos.length) + " video";
  field("empty-state").hidden = data.videos.length > 0;
  field("empty-state").textContent = data.total
    ? "Không có video nào vượt ngưỡng lượt xem đã nhập."
    : "Nguồn đã nhập không có video để lọc.";
  const skipped = data.unavailable
    ? " Bỏ qua " + number.format(data.unavailable) + " video không truy cập được hoặc thiếu lượt xem."
    : "";
  status(field("filter-status"), "Đã kiểm tra " + number.format(data.total) + " video. Ngưỡng: trên "
    + number.format(BigInt(data.minimum)) + " lượt xem." + skipped);
}

function validKey(value) {
  return /^[A-Za-z0-9_.~+/=-]{16,256}$/.test(value);
}

function loadSettings() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (!saved || typeof saved !== "object") return;
    for (const [key, id] of SETTING_FIELDS) {
      const value = saved[key];
      if (typeof value !== "string") continue;
      if (id === "language" && !["", "vi", "en"].includes(value)) continue;
      if (id === "minimum" && value === "") continue;
      field(id).value = value;
    }
  } catch {
    // Ignore storage access or parse errors so the page still works normally.
  }
}

function saveSettings() {
  try {
    const payload = {};
    for (const [key, id] of SETTING_FIELDS) payload[key] = field(id).value;
    localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // Ignore storage quota or privacy-mode errors.
  }
}

loadSettings();
for (const [, id] of SETTING_FIELDS) {
  const input = field(id);
  input.addEventListener("input", saveSettings);
  input.addEventListener("change", saveSettings);
}

field("filter-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  saveSettings();
  const button = field("filter-button");
  if (button.disabled) return;
  const key = field("youtube-key").value.trim();
  if (!validKey(key)) {
    status(field("filter-status"), "Khóa API YouTube bị thiếu hoặc sai định dạng.", true);
    field("youtube-key").focus();
    return;
  }
  button.disabled = true;
  field("rows").replaceChildren();
  field("results-count").textContent = "0 video";
  field("empty-state").hidden = false;
  field("empty-state").textContent = "Đang đọc dữ liệu YouTube…";
  status(field("filter-status"), "Đang đọc nguồn và kiểm tra lượt xem…");
  try {
    const response = await post("/api/videos", {
      youtube_key: key,
      sources: field("sources").value,
      min_views: field("minimum").value,
    }, 140000);
    renderResults(await response.json());
  } catch (error) {
    status(field("filter-status"), error.message, true);
    field("empty-state").textContent = "Kiểm tra thông báo lỗi rồi chạy lại bộ lọc.";
  } finally {
    button.disabled = false;
  }
});

async function fileText(file, pattern, maxBytes, wrongType) {
  if (!pattern.test(file.name)) throw new Error(wrongType);
  if (file.size > maxBytes) throw new Error("Tệp vượt quá kích thước cho phép (" + number.format(maxBytes) + " byte).");
  let buffer;
  try {
    buffer = await file.arrayBuffer();
  } catch {
    throw new Error("Không đọc được tệp. Hãy kiểm tra quyền đọc hoặc chọn lại tệp.");
  }
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(buffer);
  } catch {
    throw new Error("Hãy lưu tệp ở mã hóa UTF-8 rồi thử lại.");
  }
}

field("source-file").addEventListener("change", async (event) => {
  const input = event.currentTarget;
  const file = input.files[0];
  if (!file) return;
  input.disabled = true;
  try {
    const value = await fileText(file, /\.txt$/i, 400003, "Danh sách nguồn phải là tệp .txt.");
    if (!value.trim() || value.length > 100000) throw new Error("Danh sách nguồn rỗng hoặc vượt quá 100.000 ký tự.");
    field("sources").value = value;
    saveSettings();
    status(field("filter-status"), "Đã nhập danh sách nguồn từ " + file.name + ".");
  } catch (error) {
    status(field("filter-status"), error.message, true);
  } finally {
    input.value = "";
    input.disabled = false;
  }
});

async function saveDownload(response) {
  const disposition = response.headers.get("Content-Disposition") || "";
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  const filename = encoded ? decodeURIComponent(encoded[1]) : "phu-de.txt";
  const blobUrl = URL.createObjectURL(await response.blob());
  const link = element("a");
  link.href = blobUrl;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 30000);
}

function videoPayload(video) {
  return { video_id: video.id, title: video.title };
}

async function drainQueue() {
  if (draining) return;
  draining = true;
  try {
    while (queue.length) {
      const { job, key, language } = queue.shift();
      status(job.rowStatus, key ? "Đang lấy phụ đề từ DownSub…" : "Đang tải phụ đề trực tiếp từ YouTube…");
      try {
        const body = { ...videoPayload(job.video), downsub_key: key, language };
        await saveDownload(await post("/api/subtitle", body, 60000));
        status(job.rowStatus, "Đã gửi tệp TXT tới trình tải xuống.");
      } catch (error) {
        status(job.rowStatus, error.message, true);
      } finally {
        job.button.disabled = job.manual.disabled = false;
      }
      // Keep each video request separate, including after an upstream error.
      if (queue.length) await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  } finally {
    draining = false;
  }
}

field("manual-file").addEventListener("change", async (event) => {
  const input = event.currentTarget;
  const file = input.files[0];
  const job = manualJob;
  if (!file || !job) return;
  input.value = "";
  input.disabled = job.button.disabled = job.manual.disabled = true;
  const detail = field("manual-status");
  status(detail, "Đang chuyển phụ đề thành TXT…");
  status(job.rowStatus, "Đang chuyển phụ đề thành TXT…");
  try {
    const content = await fileText(file, /\.(txt|vtt|srt)$/i, maxFile, "Chỉ hỗ trợ tệp .txt, .vtt hoặc .srt.");
    const body = { ...videoPayload(job.video), name: file.name, content };
    await saveDownload(await post("/api/convert", body, 30000));
    status(job.rowStatus, "Đã gửi tệp TXT tới trình tải xuống.");
    if (manualJob === job) field("manual-dialog").close();
  } catch (error) {
    if (manualJob === job) status(detail, error.message, true);
    status(job.rowStatus, error.message, true);
  } finally {
    input.disabled = job.button.disabled = job.manual.disabled = false;
  }
});
