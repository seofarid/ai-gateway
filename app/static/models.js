(() => {
    const { apiFetch, showToast } = window.FaridUI;
    const modelInput = document.getElementById("model-input");
    const pullBtn = document.getElementById("pull-btn");
    const pullProgressBox = document.getElementById("pull-progress-box");
    const pullStatusText = document.getElementById("pull-status-text");
    const pullPercentText = document.getElementById("pull-percent-text");
    const pullProgressBar = document.getElementById("pull-progress-bar");
    const modelsTbody = document.getElementById("models-tbody");
    const diskBadge = document.getElementById("disk-badge");
    const hfResultsBox = document.getElementById("hf-results-box");
    const hfQueryInput = document.getElementById("hf-query-input");
    const hfSortSelect = document.getElementById("hf-sort-select");

    let pollTimer = null;

    async function startPull(modelName) {
        const model = modelName.trim();
        if (!model) return;
        modelInput.value = model;
        const res = await apiFetch("/admin/models/pull", {
            method: "POST",
            body: JSON.stringify({ model }),
        });
        const data = await res.json();
        if (!res.ok) {
            showToast(data.detail || "Failed to start download", true);
            return;
        }
        showToast(`Started downloading ${data.model}`);
        loadModels();
    }

    function renderModels(models, isVllm = false) {
        modelsTbody.textContent = "";
        if (!models.length) {
            const tr = document.createElement("tr");
            const td = document.createElement("td");
            td.colSpan = 3;
            td.className = "muted";
            td.textContent = isVllm
                ? "vLLM is loading model into GPU VRAM..."
                : "No models installed yet. Install one above.";
            tr.appendChild(td);
            modelsTbody.appendChild(tr);
            return;
        }

        for (const m of models) {
            const tr = document.createElement("tr");
            const tdName = document.createElement("td");
            tdName.textContent = m.name;

            const tdSize = document.createElement("td");
            tdSize.textContent = typeof m.size_gb === "number" ? `${m.size_gb} GB` : String(m.size_gb || "VRAM");

            const tdAction = document.createElement("td");
            if (isVllm) {
                const badge = document.createElement("span");
                badge.className = "badge";
                badge.textContent = "vLLM Active";
                tdAction.appendChild(badge);
            } else {
                const group = document.createElement("div");
                group.className = "action-group";

                const unloadBtn = document.createElement("button");
                unloadBtn.className = "btn btn-small btn-warn";
                unloadBtn.textContent = "Free RAM";
                unloadBtn.addEventListener("click", async () => {
                    const r = await apiFetch("/admin/models/unload", {
                        method: "POST",
                        body: JSON.stringify({ model: m.name }),
                    });
                    showToast(r.ok ? `Unloaded ${m.name} from RAM.` : "Failed to unload model.", !r.ok);
                });

                const delBtn = document.createElement("button");
                delBtn.className = "btn btn-small btn-danger";
                delBtn.textContent = "Delete";
                delBtn.addEventListener("click", async () => {
                    if (!confirm(`Delete model ${m.name}?`)) return;
                    const r = await apiFetch("/admin/models/delete", {
                        method: "POST",
                        body: JSON.stringify({ model: m.name }),
                    });
                    if (r.ok) {
                        showToast(`Deleted ${m.name}`);
                        loadModels();
                    } else {
                        const err = await r.json();
                        showToast(err.detail || "Failed to delete model", true);
                    }
                });

                group.append(unloadBtn, delBtn);
                tdAction.appendChild(group);
            }

            tr.append(tdName, tdSize, tdAction);
            modelsTbody.appendChild(tr);
        }
    }

    function handlePullState(state) {
        if (!state) return;
        if (state.in_progress) {
            pullProgressBox.classList.remove("hidden");
            pullBtn.disabled = true;
            pullStatusText.textContent = `${state.model}: ${state.status}`;
            pullPercentText.textContent = `${state.percent}%`;
            pullProgressBar.style.width = `${state.percent}%`;
            if (!pollTimer) pollTimer = setInterval(loadModels, 1500);
        } else {
            pullBtn.disabled = false;
            if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
            if (state.status === "error" && state.error) {
                pullProgressBox.classList.add("hidden");
                showToast(`Download error: ${state.error}`, true);
            } else if (state.status === "completed") {
                pullStatusText.textContent = `${state.model}: Completed`;
                pullPercentText.textContent = "100%";
                pullProgressBar.style.width = "100%";
            }
        }
    }

    async function loadModels() {
        const res = await apiFetch("/admin/models");
        const data = await res.json();
        const isVllm = data.engine_mode === "vllm";

        diskBadge.textContent = isVllm
            ? `vLLM GPU (${data.backend_nodes || 1} Node) • Free: ${data.free_disk_gb} GB`
            : `Free Disk: ${data.free_disk_gb} GB`;

        if (isVllm) {
            pullBtn.disabled = true;
            pullBtn.textContent = "Managed by vLLM";
            modelInput.disabled = true;
        }

        renderModels(data.models || [], isVllm);
        if (!isVllm) handlePullState(data.pull_state);
    }

    async function loadHuggingFaceModels() {
        const q = hfQueryInput.value.trim() || "gemma-4";
        const sort = hfSortSelect.value || "trendingScore";
        hfResultsBox.textContent = "";
        const loading = document.createElement("div");
        loading.className = "muted";
        loading.textContent = "Fetching latest GGUF models from Hugging Face...";
        hfResultsBox.appendChild(loading);

        try {
            const params = new URLSearchParams({ q, sort });
            const res = await apiFetch(`/admin/hf/search?${params.toString()}`);
            const data = await res.json();
            hfResultsBox.textContent = "";

            if (data.error) {
                const errEl = document.createElement("div");
                errEl.className = "muted";
                errEl.textContent = data.error;
                hfResultsBox.appendChild(errEl);
                return;
            }

            const items = data.models || [];
            if (!items.length) {
                const empty = document.createElement("div");
                empty.className = "muted";
                empty.textContent = "No matching public GGUF models found.";
                hfResultsBox.appendChild(empty);
                return;
            }

            for (const item of items) {
                const row = document.createElement("div");
                row.className = "hf-item";

                const info = document.createElement("div");
                const title = document.createElement("code");
                title.textContent = item.id;
                const meta = document.createElement("div");
                meta.className = "hf-meta";
                meta.textContent = `Downloads: ${item.downloads.toLocaleString()} | Likes: ${item.likes} | Updated: ${item.last_modified || "N/A"}`;
                info.append(title, meta);

                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "btn btn-small btn-primary";
                btn.textContent = "Install";
                btn.addEventListener("click", () => startPull(item.id));

                row.append(info, btn);
                hfResultsBox.appendChild(row);
            }
        } catch {
            hfResultsBox.textContent = "";
            const errEl = document.createElement("div");
            errEl.className = "muted";
            errEl.textContent = "Failed to load Hugging Face models.";
            hfResultsBox.appendChild(errEl);
        }
    }

    document.querySelectorAll(".preset-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
            modelInput.value = btn.getAttribute("data-model") || "";
        });
    });

    document.getElementById("pull-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        await startPull(modelInput.value);
    });

    document.getElementById("hf-search-form").addEventListener("submit", (e) => {
        e.preventDefault();
        loadHuggingFaceModels();
    });
    hfSortSelect.addEventListener("change", loadHuggingFaceModels);

    window.addEventListener("beforeunload", () => {
        if (pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
        }
    });

    loadModels();
    loadHuggingFaceModels();
})();