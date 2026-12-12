// Shared by every page: DOM helpers, the API calls, the status line and the battery level in the navbar.

const $ = selector => document.querySelector(selector);
const DEVICE = document.body.dataset.device;
const NO_SERVER = "Cannot reach the server. Check your connection.";
const SPINNER = '<span class="spinner-border spinner-border-sm me-2"></span>';

// ---------- API ----------

/** Calls /api/<device>/<path> and returns the phone's reply. Throws an Error with a readable message if the command fails. */
async function api(path, options) {
    let response;
    try { response = await fetch(`/api/${DEVICE}/${path}`, options); } catch { throw new Error(NO_SERVER); }
    const data = await response.json().catch(() => ({ message: `Server error (${response.status})` }));
    if (!data.success) throw new Error(data.message || "The command failed");
    return data;
}

const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

/** "3.2 MB", "480 KB" or "75 B" */
function formatSize(bytes) {
    if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MB`;
    if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
    return `${Math.round(bytes)} B`;
}

/** "3.2 MB in 1.4 s (2.3 MB/s)" */
const describeTransfer = (bytes, seconds) => `${formatSize(bytes)} in ${seconds.toFixed(seconds < 1 ? 2 : 1)} s` + (seconds > 0 ? ` (${formatSize(bytes / seconds)}/s)` : "");

/** Downloads a file the phone saved (a photo, video or recording), shows it in #preview and returns e.g.
 *  "Downloaded 3.2 MB in 40 s (82 KB/s). Phone to server: 3.2 MB in 1.4 s (2.3 MB/s)": first the speed of the browser's download from the server,
 *  then the speed at which the phone sent the file to the server. The server first gets the whole file from the phone (shown from the
 *  server's status), then the browser downloads it from the server (shown from the bytes that arrive). */
async function showDownload(filename, reply = {}) {
    filename = filename || filenameIn(reply);
    if (!filename) throw new Error("The phone did not say which file it saved.");
    // The phone does not announce the size of a file. For the progress bar the size is taken from the phone's reply if that has one,
    // otherwise estimated from the last download on this page (scaled to the recording length).
    const exact = sizeIn(reply), estimate = exact ? 0 : estimateSize();
    live.estimated = !exact && estimate > 0;
    const expected = exact || estimate;
    liveServer();
    let response;
    try { response = await fetch(`/api/${DEVICE}/files/${encodeURIComponent(filename)}?size=${expected}`); } catch { throw new Error(NO_SERVER); }
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).message || "Could not download the file");
    const total = Number(response.headers.get("Content-Length")) || 0;
    liveClient("Downloading to the browser", total);
    const chunks = [];
    let done = 0;
    try {
        const reader = response.body.getReader();
        for (let part = await reader.read(); !part.done; part = await reader.read()) {
            chunks.push(part.value);
            done += part.value.length;
            live.progress.done = done;
        }
    } catch { throw new Error("The download was interrupted. Check your connection."); }
    const blob = new Blob(chunks, { type: response.headers.get("Content-Type") || "" });
    if (blob.size === 0) throw new Error("The file is empty");
    rememberSize(blob.size);
    showBlob($("#preview"), blob);
    $("#placeholder").hidden = true;
    return describeDownloadSpeeds(response, blob.size, reply?.phone_upload);
}

/** The summary of a finished upload to the phone. Over Socket.IO: how fast the file went to the server, then how fast the phone took it.
 *  Over TCP the file goes straight to the phone, so there is only the total. */
function describeUploadSpeeds(reply) {
    const parts = [];
    if (reply.server_upload) parts.push(`Upload to the server: ${describeTransfer(reply.server_upload.bytes, reply.server_upload.seconds)}`);
    if (reply.phone_download) parts.push(`Downloaded by the phone: ${describeTransfer(reply.phone_download.bytes, reply.phone_download.seconds)}`);
    if (!parts.length && reply.upload) parts.push(describeTransfer(reply.upload.bytes, reply.upload.seconds));
    return parts.join(". ");
}

/** The summary of a finished download. The server runs on this computer, so the browser's own download from it says nothing
 *  and is left out; what matters is how fast the phone sent the file to the server, and how fast the server got it from there. */
function describeDownloadSpeeds(response, bytes, phoneUpload) {
    const [upBytes, upSeconds] = (response.headers.get("X-Phone-Upload") || "").split(",").map(Number);
    const upload = phoneUpload || (upSeconds > 0 ? { bytes: upBytes, seconds: upSeconds } : null);
    const seconds = Number(response.headers.get("X-Transfer-Seconds"));
    const parts = [];
    if (upload?.seconds > 0) parts.push(`Phone to server: ${describeTransfer(upload.bytes || bytes, upload.seconds)}`);
    if (seconds > 0) parts.push(response.headers.get("X-Transfer-From") === "phone" ? `Phone to server: ${describeTransfer(bytes, seconds)}` : `Downloaded from the server: ${describeTransfer(bytes, seconds)}`);
    return parts.join(". ") || `Downloaded ${formatSize(bytes)}`;
}

/** The file name in a phone's reply, at the top or inside "message" (as a string or under a common name). */
function filenameIn(reply) {
    for (const source of [reply, reply?.message]) {
        if (typeof source === "string" && source.trim()) return source.trim().split("/").pop();
        for (const key of ["filename", "fileName", "file_name", "file", "name"]) {
            const value = source?.[key];
            if (typeof value === "string" && value.trim()) return value.trim().split("/").pop();
        }
    }
    return "";
}

/** The file size in a phone's reply, if it has one (under a common name, at the top or inside "message"). Otherwise 0. */
function sizeIn(reply) {
    for (const source of [reply, reply?.message]) {
        for (const key of ["filesize", "fileSize", "file_size", "size", "sizeBytes", "bytes", "length"]) {
            const value = Number(source?.[key]);
            if (typeof source === "object" && value > 0) return value;
        }
    }
    return 0;
}

// The last download of each page (size and recording length), to estimate the next one.
const recordingSeconds = () => Number($("#duration")?.value) || 1;
function rememberSize(bytes) {
    try { localStorage.setItem(`lastDownload:${location.pathname}`, JSON.stringify({ bytes, seconds: recordingSeconds() })); } catch { /* storage is optional */ }
}
function estimateSize() {
    try {
        const last = JSON.parse(localStorage.getItem(`lastDownload:${location.pathname}`));
        return last ? Math.round(last.bytes / last.seconds * recordingSeconds()) : 0;
    } catch { return 0; }
}

/** Sends a form (a file) to /api/<device>/<path> and returns the phone's reply. Unlike fetch(), it can tell how much has gone out. */
function uploadForm(path, form) {
    return new Promise((resolve, reject) => {
        const request = new XMLHttpRequest();
        request.open("POST", `/api/${DEVICE}/${path}`);
        request.responseType = "json";
        request.upload.onloadstart = () => liveClient("Uploading to the server", 0);
        request.upload.onprogress = event => { if (event.lengthComputable) live.progress = { done: event.loaded, total: event.total }; };
        request.upload.onload = () => liveServer();  // now the server passes it on to the phone
        request.onerror = () => reject(new Error(NO_SERVER));
        request.onload = () => {
            const data = request.response || { message: `Server error (${request.status})` };
            if (data.success) resolve(data); else reject(new Error(data.message || "The command failed"));
        };
        request.send(form);
    });
}

// ---------- Page helpers ----------

/** Shows a message under the controls. */
function setStatus(message = "", isError = false) {
    const status = $("#status");
    if (!status) return;  // some pages have no status line
    status.textContent = message;
    status.classList.toggle("text-danger", isError);
}

/** Runs `task` with every control of the card disabled. A failure is shown in the status line.
 *  While it runs, the status line tells what is happening and is refreshed every second. */
async function busy(button, task, label = button.innerHTML) {
    const controls = button.closest("fieldset") || button;
    const original = button.innerHTML;
    controls.disabled = true;
    button.innerHTML = label;
    setStatus();
    try { await track(task); } catch (error) { setStatus(error.message, true); } finally { controls.disabled = false; button.innerHTML = original; }
}

/** Points a <audio>, <video> or <img> at a blob (or clears it when blob is null) and frees the previous one. */
function showBlob(media, blob) {
    if (media.src.startsWith("blob:")) URL.revokeObjectURL(media.src);
    if (blob) media.src = URL.createObjectURL(blob); else media.removeAttribute("src");
    media.hidden = !blob;
}

/** Keeps the label next to a slider (<id>Value) in sync with the slider. */
function bindValue(input, format = value => value) {
    const label = $(`#${input.id}Value`);
    const update = () => { label.textContent = format(input.value); paintRange(input); };
    input.addEventListener("input", update);
    update();
}

