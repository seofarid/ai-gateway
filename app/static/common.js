(() => {
    let csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";

    function setCsrfToken(nextToken) {
        if (!nextToken) return;
        csrfToken = nextToken;
        const meta = document.querySelector('meta[name="csrf-token"]');
        if (meta) meta.setAttribute("content", nextToken);
        if (window.FaridUI) window.FaridUI.csrfToken = nextToken;
    }

    function showToast(message, isError = false) {
        const toastEl = document.getElementById("toast");
        if (!toastEl) {
            alert(message);
            return;
        }
        toastEl.textContent = message;
        toastEl.className = isError ? "alert alert-error" : "alert alert-success";
        clearTimeout(toastEl._hideTimer);
        toastEl._hideTimer = setTimeout(() => {
            toastEl.className = "alert hidden";
        }, 4500);
    }

    async function apiFetch(url, options = {}) {
        const headers = { ...(options.headers || {}) };
        if (options.method && options.method !== "GET") {
            headers["X-CSRF-Token"] = csrfToken;
        }
        if (options.body && !(options.body instanceof FormData)) {
            headers["Content-Type"] = "application/json";
        }
        const res = await fetch(url, { ...options, headers });
        if (res.status === 401) {
            window.location.href = "/login";
            throw new Error("Unauthorized");
        }
        return res;
    }

    async function copyText(text, successMsg = "Copied to clipboard.") {
        await navigator.clipboard.writeText(text);
        showToast(successMsg);
    }

    const logoutBtn = document.getElementById("logout-btn");
    if (logoutBtn) {
        logoutBtn.addEventListener("click", async () => {
            if (typeof window.beforeFaridLogout === "function") {
                window.beforeFaridLogout();
            }
            await apiFetch("/logout", { method: "POST" });
            window.location.href = "/login";
        });
    }

    window.FaridUI = { csrfToken, setCsrfToken, apiFetch, showToast, copyText };
})();