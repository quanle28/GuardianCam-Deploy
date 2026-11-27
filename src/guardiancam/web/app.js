const byId = id => document.getElementById(id);
const player = byId("video-player");
const overlay = new VideoOverlay(player, byId("video-overlay"));
const analysisTabs = [...byId("analysis-tabs").querySelectorAll('[role="tab"]')];
const dialog = byId("dialog");
const popups = byId("alert-popups");
const alertSound = new AlertSound(updateSoundButton);
const statusNames = { pending: "Chờ tiếp nhận", acknowledged: "Đang kiểm tra", closed: "Đã xử lý" };
const outcomeNames = { confirmed_fall: "Xác nhận có té ngã", checked: "Đã kiểm tra", false_alarm: "Báo động nhầm" };
const roleNames = { owner: "Chủ hộ", caregiver: "Trần Đức Mạnh" };
const headings = { monitor: "Giám sát camera", history: "Lịch sử cảnh báo", settings: "Cài đặt camera" };
const dateFormat = new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "short" });
const clockFormat = new Intl.DateTimeFormat("vi-VN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
const cameras = {
  fall: { name: "Phòng khách", zone: "Trong nhà", label: "Té ngã", title: "Nghi té ngã", icon: "video", priority: 2, level: "Khẩn cấp", alertIcon: "activity" },
  intrusion: { name: "Cửa trước", zone: "Ngoài nhà", label: "Người lạ", title: "Nghi xâm nhập", icon: "door", priority: 1, level: "Cần kiểm tra", alertIcon: "person" },
};
const state = {
  user: null, view: "monitor", events: [], eventsLoaded: false, loadingEvents: false, reviewing: false,
  loadingFeeds: false, generation: 0, detailId: null, analysis: null,
};
const activeAlerts = new Map();
const alertTimes = new Map();
const feeds = Object.fromEntries(Object.entries(cameras).map(([mode, camera]) => [mode, mountCamera(mode, camera)]));

async function api(url, options) {
  const response = await fetch(url, { cache: "no-store", ...options });
  const payload = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(typeof payload?.detail === "string" ? payload.detail : "Không thể xử lý yêu cầu.");
    error.status = response.status;
    throw error;
  }
  return payload;
}

function json(payload, method = "POST") {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) };
}

function element(tag, text = "", className = "") {
  const item = document.createElement(tag);
  item.textContent = text;
  item.className = className;
  return item;
}

function icon(name) {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  const use = document.createElementNS(namespace, "use");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "/assets/icons.svg#" + name);
  svg.append(use);
  return svg;
}

function actionButton(label, onClick, primary = false) {
  const button = element("button", label, primary ? "primary" : "");
  button.type = "button";
  button.addEventListener("click", onClick);
  return button;
}

function formStatus(target, message = "", error = false) {
  const status = typeof target === "string" ? byId(target) : target;
  status.textContent = message;
  status.classList.toggle("error", error);
}

function notice(message = "") {
  byId("notice").textContent = message;
  byId("notice").hidden = !message;
}

function handleExpiredSession(error) {
  if (error.status !== 401) return false;
  showSignin(error.message);
  return true;
}

function updateSoundButton() {
  const button = byId("sound-toggle");
  const active = alertSound.active;
  button.hidden = !alertSound.AudioContext;
  button.setAttribute("aria-pressed", String(active));
  button.title = active ? "Tắt âm báo" : "Bật âm báo";
  byId("sound-icon").setAttribute("href", active ? "/assets/icons.svg#volume" : "/assets/icons.svg#volume-off");
}

function showSignin(message = "") {
  state.generation += 1;
  state.user = null;
  state.events = [];
  state.eventsLoaded = false;
  state.loadingEvents = false;
  state.reviewing = false;
  state.loadingFeeds = false;
  state.detailId = null;
  alertSound.clear();
  activeAlerts.clear();
  alertTimes.clear();
  popups.replaceChildren();
  resetPlayback();
  state.analysis = null;
  if (dialog.open) dialog.close();
  byId("dialog-content").replaceChildren();
  for (const [mode, feed] of Object.entries(feeds)) {
    clearTimeout(feed.captureTimer);
    feed.config = null;
    feed.form.reset();
    feed.form.querySelector("fieldset").disabled = true;
    formStatus(feed.status);
    delete feed.card.dataset.alert;
    for (const button of feed.card.querySelectorAll("[aria-pressed]")) button.setAttribute("aria-pressed", "false");
    for (const badge of feed.card.querySelector(".camera-feedback").children) badge.hidden = true;
    displayFeed(mode);
  }
  byId("video-form").reset();
  byId("analysis-settings").open = false;
  byId("event-list").replaceChildren();
  byId("dashboard").hidden = true;
  byId("signin").hidden = false;
  byId("login-error").textContent = message;
}