/** Colors the filled part of a slider's track (CSS reads the --p variable). */
function paintRange(input) {
    const min = Number(input.min || 0), max = Number(input.max || 100);
    input.style.setProperty("--p", `${max > min ? ((Number(input.value) - min) / (max - min)) * 100 : 0}%`);
}
document.addEventListener("input", event => { if (event.target.matches?.(".form-range")) paintRange(event.target); });
document.querySelectorAll(".form-range").forEach(paintRange);

/** How many decimal places `step` needs (0 for "1" or "5", 1 for "0.1", 2 for "0.05", ...). Phones often
 *  report a step like 0.10000000149011612 (a float32 rounded up through float64), which is really just
 *  0.1, so it's rounded to 6 decimals first to drop that noise before counting them (capped at 4: anything
 *  finer isn't meaningful on a slider anyway). */
function decimalsOf(step) {
    const text = String(Math.round(Number(step) * 1e6) / 1e6);
    const dot = text.indexOf(".");
    return Math.min(dot === -1 ? 0 : text.length - dot - 1, 4);
}

/** Replaces a slider's min/max/step with the real range a phone reports (e.g. its exposure limits),
 *  moving the current value inside the new range if it no longer fits, and refreshing its on-screen
 *  value and the two end labels (<id>Min / <id>Max) to match. `unit` is appended to the end labels,
 *  same as the slider() macro. Call bindValue() again first if you also want a custom format(); otherwise
 *  the value label is just shown rounded to the step's own precision. */
