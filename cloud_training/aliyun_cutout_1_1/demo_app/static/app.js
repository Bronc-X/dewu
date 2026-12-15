const state = {
  samples: null,
  featured: null,
  training: null,
  health: null,
  mode: "live",
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const TRAINING_UI_STORAGE_KEY = "cutout.trainingUiUrl";

function setView(view) {
  $$(".nav-item").forEach((button) => {
    button.classList.toggle("is-active", button.dataset.view === view);
  });
  $$(".view").forEach((section) => {
    section.classList.toggle("is-visible", section.id === `view-${view}`);
  });
}

function formatNumber(value, digits = 2) {
  return Number(value).toLocaleString("zh-CN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function normalizedHttpUrl(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  const candidate = /^https?:\/\//i.test(raw) ? raw : `http://${raw}`;
  const parsed = new URL(candidate);
  if (!["http:", "https:"].includes(parsed.protocol)) {
    throw new Error("只支持 http 或 https 地址。");
  }
  return parsed.href;
}

function savedTrainingUiUrl() {
  try {
    return localStorage.getItem(TRAINING_UI_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function setTrainingUiState(message, status = "idle") {
  const label = $("#training-ui-state");
  label.textContent = message;
  label.dataset.status = status;
}

function configureTrainingUi(health) {
  const config = health.training_ui || health.runtime?.training_ui || {};
  $("#training-ui-name").textContent = config.name || "Lobe Web UI";
  const input = $("#training-ui-url");
  const stored = savedTrainingUiUrl();
  input.value = stored || config.url || "";
  if (input.value) {
    setTrainingUiState(
      stored ? "已读取当前浏览器保存的地址。" : "已读取服务器预设地址。",
      "ready"
    );
  } else {
    setTrainingUiState("填入本地服务器上的 Lobe 地址后即可打开。");
  }
}

function saveTrainingUiUrl() {
  try {
    const url = normalizedHttpUrl($("#training-ui-url").value);
    if (!url) throw new Error("请先填写 Lobe 服务器地址。");
    $("#training-ui-url").value = url;
    localStorage.setItem(TRAINING_UI_STORAGE_KEY, url);
    setTrainingUiState("地址已保存到当前浏览器。", "ready");
  } catch (error) {
    setTrainingUiState(error.message, "error");
  }
}

function openTrainingUi() {
  try {
    const url = normalizedHttpUrl($("#training-ui-url").value);
    if (!url) throw new Error("请先填写 Lobe 服务器地址。");
    $("#training-ui-url").value = url;
    const opened = window.open(url, "_blank");
    if (!opened) throw new Error("浏览器阻止了新窗口，请允许弹窗后重试。");
    opened.opener = null;
    setTrainingUiState("训练页面已在新标签页打开。", "ready");
  } catch (error) {
    setTrainingUiState(error.message, "error");
  }
}

function renderFeatured(featured, stripItems) {
  state.featured = featured;
  $("#featured-title").textContent = featured.id.replaceAll("_", " ");
  $("#featured-note").textContent = "Cutout 1.1 主体像素保留，背景板经过光学匹配与接触阴影处理。";
  $("#featured-final").src = featured.final;
  $("#featured-input").src = featured.input || featured.final;
  $("#featured-cutout").src = featured.cutout || featured.final;
  $("#featured-background").src = featured.background || featured.final;
  $("#featured-stage-final").src = featured.final;
  const strip = $("#featured-strip");
  strip.innerHTML = "";
  stripItems.forEach((item) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = item.id === featured.id ? "is-active" : "";
    button.title = item.id;
    button.innerHTML = `<img src="${item.final}" alt="${item.id}">`;
    button.addEventListener("click", () => renderFeatured(item, stripItems));
    strip.appendChild(button);
  });
}

function renderCutouts(review) {
  $("#cutout-count").textContent = review.count;
  if (review.overview) $("#cutout-overview").src = review.overview;
  const grid = $("#cutout-grid");
  grid.innerHTML = "";
  review.items.forEach((item, index) => {
    const card = document.createElement("article");
    card.className = "gallery-card";
    card.innerHTML = `
      <button type="button" class="asset-button" title="查看 ${item.id}">
        <img loading="lazy" src="${item.checker || item.cutout}" alt="${item.id} 抠图检查">
      </button>
      <div class="gallery-card-copy">
        <strong>${String(index + 1).padStart(3, "0")} / ${item.id}</strong>
        <span>PASS</span>
      </div>`;
    card.querySelector(".asset-button").addEventListener("click", () => openLightbox(
      item.checker || item.cutout,
      item.id,
      "Cutout 1.1 检查图；透明边缘可在棋盘格背景上直接检查。"
    ));
    grid.appendChild(card);
  });
}

function renderBackgrounds(backgrounds) {
  $("#background-count").textContent = backgrounds.count;
  if (backgrounds.preview) $("#background-overview").src = backgrounds.preview;
  const grid = $("#background-grid");
  grid.innerHTML = "";
  backgrounds.items.forEach((item, index) => {
    const card = document.createElement("article");
    card.className = "gallery-card";
    card.innerHTML = `
      <button type="button" class="asset-button" title="查看 ${item.id}">
        <img loading="lazy" src="${item.final}" alt="${item.id} 最终成片">
      </button>
      <div class="gallery-card-copy">
        <strong>${String(index + 1).padStart(2, "0")} / ${item.id.replaceAll("_", " ")}</strong>
        <span>QA PASS</span>
      </div>`;
    card.querySelector(".asset-button").addEventListener("click", () => openLightbox(
      item.final,
      item.id,
      "空场景背景与透明主体独立生成和合成，主体不交给背景模型重绘。"
    ));
    grid.appendChild(card);
  });
}

function renderTimeline(training) {
  const timeline = (training.timeline || []).map((item) => ({ ...item }));
  const cloudTraining = timeline.find((item) => item.id === "cloud-training");
  const status = training.cloud?.training || {};
  if (cloudTraining && status.status !== "verification_pending") {
    cloudTraining.status = status.status === "complete" ? "complete" : "partial";
    cloudTraining.at = status.run_summary?.finished_at || "DSW 文件已发现";
    cloudTraining.detail = status.truth || cloudTraining.detail;
  }
  const root = $("#training-timeline");
  root.innerHTML = "";
  timeline.forEach((item) => {
    const row = document.createElement("article");
    row.className = "timeline-item";
    row.dataset.status = item.status;
    row.innerHTML = `
      <time class="timeline-time">${item.at}</time>
      <span class="timeline-marker" aria-hidden="true"></span>
      <div class="timeline-copy">
        <strong>${item.title}</strong>
        <p>${item.detail}</p>
        <span class="timeline-type">${item.type}</span>
      </div>`;
    root.appendChild(row);
  });
}

function renderPackages(training) {
  const packageList = $("#package-list");
  packageList.innerHTML = "";
  (training.cloud?.packages || []).forEach((item) => {
    const row = document.createElement("article");
    row.className = "package-row";
    row.innerHTML = `
      <div class="package-row-head">
        <strong>${item.name}</strong>
        <span>${formatNumber(item.size_mib, 2)} MiB</span>
      </div>
      <p>${item.contents}</p>
      <span class="package-status">${item.status}</span>`;
    packageList.appendChild(row);
  });

  const trainingStatus = training.cloud?.training || {};
  const expected = trainingStatus.expected_artifacts || [];
  const artifacts = trainingStatus.artifacts || expected.map((name) => ({
    name: name.replace("/", ""),
    exists: false,
  }));
  $("#run-root-state").textContent = trainingStatus.run_root_detected
    ? "已连接 DSW 运行目录"
    : "静态快照 / 待读取";
  const artifactList = $("#run-artifact-list");
  artifactList.innerHTML = "";
  artifacts.forEach((item) => {
    const row = document.createElement("div");
    row.className = "artifact-row";
    row.dataset.exists = String(Boolean(item.exists));
    const detail = item.exists
      ? item.kind === "directory"
        ? `${item.item_count || 0} files`
        : `${formatNumber(item.size_mib || 0, 3)} MiB`
      : "未核验";
    row.innerHTML = `
      <i class="artifact-led" aria-hidden="true"></i>
      <span>${item.name}</span>
      <span>${detail}</span>`;
    artifactList.appendChild(row);
  });
}

function renderMetrics(training) {
  const review = training.review || {};
  const metrics = review.metrics || {};
  const baseMae = Number(metrics.base_mae || 0);
  const refinedMae = Number(metrics.refined_mae || 0);
  const baseDice = Number(metrics.base_dice || 0);
  const refinedDice = Number(metrics.refined_dice || 0);
  $("#mae-improvement").textContent = `-${formatNumber(metrics.mae_reduction_percent || 0, 2)}%`;
  $("#improved-count").textContent = `${metrics.improved_count || 0} / ${review.count || 0} 改善`;
  $("#base-mae").textContent = formatNumber(baseMae, 5);
  $("#refined-mae").textContent = formatNumber(refinedMae, 5);
  $("#base-dice").textContent = `${formatNumber(baseDice * 100, 2)}%`;
  $("#refined-dice").textContent = `${formatNumber(refinedDice * 100, 2)}%`;
  $("#base-mae-bar").style.width = "100%";
  $("#refined-mae-bar").style.width = `${Math.min(100, (refinedMae / Math.max(baseMae, 0.000001)) * 100)}%`;
  $("#base-dice-bar").style.width = `${Math.min(100, baseDice * 100)}%`;
  $("#refined-dice-bar").style.width = `${Math.min(100, refinedDice * 100)}%`;
  $("#review-boundary").textContent = review.boundary || "";
}

function renderTraining(training) {
  state.training = training;
  const cloud = training.cloud || {};
  const instance = cloud.instance || {};
  const trainingStatus = cloud.training || {};
  const dataset = training.dataset || {};
  const review = training.review || {};
  const groups = dataset.groups || {};
  const statusBox = $("#training-status");
  statusBox.dataset.status = trainingStatus.status === "verification_pending"
    ? "pending"
    : trainingStatus.status;
  $("#training-status-label").textContent = trainingStatus.label || "状态未知";
  $("#fact-gpu").textContent = state.health?.gpu || instance.gpu || "GPU 快照";
  $("#fact-rows").textContent = Number(dataset.usable_rows || 0).toLocaleString("zh-CN");
  $("#fact-review").textContent = review.count || 0;
  $("#fact-green").textContent = groups.green_real || 0;
  $("#dataset-source-count").textContent = Number(dataset.source_masks || 0).toLocaleString("zh-CN");
  $("#dataset-row-count").textContent = Number(dataset.usable_rows || 0).toLocaleString("zh-CN");
  $("#white-real-count").textContent = Number(groups.white_real || 0).toLocaleString("zh-CN");
  $("#green-real-count").textContent = Number(groups.green_real || 0).toLocaleString("zh-CN");
  $("#green-synthetic-count").textContent = Number(groups.green_synthetic || 0).toLocaleString("zh-CN");
  $("#training-truth").textContent = trainingStatus.truth || "";
  renderTimeline(training);
  renderPackages(training);
  renderMetrics(training);
}

function openLightbox(src, title, detail) {
  $("#lightbox-image").src = src;
  $("#lightbox-title").textContent = title.replaceAll("_", " ");
  $("#lightbox-detail").textContent = detail;
  $("#lightbox").hidden = false;
}

function closeLightbox() {
  $("#lightbox").hidden = true;
  $("#lightbox-image").removeAttribute("src");
}

function applyHealth(health) {
  state.health = health;
  const isSnapshot = state.mode === "static";
  document.body.dataset.demoMode = isSnapshot ? "static" : "live";
  $("#runtime-label").textContent = isSnapshot
    ? "云端成果快照"
    : health.gpu || String(health.device || "runtime").toUpperCase();
  $("#runtime-detail").textContent = isSnapshot
    ? "A10 推理已验证 / 资产独立可访问"
    : health.background_generation_ready
      ? "GPU + 阿里云实时生图已就绪"
      : "GPU 就绪 / 实时新生图未配置";
  $("#gpu-chip").textContent = health.gpu || `运行设备 / ${health.device}`;
  $("#demo-mode-chip").textContent = isSnapshot ? "异地只读站" : "实时工作台";
  $("#demo-mode-chip").dataset.mode = isSnapshot ? "snapshot" : "live";
  configureTrainingUi(health);

  const aliyunRadio = document.querySelector('input[name="background-mode"][value="aliyun"]');
  aliyunRadio.disabled = !health.background_generation_ready;
  if (aliyunRadio.checked && aliyunRadio.disabled) {
    document.querySelector('input[name="background-mode"][value="library"]').checked = true;
  }
  if (isSnapshot) {
    $("#open-process").innerHTML = "查看训练证据 <span>→</span>";
  }
}

async function fetchJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`${url} / HTTP ${response.status}`);
  return response.json();
}

async function loadWorkspaceData() {
  try {
    const [health, samples, training] = await Promise.all([
      fetchJson("api/health"),
      fetchJson("api/samples"),
      fetchJson("api/training"),
    ]);
    state.mode = "live";
    return { health, samples, training };
  } catch (liveError) {
    const snapshot = await fetchJson("demo-data.json");
    state.mode = "static";
    return snapshot;
  }
}

async function submitProcess(event) {
  event.preventDefault();
  const file = $("#image-input").files[0];
  if (!file) {
    $("#process-state").hidden = false;
    $("#process-state").textContent = "请先选择一张原图。";
    return;
  }
  const button = $("#process-button");
  const stateLabel = $("#process-state");
  const backgroundMode = document.querySelector('input[name="background-mode"]:checked').value;
  button.disabled = true;
  stateLabel.hidden = false;
  stateLabel.textContent = backgroundMode === "aliyun"
    ? "GPU 正在抠图，随后调用阿里云背景模型……"
    : "GPU 正在抠图，随后匹配已验证背景库……";
  const form = new FormData();
  form.append("image", file);
  form.append("background_mode", backgroundMode);
  form.append("prompt", $("#prompt-input").value);
  try {
    const response = await fetch("api/process", { method: "POST", body: form });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || "处理失败");
    $("#live-input").src = body.images.input;
    $("#live-cutout").src = body.images.cutout;
    $("#live-background").src = body.images.background;
    $("#live-final").src = body.images.final;
    $("#live-result").hidden = false;
    stateLabel.textContent = "完成：Cutout 1.1 → 背景板 → 合成 → QA";
  } catch (error) {
    stateLabel.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

$$(".nav-item").forEach((button) => {
  button.addEventListener("click", () => setView(button.dataset.view));
});
$("#open-process").addEventListener("click", () => {
  if (state.mode === "static") {
    setView("training");
    return;
  }
  $("#upload-panel").classList.add("is-open");
});
$("#close-upload").addEventListener("click", () => $("#upload-panel").classList.remove("is-open"));
$("#image-input").addEventListener("change", (event) => {
  const file = event.target.files[0];
  $("#file-label").textContent = file ? file.name : "选择一张原图";
});
$("#process-form").addEventListener("submit", submitProcess);
$("#save-training-ui").addEventListener("click", saveTrainingUiUrl);
$("#open-training-ui").addEventListener("click", openTrainingUi);
$("#training-ui-url").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    openTrainingUi();
  }
});
$("#lightbox-close").addEventListener("click", closeLightbox);
$("#lightbox").addEventListener("click", (event) => {
  if (event.target.id === "lightbox") closeLightbox();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeLightbox();
});

loadWorkspaceData()
  .then(({ health, samples, training }) => {
    applyHealth(health);
    state.samples = samples;
    renderFeatured(samples.featured, samples.backgrounds.items);
    renderCutouts(samples.review);
    renderBackgrounds(samples.backgrounds);
    renderTraining(training);
  })
  .catch((error) => {
    $("#runtime-label").textContent = "连接失败";
    $("#runtime-detail").textContent = error.message;
  });