async function showDashboard(user) {
  state.user = user;
  const owner = user.role === "owner";
  state.analysis = owner ? { mode: "fall", job: null, clip: null, uploading: false, polling: false } : null;
  byId("settings-tab").hidden = !owner;
  byId("account-name").textContent = user.name;
  byId("avatar").textContent = owner ? "CH" : "TM";
  byId("logout").setAttribute("aria-label", "Đăng xuất tài khoản " + user.name);
  byId("filter").value = "all";
  byId("empty-list").hidden = false;
  byId("empty-list").textContent = "Đang tải cảnh báo…";
  byId("history-table").hidden = true;
  for (const feed of Object.values(feeds)) feed.card.querySelector('[data-control="settings"]').hidden = !owner;
  if (owner) selectAnalysisTab(analysisTabs[0]);
  byId("signin").hidden = true;
  byId("dashboard").hidden = false;
  notice();
  updateSoundButton();
  navigate("monitor");
  await Promise.all([loadFeeds(), refresh()]);
}

function navigate(view) {
  if (!state.user || (view === "settings" && state.user.role !== "owner")) return;
  state.view = view;
  byId("dashboard-title").textContent = headings[view];
  for (const panel of byId("dashboard").querySelectorAll("[data-view]")) panel.hidden = panel.dataset.view !== view;
  for (const button of byId("navigation").querySelectorAll("[data-page]")) {
    if (button.dataset.page === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const feed of Object.values(feeds)) syncFeedPlayback(feed);
  if (view === "settings") refreshVideoJob();
}

function mountCamera(mode, camera) {
  const card = byId("camera-template").content.firstElementChild.cloneNode(true);
  const panel = byId("config-template").content.firstElementChild.cloneNode(true);
  card.dataset.camera = mode;
  panel.dataset.config = mode;
  card.querySelector(".camera-icon use").setAttribute("href", "/assets/icons.svg#" + camera.icon);
  for (const container of [card, panel]) {
    const pill = container.querySelector("[data-detection]");
    pill.classList.add(mode);
    pill.textContent = "Phát hiện " + camera.label.toLowerCase();
  }
  panel.querySelector("[data-hours]").hidden = mode === "fall";
  byId("camera-grid").append(card);
  byId("config-grid").append(panel);
  const video = card.querySelector("video");
  const form = panel.querySelector("form");
  const feed = {
    card, panel, video, form, status: panel.querySelector(".form-status"),
    source: null, config: null, captureTimer: null,
    monitor: null, overlay: new VideoOverlay(video, card.querySelector(".video-overlay")),
    monitorStatus: card.querySelector("[data-monitor-status]"),
  };
  card.querySelector("[data-camera-name]").textContent = camera.name;
  card.querySelector("[data-camera-zone]").textContent = camera.zone;
  panel.querySelector("[data-camera-name]").textContent = camera.name;
  form.addEventListener("submit", event => {
    event.preventDefault();
    saveFeed(mode);
  });
  form.elements.namedItem("video").addEventListener("change", () => updateFeedFileName(feed));
  video.addEventListener("loadeddata", () => {
    if (feed.source) setFeedStatus(feed, "");
  });
  video.addEventListener("playing", () => {
    if (!feed.source) return;
    setFeedStatus(feed, "");
    video.controls = false;
    card.querySelector(".feed-label").hidden = false;
    card.querySelector(".camera-clock").hidden = false;
    void pollMonitor(feed);
  });
  video.addEventListener("timeupdate", () => trackMonitorPosition(feed));
  video.addEventListener("error", () => {
    if (feed.source) setFeedStatus(feed, "Không phát được video. Hãy dùng MP4 mã hóa H.264.");
  });
  card.querySelector(".camera-tools").addEventListener("click", event => {
    const button = event.target.closest("[data-control]");
    if (button) cameraControl(mode, button);
  });
  return feed;
}

function setFeedStatus(feed, message) {
  const placeholder = feed.card.querySelector(".camera-placeholder");
  placeholder.querySelector("[data-video-status]").textContent = message;
  placeholder.hidden = !message;
  if (message) {
    feed.card.querySelector(".feed-label").hidden = true;
    feed.card.querySelector(".camera-clock").hidden = true;
  }
}

function syncFeedPlayback(feed) {
  if (state.view !== "monitor" || !state.user) {
    feed.video.pause();
    return;
  }
  const source = feed.source;
  if (!source) return;
  feed.video.play().catch(error => {
    if (feed.source === source && state.view === "monitor" && error.name === "NotAllowedError") {
      setFeedStatus(feed, "");
      feed.video.controls = true;
    }
  });
}

function showMonitorStatus(feed, message = "", error = false) {
  const window = feed.monitor?.guardWindow;
  const text = message && window ? message + " · Giờ giám sát " + window : message;
  if (feed.monitorStatus.textContent !== text) formStatus(feed.monitorStatus, text, error);
  feed.monitorStatus.hidden = !message;
}

function trackMonitorPosition(feed) {
  const monitor = feed.monitor;
  if (!monitor || state.view !== "monitor" || feed.video.error) return;
  const { currentTime, duration } = feed.video;
  if (Number.isFinite(duration) && currentTime < monitor.previous && currentTime < 0.45 &&
      monitor.previous >= duration - 0.45) {
    monitor.playedThrough = duration;
  }
  monitor.playedThrough = Math.max(monitor.playedThrough, currentTime);
  monitor.previous = currentTime;
}

async function pollMonitor(feed) {
  const monitor = feed.monitor;
  if (!state.user || !state.eventsLoaded || state.view !== "monitor" || !monitor || monitor.pending ||
      monitor.stopped || feed.video.paused || feed.video.error) return;
  trackMonitorPosition(feed);
  monitor.pending = true;
  try {
    const job = await api(monitor.url, json({
      seconds: feed.video.currentTime, played_through: monitor.playedThrough, retry: monitor.first,
    }));
    if (monitor !== feed.monitor) return;
    feed.overlay.setFrames(job.overlay_frames);
    if (job.guard_window) monitor.guardWindow = job.guard_window;
    if (job.status === "outside_hours") {
      monitor.due.clear();
      showMonitorStatus(feed, "Ngoài giờ giám sát");
      return;
    }
    if (job.status !== "waiting") monitor.first = false;
    if (job.status === "failed") {
      monitor.stopped = true;
      showMonitorStatus(feed, job.error + " Tải lại trang để thử lại.", true);
    } else if (job.status === "completed") {
      showMonitorStatus(feed, "AI đang giám sát");
    } else {
      showMonitorStatus(feed, "AI đang phân tích video…");
    }
    for (const event of job.events) {
      if (event.video_seconds <= monitor.playedThrough) monitor.due.add(event.id);
    }
    if ([...monitor.due].some(id => !alertTimes.has(id))) void refresh();
  } catch (error) {
    if (monitor !== feed.monitor || handleExpiredSession(error)) return;
    monitor.stopped = error.status === 404 || error.status === 409;
    showMonitorStatus(feed, monitor.stopped ? error.message : "AI đang kết nối lại với hub…", true);
  } finally {
    monitor.pending = false;
  }
}

function displayFeed(mode) {
  const feed = feeds[mode];
  const { config, video, card, form } = feed;
  const name = config?.name ?? cameras[mode].name;
  card.querySelector("[data-camera-name]").textContent = name;
  card.querySelector("[data-camera-zone]").textContent = config?.zone_name ?? cameras[mode].zone;
  card.querySelector(".camera-tools").setAttribute("aria-label", "Điều khiển camera " + name);
  video.setAttribute("aria-label", "Video mô phỏng camera " + name);
  feed.panel.querySelector("[data-camera-name]").textContent = name;
  if (config && state.user?.role === "owner") {
    for (const field of ["name", "zone_name", "guard_start", "guard_end"]) {
      form.elements.namedItem(field).value = config[field];
    }
  }
  updateFeedFileName(feed);
  const source = config?.video_url ?? null;
  const url = config?.monitor_url;
  const guardWindow = config?.guard_window ||
    (mode === "intrusion" && config?.guard_start && config.guard_end ? config.guard_start + "–" + config.guard_end : "");
  feed.monitor = url ? { url, guardWindow, previous: 0, playedThrough: 0, due: new Set(), first: true } : null;
  feed.overlay.setFrames([]);
  showMonitorStatus(feed, url ? "AI đang chờ video phát" : "");
  if (source === feed.source && source) return;
  feed.source = source;
  video.controls = false;
  video.hidden = !source;
  setFeedStatus(feed, source ? "Đang tải video…" : config ? "Chưa có video MP4" : "Đang tải camera…");
  if (source) {
    video.src = source;
    syncFeedPlayback(feed);
  } else if (video.hasAttribute("src")) {
    video.pause();
    video.removeAttribute("src");
    video.load();
  }
}

async function loadFeeds() {
  if (!state.user || state.loadingFeeds) return;
  const user = state.user;
  state.loadingFeeds = true;
  try {
    const configs = await api("/api/cameras");
    if (user !== state.user) return;
    for (const config of configs) {
      const feed = feeds[config.mode];
      feed.config = config;
      displayFeed(config.mode);
      feed.form.querySelector("fieldset").disabled = user.role !== "owner";
    }
    formStatus("feeds-status");
    updateAnalysisControls();
  } catch (error) {
    if (user !== state.user || handleExpiredSession(error)) return;
    for (const feed of Object.values(feeds)) setFeedStatus(feed, "Chưa tải được camera.");
    formStatus("feeds-status", "Chưa tải được cấu hình camera. Hãy mở lại mục này để thử lại.", true);
  } finally {
    if (user === state.user) state.loadingFeeds = false;
  }
}

function updateFeedFileName(feed) {
  const file = feed.form.elements.namedItem("video").files[0];
  feed.form.querySelector(".file-name").textContent = file?.name ?? (feed.config?.video_url ? "Đang dùng video đã lưu" : "Chưa chọn tệp");
}

function validateFile(file) {
  if (!file.name.toLowerCase().endsWith(".mp4")) return "Hãy chọn tệp video .mp4.";
  if (!file.size) return "Tệp video trống.";
  return "";
}

async function saveFeed(mode) {
  const user = state.user;
  const feed = feeds[mode];
  const fields = feed.form.querySelector("fieldset");
  if (user?.role !== "owner" || fields.disabled) return;
  const data = Object.fromEntries(new FormData(feed.form));
  const file = feed.form.elements.namedItem("video").files[0];
  delete data.video;
  if (!data.name.trim() || !data.zone_name.trim()) {
    formStatus(feed.status, "Hãy nhập tên camera và khu vực.", true);
    return;
  }
  if (data.guard_start === data.guard_end) {
    formStatus(feed.status, "Giờ bắt đầu và kết thúc giám sát phải khác nhau.", true);
    return;
  }
  const fileError = file && validateFile(file);
  if (fileError) {
    formStatus(feed.status, fileError, true);
    return;
  }
  fields.disabled = true;
  formStatus(feed.status, "Đang lưu camera…");
  let configSaved = false;
  try {
    const path = "/api/cameras/" + mode;
    const config = await api(path, json(data, "PUT"));
    if (user !== state.user) return;
    configSaved = true;
    feed.config = config;
    displayFeed(mode);
    if (file) {
      const updated = await api(path + "/video", {
        method: "PUT", headers: { "Content-Type": "video/mp4" }, body: file,
      });
      if (user !== state.user) return;
      feed.config = updated;
      feed.form.elements.namedItem("video").value = "";
      displayFeed(mode);
    }
    formStatus(feed.status, file ? "Đã lưu camera và video." : "Đã lưu cấu hình camera.");
  } catch (error) {
    if (user !== state.user || handleExpiredSession(error)) return;
    formStatus(feed.status, (configSaved ? "Đã lưu thông tin camera. " : "") + error.message, true);
  } finally {
    if (user === state.user) {
      fields.disabled = false;
      updateAnalysisControls();
    }
  }
}

function cameraControl(mode, button) {
  const feed = feeds[mode];
  const action = button.dataset.control;
  if (action === "replay") {
    openReplay(mode);
  } else if (action === "settings") {
    openSettings(mode);
  } else if (action === "capture") {
    const badge = feed.card.querySelector("[data-capture-status]");
    clearTimeout(feed.captureTimer);
    badge.hidden = false;
    feed.captureTimer = setTimeout(() => { badge.hidden = true; }, 2000);
  } else {
    const active = button.getAttribute("aria-pressed") !== "true";
    button.setAttribute("aria-pressed", String(active));
    feed.card.querySelector("[data-" + action + "-status]").hidden = !active;
  }
}

function openSettings(mode) {
  navigate("settings");
  if (!feeds[mode].config) void loadFeeds();
  const nameField = feeds[mode].form.elements.namedItem("name");
  feeds[mode].panel.scrollIntoView({ block: "nearest" });
  nameField.focus({ preventScroll: true });
}

function openReplay(mode) {
  const feed = feeds[mode];
  const content = document.createDocumentFragment();
  let video;
  if (feed.source) {
    const surface = element("div", "", "video-surface");
    video = document.createElement("video");
    video.src = feed.source;
    video.controls = true;
    video.muted = true;
    video.playsInline = true;
    video.setAttribute("aria-label", "Phát lại camera " + feed.config.name);
    const status = element("p", "", "form-status error");
    status.setAttribute("role", "status");
    video.addEventListener("error", () => { status.textContent = "Không phát được video MP4 này."; });
    surface.append(video);
    content.append(surface, status);
  } else {
    content.append(element("p", "Camera này chưa có video MP4.", "muted"));
  }
  const actions = element("div", "", "actions");
  actions.append(actionButton("Thử cảnh báo " + cameras[mode].label.toLowerCase(), () => {
    dialog.close();
    simulateAlert(mode);
  }, true));
  if (state.user.role === "owner") {
    actions.append(actionButton("Phân tích video", () => {
      dialog.close();
      navigate("settings");
      if (!feed.config) void loadFeeds();
      byId("analysis-settings").open = true;
      byId("video-form").reset();
      selectAnalysisTab(analysisTabs.find(tab => tab.dataset.mode === mode));
      byId("analysis-settings").scrollIntoView({ block: "nearest" });
      byId("video-file").focus({ preventScroll: true });
    }));
  }
  content.append(actions);
  openDialog("Phát lại · " + (feed.config?.name ?? cameras[mode].name), content);
  video?.play().catch(() => {});
}

function openDialog(title, content) {
  state.detailId = null;
  byId("dialog-title").textContent = title;
  byId("dialog-content").replaceChildren(content);
  if (!dialog.open) dialog.showModal();
}

function showEvent(event) {
  openDialog(cameras[event.type].title, eventDetail(event));
  if (!event.demo) state.detailId = event.id;
}

function showPopup(event) {
  if (activeAlerts.has(event.id)) return false;
  const shownAt = new Date();
  const camera = cameras[event.type];
  const node = byId("popup-template").content.firstElementChild.cloneNode(true);
  node.dataset.kind = event.type;
  node.dataset.priority = camera.priority;
  node.querySelector(".popup-icon use").setAttribute("href", "/assets/icons.svg#" + camera.alertIcon);
  node.querySelector("[data-title]").textContent = camera.title;
  node.querySelector(".popup-priority").textContent = camera.level;
  const place = event.camera_name || event.zone_name;
  const context = [place, clockFormat.format(shownAt)];
  if (event.demo) context.push("Cảnh báo thử");
  node.querySelector("[data-context]").textContent = context.join(" · ");
  node.querySelector(".popup-details").addEventListener("click", () => {
    showEvent(state.events.find(item => item.id === event.id) ?? event);
  });
  const dismiss = node.querySelector(".popup-dismiss");
  dismiss.setAttribute("aria-label", "Đóng cảnh báo " + camera.title.toLowerCase());
  dismiss.addEventListener("click", () => {
    removePopup(event.id);
    (popups.querySelector(".popup-details") || byId("navigation").querySelector('[aria-current="page"]')).focus();
  });
  const next = [...popups.children].find(item => Number(item.dataset.priority) <= camera.priority);
  popups.insertBefore(node, next ?? null);
  popups.scrollTop = 0;
  node.querySelector('[role="alert"]').textContent = [camera.level, camera.title, ...context].join(". ");
  activeAlerts.set(event.id, node);
  alertTimes.set(event.id, shownAt);
  feeds[event.type].card.dataset.alert = event.type;
  return true;
}

function removePopup(id) {
  const popup = activeAlerts.get(id);
  if (!popup) return;
  const mode = popup.dataset.kind;
  popup.remove();
  activeAlerts.delete(id);
  if (!popups.querySelector('[data-kind="' + mode + '"]')) delete feeds[mode].card.dataset.alert;
}

function simulateAlert(mode) {
  const feed = feeds[mode];
  const event = {
    id: "demo-" + mode,
    type: mode,
    detected_at: new Date().toISOString(),
    camera_name: feed.config?.name ?? cameras[mode].name,
    zone_name: feed.config?.zone_name ?? cameras[mode].zone,
    video_seconds: feed.video.currentTime || null,
    reason: "Cảnh báo thử để kiểm tra popup và âm báo.",
    demo: true,
  };
  if (showPopup(event)) {
    alertSound.unlock().then(() => {
      if (activeAlerts.has(event.id)) alertSound.enqueue([mode]);
    });
  }
}

function formatVideoTime(seconds) {
  const centiseconds = Math.round(seconds * 100);
  const wholeSeconds = Math.floor(centiseconds / 100);
  const hours = Math.floor(wholeSeconds / 3600);
  const parts = [Math.floor(wholeSeconds / 60) % 60, wholeSeconds % 60];
  if (hours) parts.unshift(hours);
  const clock = parts.map(part => String(part).padStart(2, "0")).join(":");
  return clock + "." + String(centiseconds % 100).padStart(2, "0");
}

function renderHistory() {
  const filter = byId("filter").value;
  const events = state.events.filter(event => filter === "all" || filter === event.review_status);
  const focusedId = document.activeElement?.dataset.eventId;
  const rows = events.map(event => {
    const row = element("tr");
    const button = actionButton(cameras[event.type].title, () => showEvent(event));
    button.className = "event-button";
    button.append(icon("chevron"));
    button.dataset.eventId = event.id;
    row.insertCell().append(button);
    row.insertCell().textContent = event.camera_name || event.zone_name;
    const time = row.insertCell();
    time.textContent = dateFormat.format(new Date(event.detected_at));
    if (event.video_seconds != null) time.append(element("span", "Video " + formatVideoTime(event.video_seconds), "history-marker"));
    row.insertCell().append(element("span", statusNames[event.review_status], "pill " + event.review_status));
    return row;
  });
  byId("event-list").replaceChildren(...rows);
  byId("history-table").hidden = events.length === 0;
  byId("empty-list").hidden = events.length > 0;
  byId("empty-list").textContent = state.events.length ? "Chưa có cảnh báo ở trạng thái này." : "Chưa có cảnh báo.";
  rows.find(row => row.cells[0].firstChild.dataset.eventId === focusedId)?.cells[0].firstChild.focus({ preventScroll: true });
}

function eventDetail(event) {
  const detail = element("div", "", "event-detail");
  const camera = cameras[event.type];
  detail.append(element("span", camera.level, "pill " + (event.type === "fall" ? "pending" : "intrusion")));
  const list = element("dl");
  const fields = [
    ["Camera", event.camera_name],
    ["Khu vực", event.zone_name],
    ["Thời điểm", dateFormat.format(alertTimes.get(event.id) ?? new Date(event.detected_at))],
  ];
  if (!event.demo) {
    fields.push(["Trạng thái", statusNames[event.review_status]]);
  }
  if (event.acknowledged_by) fields.push(["Đã tiếp nhận bởi", roleNames[event.acknowledged_by]]);
  if (event.outcome) fields.push(["Kết quả", outcomeNames[event.outcome] + " · " + roleNames[event.resolved_by]]);
  for (const [label, value] of fields) {
    if (!value) continue;
    const field = element("div");
    field.append(element("dt", label), element("dd", value));
    list.append(field);
  }
  const reason = event.reason.replace("Cần người chăm sóc kiểm tra.", "Cần thành viên kiểm tra.");
  detail.append(list, element("p", reason));
  const actions = element("div", "", "actions");
  if (event.review_status === "pending") {
    actions.append(actionButton("Tiếp nhận", () => updateEvent(event.id, "acknowledge"), true));
  }
  if (event.review_status === "acknowledged") {
    const outcome = event.type === "fall" ? "confirmed_fall" : "checked";
    actions.append(
      actionButton(outcomeNames[outcome], () => updateEvent(event.id, "resolve", outcome), true),
      actionButton(outcomeNames.false_alarm, () => updateEvent(event.id, "resolve", "false_alarm")),
    );
  }
  if (actions.childElementCount) detail.append(actions, element("p", "", "form-status"));
  return detail;
}

async function refresh() {
  if (!state.user || state.reviewing || state.loadingEvents) return;
  const generation = state.generation;
  state.loadingEvents = true;
  try {
    const events = await api("/api/events");
    if (generation !== state.generation) return;
    const original = new Map(state.events.map(event => [event.id, event]));
    const newAlerts = [];
    for (const event of events) {
      const previous = original.get(event.id);
      if (event.review_status !== "pending" && previous?.review_status !== event.review_status) removePopup(event.id);
      const monitor = event.id.startsWith("monitor-") ? feeds[event.type]?.monitor : null;
      const reachedInVideo = monitor?.due.has(event.id);
      const newPending = state.eventsLoaded && !previous && event.review_status === "pending";
      if (alertTimes.has(event.id) || (!reachedInVideo && (!newPending || (monitor && state.view === "monitor")))) continue;
      if (showPopup(event)) {
        newAlerts.push(event.type);
      }
    }
    alertSound.enqueue(newAlerts);
    const changed = !state.eventsLoaded || JSON.stringify(events) !== JSON.stringify(state.events);
    state.events = events;
    state.eventsLoaded = true;
    if (changed) {
      renderHistory();
      const current = events.find(event => event.id === state.detailId);
      if (current && current.version !== original.get(current.id)?.version) {
        byId("dialog-content").replaceChildren(eventDetail(current));
      }
    }
    if (byId("notice").textContent === "Mất kết nối với hub. Đang thử lại…") notice();
  } catch (error) {
    if (generation === state.generation && !handleExpiredSession(error)) notice("Mất kết nối với hub. Đang thử lại…");
  } finally {
    if (generation === state.generation) state.loadingEvents = false;
  }
}

async function updateEvent(id, action, outcome) {
  if (state.reviewing) return;
  const generation = ++state.generation;
  state.loadingEvents = false;
  state.reviewing = true;
  const content = byId("dialog-content");
  for (const button of content.querySelectorAll("button")) button.disabled = true;
  try {
    const event = await api("/api/events/" + encodeURIComponent(id) + "/" + action, json(outcome ? { outcome } : {}));
    if (generation !== state.generation) return;
    state.events = state.events.map(item => item.id === id ? event : item);
    removePopup(id);
    renderHistory();
    if (state.detailId === id) {
      content.replaceChildren(eventDetail(event));
      (content.querySelector("button") || byId("close-dialog")).focus();
    }
  } catch (error) {
    if (generation !== state.generation || handleExpiredSession(error)) return;
    if (state.detailId === id) formStatus(content.querySelector(".form-status"), error.message, true);
  } finally {
    if (generation === state.generation) {
      state.reviewing = false;
      for (const button of content.querySelectorAll("button")) button.disabled = false;
      void refresh();
    }
  }
}

function resetPlayback() {
  const clip = state.analysis?.clip;
  if (clip) {
    state.analysis.clip = null;
    player.pause();
    player.removeAttribute("src");
    player.load();
    if (clip.local) URL.revokeObjectURL(clip.url);
  }
  overlay.setFrames([]);
  byId("playback-panel").hidden = true;
  byId("video-alert-list").replaceChildren();
  formStatus("player-message");
}

function preparePlayback(file, mode) {
  resetPlayback();
  const url = file ? URL.createObjectURL(file) : feeds[mode].source;
  const clip = { url, local: Boolean(file), mode, jobId: null, alertCount: 0, lastPosition: -1, startError: null };
  state.analysis.clip = clip;
  player.controls = false;
  player.src = url;
  byId("playback-heading").textContent = "Video · " + cameras[mode].label;
  byId("playing-file").textContent = file?.name ?? feeds[mode].config.name;
  byId("player-state").textContent = "Đang chuẩn bị";
  formStatus("video-alert-status", "Đang chuẩn bị phân tích…");
  byId("open-video-event").hidden = true;
  byId("playback-panel").hidden = false;
  byId("playback-panel").scrollIntoView({ block: "nearest" });
  return clip;
}

function displayPlaybackAlerts(job) {
  const clip = state.analysis?.clip;
  if (!clip?.jobId || job?.id !== clip.jobId) return;
  const newEvents = job.events.slice(clip.alertCount);
  for (const event of newEvents) {
    const row = element("li", "", "video-alert");
    const time = formatVideoTime(event.video_seconds);
    const marker = actionButton(time, () => { player.currentTime = event.video_seconds; });
    marker.setAttribute("aria-label", "Đến mốc " + time);
    row.append(element("strong", cameras[event.type].title), marker);
    byId("video-alert-list").append(row);
  }
  clip.alertCount = job.events.length;
  byId("open-video-event").hidden = job.events.length === 0;
  if (newEvents.length) void refresh();

  let message = "Cảnh báo sẽ hiện khi video đến mốc phát hiện.";
  if (job.status === "failed") message = job.error;
  else if (job.status === "completed" && job.pending_count === 0) {
    message = job.events.length ? job.events.length + " cảnh báo đã ghi nhận." : "Chưa phát hiện tình huống cần cảnh báo.";
  } else if (player.ended) {
    message = "Video đã phát hết. Hub đang xử lý các khung hình còn lại…";
  }
  formStatus("video-alert-status", message, job.status === "failed");
}

function videoJobBusy(job) {
  return job?.status === "uploading" || job?.status === "processing";
}

function updateAnalysisControls() {
  const analysis = state.analysis;
  const feed = feeds[analysis?.mode];
  byId("video-fields").disabled = !feed?.config || analysis.uploading || videoJobBusy(analysis.job);
  byId("video-file").required = !feed?.source;
  byId("video-file-help").textContent = feed?.source
    ? "Để trống để phân tích video đã lưu của camera, hoặc chọn tệp khác."
    : "Video được phân tích trên thiết bị tại nhà.";
  byId("camera-context").textContent = feed?.config ? feed.config.name + " · " + feed.config.zone_name : "";
  byId("video-file-name").textContent = byId("video-file").files[0]?.name || (feed?.source ? "Dùng video đã lưu" : "Chưa chọn tệp");
}

function updateVideoFormStatus() {
  const { clip, mode, job, uploading } = state.analysis;
  if (clip?.mode !== mode) {
    formStatus("video-status", uploading || videoJobBusy(job) ? "Hub đang xử lý một video…" : "");
    return;
  }
  if (clip.startError) formStatus("video-status", clip.startError, true);
  else if (uploading && !clip.jobId) formStatus("video-status", "Đang gửi và chuẩn bị video trên hub…");
  else if (!job || job.id !== clip.jobId) formStatus("video-status");
  else if (videoJobBusy(job)) formStatus("video-status", "Hub đang phân tích video…");
  else if (job.status === "failed") formStatus("video-status", job.error, true);
  else if (job.pending_count) formStatus("video-status", "Đã phân tích. Cảnh báo sẽ hiện theo mốc phát.");
  else if (job.events.length) formStatus("video-status", "Phân tích xong. Đã tạo " + job.events.length + " cảnh báo.");
  else formStatus("video-status", "Phân tích xong. Chưa có tình huống đạt điều kiện cảnh báo.");
}

function displayVideoJob(job) {
  state.analysis.job = job;
  updateVideoFormStatus();
  displayPlaybackAlerts(job);
  updateAnalysisControls();
}

async function refreshVideoJob() {
  const analysis = state.analysis;
  if (!analysis || analysis.uploading || analysis.polling) return;
  const clip = analysis.clip;
  const hasPlayback = Boolean(clip?.jobId);
  if (!hasPlayback && state.view !== "settings") return;
  const position = player.currentTime;
  if (hasPlayback && !videoJobBusy(analysis.job) && position === clip.lastPosition) return;
  analysis.polling = true;
  try {
    const job = hasPlayback
      ? await api("/api/camera/analysis/" + encodeURIComponent(clip.jobId) + "/playback", json({ seconds: position }))
      : await api("/api/camera/analysis");
    if (analysis !== state.analysis || clip !== analysis.clip || analysis.uploading) return;
    if (hasPlayback) {
      clip.lastPosition = position;
      overlay.setFrames(job.overlay_frames ?? []);
    }
    if (analysis.job?.id !== job?.id || analysis.job?.status !== job?.status ||
        analysis.job?.events.length !== job?.events.length || analysis.job?.pending_count !== job?.pending_count) {
      displayVideoJob(job);
    }
  } catch (error) {
    if (analysis !== state.analysis || clip !== analysis.clip || analysis.uploading || handleExpiredSession(error)) return;
    if (hasPlayback && error.status === 404) {
      clip.jobId = null;
      overlay.setFrames([]);
      formStatus("video-alert-status", error.message, true);
    }
  } finally {
    analysis.polling = false;
  }
}

function selectAnalysisTab(tab) {
  const analysis = state.analysis;
  const mode = tab.dataset.mode;
  const form = byId("video-form");
  if (mode !== analysis.mode) form.reset();
  analysis.mode = mode;
  for (const item of analysisTabs) {
    const selected = item === tab;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    byId(item.getAttribute("aria-controls")).hidden = !selected;
  }
  const panel = byId(tab.getAttribute("aria-controls"));
  if (form.parentElement !== panel) panel.append(form);
  byId("playback-panel").hidden = analysis.clip?.mode !== analysis.mode;
  const intrusion = analysis.mode === "intrusion";
  byId("recorded-at").required = intrusion;
  byId("recorded-at-help").textContent = intrusion
    ? "Nhập giờ quay để đối chiếu lịch giám sát của camera cửa."
    : "Có thể để trống để dùng thời điểm bắt đầu phân tích.";
  updateAnalysisControls();
  updateVideoFormStatus();
}

function recordingTimestamp(value) {
  const offset = -new Date(value).getTimezoneOffset();
  const hours = String(Math.floor(Math.abs(offset) / 60)).padStart(2, "0");
  const minutes = String(Math.abs(offset) % 60).padStart(2, "0");
  return value + (offset < 0 ? "-" : "+") + hours + ":" + minutes;
}

async function submitAnalysis(event) {
  event.preventDefault();
  const analysis = state.analysis;
  if (!analysis || analysis.uploading || videoJobBusy(analysis.job)) return;
  const { mode } = analysis;
  const feed = feeds[mode];
  if (!feed.config) return;

  const file = byId("video-file").files[0];
  const error = file ? validateFile(file) : feed.source ? "" : "Hãy chọn tệp video .mp4.";
  if (error) {
    formStatus("video-status", error, true);
    return;
  }
  const query = new URLSearchParams();
  const recorded = byId("recorded-at").value;
  if (recorded) query.set("recorded_at", recordingTimestamp(recorded));
  if (!file) query.set("saved_video", "true");
  analysis.uploading = true;
  void alertSound.unlock();
  updateAnalysisControls();
  const clip = preparePlayback(file, mode);
  updateVideoFormStatus();
  try {
    const options = file ? { headers: { "Content-Type": "video/mp4" }, body: file } : {};
    const job = await api("/api/cameras/" + mode + "/analysis?" + query, { method: "POST", ...options });
    if (analysis !== state.analysis) return;
    clip.jobId = job.id;
    displayVideoJob(job);
    player.controls = true;
    if (!player.error) {
      player.play().catch(() => {
        if (analysis !== state.analysis || clip !== analysis.clip || player.error) return;
        byId("player-state").textContent = "Sẵn sàng phát";
        formStatus("player-message", "Bấm Phát trên video để bắt đầu.");
      });
    }
  } catch (error) {
    if (analysis !== state.analysis || handleExpiredSession(error)) return;
    clip.startError = error.message;
    byId("player-state").textContent = "Chưa nhận video";
    formStatus("video-alert-status", error.message, true);
  } finally {
    analysis.uploading = false;
    if (analysis === state.analysis) {
      updateVideoFormStatus();
      updateAnalysisControls();
      if (clip.jobId) void refreshVideoJob();
    }
  }
}

byId("navigation").addEventListener("click", event => {
  const button = event.target.closest("[data-page]");
  if (!button) return;
  navigate(button.dataset.page);
  if (Object.values(feeds).some(feed => !feed.config)) void loadFeeds();
});
byId("close-dialog").addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => {
  if (dialog.open) return;
  state.detailId = null;
  byId("dialog-content").replaceChildren();
});
byId("filter").addEventListener("change", renderHistory);
byId("sound-toggle").addEventListener("click", () => alertSound.toggle());
byId("dashboard").addEventListener("click", event => {
  if (event.isTrusted && !event.target.closest("#sound-toggle")) void alertSound.unlock();
}, { capture: true });