function setSliderRange(input, { min, max, step }, unit = "") {
    const decimals = decimalsOf(step);
    // Rewritten through toFixed so a noisy float (0.10000000149011612) becomes the clean "0.1" the
    // slider actually steps by, instead of letting the browser inherit the original's floating-point drift.
    const cleanStep = Number(step).toFixed(decimals);
    input.min = Number(min).toFixed(decimals);
    input.max = Number(max).toFixed(decimals);
    input.step = cleanStep;
    const clamped = Math.min(Math.max(Number(input.value), min), max);
    if (clamped !== Number(input.value)) input.value = clamped;
    $(`#${input.id}Min`).textContent = `${Number(min).toFixed(decimals)}${unit}`;
    $(`#${input.id}Max`).textContent = `${Number(max).toFixed(decimals)}${unit}`;
    input.dispatchEvent(new Event("input"));  // tells bindValue() (and anything else listening) to redraw
}

const selectedFacing = () => $('input[name="facing"]:checked').value;

/** For recordings: counts down while the phone records (the phone only answers once the recording is over). `task` may return the final message. */
async function withProgress(seconds, task) {
    live.recording = { seconds };
    document.body.classList.add("is-recording");  // shows the red REC badge on the preview
    liveRender();
    try {
        const message = await task();
        setStatus(message || "Recording complete");
        return message;
    } finally { document.body.classList.remove("is-recording"); }
}

// ---------- Live status: what is happening, refreshed every second ----------
// A slow network can make any step take a long time: the browser to the server, the server to the phone, or back.
// So while a task runs, a timer rewrites the status line every second with the time passed and the step it is in.
// The server's step comes from /api/<device>/status (asked every second); the browser's own steps (uploading, downloading) are counted here.

const COMMANDS = {
    camera: "Taking the photo", video_record: "Recording the video", audio_record: "Recording the audio", audio_play: "Playing the audio",
    torch: "Switching the torch", volume_get: "Reading the volume", volume_set: "Setting the volume", battery_info: "Reading the battery", request_file: "Sending the file",
    device_info: "Reading the device info", system_info: "Reading the system info", list_files: "Listing the files", upload_file: "Saving the file on the phone", delete_file: "Deleting the file", sensors_read: "Reading the sensors", ip_addresses: "Reading the IP addresses",
    audio_upload: "Saving the audio on the phone", list_audio_files: "Listing the audio files", delete_audio_file: "Deleting the audio file",
    audio_is_playing: "Checking the playback", audio_pause: "Pausing the audio", audio_resume: "Resuming the audio", audio_stop: "Stopping the audio",
    bluetooth_get: "Reading Bluetooth", bluetooth_set: "Switching Bluetooth", bluetooth_scan: "Scanning for Bluetooth devices", wifi_scan: "Scanning for Wi-Fi networks",
};

const live = { tasks: 0, timer: null, began: 0, mode: "server", text: "", progress: null, phaseBegan: 0, server: null, serverAt: 0, polling: false, recording: null, shown: "", estimated: false };

/** Runs `task` with the live status. Several at once share one status line. */
async function track(task) {
    liveStart();
    try { const result = await task(); liveEnd(true); return result; } catch (error) { liveEnd(false); throw error; }
}

