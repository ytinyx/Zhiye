(() => {
  const find = (id) => document.getElementById(id);
  const dialog = find("modelSettingsDialog");
  const closeButton = find("closeModelSettings");
  const retry = find("retryModelSettings");
  const body = find("modelSettingsBody");
  const statusMessage = find("modelSettingsMessage");
  const errorMessage = find("modelSettingsError");
  const defaultForm = find("modelDefaultForm");
  const defaultModel = find("modelDefault");
  const saveDefault = find("saveModelDefault");
  const providerList = find("modelProviderList");
  const addProvider = find("addModelProvider");
  const providerForm = find("modelProviderForm");
  const providerFields = find("modelProviderFields");
  const providerName = find("modelProviderName");
  const providerUrl = find("modelProviderUrl");
  const providerKey = find("modelProviderKey");
  const keyHint = find("modelProviderKeyHint");
  const modelList = find("modelProviderModelList");
  const manualModel = find("manualProviderModel");
  const deleteProvider = find("deleteModelProvider");
  const confirmDelete = find("confirmModelProviderDelete");
  const applyDelete = find("applyModelProviderDelete");
  const endpoint = "/settings/models";
  let settings;
  let editing;
  let busy = false;
  let discovered = [];
  const selected = new Set();

  class SettingsRequestError extends Error {}

  function setStatus(message = "", error = false) {
    statusMessage.textContent = error ? "" : message;
    errorMessage.textContent = error ? message : "";
  }

  function updateControls() {
    closeButton.disabled = busy;
    retry.disabled = busy;
    addProvider.disabled = busy;
    defaultModel.disabled = busy || !defaultModel.value;
    saveDefault.disabled = defaultModel.disabled || defaultModel.value === settings?.default_model;
    providerFields.disabled = busy;
    for (const button of providerList.querySelectorAll("button")) button.disabled = busy;
  }

  async function request(path = "", method = "GET", data) {
    const options = { method, cache: "no-store" };
    if (method === "GET") options.signal = AbortSignal.timeout(8000);
    if (data !== undefined) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(data);
    }
    const response = await fetch(endpoint + path, options);
    if (response.ok) return response.json();
    const payload = await response.json().catch(() => null);
    throw new SettingsRequestError(typeof payload?.detail === "string" ? payload.detail : "");
  }

  async function perform(progress, fallback, action) {
    if (busy) return;
    const focused = document.activeElement;
    busy = true;
    updateControls();
    setStatus(progress);
    try {
      await action();
    } catch (error) {
      setStatus(error instanceof SettingsRequestError && error.message ? error.message : fallback, true);
    } finally {
      busy = false;
      updateControls();
      if (!dialog.contains(document.activeElement)) {
        const canRestore = dialog.contains(focused) && !focused.closest("[hidden]") && !focused.matches(":disabled");
        (canRestore ? focused : closeButton).focus({ preventScroll: true });
      }
    }
  }

  function renderProviders() {
    const rows = settings.providers.map((provider) => {
      const item = document.createElement("li");
      const row = document.createElement(provider.editable ? "button" : "div");
      const name = document.createElement("strong");
      const address = document.createElement("span");
      const info = document.createElement("span");
      row.className = "model-provider-row";
      name.textContent = provider.name;
      address.textContent = provider.base_url;
      address.hidden = !provider.base_url;
      if (provider.editable) {
        row.type = "button";
        row.disabled = busy;
        if (provider.id === editing?.id) row.setAttribute("aria-current", "true");
        row.addEventListener("click", () => openProvider(provider));
        const validated = provider.has_api_key ? "调用已验证" : "未配置 API Key";
        info.textContent = provider.models.length + " 个模型 · " + validated;
      } else {
        const keyStatus = provider.has_api_key ? "已配置 API Key" : "未配置 API Key";
        info.textContent = "由环境变量管理 · " + provider.models.length + " 个模型 · " + keyStatus;
      }
      row.append(name, address, info);
      item.append(row);
      return item;
    });
    providerList.replaceChildren(...rows);
  }

  function renderSettings(payload) {
    settings = payload;
    const options = settings.providers.flatMap((provider) => provider.models.map(({ id, model }) => {
      return new Option(provider.editable ? model + " · " + provider.name : model, id);
    }));
    if (!options.length) options.push(new Option("暂无可用模型", ""));
    defaultModel.replaceChildren(...options);
    defaultModel.value = settings.default_model;
    renderProviders();
    body.hidden = false;
  }

  async function loadSettings() {
    body.hidden = true;
    retry.hidden = true;
    await perform("正在读取模型设置…", "暂时无法读取模型设置，请重试。", async () => {
      renderSettings(await request());
      setStatus();
    });
    retry.hidden = !body.hidden;
    if (body.hidden) retry.focus();
  }

  function renderModelList() {
    const rows = [...new Set([...selected, ...discovered])].map((model) => {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = selected.has(model);
      input.addEventListener("change", () => {
        if (input.checked) selected.add(model);
        else selected.delete(model);
      });
      label.append(input, model);
      return label;
    });
    modelList.replaceChildren(...rows);
    modelList.hidden = !rows.length;
  }

  function updateKeyHint() {
    keyHint.hidden = !editing?.has_api_key;
    if (keyHint.hidden) {
      keyHint.textContent = "";
      return;
    }
    const baseUrl = providerUrl.value.trim().replace(/\/+$/, "").replace(/^https?:/i, (scheme) => scheme.toLowerCase());
    keyHint.textContent = baseUrl === editing.base_url
      ? "已配置 API Key，留空可沿用。"
      : "为新的 Base URL 输入 API Key。";
  }

  function showDeleteConfirmation(show) {
    find("modelProviderActions").hidden = show;
    confirmDelete.hidden = !show;
  }

  function clearEditor() {
    providerForm.reset();
    providerForm.hidden = true;
    editing = null;
    discovered = [];
    selected.clear();
    renderModelList();
    showDeleteConfirmation(false);
  }

  function openProvider(provider = null) {
    clearEditor();
    editing = provider;
    find("modelProviderFormTitle").textContent = provider ? "编辑服务商" : "添加服务商";
    providerName.value = provider?.name || "";
    providerUrl.value = provider?.base_url || "";
    for (const model of provider?.models || []) selected.add(model.model);
    updateKeyHint();
    renderModelList();
    deleteProvider.hidden = !provider;
    renderProviders();
    providerForm.hidden = false;
    setStatus();
    providerName.focus();
  }

  function credentials() {
    const data = { base_url: providerUrl.value.trim() };
    const key = providerKey.value.trim();
    if (editing) data.id = editing.id;
    if (key) data.api_key = key;
    return data;
  }

  function addTypedModel() {
    const model = manualModel.value.trim();
    if (!model) return false;
    selected.add(model);
    manualModel.value = "";
    renderModelList();
    return true;
  }

  function updateChatModels(useDefault = false) {
    document.dispatchEvent(new CustomEvent("zhiye:model-settings-changed", { detail: { useDefault } }));
  }

  find("openModelSettings").addEventListener("click", () => {
    dialog.showModal();
    loadSettings();
  });
  dialog.addEventListener("cancel", (event) => {
    if (busy) event.preventDefault();
  });
  dialog.addEventListener("close", () => {
    clearEditor();
    body.hidden = true;
  });
  retry.addEventListener("click", loadSettings);
  addProvider.addEventListener("click", () => openProvider());

  defaultModel.addEventListener("change", updateControls);
  defaultForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (saveDefault.disabled) return;
    const model = defaultModel.value;
    perform("正在更新默认模型…", "暂时无法更新默认模型，请重试。", async () => {
      renderSettings(await request("/default", "PUT", { model }));
      updateChatModels(true);
      setStatus("默认模型已更新。");
    });
  });

  function connectionChanged() {
    if (!discovered.length) return;
    discovered = [];
    renderModelList();
  }

  providerUrl.addEventListener("input", () => {
    updateKeyHint();
    connectionChanged();
  });
  providerKey.addEventListener("input", connectionChanged);
  find("discoverProviderModels").addEventListener("click", () => {
    if (!providerUrl.reportValidity()) return;
    const data = credentials();
    perform("正在获取模型…", "无法获取模型列表，可以手动添加模型 ID。", async () => {
      const { models } = await request("/discover", "POST", data);
      discovered = models;
      renderModelList();
      setStatus(models.length ? "获取到 " + models.length + " 个模型，请勾选要使用的模型。" : "服务商未返回模型，可以手动添加模型 ID。");
    });
  });

  find("addManualProviderModel").addEventListener("click", () => {
    if (addTypedModel()) setStatus();
    manualModel.focus();
  });
  manualModel.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (addTypedModel()) setStatus();
  });

  providerForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!confirmDelete.hidden) return;
    if (!providerName.value.trim()) {
      setStatus("请输入服务商名称。", true);
      providerName.focus();
      return;
    }
    addTypedModel();
    if (!selected.size) {
      setStatus("请选择或手动添加至少一个模型。", true);
      manualModel.focus();
      return;
    }
    const data = { ...credentials(), name: providerName.value.trim(), models: [...selected] };
    perform("正在测试模型，验证成功后将保存…", "暂时无法保存服务商，请重试。", async () => {
      const payload = await request("/providers", "POST", data);
      clearEditor();
      renderSettings(payload);
      updateChatModels();
      setStatus("模型已通过测试并保存。");
    });
  });

  find("cancelModelProvider").addEventListener("click", () => {
    clearEditor();
    renderProviders();
    setStatus();
    addProvider.focus();
  });
  deleteProvider.addEventListener("click", () => {
    showDeleteConfirmation(true);
    setStatus();
    find("cancelModelProviderDelete").focus();
  });
  find("cancelModelProviderDelete").addEventListener("click", () => {
    showDeleteConfirmation(false);
    deleteProvider.focus();
  });
  applyDelete.addEventListener("click", () => {
    if (!editing) return;
    const path = "/providers/" + encodeURIComponent(editing.id);
    perform("正在删除服务商…", "暂时无法删除服务商，请重试。", async () => {
      const payload = await request(path, "DELETE");
      clearEditor();
      renderSettings(payload);
      updateChatModels();
      setStatus("服务商已删除。");
    });
  });
})();