for (const tab of analysisTabs) tab.addEventListener("click", () => selectAnalysisTab(tab));
byId("analysis-tabs").addEventListener("keydown", event => {
  const index = analysisTabs.indexOf(event.target);
  if (index < 0 || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  const nextIndex = event.key === "Home" ? 0 : event.key === "End" ? analysisTabs.length - 1 : 1 - index;
  event.preventDefault();
  selectAnalysisTab(analysisTabs[nextIndex]);
  analysisTabs[nextIndex].focus();
});
byId("video-file").addEventListener("change", updateAnalysisControls);
byId("video-form").addEventListener("submit", submitAnalysis);
player.addEventListener("timeupdate", refreshVideoJob);
player.addEventListener("playing", () => { byId("player-state").textContent = "Đang phát"; });
player.addEventListener("pause", () => {
  if (state.analysis?.clip?.jobId && !player.ended) byId("player-state").textContent = "Tạm dừng";
});
player.addEventListener("seeked", refreshVideoJob);
player.addEventListener("ended", () => {
  byId("player-state").textContent = "Đã phát hết";
  displayPlaybackAlerts(state.analysis?.job);
  void refreshVideoJob();
});
player.addEventListener("error", () => {
  if (!state.analysis?.clip) return;
  byId("player-state").textContent = "Lỗi phát video";
  formStatus("player-message", "Trình duyệt không phát được tệp này. Hãy thử MP4 mã hóa H.264.", true);
});

byId("open-video-event").addEventListener("click", async () => {
  const analysis = state.analysis;
  const id = analysis?.job?.events.at(-1)?.id;
  if (!id) return;
  try {
    const event = await api("/api/events/" + encodeURIComponent(id));
    if (analysis === state.analysis) showEvent(event);
  } catch (error) {
    if (analysis === state.analysis && !handleExpiredSession(error)) formStatus("video-status", error.message, true);
  }
});

byId("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  byId("login-error").textContent = "";
  void alertSound.unlock();
  try {
    const user = await api("/api/session", json({ username: byId("username").value, password: byId("password").value }));
    byId("password").value = "";
    await showDashboard(user);
  } catch (error) {
    byId("login-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

byId("logout").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api("/api/session", { method: "DELETE" });
    showSignin();
    byId("username").focus();
  } catch {
    notice("Chưa thể đăng xuất vì mất kết nối với hub.");
  } finally {
    button.disabled = false;
  }
});

api("/api/session").then(showDashboard).catch(() => showSignin());
setInterval(() => {
  void refresh();
  if (!state.analysis?.clip?.jobId) void refreshVideoJob();
}, 2500);
setInterval(() => {
  if (state.analysis?.clip?.jobId) void refreshVideoJob();
}, 200);
setInterval(() => {
  for (const feed of Object.values(feeds)) void pollMonitor(feed);
}, 300);
setInterval(() => {
  if (!state.user || state.view !== "monitor") return;
  const time = clockFormat.format(Date.now());
  for (const feed of Object.values(feeds)) feed.card.querySelector(".camera-clock").textContent = time;
}, 1000);
