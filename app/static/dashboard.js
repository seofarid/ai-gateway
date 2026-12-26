(() => {
    const { apiFetch } = window.FaridUI;
    const engineModeBadge = document.getElementById("engine-mode-badge");
    const livePill = document.querySelector(".live-pill");
    const dashModelsList = document.getElementById("dash-models-list");
    const dashChatsList = document.getElementById("dash-chats-list");
    const dashBackendsList = document.getElementById("dash-backends-list");
    const dashAnalyticsBox = document.getElementById("dash-analytics-box");

    let statsWs = null;
    let statsSse = null;
    let fastPollTimer = null;
    let lastStatAt = 0;
    let isShuttingDown = false;

    function setLiveLabel(text) {
        if (!livePill) return;
        livePill.textContent = "";
        const dot = document.createElement("span");
        dot.className = "live-dot";
        livePill.append(dot, document.createTextNode(` ${text}`));
    }

    function renderBackends(backends) {
        if (!dashBackendsList || !Array.isArray(backends)) return;
        dashBackendsList.textContent = "";
        if (!backends.length) {
            const empty = document.createElement("div");
            empty.className = "muted";
            empty.textContent = "No inference backends configured.";
            dashBackendsList.appendChild(empty);
            return;
        }
        for (const node of backends) {
            const row = document.createElement("div");
            row.className = "summary-row";
            const left = document.createElement("div");
            left.className = "row-actions";
            const badge = document.createElement("span");
            badge.className = node.healthy ? "status-active" : "status-paused";
            badge.textContent = node.healthy ? "Healthy" : "Down";
            const urlCode = document.createElement("code");
            urlCode.textContent = node.url;
            left.append(badge, urlCode);

            const meta = document.createElement("span");
            meta.className = "muted";
            const lat = typeof node.latency_ms === "number" ? `${node.latency_ms}ms` : "--";
            meta.textContent = `${node.inflight ?? 0} active | ${lat}`;
            row.append(left, meta);
            dashBackendsList.appendChild(row);
        }
    }

    function applyStats(data) {
        lastStatAt = Date.now();
        const s = data.system || {};
        const u = data.usage || {};
        const cpuText = typeof s.cpu_percent === "number"
            ? `${s.cpu_percent.toFixed(1)}%`
            : `Load ${s.cpu_load_1m ?? 0}`;

        document.getElementById("stat-cpu").textContent = cpuText;
        document.getElementById("stat-cores").textContent = `${s.cpu_cores ?? 1} Cores | Load ${s.cpu_load_1m ?? 0}`;
        document.getElementById("stat-ram").textContent = `${(s.ram_percent ?? 0).toFixed(1)}%`;
        document.getElementById("stat-ram-sub").textContent = `${s.ram_used_gb ?? 0} / ${s.ram_total_gb ?? 0} GB`;
        document.getElementById("stat-disk").textContent = `${s.disk_free_gb ?? 0} GB`;
        document.getElementById("stat-disk-sub").textContent = `${s.disk_percent ?? 0}% used`;
        document.getElementById("stat-reqs").textContent = `${(u.total_api_requests ?? 0).toLocaleString()} reqs`;
        document.getElementById("stat-keys").textContent = `${u.active_inflight ?? 0} live | ${u.active_keys ?? 0} Keys | ${(u.total_tokens ?? 0).toLocaleString()} tokens`;

        if (engineModeBadge && s.engine_mode) {
            engineModeBadge.textContent = s.engine_mode === "vllm"
                ? `vLLM GPU (${s.backend_nodes || 1})`
                : "Ollama CPU";
        }
        if (data.backends) renderBackends(data.backends);
    }

    async function loadStats() {
        try {
            const res = await apiFetch("/admin/stats");
            applyStats(await res.json());
        } catch { }
    }

    function stopTelemetry() {
        if (statsWs) { try { statsWs.close(); } catch { } statsWs = null; }
        if (statsSse) { try { statsSse.close(); } catch { } statsSse = null; }
        if (fastPollTimer) { clearInterval(fastPollTimer); fastPollTimer = null; }
    }

    function startFastPollFallback() {
        if (fastPollTimer || isShuttingDown) return;
        setLiveLabel("LIVE (Poll)");
        fastPollTimer = setInterval(() => {
            if (!document.hidden) loadStats();
        }, 250);
    }

    function startSseFallback() {
        if (isShuttingDown) return;
        stopTelemetry();
        const gotBefore = lastStatAt;
        statsSse = new EventSource("/admin/stats/stream");
        statsSse.onopen = () => setLiveLabel("LIVE (SSE)");
        statsSse.onmessage = (event) => {
            try { applyStats(JSON.parse(event.data)); } catch { }
        };
        statsSse.onerror = () => {
            stopTelemetry();
            startFastPollFallback();
        };
        setTimeout(() => {
            if (!isShuttingDown && statsSse && lastStatAt === gotBefore) {
                stopTelemetry();
                startFastPollFallback();
            }
        }, 2500);
    }

    function connectLiveTelemetry() {
        if (isShuttingDown || document.hidden) return;
        stopTelemetry();
        const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
        const startedAt = lastStatAt;
        try {
            statsWs = new WebSocket(`${proto}//${window.location.host}/admin/stats/ws`);
            statsWs.onopen = () => setLiveLabel("LIVE 20/s");
            statsWs.onmessage = (event) => {
                try { applyStats(JSON.parse(event.data)); } catch { }
            };
            statsWs.onerror = () => { };
            statsWs.onclose = () => {
                if (!isShuttingDown && !document.hidden) startSseFallback();
            };
            setTimeout(() => {
                if (!isShuttingDown && statsWs && statsWs.readyState !== WebSocket.OPEN && lastStatAt === startedAt) {
                    startSseFallback();
                }
            }, 2500);
        } catch {
            startSseFallback();
        }
    }

    async function loadSummaries() {
        try {
            const mRes = await apiFetch("/admin/models");
            const mData = await mRes.json();
            dashModelsList.textContent = "";
            const models = (mData.models || []).slice(0, 5);
            if (!models.length) {
                const empty = document.createElement("div");
                empty.className = "muted";
                empty.textContent = "No models installed yet.";
                dashModelsList.appendChild(empty);
            } else {
                for (const m of models) {
                    const row = document.createElement("div");
                    row.className = "summary-row";
                    const name = document.createElement("code");
                    name.textContent = m.name;
                    const sz = document.createElement("span");
                    sz.className = "muted";
                    sz.textContent = typeof m.size_gb === "number" ? `${m.size_gb} GB` : String(m.size_gb || "VRAM");
                    row.append(name, sz);
                    dashModelsList.appendChild(row);
                }
            }
        } catch { }

        try {
            const cRes = await apiFetch("/admin/conversations");
            const cData = await cRes.json();
            dashChatsList.textContent = "";
            const chats = (cData.conversations || []).slice(0, 5);
            if (!chats.length) {
                const empty = document.createElement("div");
                empty.className = "muted";
                empty.textContent = "No conversations yet.";
                dashChatsList.appendChild(empty);
            } else {
                for (const c of chats) {
                    const row = document.createElement("div");
                    row.className = "summary-row";
                    const link = document.createElement("a");
                    link.href = `/chat?id=${encodeURIComponent(c.id)}`;
                    link.className = "text-link";
                    link.textContent = c.title;
                    const mdl = document.createElement("span");
                    mdl.className = "muted";
                    mdl.textContent = c.model;
                    row.append(link, mdl);
                    dashChatsList.appendChild(row);
                }
            }
        } catch { }

        try {
            const aRes = await apiFetch("/admin/analytics?days=7");
            const aData = await aRes.json();
            dashAnalyticsBox.textContent = "";
            const daily = aData.daily || [];
            if (!daily.length) {
                const empty = document.createElement("div");
                empty.className = "muted";
                empty.textContent = "No API traffic recorded in the last 7 days.";
                dashAnalyticsBox.appendChild(empty);
            } else {
                const maxReqs = Math.max(1, ...daily.map((d) => Number(d.requests || 0)));
                for (const d of daily) {
                    const row = document.createElement("div");
                    row.className = "bar-row";
                    const lbl = document.createElement("span");
                    lbl.className = "bar-label";
                    lbl.textContent = String(d.day || "").slice(5);
                    const track = document.createElement("div");
                    track.className = "bar-track";
                    const fill = document.createElement("div");
                    fill.className = "bar-fill";
                    const pct = Math.max(4, Math.round((Number(d.requests || 0) / maxReqs) * 100));
                    fill.style.width = `${pct}%`;
                    track.appendChild(fill);
                    const val = document.createElement("span");
                    val.className = "bar-val";
                    val.textContent = `${d.requests} reqs (${Number(d.tokens || 0).toLocaleString()} tok)`;
                    row.append(lbl, track, val);
                    dashAnalyticsBox.appendChild(row);
                }
            }
        } catch { }
    }

    window.beforeFaridLogout = () => {
        isShuttingDown = true;
        stopTelemetry();
    };
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) stopTelemetry();
        else connectLiveTelemetry();
    });
    window.addEventListener("beforeunload", () => {
        isShuttingDown = true;
        stopTelemetry();
    });

    loadStats();
    connectLiveTelemetry();
    loadSummaries();
})();
