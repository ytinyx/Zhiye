(() => {
  const byId = (id) => document.getElementById(id);
  const uploadForm = byId("uploadForm");
  const submitButton = byId("submitImport");
  const stagedFiles = byId("stagedFiles");
  const uploadNotice = byId("uploadNotice");
  const fileList = byId("fileList");
  const modeButtons = [...document.querySelectorAll("[data-import-mode]")];
  const pickButtons = [...document.querySelectorAll("[data-pick-file]")];
  const clearCompleted = byId("clearCompleted");

  const documentTypes = [".pdf", ".md"];
  const imageTypes = [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"];
  const drafts = {
    documents: { files: [], images: [] },
    illustrated: { files: [], images: [] },
  };
  const stateLabels = {
    pending: "等待处理",
    processing: "处理中",
    completed: "已完成",
    failed: "导入失败",
  };
  const nodeLabels = {
    upload_file: "上传文件",
    开始上传文件: "上传文件",
    node_entry: "检查文件",
    node_pdf_to_md: "解析 PDF",
    PDF转Markdown: "解析 PDF",
    node_md_img: "处理 Markdown 图片",
    Markdown图片处理: "处理 Markdown 图片",
    node_document_split: "切分文档",
    文档切分: "切分文档",
    node_item_name_recognition: "识别主体名称",
    主体名称识别: "识别主体名称",
    node_bge_embedding: "生成向量",
    向量生成: "生成向量",
    node_import_milvus: "写入知识库",
    导入向量库: "写入知识库",
  };
  const jobs = new Map();
  const pollInterval = 1800;
  let activeMode = "documents";
  let isUploading = false;
  let hasImportedDocument = false;

  function extension(file) {
    return file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  }

  function formatSize(size) {
    if (size < 1024) return size + " B";
    if (size < 1024 * 1024) return (size / 1024).toFixed(1) + " KB";
    return (size / (1024 * 1024)).toFixed(1) + " MB";
  }

  function sameFile(first, second) {
    return first.name === second.name && first.size === second.size && first.lastModified === second.lastModified;
  }

  function setNotice(message = "", kind = "info") {
    uploadNotice.textContent = message;
    uploadNotice.dataset.kind = kind;
    uploadNotice.hidden = !message;
  }

  function announce(message) {
    byId("queueAnnouncement").textContent = message;
  }

  function describeFile(row, file, detail) {
    row.querySelector(".import-file-format").textContent = extension(file).slice(1).toUpperCase();
    row.querySelector(".import-file-name").textContent = file.name;
    row.querySelector(".import-file-meta").textContent = detail;
  }

  function renderDraft() {
    const draft = drafts[activeMode];
    const illustrated = activeMode === "illustrated";
    const count = draft.files.length + draft.images.length;
    byId("documentMode").hidden = illustrated;
    byId("illustratedMode").hidden = !illustrated;

    for (const button of modeButtons) {
      button.setAttribute("aria-pressed", button.dataset.importMode === activeMode);
      button.disabled = isUploading;
    }
    for (const button of pickButtons) button.disabled = isUploading;

    stagedFiles.replaceChildren();
    for (const file of [...draft.files, ...draft.images]) {
      const isImage = draft.images.includes(file);
      const row = byId("stagedItemTemplate").content.firstElementChild.cloneNode(true);
      const detail = (illustrated ? (isImage ? "配图 · " : "文档 · ") : "") + formatSize(file.size);
      describeFile(row, file, detail);
      const remove = row.querySelector(".import-remove");
      remove.setAttribute("aria-label", "移除 " + file.name);
      remove.disabled = isUploading;
      remove.addEventListener("click", () => {
        const group = isImage ? draft.images : draft.files;
        const index = [...stagedFiles.children].indexOf(row);
        group.splice(group.indexOf(file), 1);
        setNotice();
        renderDraft();
        const nextRow = stagedFiles.children[index] || stagedFiles.lastElementChild;
        const picker = illustrated ? (isImage ? "markdownImagesInput" : "markdownFileInput") : "fileInput";
        const target = nextRow?.querySelector(".import-remove")
          || pickButtons.find((button) => button.dataset.pickFile === picker);
        target.focus();
      });
      stagedFiles.append(row);
    }

    stagedFiles.hidden = !count;
    byId("stagedCount").textContent = count ? "已选择 " + count + " 个文件" : "尚未选择文件";
    submitButton.disabled = isUploading || !draft.files.length;
    submitButton.textContent = isUploading ? "正在上传…" : "开始导入";
    uploadForm.setAttribute("aria-busy", String(isUploading));
  }

  function stageFiles(kind, selection) {
    const mode = kind === "documents" ? "documents" : "illustrated";
    if (isUploading || !selection.length || activeMode !== mode) return;
    const draft = drafts[activeMode];
    const formats = { documents: documentTypes, markdown: [".md"], images: imageTypes };
    const invalid = [];
    const duplicates = [];
    const valid = [];

    for (const file of selection) {
      if (formats[kind].includes(extension(file))) {
        valid.push(file);
      } else {
        invalid.push(file.name);
      }
    }

    if (kind === "documents") {
      for (const file of valid) {
        if (draft.files.some((item) => sameFile(item, file))) continue;
        draft.files.push(file);
      }
    } else if (kind === "images") {
      for (const file of valid) {
        if (draft.images.some((item) => item.name.toLowerCase() === file.name.toLowerCase())) {
          duplicates.push(file.name);
          continue;
        }
        draft.images.push(file);
      }
    } else if (valid.length === 1) {
      draft.files = valid;
    }

    const messages = [];
    if (invalid.length) {
      messages.push("格式不支持：" + invalid.join("、") + "。");
    }
    if (duplicates.length) {
      messages.push("已有同名配图：" + duplicates.join("、") + "。替换前请先移除原配图。");
    }
    if (kind === "markdown" && valid.length > 1) {
      messages.push("请一次选择一份 Markdown 文档。");
    }
    setNotice(messages.join(" "), "error");
    renderDraft();
  }

  function bindFileSelection(inputId, zoneId, kind) {
    const input = byId(inputId);
    const zone = byId(zoneId);
    const picker = pickButtons.find((button) => button.dataset.pickFile === inputId);
    picker.addEventListener("click", () => input.click());
    input.addEventListener("change", () => {
      stageFiles(kind, [...input.files]);
      input.value = "";
    });
    zone.addEventListener("dragover", (event) => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      if (isUploading) return;
      zone.dataset.dragOver = "";
      event.dataTransfer.dropEffect = "copy";
    });
    zone.addEventListener("dragleave", (event) => {
      if (!zone.contains(event.relatedTarget)) delete zone.dataset.dragOver;
    });
    zone.addEventListener("drop", (event) => {
      event.preventDefault();
      delete zone.dataset.dragOver;
      stageFiles(kind, [...event.dataTransfer.files]);
    });
  }

  for (const button of modeButtons) {
    button.addEventListener("click", () => {
      activeMode = button.dataset.importMode;
      setNotice();
      renderDraft();
    });
  }
  bindFileSelection("fileInput", "dropZone", "documents");
  bindFileSelection("markdownFileInput", "markdownDrop", "markdown");
  bindFileSelection("markdownImagesInput", "imagesDrop", "images");

  function normalizeSteps(values) {
    if (!Array.isArray(values)) return [];
    return values.filter((value) => typeof value === "string" && value.trim()).map((value) => {
      const label = value.trim();
      return Object.hasOwn(nodeLabels, label) ? nodeLabels[label] : label;
    });
  }

  function describeStage(job) {
    if (job.status === "pending") return "文件已接收，等待处理。";
    if (job.status === "completed" || job.status === "failed") return "";
    if (job.running.length) return "正在" + job.running.join("、");
    return job.done.length ? "最近完成 · " + job.done.at(-1) : "正在处理文档";
  }

  function renderJob(job) {
    const { row, status } = job;
    row.dataset.status = status;
    row.querySelector(".import-job-state").textContent = stateLabels[status];
    const stage = row.querySelector(".import-job-stage");
    stage.textContent = describeStage(job);
    stage.hidden = !stage.textContent;

    const error = row.querySelector(".import-job-error");
    error.textContent = job.pollError || job.error;
    error.hidden = !error.textContent;
    row.querySelector('[data-job-action="poll"]').hidden = !job.pollError;
    row.querySelector('[data-job-action="retry"]').hidden = status !== "failed";

    const details = row.querySelector(".import-job-details");
    const list = details.querySelector(".import-job-steps");
    const newSteps = [
      ...job.done.map((label) => [label, "done", " · 已完成"]),
      ...job.running.map((label) => status === "failed"
        ? [label, "stopped", " · 处理已停止"]
        : [label, "running", " · 进行中"]),
    ];
    const signature = JSON.stringify(newSteps);
    if (signature !== job.stepsSignature) {
      list.replaceChildren();
      for (const [label, state, suffix] of newSteps) {
        const item = document.createElement("li");
        item.dataset.state = state;
        item.textContent = label + suffix;
        list.append(item);
      }
      job.stepsSignature = signature;
    }
    details.hidden = !newSteps.length;
  }

  function renderQueue() {
    const count = jobs.size;
    byId("queueEmpty").hidden = Boolean(count) || hasImportedDocument;
    fileList.hidden = !count;
    byId("taskCount").hidden = !count;
    byId("taskCount").textContent = count + " 项任务";
    clearCompleted.hidden = ![...jobs.values()].some((job) => job.status === "completed");
    byId("importSuccess").hidden = !hasImportedDocument;
  }

  function restoreJob(job) {
    if (isUploading) return;
    activeMode = job.mode;
    const draft = drafts[activeMode];
    const illustrated = activeMode === "illustrated";
    if (illustrated && draft.files.length && !sameFile(draft.files[0], job.file)) {
      setNotice("请先移除当前待导入的 Markdown 文档，再恢复这项任务的文件。", "error");
      renderDraft();
      uploadNotice.focus();
      return;
    }

    if (!draft.files.some((file) => sameFile(file, job.file))) draft.files.push(job.file);
    const currentNames = new Set(draft.images.map((file) => file.name.toLowerCase()));
    draft.images.push(...job.images.filter((file) => !currentNames.has(file.name.toLowerCase())));
    setNotice("已恢复这项任务的文件，可以补充或替换后重新导入。");
    renderDraft();
    uploadNotice.focus();
  }

  function addJob(id, file, images, mode) {
    const row = byId("fileItemTemplate").content.firstElementChild.cloneNode(true);
    const attachments = images.length ? " · " + images.length + " 张配图" : "";
    describeFile(row, file, formatSize(file.size) + attachments);
    const job = {
      id, file, images, mode, row,
      status: "pending",
      done: ["上传文件"],
      running: [],
      error: "",
      pollError: "",
      polling: false,
      stepsSignature: "",
    };
    row.querySelector('[data-job-action="poll"]').addEventListener("click", () => pollJob(job));
    row.querySelector('[data-job-action="retry"]').addEventListener("click", () => restoreJob(job));
    jobs.set(id, job);
    fileList.prepend(row);
    renderJob(job);
    void pollJob(job);
  }

  async function pollJob(job) {
    if (job.polling || job.status === "completed" || job.status === "failed") return;
    job.polling = true;
    const retryButton = job.row.querySelector('[data-job-action="poll"]');
    retryButton.disabled = true;

    try {
      const response = await fetch("/status/" + encodeURIComponent(job.id), {
        cache: "no-store",
        signal: AbortSignal.timeout(12000),
      });
      if (!response.ok) throw Error("HTTP " + response.status);
      const data = await response.json();
      const nextStatus = data.status;
      const done = normalizeSteps(data.done_list);
      const running = normalizeSteps(data.running_list);
      if (data.task_id !== job.id || !Object.hasOwn(stateLabels, nextStatus) && nextStatus !== "") {
        throw Error("Unexpected status response");
      }
      if (nextStatus === "" && !done.length && !running.length) throw Error("Unknown task");

      const previousStatus = job.status;
      if (nextStatus && !(nextStatus === "pending" && job.status === "processing")) {
        job.status = nextStatus;
      }
      job.done = [...new Set([...job.done, ...done])];
      job.running = job.status === "completed" ? [] : [...new Set(running.filter((step) => !job.done.includes(step)))];
      job.pollError = "";

      if (job.status === "completed") {
        hasImportedDocument = true;
        job.file = null;
        job.images = [];
      }

      if (job.status === "failed") {
        job.error = typeof data.error === "string" && data.error.trim()
          ? data.error.trim()
          : "服务未提供具体原因。检查文件后可重新导入。";
      }

      if (previousStatus !== job.status && (job.status === "completed" || job.status === "failed")) {
        const fileName = job.row.querySelector(".import-file-name").textContent;
        announce(fileName + " · " + stateLabels[job.status]);
        renderQueue();
      }
    } catch {
      job.pollError = "暂时无法查询任务状态。可以重新查询这项任务。";
      announce(job.row.querySelector(".import-file-name").textContent + " · 查询失败");
    } finally {
      job.polling = false;
      retryButton.disabled = false;
      renderJob(job);
    }

    if (!job.pollError && (job.status === "pending" || job.status === "processing")) {
      window.setTimeout(() => pollJob(job), pollInterval);
    }
  }

  clearCompleted.addEventListener("click", () => {
    for (const [id, job] of jobs) {
      if (job.status !== "completed") continue;
      job.row.remove();
      jobs.delete(id);
    }
    renderQueue();
    byId("importSuccess").querySelector("a").focus();
    announce("已清除队列中的已完成任务。");
  });

  uploadForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const mode = activeMode;
    const { files, images } = drafts[mode];
    if (isUploading || !files.length) return;
    const formData = new FormData();
    for (const file of files) formData.append("files", file);
    for (const image of images) formData.append("images", image);

    isUploading = true;
    setNotice("正在向服务提交文件。");
    renderDraft();

    try {
      const response = await fetch("/upload", { method: "POST", body: formData });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const message = typeof data.detail === "string" ? data.detail : "上传失败。请稍后重试。";
        setNotice(message, "error");
        return;
      }
      const ids = data.task_ids;
      if (data.code !== 200 || !Array.isArray(ids) || ids.length !== files.length
        || new Set(ids).size !== ids.length || ids.some((id) => typeof id !== "string" || !id || jobs.has(id))) {
        setNotice("服务未返回有效的任务编号，暂时无法确认本次上传。", "error");
        return;
      }

      files.forEach((file, index) => addJob(ids[index], file, images, mode));
      drafts[mode] = { files: [], images: [] };
      setNotice();
      renderQueue();
      announce("已提交 " + ids.length + " 项导入任务。");
    } catch {
      setNotice("上传连接中断，暂时无法确认服务是否收到文件。", "error");
    } finally {
      isUploading = false;
      renderDraft();
    }
  });

  renderDraft();
  renderQueue();
})();