function liveStart() {
    if (live.tasks++ > 0) return;
    Object.assign(live, { began: Date.now(), mode: "server", text: "", progress: null, phaseBegan: Date.now(), server: null, serverAt: Date.now(), recording: null, shown: "", estimated: false });
    const line = $("#status");
    if (line) line.textContent = "";  // a message left by the last task would stop the live updates (liveRender leaves a page's own message alone)
    $("#status")?.setAttribute("aria-live", "off");  // one announcement per second would be too much for a screen reader
    if ($("#progress")) $("#progress").hidden = false;
    live.timer = setInterval(() => { pollServer(); liveRender(); }, 1000);
    liveRender();
    pollServer();
}

function liveEnd(ok) {
    if (--live.tasks > 0) return;
    clearInterval(live.timer);
    live.timer = null;
    const status = $("#status");
    if (status) {
        status.setAttribute("aria-live", "polite");
        if (status.textContent === live.shown) setStatus();  // the task shows its own result, otherwise the line is emptied
    }
    renderBar(ok ? 1 : 0);
}

/** The next step is the browser talking to the server (uploading or downloading); `total` is the size if known. */
function liveClient(text, total) {
    Object.assign(live, { mode: "client", text, progress: { done: 0, total }, phaseBegan: Date.now() });
    liveRender();
}

/** The next step is the server working with the phone. */
function liveServer() {
    Object.assign(live, { mode: "server", phaseBegan: Date.now() });
    liveRender();
    pollServer();
}

/** Asks the server what it is doing with the phone. At most one question at a time, and it gives up after 4 s. */
async function pollServer() {
    if (live.polling || live.mode !== "server" || !live.timer) return;
    live.polling = true;
    const controller = new AbortController();
    const giveUp = setTimeout(() => controller.abort(), 4000);
    try {
        const data = await (await fetch(`/api/${DEVICE}/status`, { cache: "no-store", signal: controller.signal })).json();
        if (data.success) { live.server = data; live.serverAt = Date.now(); }
    } catch { /* the status line says that the server does not answer */ } finally {
        clearTimeout(giveUp);
        live.polling = false;
        liveRender();
    }
}

function formatElapsed(ms) {
    const total = Math.floor(ms / 1000);
    return total < 60 ? `${total} s` : `${Math.floor(total / 60)} min ${total % 60} s`;
}

/** "1.2 MB of 3.4 MB (35%, 400 KB/s)", or "1.2 MB (400 KB/s)" when the total is not known */
function describeProgress(done, total, seconds, approximate = false, reportedSpeed = 0) {
    // The phone's own speed is used when it reports one; otherwise it is worked out from the time since the step began
    const speed = reportedSpeed > 0 ? `${formatSize(reportedSpeed)}/s` : seconds >= 1 && done > 0 ? `${formatSize(done / seconds)}/s` : "";
    if (!total) return speed ? `${formatSize(done)} (${speed})` : formatSize(done);
    const mark = approximate ? "~" : "";
    return `${formatSize(done)} of ${mark}${formatSize(total)} (${mark}${Math.floor(Math.min(done / total, 1) * 100)}%${speed ? `, ${speed}` : ""})`;
}

/** What to say now: { text, fraction (0..1, or null when nobody knows how far it is), bare (no elapsed time after the text) } */
function liveView() {
    if (live.mode === "client") {
        const { done, total } = live.progress;
        return { text: `${live.text}: ${describeProgress(done, total, (Date.now() - live.phaseBegan) / 1000)}`, fraction: total ? done / total : null };
    }
    const silence = (Date.now() - live.serverAt) / 1000;
    if (silence >= 3) return { text: `No news from the server for ${Math.floor(silence)} s. The connection may be slow, the command is probably still running`, fraction: null };
    const { server } = live, activity = server?.activity;
    if (!activity) return { text: server ? "Waiting for the server" : "Contacting the server", fraction: null };

    const phoneName = server.name, what = COMMANDS[activity.command] || activity.command;
    const phaseSeconds = activity.phase_seconds + (Date.now() - live.serverAt) / 1000;
    const queue = server.waiting ? `, ${server.waiting} more request${server.waiting > 1 ? "s" : ""} waiting` : "";
    // An estimated size that turns out too small is dropped: from then on only the bytes are shown
    const total = live.estimated && activity.done >= activity.total ? 0 : activity.total;
    const progress = describeProgress(activity.done, total, phaseSeconds, live.estimated, activity.speed);
    const fraction = total ? activity.done / total : null;
    switch (activity.phase) {
        case "connecting": return { text: `Connecting to ${phoneName}${queue}`, fraction: null };
        case "sending": return { text: `Sending the command to ${phoneName}${queue}`, fraction: null };
        case "uploading": return { text: `Uploading to ${phoneName}: ${progress}`, fraction };
        // The phone is fetching the file we sent to the relay: still our upload to the phone
        case "phone_downloading": return { text: `${phoneName} is downloading from the server: ${progress}`, fraction };
        // Socket.IO: our file is going to the server first (the phone fetches it from there afterwards)
        case "server_uploading": return { text: `Uploading to the server: ${progress}`, fraction };
        // The phone is sending its file (a recording, a photo, a file) to the server, which is where it lands first
        case "phone_uploading": return { text: `Uploading to the server: ${progress}`, fraction };
        case "receiving": return { text: `Receiving the file from ${phoneName}: ${progress}`, fraction };
        // Socket.IO: the file is on the relay, and the server is now taking it from there
        case "server_receiving": return { text: `Receiving the file from the server: ${progress}`, fraction };
    }
    // Waiting for the phone's answer. A recording (video_record, audio_record) is counted down from the moment the phone starts it.
    if (live.recording && activity.command.endsWith("_record")) {
        const left = live.recording.seconds - phaseSeconds;
        if (left > 0) return { text: `Recording... ${Math.ceil(left)} s remaining`, fraction: phaseSeconds / live.recording.seconds, bare: true };
        return { text: `Recording finished, waiting for ${phoneName} to save and send it${queue}`, fraction: null };
    }
    return { text: `${what}: waiting for ${phoneName} to answer${queue}`, fraction: null };
}

