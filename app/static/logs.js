(() => {
    const { apiFetch } = window.FaridUI;
    const logsTbody = document.getElementById("logs-tbody");
    const statusSelect = document.getElementById("logs-status-filter");
    const modelInput = document.getElementById("logs-model-filter");
    const summaryText = document.getElementById("logs-summary-text");
    const prevBtn = document.getElementById("logs-prev-btn");
    const nextBtn = document.getElementById("logs-next-btn");

    const PAGE_SIZE = 50;
    let offset = 0;
    let totalCount = 0;

    async function loadLogs() {
        const params = new URLSearchParams({
            limit: String(PAGE_SIZE),
            offset: String(offset),
            status_filter: statusSelect.value || "",
            model: modelInput.value.trim(),
        });
        const res = await apiFetch(`/admin/logs?${params.toString()}`);
        const data = await res.json();
        totalCount = Number(data.total || 0);
        const rows = data.logs || [];

        logsTbody.textContent = "";
        if (!rows.length) {
            const tr = document.createElement("tr");
            const td = document.createElement("td");
            td.colSpan = 8;
            td.className = "muted";
            td.textContent = "No matching API request logs found.";
            tr.appendChild(td);
            logsTbody.appendChild(tr);
        } else {
            for (const row of rows) {
                const tr = document.createElement("tr");

                const tdTime = document.createElement("td");
                tdTime.textContent = String(row.created_at || "").slice(0, 19).replace("T", " ");

                const tdKey = document.createElement("td");
                const keyName = document.createElement("div");
                keyName.textContent = row.key_name || "Key";
                const keyPre = document.createElement("code");
                keyPre.textContent = row.key_prefix || "";
                tdKey.append(keyName, keyPre);

                const tdIp = document.createElement("td");
                tdIp.textContent = row.client_ip || "unknown";

                const tdEp = document.createElement("td");
                const epCode = document.createElement("code");
                epCode.textContent = `${row.endpoint}${row.is_stream ? " (SSE)" : ""}`;
                tdEp.appendChild(epCode);

                const tdModel = document.createElement("td");
                tdModel.textContent = row.model || "";

                const tdStatus = document.createElement("td");
                const st = document.createElement("span");
                st.className = Number(row.status_code) < 400 ? "status-active" : "status-paused";
                st.textContent = String(row.status_code);
                tdStatus.appendChild(st);

                const tdLat = document.createElement("td");
                tdLat.textContent = `${row.latency_ms ?? 0} ms`;

                const tdTok = document.createElement("td");
                const totalT = Number(row.total_tokens || 0);
                tdTok.textContent = totalT > 0 ? `${totalT.toLocaleString()} (${row.prompt_tokens}+${row.completion_tokens})` : "--";

                tr.append(tdTime, tdKey, tdIp, tdEp, tdModel, tdStatus, tdLat, tdTok);
                logsTbody.appendChild(tr);
            }
        }

        const start = totalCount === 0 ? 0 : offset + 1;
        const end = Math.min(totalCount, offset + rows.length);
        summaryText.textContent = `Showing ${start}-${end} of ${totalCount} logs`;
        prevBtn.disabled = offset <= 0;
        nextBtn.disabled = offset + PAGE_SIZE >= totalCount;
    }

    function exportLogs(format) {
        const params = new URLSearchParams({
            format,
            status_filter: statusSelect.value || "",
            model: modelInput.value.trim(),
        });
        window.location.href = `/admin/logs/export?${params.toString()}`;
    }

    document.getElementById("logs-filter-form").addEventListener("submit", (e) => {
        e.preventDefault();
        offset = 0;
        loadLogs();
    });
    document.getElementById("logs-refresh-btn").addEventListener("click", loadLogs);
    prevBtn.addEventListener("click", () => {
        offset = Math.max(0, offset - PAGE_SIZE);
        loadLogs();
    });
    nextBtn.addEventListener("click", () => {
        offset += PAGE_SIZE;
        loadLogs();
    });
    document.getElementById("export-logs-csv").addEventListener("click", () => exportLogs("csv"));
    document.getElementById("export-logs-json").addEventListener("click", () => exportLogs("json"));

    loadLogs();
})();
