(() => {
    function createHistoryManager(ctx) {
        const {
            historyList,
            historySearchInput,
            apiFetch,
            getActiveConvId,
            onOpenConv,
            onResetNewChat,
        } = ctx;

        let allConversations = [];

        function renderHistoryList() {
            const q = (historySearchInput?.value || "").trim().toLowerCase();
            historyList.textContent = "";
            const filtered = q ? allConversations.filter((c) => c.title.toLowerCase().includes(q)) : allConversations;

            if (!filtered.length) {
                const empty = document.createElement("div");
                empty.className = "muted";
                empty.textContent = q ? "No matching chats." : "No saved chats yet.";
                historyList.appendChild(empty);
                return;
            }

            const activeId = getActiveConvId();
            for (const c of filtered) {
                const row = document.createElement("div");
                row.className = c.id === activeId ? "history-item active" : "history-item";

                const titleBtn = document.createElement("button");
                titleBtn.type = "button";
                titleBtn.className = "history-title";
                titleBtn.textContent = c.title;
                titleBtn.addEventListener("click", () => onOpenConv(c.id));

                const renBtn = document.createElement("button");
                renBtn.type = "button";
                renBtn.className = "history-rename";
                renBtn.textContent = "Edit";
                renBtn.title = "Rename conversation";
                renBtn.addEventListener("click", async (e) => {
                    e.stopPropagation();
                    const nextTitle = prompt("Rename conversation:", c.title);
                    if (!nextTitle || !nextTitle.trim()) return;
                    await apiFetch(`/admin/conversations/${c.id}/rename`, {
                        method: "POST",
                        body: JSON.stringify({ title: nextTitle.trim() }),
                    });
                    loadHistory();
                });

                const delBtn = document.createElement("button");
                delBtn.type = "button";
                delBtn.className = "history-del";
                delBtn.textContent = "x";
                delBtn.title = "Delete conversation";
                delBtn.addEventListener("click", async (e) => {
                    e.stopPropagation();
                    await apiFetch(`/admin/conversations/${c.id}`, { method: "DELETE" });
                    if (getActiveConvId() === c.id) onResetNewChat();
                    loadHistory();
                });

                row.append(titleBtn, renBtn, delBtn);
                historyList.appendChild(row);
            }
        }

        async function loadHistory() {
            const res = await apiFetch("/admin/conversations");
            const data = await res.json();
            allConversations = data.conversations || [];
            renderHistoryList();
        }

        return { renderHistoryList, loadHistory };
    }

    window.FaridChatHistory = { createHistoryManager };
})();