function liveRender() {
    if (!live.tasks) return;
    const { text, fraction, bare } = liveView();
    renderBar(fraction);
    const status = $("#status");
    if (!status) return;  // the page has no status line
    if (status.textContent && status.textContent !== live.shown) return;  // the page has put its own message there (result or error)
    live.shown = bare ? text : `${text} · ${formatElapsed(Date.now() - live.began)}`;
    setStatus(live.shown);
}

/** Fills the page's progress bar (if it has one). No fraction = moving stripes, because nobody knows how far it is. */
function renderBar(fraction) {
    const bar = $("#progressBar");
    if (!bar) return;
    const unknown = fraction === null;
    const percent = unknown ? 100 : Math.floor(Math.min(fraction, 1) * 100);
    bar.classList.toggle("progress-bar-striped", unknown);
    bar.classList.toggle("progress-bar-animated", unknown);
    bar.style.width = `${percent}%`;
    $("#progressText").textContent = unknown ? "" : `${percent}%`;
}

// ---------- Small builders shared by the info pages ----------

/** A new element with a class and text. */
function make(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

/** The value at `path` ("a.b" reaches inside a) with its unit, or "-" when it is missing. */
function readPath(info, path, unit = "") {
    const value = path.split(".").reduce((object, key) => object?.[key], info);
    return value === null || value === undefined ? "-" : `${value}${unit}`;
}

/** A card with a title and label/value rows ([[label, value], ...]), like the ones on the Battery page. */
function infoPanel(title, rows) {
    const panel = make("div", "card-panel");
    panel.append(make("div", "section-title", title));
    for (const [label, value] of rows) {
        const row = make("div", "info-row");
        row.append(make("span", "info-label", label), make("span", "info-value", value));
        panel.append(row);
    }
    return panel;
}

/** A line of a list: a title with a small line under it on the left, and whatever `side` holds (nodes) on the right. */
function listItem(title, subtitle, ...side) {
    const item = make("div", "list-item"), text = make("div", "list-text");
    text.append(make("div", "list-title", title));
    if (subtitle) text.append(make("div", "list-sub", subtitle));
    const right = make("div", "list-side");
    right.append(...side);
    item.append(text, right);
    return item;
}

/** A small pill. `tone` is "good", "bad" or nothing. */
const badge = (text, tone = "") => make("span", `status-badge${tone ? " " + tone : ""}`, text);

// ---------- Battery level in the navbar ----------

/** Reads the phone's battery, shows the level in the navbar and returns the details.
 *  While the phone has not answered, the navbar counts the seconds ("4s") so a slow phone does not look frozen. */
async function loadBattery() {
    const badge = $("#navBattery"), began = Date.now();
    const count = () => { badge.textContent = `${Math.floor((Date.now() - began) / 1000)}s`; };
    count();
    const timer = setInterval(count, 1000);
    try {
        const { message } = await api("battery");
        badge.textContent = `${Math.round(message.level)}%`;
        return message;
    } catch (error) {
        badge.textContent = "Offline";
        throw error;
    } finally { clearInterval(timer); }
}

// Started on every page. The battery page reuses the answer instead of asking the phone twice.
const batteryRequest = loadBattery();
batteryRequest.catch(() => {});
