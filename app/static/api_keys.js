(() => {
    const { apiFetch, showToast, copyText } = window.FaridUI;
    const keysTbody = document.getElementById("keys-tbody");
    const keyModelSelect = document.getElementById("key-model-select");
    const editKeyModal = document.getElementById("edit-key-modal");
    const editKeyModelSelect = document.getElementById("edit-key-model");
    let installedModelsCache = [];

    function formatKeyLimits(k) {
        const parts = [];
        if (k.rate_limit_max > 0) parts.push(`Key ${k.rate_limit_max}/${k.rate_limit_window_sec}s`);
        if (k.ip_limit_max > 0) parts.push(`IP ${k.ip_limit_max}/${k.rate_limit_window_sec}s`);
        if (k.ip_cooldown_sec > 0) parts.push(`${k.ip_cooldown_sec}s cd`);
        if (k.daily_request_limit > 0) parts.push(`${k.daily_requests || 0}/${k.daily_request_limit} day`);
        if (k.daily_token_limit > 0) parts.push(`${k.daily_tokens || 0}/${k.daily_token_limit} tok/d`);
        if (k.ip_allowlist) parts.push("IP Locked");
        if (k.expires_at) parts.push(`Exp ${String(k.expires_at).slice(0, 10)}`);
        if (k.bypass_global) {
            return parts.length ? `${parts.join(" | ")} (No Global)` : "No Limit";
        }
        return parts.length ? parts.join(" | ") : "Global / No Limit";
    }

    async function loadGlobalLimits() {
        const res = await apiFetch("/admin/api-limits");
        if (!res.ok) return;
        const gl = await res.json();
        document.getElementById("global-key-limit").value = gl.key_limit_max ?? 0;
        document.getElementById("global-ip-limit").value = gl.ip_limit_max ?? 0;
        document.getElementById("global-window-sec").value = gl.window_sec ?? 60;
        document.getElementById("global-ip-cooldown").value = gl.ip_cooldown_sec ?? 0;
    }

    async function loadModelsForSelects() {
        const res = await apiFetch("/admin/models");
        const data = await res.json();
        installedModelsCache = data.models || [];
        keyModelSelect.textContent = "";

        const allOpt = document.createElement("option");
        allOpt.value = "*";
        allOpt.textContent = "All Models (*)";
        keyModelSelect.appendChild(allOpt);

        for (const m of installedModelsCache) {
            const opt = document.createElement("option");
            opt.value = m.name;
            opt.textContent = m.name;
            keyModelSelect.appendChild(opt);
        }
    }

    function populateEditModelSelect(selectedModel) {
        editKeyModelSelect.textContent = "";
        const allOpt = document.createElement("option");
        allOpt.value = "*";
        allOpt.textContent = "All Models (*)";
        editKeyModelSelect.appendChild(allOpt);
        for (const m of installedModelsCache) {
            const opt = document.createElement("option");
            opt.value = m.name;
            opt.textContent = m.name;
            editKeyModelSelect.appendChild(opt);
        }
        if (selectedModel && !Array.from(editKeyModelSelect.options).some((o) => o.value === selectedModel)) {
            const extra = document.createElement("option");
            extra.value = selectedModel;
            extra.textContent = selectedModel;
            editKeyModelSelect.appendChild(extra);
        }
        editKeyModelSelect.value = selectedModel || "*";
    }

    function openEditModal(k) {
        document.getElementById("edit-key-id").value = String(k.id);
        document.getElementById("edit-key-name-title").textContent = `Edit Limits: ${k.name}`;
        populateEditModelSelect(k.allowed_model);
        document.getElementById("edit-key-max").value = k.rate_limit_max ?? 0;
        document.getElementById("edit-key-ip-max").value = k.ip_limit_max ?? 0;
        document.getElementById("edit-key-window").value = k.rate_limit_window_sec ?? 60;
        document.getElementById("edit-key-cooldown").value = k.ip_cooldown_sec ?? 0;
        document.getElementById("edit-key-daily-req").value = k.daily_request_limit ?? 0;
        document.getElementById("edit-key-daily-tok").value = k.daily_token_limit ?? 0;
        document.getElementById("edit-key-ip-allowlist").value = k.ip_allowlist || "";
        document.getElementById("edit-key-expires").value = k.expires_at ? String(k.expires_at).slice(0, 10) : "";
        document.getElementById("edit-key-bypass").checked = Boolean(k.bypass_global);
        editKeyModal.classList.remove("hidden");
    }

    function closeEditModal() {
        editKeyModal.classList.add("hidden");
    }

    async function loadKeys() {
        const res = await apiFetch("/admin/keys");
        const data = await res.json();
        keysTbody.textContent = "";

        if (!data.keys.length) {
            const tr = document.createElement("tr");
            const td = document.createElement("td");
            td.colSpan = 8;
            td.className = "muted";
            td.textContent = "No API keys created yet.";
            tr.appendChild(td);
            keysTbody.appendChild(tr);
            return;
        }

        for (const k of data.keys) {
            const tr = document.createElement("tr");

            const tdName = document.createElement("td");
            tdName.textContent = k.name;

            const tdPrefix = document.createElement("td");
            const code = document.createElement("code");
            code.textContent = k.key_prefix;
            tdPrefix.appendChild(code);

            const tdModel = document.createElement("td");
            tdModel.textContent = k.allowed_model;

            const tdLimits = document.createElement("td");
            const badge = document.createElement("span");
            badge.className = "limit-badge";
            badge.textContent = formatKeyLimits(k);
            tdLimits.appendChild(badge);

            const tdStatus = document.createElement("td");
            const st = document.createElement("span");
            const isExpired = k.expires_at && new Date(k.expires_at) <= new Date();
            st.className = (k.is_active && !isExpired) ? "status-active" : "status-paused";
            st.textContent = isExpired ? "Expired" : (k.is_active ? "Active" : "Paused");
            tdStatus.appendChild(st);

            const tdReqs = document.createElement("td");
            const totalTokens = Number(k.total_prompt_tokens || 0) + Number(k.total_completion_tokens || 0);
            tdReqs.textContent = `${Number(k.total_requests ?? 0).toLocaleString()} reqs / ${totalTokens.toLocaleString()} tok`;

            const tdLast = document.createElement("td");
            tdLast.textContent = k.last_used_at ? k.last_used_at.slice(0, 19).replace("T", " ") : "Never";

            const tdAction = document.createElement("td");
            const group = document.createElement("div");
            group.className = "action-group";

            const editBtn = document.createElement("button");
            editBtn.className = "btn btn-small btn-secondary";
            editBtn.textContent = "Edit";
            editBtn.addEventListener("click", () => openEditModal(k));

            const rotateBtn = document.createElement("button");
            rotateBtn.className = "btn btn-small btn-secondary";
            rotateBtn.textContent = "Rotate";
            rotateBtn.addEventListener("click", async () => {
                if (!confirm(`Rotate secret for "${k.name}"? The old key will stop working immediately.`)) return;
                const r = await apiFetch(`/admin/keys/${k.id}/rotate`, { method: "POST" });
                const payload = await r.json();
                if (r.ok) {
                    document.getElementById("new-key-value").textContent = payload.api_key;
                    document.getElementById("new-key-box").classList.remove("hidden");
                    showToast("API key secret rotated.");
                    loadKeys();
                } else {
                    showToast(payload.detail || "Rotation failed", true);
                }
            });

            const toggleBtn = document.createElement("button");
            toggleBtn.className = k.is_active ? "btn btn-small btn-warn" : "btn btn-small btn-primary";
            toggleBtn.textContent = k.is_active ? "Pause" : "Resume";
            toggleBtn.addEventListener("click", async () => {
                const r = await apiFetch(`/admin/keys/${k.id}/toggle`, { method: "POST" });
                if (r.ok) {
                    showToast(k.is_active ? "API key paused." : "API key resumed.");
                    loadKeys();
                }
            });

            const delBtn = document.createElement("button");
            delBtn.className = "btn btn-small btn-danger";
            delBtn.textContent = "Revoke";
            delBtn.addEventListener("click", async () => {
                if (!confirm(`Revoke API key "${k.name}"?`)) return;
                const r = await apiFetch(`/admin/keys/${k.id}`, { method: "DELETE" });
                if (r.ok) {
                    showToast("API key revoked.");
                    loadKeys();
                }
            });

            group.append(editBtn, rotateBtn, toggleBtn, delBtn);
            tdAction.appendChild(group);
            tr.append(tdName, tdPrefix, tdModel, tdLimits, tdStatus, tdReqs, tdLast, tdAction);
            keysTbody.appendChild(tr);
        }
    }

    document.getElementById("global-limits-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const res = await apiFetch("/admin/api-limits", {
            method: "POST",
            body: JSON.stringify({
                key_limit_max: parseInt(document.getElementById("global-key-limit").value || "0", 10),
                ip_limit_max: parseInt(document.getElementById("global-ip-limit").value || "0", 10),
                window_sec: parseInt(document.getElementById("global-window-sec").value || "60", 10),
                ip_cooldown_sec: parseFloat(document.getElementById("global-ip-cooldown").value || "0"),
            }),
        });
        const data = await res.json();
        showToast(res.ok ? "Global limits saved (live immediately)." : (data.detail || "Save failed"), !res.ok);
    });

    document.getElementById("create-key-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const res = await apiFetch("/admin/keys", {
            method: "POST",
            body: JSON.stringify({
                name: document.getElementById("key-name-input").value.trim(),
                allowed_model: keyModelSelect.value,
                rate_limit_max: parseInt(document.getElementById("key-max-input").value || "0", 10),
                rate_limit_window_sec: parseInt(document.getElementById("key-window-input").value || "60", 10),
                ip_limit_max: parseInt(document.getElementById("key-ip-max-input").value || "0", 10),
                ip_cooldown_sec: parseFloat(document.getElementById("key-cooldown-input").value || "0"),
                daily_request_limit: parseInt(document.getElementById("key-daily-req-input").value || "0", 10),
                daily_token_limit: parseInt(document.getElementById("key-daily-tok-input").value || "0", 10),
                ip_allowlist: document.getElementById("key-ip-allowlist-input").value.trim(),
                expires_at: document.getElementById("key-expires-input").value || null,
                bypass_global: document.getElementById("key-bypass-global").checked,
            }),
        });
        const data = await res.json();
        if (!res.ok) {
            showToast(data.detail || "Failed to create API key", true);
            return;
        }
        document.getElementById("key-name-input").value = "";
        document.getElementById("new-key-value").textContent = data.api_key;
        document.getElementById("new-key-box").classList.remove("hidden");
        loadKeys();
    });

    document.getElementById("copy-key-btn").addEventListener("click", () => {
        copyText(document.getElementById("new-key-value").textContent, "API key copied.");
    });

    document.getElementById("edit-key-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const keyId = document.getElementById("edit-key-id").value;
        const res = await apiFetch(`/admin/keys/${keyId}/limits`, {
            method: "POST",
            body: JSON.stringify({
                allowed_model: editKeyModelSelect.value,
                rate_limit_max: parseInt(document.getElementById("edit-key-max").value || "0", 10),
                rate_limit_window_sec: parseInt(document.getElementById("edit-key-window").value || "60", 10),
                ip_limit_max: parseInt(document.getElementById("edit-key-ip-max").value || "0", 10),
                ip_cooldown_sec: parseFloat(document.getElementById("edit-key-cooldown").value || "0"),
                daily_request_limit: parseInt(document.getElementById("edit-key-daily-req").value || "0", 10),
                daily_token_limit: parseInt(document.getElementById("edit-key-daily-tok").value || "0", 10),
                ip_allowlist: document.getElementById("edit-key-ip-allowlist").value.trim(),
                expires_at: document.getElementById("edit-key-expires").value || null,
                bypass_global: document.getElementById("edit-key-bypass").checked,
            }),
        });
        const data = await res.json();
        if (!res.ok) {
            showToast(data.detail || "Failed to update limits", true);
            return;
        }
        closeEditModal();
        showToast("API key limits updated.");
        loadKeys();
    });

    document.getElementById("close-edit-modal-btn").addEventListener("click", closeEditModal);
    document.getElementById("cancel-edit-modal-btn").addEventListener("click", closeEditModal);
    editKeyModal.addEventListener("click", (e) => {
        if (e.target === editKeyModal) closeEditModal();
    });

    loadGlobalLimits();
    loadModelsForSelects();
    loadKeys();
})();
