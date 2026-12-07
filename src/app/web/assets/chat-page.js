(() => {
  const find = (id) => document.getElementById(id);
  const chat = find("chat");
  const chatStart = find("chatStart");
  const scrollArea = find("chatScroll");
  const jumpButton = find("jumpToLatest");
  const form = find("composerForm");
  const input = find("input");
  const sendButton = find("send");
  const sendLabel = find("sendLabel");
  const clearButton = find("btnClear");
  const clearDialog = find("clearDialog");
  const streaming = find("streamToggle");
  const chatModel = find("chatModel");
  const chatModelReadout = find("chatModelReadout");
  const chatModelName = find("chatModelName");
  const chatModelStatus = find("chatModelStatus");
  const apiPill = find("apiPill");
  const notice = find("chatNotice");
  const imageDialog = find("imageDialog");
  const imagePreview = find("imagePreview");
  const imageSource = find("imageSource");
  const timeFormat = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit" });
  const imageExtension = /\.(?:apng|avif|bmp|gif|ico|jpe?g|png|svg|webp)$/i;
  const imageMarker = /(?:^|\r?\n)[ \t]*(?:【\s*图片\s*】|\[\s*图片\s*\])[ \t]*/g;

  function getSessionId() {
    const freshId = "sess-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
    try {
      const previousId = localStorage.getItem("kb_session_id");
      if (previousId) return previousId;
      localStorage.setItem("kb_session_id", freshId);
    } catch {
      // A browser that blocks storage can still use a session for this visit.
    }
    return freshId;
  }

  const sessionId = getSessionId();
  const historyPath = "/history/" + encodeURIComponent(sessionId);
  let loadingHistory = true;
  let activeRun;
  let clearing = false;
  let composing = false;
  let checkingService = false;
  let loadingModels = false;
  let modelRequest = 0;
  let selectedModel = "";
  let preferredModel = "";
  try {
    preferredModel = localStorage.getItem("zhiye_chat_model") || "";
  } catch {
    // The model can still be selected when storage is unavailable.
  }

  function makeElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function setNotice(message, error = false) {
    notice.textContent = message;
    notice.dataset.error = String(error);
  }

  function updateControls() {
    const busy = Boolean(activeRun || clearing);
    const online = apiPill.dataset.state === "online";
    sendButton.disabled = busy || loadingHistory || !online || !selectedModel || !input.value.trim();
    sendLabel.textContent = activeRun ? "回答中" : "发送";
    clearButton.disabled = busy || loadingHistory || !online || !chat.childElementCount;
    streaming.disabled = busy;
    chatModel.disabled = busy || !online || chatModel.hidden;
  }

  function syncTranscript() {
    chat.hidden = !chat.childElementCount;
    chatStart.hidden = !chat.hidden;
    updateControls();
    updateJump();
  }

  function nearLatest() {
    return scrollArea.scrollHeight - scrollArea.clientHeight - scrollArea.scrollTop < 64;
  }

  function updateJump() {
    jumpButton.hidden = chat.hidden || nearLatest();
  }

  function goToLatest() {
    scrollArea.scrollTop = scrollArea.scrollHeight;
    updateJump();
  }

  function updateScroll(follow) {
    if (follow) goToLatest();
    else updateJump();
  }

  function resizeInput() {
    const follow = nearLatest();
    input.style.height = "";
    if (input.scrollHeight > input.clientHeight) input.style.height = input.scrollHeight + "px";
    updateScroll(follow);
  }

  function editQuestion(question) {
    input.value = question;
    input.focus();
    input.setSelectionRange(question.length, question.length);
    resizeInput();
    updateControls();
  }

  function messageTime(timestamp) {
    const seconds = Number(timestamp);
    const date = seconds > 0 ? new Date(seconds * 1000) : new Date();
    const safeDate = Number.isNaN(date.getTime()) ? new Date() : date;
    const time = makeElement("time", "", timeFormat.format(safeDate));
    time.dateTime = safeDate.toISOString();
    return time;
  }

  function addMessage(role, timestamp) {
    const isUser = role === "user";
    const message = makeElement("article", "chat-message chat-message--" + (isUser ? "user" : "assistant"));
    const header = makeElement("div", "chat-message-header");
    if (!isUser) {
      const mark = makeElement("span", "chat-assistant-mark", "知");
      mark.setAttribute("aria-hidden", "true");
      header.append(mark);
    }
    header.append(makeElement("strong", "", isUser ? "我" : "知页"), messageTime(timestamp));
    message.append(header);
    chat.append(message);
    return message;
  }

  function addQuestion(text, timestamp) {
    addMessage("user", timestamp).append(makeElement("div", "chat-question", text));
  }

  function addReply(timestamp) {
    const message = addMessage("assistant", timestamp);
    const model = makeElement("span", "chat-reply-model");
    model.hidden = true;
    message.querySelector(".chat-message-header").append(model);
    const card = makeElement("div", "chat-answer-card");
    const answer = makeElement("div", "chat-answer-text");
    answer.hidden = true;
    card.append(answer);
    message.append(card);
    return { message, card, answer, model };
  }

  function safeImageUrl(rawUrl, requireExtension) {
    if (typeof rawUrl !== "string" || !rawUrl.trim()) return null;
    try {
      const url = new URL(rawUrl.trim());
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
      if (requireExtension && !imageExtension.test(url.pathname)) return null;
      return url.href;
    } catch {
      return null;
    }
  }

  function imageUrlsIn(text) {
    const matches = text.match(/https?:\/\/[^\s<>"']+/gi) || [];
    return matches.map((url) => safeImageUrl(url.replace(/[)\]}。，、；，！？、）】>,;]+$/u, ""), true)).filter(Boolean);
  }

  function answerParts(rawAnswer, candidates) {
    const raw = typeof rawAnswer === "string" ? rawAnswer : "";
    const markers = [...raw.matchAll(imageMarker)];
    const marker = markers.at(-1);
    const images = new Set();
    for (const url of imageUrlsIn(raw)) images.add(url);
    if (marker) {
      const block = raw.slice(marker.index + marker[0].length);
      for (const line of block.split(/\r?\n/)) {
        const url = safeImageUrl(line.trim().replace(/^<|>$/g, ""), true);
        if (url) images.add(url);
      }
    }
    if (Array.isArray(candidates)) {
      for (const candidate of candidates) {
        const url = safeImageUrl(candidate, false);
        if (url) images.add(url);
      }
    }
    return { text: (marker ? raw.slice(0, marker.index) : raw).trim(), images: [...images] };
  }

  function previewImage(url, label) {
    imagePreview.alt = label;
    imagePreview.referrerPolicy = "no-referrer";
    imagePreview.src = url;
    imageSource.href = url;
    imageDialog.showModal();
  }

  function addImages(card, urls) {
    if (!urls.length) return;
    const gallery = makeElement("section", "chat-images");
    const grid = makeElement("div", "chat-image-grid");
    urls.forEach((url, index) => {
      const label = "文档配图 " + (index + 1);
      const thumbnail = makeElement("button", "chat-thumbnail");
      thumbnail.type = "button";
      thumbnail.setAttribute("aria-label", "查看" + label);
      const image = makeElement("img");
      image.loading = "lazy";
      image.decoding = "async";
      image.referrerPolicy = "no-referrer";
      image.alt = label;
      image.addEventListener("error", () => {
        thumbnail.disabled = true;
        thumbnail.setAttribute("aria-label", label + "无法加载");
        thumbnail.replaceChildren(makeElement("span", "chat-image-unavailable", "图片无法加载"));
      }, { once: true });
      thumbnail.append(image);
      thumbnail.addEventListener("click", () => previewImage(url, label));
      image.src = url;
      grid.append(thumbnail);
    });
    gallery.append(makeElement("h3", "", "文档配图"), grid);
    card.append(gallery);
  }

  function addCopy(message, text) {
    const button = makeElement("button", "button button-quiet", "复制回答");
    button.type = "button";
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(text);
        setNotice("已复制回答");
      } catch {
        setNotice("无法访问剪贴板，请选中回答后复制。", true);
      }
    });
    answerTools(message).append(button);
  }

  function answerTools(message) {
    let tools = message.querySelector(".chat-answer-tools");
    if (!tools) {
      tools = makeElement("div", "chat-answer-tools");
      message.append(tools);
    }
    return tools;
  }

  function addReedit(message, question) {
    const button = makeElement("button", "button button-quiet", "重新编辑问题");
    button.type = "button";
    let nextDraft = question;
    button.addEventListener("click", () => {
      const currentDraft = input.value;
      const nextText = nextDraft;
      nextDraft = currentDraft.trim() && currentDraft !== nextText ? currentDraft : question;
      button.textContent = nextDraft === question ? "重新编辑问题" : "恢复上一份草稿";
      editQuestion(nextText);
    });
    answerTools(message).append(button);
  }

  function renderReply(reply, rawAnswer, urls, error = "") {
    const { text, images } = answerParts(rawAnswer, urls);
    reply.answer.textContent = text || (!images.length && !error ? "知识库没有返回可显示的答案。" : "");
    reply.answer.hidden = !reply.answer.textContent;
    if (text) addCopy(reply.message, text);
    if (error) {
      const errorMessage = makeElement("p", "chat-answer-error", error);
      errorMessage.setAttribute("role", "alert");
      reply.card.append(errorMessage);
    }
    addImages(reply.card, images);
  }

  function makeProgress(reply) {
    const details = makeElement("details", "chat-progress");
    const summary = makeElement("summary", "", "处理进度");
    const list = makeElement("ul");
    details.append(summary, list);
    details.hidden = true;
    reply.card.append(details);
    return { details, summary, list };
  }

  function renderProgress(run, done, running, completed = false, failed = false) {
    const finished = Array.isArray(done) ? done : [];
    const current = Array.isArray(running) ? running : [];
    const { details, summary, list } = run.progress;
    details.hidden = !finished.length && !current.length;
    summary.textContent = finished.length ? "处理进度 · 已完成 " + finished.length + " 步" : "处理进度";
    const rows = [...finished.map((label) => [label, "done"])];
    if (!completed) rows.push(...current.map((label) => [label, failed ? "unconfirmed" : "running"]));
    const contents = rows.map(([label, state]) => {
      const item = makeElement("li", "", String(label));
      item.dataset.state = state;
      return item;
    });
    list.replaceChildren(...contents);
  }

  function finish(run, { answer, image_urls: imageUrls, error, done_list: done } = {}) {
    if (activeRun !== run) return;
    const follow = nearLatest();
    run.source?.close();
    if (run.frame !== undefined) cancelAnimationFrame(run.frame);
    activeRun = undefined;
    run.status.remove();
    run.progress.details.remove();
    const finalText = typeof answer === "string" && answer.trim() ? answer : run.raw;
    renderReply(run.reply, finalText, imageUrls, error);
    if (error) addReedit(run.reply.message, run.question);
    renderProgress(run, done || run.done, run.running, !error, Boolean(error));
    run.progress.details.open = false;
    run.reply.card.append(run.progress.details);
    updateControls();
    if (!error) setNotice("回答已生成");
    updateScroll(follow);
  }

  function readEvent(event) {
    try {
      const payload = JSON.parse(event.data);
      if (payload && typeof payload === "object") return payload;
    } catch {
      // A malformed frame has no usable payload.
    }
    return null;
  }

  function openStream(run, streamSession) {
    if (typeof streamSession !== "string" || !streamSession) {
      finish(run, { error: "服务没有返回会话编号，请重试。" });
      return;
    }

    const source = new EventSource("/stream/" + encodeURIComponent(streamSession));
    run.source = source;
    source.addEventListener("progress", (event) => {
      const progress = readEvent(event);
      if (!progress || activeRun !== run) return;
      const follow = nearLatest();
      run.done = progress.done_list;
      run.running = progress.running_list;
      renderProgress(run, run.done, run.running);
      if (!run.raw && progress.status === "processing") {
        run.status.textContent = "正在检索知识库…";
      }
      updateScroll(follow);
    });
    source.addEventListener("delta", (event) => {
      const delta = readEvent(event)?.delta;
      if (typeof delta !== "string" || !delta || activeRun !== run) return;
      run.raw += delta;
      if (run.frame !== undefined) return;
      run.frame = requestAnimationFrame(() => {
        run.frame = undefined;
        const follow = nearLatest();
        const marker = [...run.raw.matchAll(imageMarker)].at(-1);
        const text = marker ? run.raw.slice(0, marker.index) : run.raw;
        run.reply.answer.textContent = text;
        run.reply.answer.hidden = !text.trim();
        run.status.hidden = !run.reply.answer.hidden;
        updateScroll(follow);
      });
    });
    function receiveFinal(event) {
      const final = readEvent(event);
      finish(run, final || { error: "服务返回了无法读取的回答，请重试。" });
    }
    source.addEventListener("final", receiveFinal);
    source.addEventListener("final_answer", receiveFinal);
    source.addEventListener("error", (event) => {
      const details = readEvent(event);
      finish(run, { error: details?.error || "回答连接已中断，请重试。" });
    });
  }

  async function readResponse(response) {
    if (response.ok) return response.json();
    const contentType = response.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      const payload = await response.json();
      if (typeof payload.detail === "string") throw new Error(payload.detail);
    }
    throw new Error("请求失败（HTTP " + response.status + "）。");
  }

  async function submit(event) {
    event.preventDefault();
    const question = input.value.trim();
    if (!question || sendButton.disabled || composing) return;

    const isStream = streaming.checked;
    const model = selectedModel;
    input.value = "";
    setNotice("");
    addQuestion(question);
    const reply = addReply();
    const status = makeElement("div", "chat-response-status", "正在提交问题…");
    status.setAttribute("role", "status");
    reply.card.prepend(status);
    const run = { question, reply, status, progress: makeProgress(reply), raw: "", done: [], running: [] };
    activeRun = run;
    syncTranscript();
    resizeInput();
    goToLatest();

    try {
      const response = await fetch("/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: question, session_id: sessionId, is_stream: isStream, model }),
      });
      if (response.status === 422) await loadModels();
      const payload = await readResponse(response);
      if (activeRun !== run) return;
      const modelLabel = typeof payload.model_label === "string" && payload.model_label
        ? payload.model_label
        : payload.model;
      if (typeof modelLabel === "string" && modelLabel) {
        reply.model.textContent = modelLabel;
        reply.model.hidden = false;
      }
      if (isStream) openStream(run, payload.session_id);
      else finish(run, payload);
    } catch (error) {
      finish(run, { error: error.message || "问题提交失败，请重试。" });
    }
  }

  async function loadHistory() {
    try {
      const response = await fetch(historyPath, { signal: AbortSignal.timeout(5000) });
      const payload = await readResponse(response);
      if (!Array.isArray(payload.items)) throw new Error();
      for (const item of payload.items) {
        if (item.role === "user") addQuestion(item.text || "", item.ts);
        if (item.role === "assistant") renderReply(addReply(item.ts), item.text, item.image_urls);
      }
      syncTranscript();
      goToLatest();
    } catch {
      setNotice("历史记录暂时无法加载。", true);
    } finally {
      loadingHistory = false;
      updateControls();
    }
  }

  async function clearHistory() {
    if (clearButton.disabled) return;
    clearing = true;
    updateControls();
    setNotice("正在清空对话…");
    try {
      const response = await fetch(historyPath, { method: "DELETE" });
      if (!response.ok) throw new Error();
      chat.replaceChildren();
      syncTranscript();
      setNotice("对话已清空");
      input.focus();
    } catch {
      setNotice("服务暂时无法清空对话，当前记录已保留。", true);
    } finally {
      clearing = false;
      updateControls();
    }
  }

  function showModelStatus(message) {
    selectedModel = "";
    chatModel.hidden = true;
    chatModelReadout.hidden = false;
    chatModelName.hidden = true;
    chatModelStatus.textContent = message;
    updateControls();
  }

  function rememberModel(model) {
    preferredModel = model;
    try {
      if (model) localStorage.setItem("zhiye_chat_model", model);
      else localStorage.removeItem("zhiye_chat_model");
    } catch {
      // Keep the current selection even when storage is unavailable.
    }
  }

  async function loadModels() {
    const request = ++modelRequest;
    loadingModels = true;
    showModelStatus("正在读取模型…");
    try {
      const response = await fetch("/models", { cache: "no-store", signal: AbortSignal.timeout(5000) });
      const { default_model: defaultModel, models, choices } = await readResponse(response);
      if (request !== modelRequest || apiPill.dataset.state !== "online") return;
      if (!Array.isArray(models)) throw new Error();
      if (!models.length) {
        rememberModel("");
        showModelStatus("尚未配置可用模型");
        return;
      }
      if (!models.includes(defaultModel)) throw new Error();

      if (preferredModel && !models.includes(preferredModel)) rememberModel("");
      selectedModel = preferredModel || defaultModel;
      const labels = new Map(Array.isArray(choices) ? choices.map(({ id, label }) => [id, label]) : []);
      if (models.length > 1) {
        chatModel.replaceChildren(...models.map((model) => new Option(labels.get(model) || model, model)));
        chatModel.value = selectedModel;
        chatModel.hidden = false;
        chatModelReadout.hidden = true;
      } else {
        chatModelName.textContent = labels.get(selectedModel) || selectedModel;
        chatModelName.hidden = false;
        chatModelStatus.textContent = "仅配置一个模型";
      }
    } catch {
      if (request === modelRequest && apiPill.dataset.state === "online") {
        showModelStatus("无法读取模型列表");
      }
    } finally {
      if (request === modelRequest) {
        loadingModels = false;
        updateControls();
      }
    }
  }

  async function checkService() {
    if (checkingService) return;
    checkingService = true;
    try {
      const response = await fetch("/health", { cache: "no-store", signal: AbortSignal.timeout(5000) });
      if (!response.ok) throw new Error();
      apiPill.dataset.state = "online";
      apiPill.textContent = "服务已连接";
      if (!selectedModel && !loadingModels) await loadModels();
    } catch {
      apiPill.dataset.state = "offline";
      apiPill.textContent = "服务未连接";
      showModelStatus("服务未连接");
    } finally {
      checkingService = false;
      updateControls();
    }
  }

  form.addEventListener("submit", submit);
  chatModel.addEventListener("change", () => {
    selectedModel = chatModel.value;
    rememberModel(selectedModel);
    updateControls();
  });
  document.addEventListener("zhiye:model-settings-changed", (event) => {
    if (event.detail.useDefault) rememberModel("");
    if (apiPill.dataset.state === "online") loadModels();
    else checkService();
  });
  input.addEventListener("input", () => {
    resizeInput();
    updateControls();
  });
  input.addEventListener("compositionstart", () => { composing = true; });
  input.addEventListener("compositionend", () => { composing = false; });
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229 || composing) return;
    event.preventDefault();
    if (!sendButton.disabled) form.requestSubmit();
  });

  for (const suggestion of document.querySelectorAll("[data-prompt]")) {
    suggestion.addEventListener("click", () => editQuestion(suggestion.dataset.prompt));
  }

  clearButton.addEventListener("click", () => {
    clearDialog.returnValue = "";
    clearDialog.showModal();
  });
  clearDialog.addEventListener("close", () => {
    if (clearDialog.returnValue === "clear") clearHistory();
  });
  imageDialog.addEventListener("close", () => {
    imagePreview.removeAttribute("src");
    imageSource.removeAttribute("href");
  });
  jumpButton.addEventListener("click", () => {
    goToLatest();
    scrollArea.focus({ preventScroll: true });
  });
  scrollArea.addEventListener("scroll", updateJump, { passive: true });
  window.addEventListener("resize", resizeInput);
  window.addEventListener("focus", checkService);
  window.addEventListener("pagehide", () => {
    if (activeRun?.source) finish(activeRun, { error: "离开页面后，回答连接已结束。" });
  });

  checkService();
  window.setInterval(checkService, 15000);
  loadHistory();
})();
