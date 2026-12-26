(() => {
    const { apiFetch, showToast, copyText, setCsrfToken } = window.FaridUI;
    const cdEnabled = document.getElementById("cd-enabled");
    const cdDomain = document.getElementById("cd-domain");
    const cdMode = document.getElementById("cd-mode");
    const cdEmail = document.getElementById("cd-email");
    const cdTrustMode = document.getElementById("cd-trust-mode");
    const cdTunnelBadge = document.getElementById("cd-tunnel-badge");
    const cdDnsResult = document.getElementById("cd-dns-result");
    const cdConfigBox = document.getElementById("cd-config-box");
    const presetsList = document.getElementById("presets-list");

    let domainState = {};
    let activeCdTab = "caddy";

    function renderDomainConfigPreview() {
        const domain = cdDomain.value.trim() || "ai.yourdomain.com";
        if (activeCdTab === "caddy") {
            cdConfigBox.textContent = domainState.caddy_config || `${domain} {\n    encode zstd gzip\n    reverse_proxy gateway:8000 {\n        flush_interval -1\n        header_up X-Real-IP {remote_host}\n    }\n}`;
        } else if (activeCdTab === "nginx") {
            cdConfigBox.textContent = domainState.nginx_config || "";
        } else if (activeCdTab === "apache") {
            cdConfigBox.textContent = domainState.apache_config || "";
        } else {
            cdConfigBox.textContent =
                `# 1. Point DNS A record for "${domain}" to your VPS public IP\n` +
                `# 2. Set in .env:\n` +
                `CUSTOM_DOMAIN_ENABLED=true\n` +
                `CUSTOM_DOMAIN=${domain}\n` +
                `CUSTOM_DOMAIN_MODE=caddy\n` +
                `APP_PORT=8080\n` +
                `# Optional: disable Cloudflare Quick Tunnel if using custom subdomain only:\n` +
                `CLOUDFLARE_TUNNEL_ENABLED=false\n\n` +
                `# 3. Start with built-in Caddy Auto-HTTPS (Linux/Docker):\n` +
                `docker compose -f docker-compose.yml -f docker-compose.custom-domain.yml -f docker-compose.no-tunnel.yml up -d\n\n` +
                `# Or keep Cloudflare Tunnel running alongside Custom Subdomain:\n` +
                `docker compose -f docker-compose.yml -f docker-compose.custom-domain.yml up -d`;
        }
    }

    async function loadCustomDomain() {
        try {
            const res = await apiFetch("/admin/custom-domain");
            if (!res.ok) return;
            domainState = await res.json();
            cdEnabled.checked = Boolean(domainState.enabled);
            cdDomain.value = domainState.domain || "";
            cdMode.value = domainState.mode || "caddy";
            cdEmail.value = domainState.email || "";
            cdTrustMode.value = domainState.proxy_trust_mode || "auto";

            const t = domainState.tunnel || {};
            const modeLabel = t.mode === "disabled" ? "Disabled" : (t.mode === "named" ? "Named Tunnel" : "Quick Tunnel");
            cdTunnelBadge.textContent = `Cloudflare Tunnel: ${modeLabel}`;
            renderDomainConfigPreview();
        } catch { }
    }

    async function loadServerInfo() {
        try {
            const res = await apiFetch("/admin/stats");
            const data = await res.json();
            const s = data.system || {};
            document.getElementById("srv-engine").textContent = s.engine_mode === "vllm" ? "vLLM GPU" : "Ollama";
            document.getElementById("srv-backends").textContent = String(s.backend_nodes ?? 1);
            document.getElementById("srv-cores").textContent = String(s.cpu_cores ?? 1);
            document.getElementById("srv-ram").textContent = `${s.ram_used_gb ?? 0} / ${s.ram_total_gb ?? 0} GB (${(s.ram_percent ?? 0).toFixed(1)}%)`;
            document.getElementById("srv-disk").textContent = `${s.disk_free_gb ?? 0} GB free / ${s.disk_total_gb ?? 0} GB`;
        } catch { }
    }

    async function loadPresets() {
        try {
            const res = await apiFetch("/admin/presets");
            const data = await res.json();
            presetsList.textContent = "";
            const presets = data.presets || [];
            if (!presets.length) {
                const empty = document.createElement("div");
                empty.className = "muted";
                empty.textContent = "No custom presets saved yet.";
                presetsList.appendChild(empty);
                return;
            }
            for (const p of presets) {
                const row = document.createElement("div");
                row.className = "summary-row";
                const info = document.createElement("div");
                const title = document.createElement("strong");
                title.textContent = p.name;
                const snippet = document.createElement("div");
                snippet.className = "muted";
                snippet.textContent = p.system_prompt.slice(0, 120) + (p.system_prompt.length > 120 ? "..." : "");
                info.append(title, snippet);

                const delBtn = document.createElement("button");
                delBtn.type = "button";
                delBtn.className = "btn btn-small btn-danger";
                delBtn.textContent = "Delete";
                delBtn.addEventListener("click", async () => {
                    const r = await apiFetch(`/admin/presets/${p.id}`, { method: "DELETE" });
                    if (r.ok) {
                        showToast("Preset deleted.");
                        loadPresets();
                    }
                });
                row.append(info, delBtn);
                presetsList.appendChild(row);
            }
        } catch { }
    }

    document.getElementById("password-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const res = await apiFetch("/admin/password", {
            method: "POST",
            body: JSON.stringify({
                current_password: document.getElementById("current-password").value,
                new_password: document.getElementById("new-password").value,
            }),
        });
        const data = await res.json();
        if (!res.ok) {
            showToast(data.detail || "Password update failed", true);
            return;
        }
        if (data.csrf_token && setCsrfToken) setCsrfToken(data.csrf_token);
        document.getElementById("password-form").reset();
        document.getElementById("default-pw-banner")?.classList.add("hidden");
        showToast("Password changed and old sessions invalidated.");
    });

    document.getElementById("revoke-sessions-btn").addEventListener("click", async () => {
        const res = await apiFetch("/admin/sessions/revoke", { method: "POST" });
        const data = await res.json();
        if (res.ok && data.csrf_token && setCsrfToken) setCsrfToken(data.csrf_token);
        showToast(res.ok ? (data.message || "Other sessions revoked.") : "Failed to revoke sessions.", !res.ok);
    });

    document.getElementById("download-backup-btn").addEventListener("click", () => {
        window.location.href = "/admin/backup/export";
    });

    document.getElementById("custom-domain-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const res = await apiFetch("/admin/custom-domain", {
            method: "POST",
            body: JSON.stringify({
                enabled: cdEnabled.checked,
                domain: cdDomain.value.trim(),
                mode: cdMode.value,
                email: cdEmail.value.trim(),
                proxy_trust_mode: cdTrustMode.value,
            }),
        });
        const data = await res.json();
        if (!res.ok) {
            showToast(data.detail || "Failed to save subdomain settings", true);
            return;
        }
        domainState = data;
        renderDomainConfigPreview();
        showToast(data.enabled ? `Custom subdomain saved (${data.domain}).` : "Custom subdomain disabled.");
    });

    document.getElementById("cd-check-dns-btn").addEventListener("click", async () => {
        const domain = cdDomain.value.trim();
        if (!domain) {
            showToast("Enter a subdomain hostname first.", true);
            return;
        }
        cdDnsResult.className = "alert";
        cdDnsResult.textContent = `Checking DNS & HTTPS for ${domain}...`;
        const res = await apiFetch("/admin/custom-domain/check", {
            method: "POST",
            body: JSON.stringify({ domain }),
        });
        const data = await res.json();
        if (!res.ok) {
            cdDnsResult.className = "alert alert-error";
            cdDnsResult.textContent = data.detail || "DNS check failed.";
            return;
        }
        cdDnsResult.className = data.https_ok
            ? "alert alert-success"
            : (data.resolved ? "alert alert-warn" : "alert alert-error");
        const ips = (data.public_ips || []).join(", ");
        cdDnsResult.textContent = ips ? `${data.detail} (IPs: ${ips})` : data.detail;
    });

    document.querySelectorAll(".cd-tab-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
            document.querySelectorAll(".cd-tab-btn").forEach((b) => b.classList.remove("active"));
            btn.classList.add("active");
            activeCdTab = btn.getAttribute("data-tab") || "caddy";
            renderDomainConfigPreview();
        });
    });

    document.getElementById("cd-copy-config-btn").addEventListener("click", () => {
        copyText(cdConfigBox.textContent, "Configuration copied.");
    });

    document.getElementById("default-prompt-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const val = document.getElementById("default-system-prompt").value.trim();
        const res = await apiFetch("/admin/system-prompt", {
            method: "POST",
            body: JSON.stringify({ system_prompt: val }),
        });
        showToast(res.ok ? "Default instructions saved across all devices." : "Failed to save.", !res.ok);
    });

    document.getElementById("presets-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const name = document.getElementById("preset-name-input").value.trim();
        const system_prompt = document.getElementById("preset-prompt-input").value.trim();
        const res = await apiFetch("/admin/presets", {
            method: "POST",
            body: JSON.stringify({ name, system_prompt }),
        });
        const data = await res.json();
        if (!res.ok) {
            showToast(data.detail || "Failed to save preset", true);
            return;
        }
        document.getElementById("presets-form").reset();
        showToast(`Saved preset "${data.name}".`);
        loadPresets();
    });

    loadServerInfo();
    loadCustomDomain();
    loadPresets();
})();
