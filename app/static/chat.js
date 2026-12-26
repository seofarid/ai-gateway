(() => {
  const { apiFetch } = window.FaridUI;
  const { renderSafeContent } = window.FaridMarkdown;
  const { stopSpeaking, setupVoiceInput } = window.FaridVoice;
  const { createMessageRenderer } = window.FaridChatMessages;
  const { createHistoryManager } = window.FaridChatHistory;

  const modelSelect = document.getElementById("chat-model-select");
  const fastModeToggle = document.getElementById("fast-mode-toggle");
  const quranLookupToggle = document.getElementById("quran-lookup-toggle");
  const webSearchBtn = document.getElementById("web-search-btn");
  const presetSelect = document.getElementById("preset-select");
  const systemPromptInput = document.getElementById("system-prompt-input");
  const saveDefaultPromptBtn = document.getElementById("save-default-prompt-btn");
  const tempSlider = document.getElementById("temp-slider");
  const tempValue = document.getElementById("temp-value");
  const maxTokensSlider = document.getElementById("max-tokens-slider");
  const maxTokensValue = document.getElementById("max-tokens-value");
  const topPSlider = document.getElementById("top-p-slider");
  const topPValue = document.getElementById("top-p-value");
  const historyList = document.getElementById("history-list");
  const historySearchInput = document.getElementById("history-search-input");
  const messagesContainer = document.getElementById("messages-container");
  const chatForm = document.getElementById("chat-form");
  const promptInput = document.getElementById("prompt-input");
  const sendBtn = document.getElementById("send-btn");
  const stopBtn = document.getElementById("stop-btn");
  const fileInput = document.getElementById("file-input");
  const attachBtn = document.getElementById("attach-btn");
  const attachmentBar = document.getElementById("attachment-bar");
  const attachmentThumb = document.getElementById("attachment-thumb");
  const attachmentNameEl = document.getElementById("attachment-name");
  const removeFileBtn = document.getElementById("remove-file-btn");
  const micBtn = document.getElementById("mic-btn");
  const voiceLangSelect = document.getElementById("voice-lang-select");
  const exportBtn = document.getElementById("export-chat-btn");
  const exportJsonBtn = document.getElementById("export-json-btn");
  const sidebar = document.getElementById("playground-sidebar");
  const sidebarBackdrop = document.getElementById("sidebar-backdrop");
  const mobileMenuBtn = document.getElementById("mobile-menu-btn");
  const mobileNewChatBtn = document.getElementById("mobile-new-chat-btn");
  const closeSidebarBtn = document.getElementById("close-sidebar-btn");
  const mobileActiveModel = document.getElementById("mobile-active-model");

  let savedDefaultPrompt = systemPromptInput.value || "";
  let activeConversationId = null;
  let presetsCache = [];
  let isStreaming = false;
  let webSearchEnabled = false;
  let currentAbortController = null;
  let selectedFile = null;

  function openDrawer() { sidebar.classList.add("open"); sidebarBackdrop.classList.remove("hidden"); }
  function closeDrawer() { sidebar.classList.remove("open"); sidebarBackdrop.classList.add("hidden"); }

  function syncMobileModelBadge() {
    if (mobileActiveModel) mobileActiveModel.textContent = modelSelect.value || "No model";
    if (modelSelect.value) {
      try { localStorage.setItem("farid_ai_last_model", modelSelect.value); } catch {}
    }
  }

  function updateUrlConversationId(convId) {
    try {
      const url = new URL(window.location.href);
      if (convId) url.searchParams.set("id", String(convId));
      else url.searchParams.delete("id");
      window.history.replaceState({}, "", url.toString());
    } catch {}
  }

  function clearAttachment() {
    selectedFile = null;
    fileInput.value = "";
    attachmentBar.classList.add("hidden");
    attachmentThumb.classList.add("hidden");
    attachmentThumb.src = "";
    attachmentNameEl.textContent = "";
  }

  function setAttachment(file) {
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) { alert("File size exceeds 8 MB limit."); return; }
    selectedFile = file;
    attachmentNameEl.textContent = `${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
    attachmentBar.classList.remove("hidden");

    if (file.type.startsWith("image/")) {
      const reader = new FileReader();
      reader.onload = () => {
        attachmentThumb.src = String(reader.result || "");
        attachmentThumb.classList.remove("hidden");
      };
      reader.readAsDataURL(file);
    } else {
      attachmentThumb.classList.add("hidden");
      attachmentThumb.src = "";
    }
  }

  function resetToNewChat() {
    if (currentAbortController) currentAbortController.abort();
    stopSpeaking();
    closeDrawer();
    activeConversationId = null;
    updateUrlConversationId(null);
    systemPromptInput.value = savedDefaultPrompt;
    clearAttachment();
    messagesContainer.textContent = "";

    const empty = document.createElement("div");
    empty.className = "empty-chat-state";
    const badge = document.createElement("div");
    badge.className = "brand-badge";
    badge.textContent = "Farid AI Studio";
    const h2 = document.createElement("h2");
    h2.textContent = "Ask Anything, Upload Images or Documents";
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = "Supports multi-turn vision memory, Verified Quran Lookup, Live Google Search, drag & drop files, voice input/output, message edit/regenerate, and PDF/DOCX/Code analysis.";
    empty.append(badge, h2, p);
    messagesContainer.appendChild(empty);
    document.querySelectorAll(".history-item").forEach((el) => el.classList.remove("active"));
  }

  const historyMgr = createHistoryManager({
    historyList,
    historySearchInput,
    apiFetch,
    getActiveConvId: () => activeConversationId,
    onOpenConv: (cid) => openConversation(cid),
    onResetNewChat: resetToNewChat,
  });

  const { appendMessageBubble } = createMessageRenderer({
    messagesContainer,
    modelSelect,
    apiFetch,
    getActiveConvId: () => activeConversationId,
    getIsStreaming: () => isStreaming,
    onOpenConv: (cid) => openConversation(cid),
    onRegenerate: () => runRegenerate(),
  });

  async function consumeStreamingResponse(res, assistantMsg, waitingLabel) {
    const startedAt = performance.now();
    let chunkCount = 0;
    let accumulated = "";
    let reasoningAcc = "";
    let rafPending = false;
    let latestDisplay = waitingLabel;

    function scheduleRender(text, reasoning) {
      latestDisplay = text;
      if (rafPending) return;
      rafPending = true;
      requestAnimationFrame(() => {
        rafPending = false;
        renderSafeContent(assistantMsg.body, latestDisplay, reasoning);
        messagesContainer.scrollTop = messagesContainer.scrollHeight;
      });
    }

    function processSseLine(rawLine) {
      const trimmed = rawLine.trim();
      if (!trimmed.startsWith("data:")) return;
      const payload = trimmed.slice(5).trim();
      if (payload === "[DONE]") return;
      try {
        const parsed = JSON.parse(payload);
        if (parsed.error) {
          accumulated += `\n[Error]: ${parsed.error}`;
        } else {
          const delta = parsed.choices?.[0]?.delta || {};
          const rDelta = delta.reasoning || delta.reasoning_content || "";
          if (rDelta) { reasoningAcc += rDelta; chunkCount++; }
          if (delta.content) { accumulated += delta.content; chunkCount++; }
        }
        assistantMsg.wrapper.dataset.rawText = accumulated || reasoningAcc;
        scheduleRender(accumulated || (reasoningAcc ? "" : waitingLabel), reasoningAcc);
      } catch {}
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) processSseLine(line);
    }

    if (buffer.trim()) processSseLine(buffer);

    const finalText = accumulated || (reasoningAcc ? "" : "No response received.");
    assistantMsg.wrapper.dataset.rawText = accumulated || reasoningAcc || finalText;
    renderSafeContent(assistantMsg.body, finalText, reasoningAcc);
    messagesContainer.scrollTop = messagesContainer.scrollHeight;

    const elapsedSec = Math.max(0.1, (performance.now() - startedAt) / 1000);
    const tps = (chunkCount / elapsedSec).toFixed(1);
    assistantMsg.metricsEl.textContent = `${elapsedSec.toFixed(1)}s | ~${tps} tok/s`;
    assistantMsg.metricsEl.classList.remove("hidden");
  }

  async function openConversation(convId) {
    if (currentAbortController) currentAbortController.abort();
    stopSpeaking();
    closeDrawer();
    const res = await apiFetch(`/admin/conversations/${convId}`);
    if (!res.ok) return;
    const conv = await res.json();

    activeConversationId = conv.id;
    updateUrlConversationId(conv.id);
    systemPromptInput.value = conv.system_prompt || "";
    if (Array.from(modelSelect.options).some((o) => o.value === conv.model)) modelSelect.value = conv.model;
    syncMobileModelBadge();

    messagesContainer.textContent = "";
    const msgs = conv.messages || [];
    msgs.forEach((m, idx) => {
      appendMessageBubble(m.role, m.content, {
        attachmentLabel: m.attachment_name || null,
        previewDataUrl: m.attachment_url || null,
        msgId: m.id,
        modelLabel: conv.model,
        isLastAssistant: m.role === "assistant" && idx === msgs.length - 1,
      });
    });
    historyMgr.renderHistoryList();
  }

  async function runRegenerate() {
    if (isStreaming || !activeConversationId) return;
    const model = modelSelect.value;
    if (!model) return;

    stopSpeaking();
    isStreaming = true;
    currentAbortController = new AbortController();
    sendBtn.classList.add("hidden");
    stopBtn.classList.remove("hidden");

    const lastMsg = messagesContainer.lastElementChild;
    if (lastMsg && lastMsg.classList.contains("msg-assistant")) lastMsg.remove();

    const formData = new FormData();
    formData.append("model", model);
    formData.append("system_prompt", systemPromptInput.value.trim());
    formData.append("temperature", tempSlider.value);
    formData.append("max_tokens", maxTokensSlider.value);
    formData.append("top_p", topPSlider.value);
    formData.append("thinking", String(!fastModeToggle.checked));
    formData.append("quran_lookup", String(quranLookupToggle ? quranLookupToggle.checked : true));
    formData.append("web_search", String(webSearchEnabled));

    const waitingLabel = webSearchEnabled ? "Searching & regenerating response..." : "Regenerating...";
    const assistantMsg = appendMessageBubble("assistant", waitingLabel, { modelLabel: model });

    try {
      const res = await apiFetch(`/admin/conversations/${activeConversationId}/regenerate`, {
        method: "POST",
        body: formData,
        signal: currentAbortController.signal,
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Regenerate failed" }));
        renderSafeContent(assistantMsg.body, `Error: ${err.detail || "Regenerate failed"}`);
        return;
      }
      await consumeStreamingResponse(res, assistantMsg, waitingLabel);
      await openConversation(activeConversationId);
      historyMgr.loadHistory();
    } catch (err) {
      if (err && err.name === "AbortError") {
        assistantMsg.metricsEl.textContent = "Generation stopped";
        assistantMsg.metricsEl.classList.remove("hidden");
        historyMgr.loadHistory();
      } else {
        renderSafeContent(assistantMsg.body, `**[Connection interrupted: ${err?.message || "Network dropped"}]**`);
      }
    } finally {
      isStreaming = false;
      currentAbortController = null;
      stopBtn.classList.add("hidden");
      sendBtn.classList.remove("hidden");
    }
  }

  async function sendMessage() {
    if (isStreaming) return;
    const model = modelSelect.value;
    const message = promptInput.value.trim();
    if (!model || (!message && !selectedFile)) return;

    stopSpeaking();
    isStreaming = true;
    currentAbortController = new AbortController();
    sendBtn.classList.add("hidden");
    stopBtn.classList.remove("hidden");
    promptInput.value = "";

    const attachedFile = selectedFile;
    const thumbPreview = attachmentThumb.src && !attachmentThumb.classList.contains("hidden") ? attachmentThumb.src : null;
    const displayLabel = attachedFile ? attachedFile.name : null;
    const displayMsg = message || `Please analyze this uploaded file (${attachedFile.name}).`;

    const formData = new FormData();
    if (activeConversationId !== null) formData.append("conversation_id", String(activeConversationId));
    formData.append("model", model);
    formData.append("message", message);
    formData.append("system_prompt", systemPromptInput.value.trim());
    formData.append("temperature", tempSlider.value);
    formData.append("max_tokens", maxTokensSlider.value);
    formData.append("top_p", topPSlider.value);
    formData.append("thinking", String(!fastModeToggle.checked));
    formData.append("quran_lookup", String(quranLookupToggle ? quranLookupToggle.checked : true));
    formData.append("web_search", String(webSearchEnabled));
    if (attachedFile) formData.append("file", attachedFile);

    clearAttachment();
    appendMessageBubble("user", displayMsg, { attachmentLabel: displayLabel, previewDataUrl: thumbPreview });
    const waitingLabel = attachedFile
      ? "Reading uploaded file & preparing response..."
      : (webSearchEnabled ? "Searching Google & preparing answer..." : "Thinking...");
    const assistantMsg = appendMessageBubble("assistant", waitingLabel, { modelLabel: model });

    try {
      const res = await apiFetch("/admin/chat", {
        method: "POST",
        body: formData,
        signal: currentAbortController.signal,
      });

      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Request failed" }));
        renderSafeContent(assistantMsg.body, `Error: ${err.detail || "Request failed"}`);
        return;
      }

      const returnedConvId = res.headers.get("X-Conversation-Id");
      if (returnedConvId) {
        activeConversationId = parseInt(returnedConvId, 10);
        updateUrlConversationId(activeConversationId);
      }

      await consumeStreamingResponse(res, assistantMsg, waitingLabel);
      if (activeConversationId) await openConversation(activeConversationId);
      historyMgr.loadHistory();
    } catch (err) {
      if (err && err.name === "AbortError") {
        assistantMsg.metricsEl.textContent = "Generation stopped";
        assistantMsg.metricsEl.classList.remove("hidden");
        historyMgr.loadHistory();
      } else {
        const curRaw = assistantMsg.wrapper.dataset.rawText || "";
        const note = `\n\n**[Connection interrupted: ${err?.message || "Network dropped"}]**`;
        renderSafeContent(assistantMsg.body, curRaw + note);
      }
    } finally {
      isStreaming = false;
      currentAbortController = null;
      stopBtn.classList.add("hidden");
      sendBtn.classList.remove("hidden");
      promptInput.focus();
    }
  }

  async function loadModels() {
    const res = await apiFetch("/admin/models");
    const data = await res.json();
    modelSelect.textContent = "";
    const models = data.models || [];
    if (!models.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No models installed (install from Models)";
      modelSelect.appendChild(opt);
      syncMobileModelBadge();
      return;
    }
    for (const m of models) {
      const opt = document.createElement("option");
      opt.value = m.name;
      opt.textContent = m.name;
      modelSelect.appendChild(opt);
    }
    try {
      const last = localStorage.getItem("farid_ai_last_model");
      if (last && models.some((m) => m.name === last)) modelSelect.value = last;
    } catch {}
    syncMobileModelBadge();
  }

  async function loadPresets() {
    try {
      const res = await apiFetch("/admin/presets");
      const data = await res.json();
      presetsCache = data.presets || [];
      presetSelect.textContent = "";
      const defOpt = document.createElement("option");
      defOpt.value = "";
      defOpt.textContent = "Load Preset...";
      presetSelect.appendChild(defOpt);
      for (const p of presetsCache) {
        const opt = document.createElement("option");
        opt.value = String(p.id);
        opt.textContent = p.name;
        presetSelect.appendChild(opt);
      }
    } catch {}
  }

  stopBtn.addEventListener("click", () => { if (currentAbortController) currentAbortController.abort(); });
  webSearchBtn.addEventListener("click", () => {
    webSearchEnabled = !webSearchEnabled;
    webSearchBtn.textContent = webSearchEnabled ? "Google: ON" : "Google: OFF";
    webSearchBtn.classList.toggle("btn-web-on", webSearchEnabled);
  });
  presetSelect.addEventListener("change", () => {
    const pid = parseInt(presetSelect.value, 10);
    const found = presetsCache.find((p) => p.id === pid);
    if (found) systemPromptInput.value = found.system_prompt;
  });
  saveDefaultPromptBtn.addEventListener("click", async () => {
    const val = systemPromptInput.value.trim();
    const res = await apiFetch("/admin/system-prompt", { method: "POST", body: JSON.stringify({ system_prompt: val }) });
    if (res.ok) {
      savedDefaultPrompt = val;
      saveDefaultPromptBtn.textContent = "Saved!";
      setTimeout(() => { saveDefaultPromptBtn.textContent = "Save Default"; }, 1500);
    }
  });

  setupVoiceInput(micBtn, voiceLangSelect, promptInput);
  messagesContainer.addEventListener("dragover", (e) => { e.preventDefault(); messagesContainer.classList.add("drag-over"); });
  messagesContainer.addEventListener("dragleave", () => { messagesContainer.classList.remove("drag-over"); });
  messagesContainer.addEventListener("drop", (e) => {
    e.preventDefault();
    messagesContainer.classList.remove("drag-over");
    if (e.dataTransfer?.files?.[0]) setAttachment(e.dataTransfer.files[0]);
  });

  historySearchInput.addEventListener("input", () => historyMgr.renderHistoryList());
  modelSelect.addEventListener("change", syncMobileModelBadge);
  mobileMenuBtn.addEventListener("click", openDrawer);
  closeSidebarBtn.addEventListener("click", closeDrawer);
  sidebarBackdrop.addEventListener("click", closeDrawer);
  mobileNewChatBtn.addEventListener("click", resetToNewChat);
  tempSlider.addEventListener("input", () => { tempValue.textContent = tempSlider.value; });
  maxTokensSlider.addEventListener("input", () => { maxTokensValue.textContent = maxTokensSlider.value; });
  topPSlider.addEventListener("input", () => { topPValue.textContent = topPSlider.value; });
  attachBtn.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => { if (fileInput.files?.[0]) setAttachment(fileInput.files[0]); });
  removeFileBtn.addEventListener("click", clearAttachment);
  promptInput.addEventListener("paste", (e) => {
    const files = e.clipboardData?.files;
    if (files && files.length > 0) { e.preventDefault(); setAttachment(files[0]); }
  });
  exportBtn.addEventListener("click", () => {
    if (!activeConversationId) { alert("Select or start a conversation first."); return; }
    window.location.href = `/admin/conversations/${activeConversationId}/export?format=md`;
  });
  exportJsonBtn.addEventListener("click", () => {
    if (!activeConversationId) { alert("Select or start a conversation first."); return; }
    window.location.href = `/admin/conversations/${activeConversationId}/export?format=json`;
  });
  document.getElementById("new-chat-btn").addEventListener("click", resetToNewChat);
  chatForm.addEventListener("submit", (e) => { e.preventDefault(); sendMessage(); });
  promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMessage(); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && isStreaming && currentAbortController) currentAbortController.abort();
    else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "n") { e.preventDefault(); resetToNewChat(); }
  });

  window.beforeFaridLogout = stopSpeaking;
  window.addEventListener("beforeunload", () => {
    if (currentAbortController) currentAbortController.abort();
    stopSpeaking();
  });

  loadModels().then(() => {
    const urlId = parseInt(new URLSearchParams(window.location.search).get("id") || "", 10);
    if (!Number.isNaN(urlId) && urlId > 0) openConversation(urlId);
  });
  historyMgr.loadHistory();
  loadPresets();
})();
