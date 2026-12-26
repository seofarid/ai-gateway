(() => {
    const { renderSafeContent } = window.FaridMarkdown;
    const { speakText } = window.FaridVoice;

    function createMessageRenderer(ctx) {
        const {
            messagesContainer,
            modelSelect,
            apiFetch,
            getActiveConvId,
            getIsStreaming,
            onOpenConv,
            onRegenerate,
        } = ctx;

        function startEditMessage(wrapper, msgId, originalText, bodyEl) {
            const convId = getActiveConvId();
            if (getIsStreaming() || !convId || !msgId) return;
            bodyEl.textContent = "";
            const box = document.createElement("div");
            box.className = "msg-edit-box";
            const ta = document.createElement("textarea");
            ta.rows = 3;
            ta.value = originalText;
            const btnRow = document.createElement("div");
            btnRow.className = "row-actions";

            const saveBtn = document.createElement("button");
            saveBtn.type = "button";
            saveBtn.className = "btn btn-small btn-primary";
            saveBtn.textContent = "Save & Resend";

            const cancelBtn = document.createElement("button");
            cancelBtn.type = "button";
            cancelBtn.className = "btn btn-small btn-secondary";
            cancelBtn.textContent = "Cancel";
            cancelBtn.addEventListener("click", () => renderSafeContent(bodyEl, wrapper.dataset.rawText || originalText));

            saveBtn.addEventListener("click", async () => {
                const nextText = ta.value.trim();
                if (!nextText) return;
                const r = await apiFetch(`/admin/conversations/${convId}/messages/${msgId}`, {
                    method: "PUT",
                    body: JSON.stringify({ content: nextText }),
                });
                if (!r.ok) return;
                await onOpenConv(convId);
                await onRegenerate();
            });

            btnRow.append(saveBtn, cancelBtn);
            box.append(ta, btnRow);
            bodyEl.appendChild(box);
        }

        function appendMessageBubble(role, content, opts = {}) {
            const {
                attachmentLabel = null,
                previewDataUrl = null,
                msgId = null,
                modelLabel = null,
                isLastAssistant = false,
            } = opts;

            const emptyState = messagesContainer.querySelector(".empty-chat-state");
            if (emptyState) emptyState.remove();

            const wrapper = document.createElement("div");
            wrapper.className = role === "user" ? "chat-msg msg-user" : "chat-msg msg-assistant";
            wrapper.dataset.rawText = content;
            if (msgId) wrapper.dataset.msgId = String(msgId);

            const header = document.createElement("div");
            header.className = "msg-header";

            const roleLabel = document.createElement("div");
            roleLabel.className = "msg-role";
            roleLabel.textContent = role === "user" ? "You" : (modelLabel || modelSelect.value || "Farid AI");

            const actions = document.createElement("div");
            actions.className = "msg-actions";

            const copyMsgBtn = document.createElement("button");
            copyMsgBtn.type = "button";
            copyMsgBtn.className = "btn btn-small";
            copyMsgBtn.textContent = "Copy";
            copyMsgBtn.addEventListener("click", async () => {
                await navigator.clipboard.writeText(wrapper.dataset.rawText || "");
                copyMsgBtn.textContent = "Copied";
                setTimeout(() => { copyMsgBtn.textContent = "Copy"; }, 1500);
            });
            actions.appendChild(copyMsgBtn);

            const body = document.createElement("div");
            body.className = "msg-body";

            if (role === "user" && msgId) {
                const editMsgBtn = document.createElement("button");
                editMsgBtn.type = "button";
                editMsgBtn.className = "btn btn-small";
                editMsgBtn.textContent = "Edit";
                editMsgBtn.addEventListener("click", () => startEditMessage(wrapper, msgId, wrapper.dataset.rawText || content, body));
                actions.appendChild(editMsgBtn);
            }

            if (role === "assistant") {
                const speakBtn = document.createElement("button");
                speakBtn.type = "button";
                speakBtn.className = "btn btn-small";
                speakBtn.textContent = "Speak";
                speakBtn.addEventListener("click", () => speakText(wrapper.dataset.rawText || "", speakBtn, apiFetch));
                actions.appendChild(speakBtn);

                if (isLastAssistant && getActiveConvId()) {
                    const regenBtn = document.createElement("button");
                    regenBtn.type = "button";
                    regenBtn.className = "btn btn-small";
                    regenBtn.textContent = "Regenerate";
                    regenBtn.addEventListener("click", () => onRegenerate());
                    actions.appendChild(regenBtn);
                }
            }

            const convId = getActiveConvId();
            if (msgId && convId) {
                const delMsgBtn = document.createElement("button");
                delMsgBtn.type = "button";
                delMsgBtn.className = "btn btn-small btn-danger";
                delMsgBtn.textContent = "Del";
                delMsgBtn.title = "Delete from here";
                delMsgBtn.addEventListener("click", async () => {
                    if (getIsStreaming()) return;
                    const r = await apiFetch(`/admin/conversations/${convId}/messages/${msgId}`, { method: "DELETE" });
                    if (r.ok) onOpenConv(convId);
                });
                actions.appendChild(delMsgBtn);
            }

            header.append(roleLabel, actions);
            wrapper.appendChild(header);

            if (attachmentLabel) {
                const pill = document.createElement("div");
                pill.className = "msg-attachment-pill";
                pill.textContent = `Attachment: ${attachmentLabel}`;
                wrapper.appendChild(pill);
            }

            if (previewDataUrl) {
                const img = document.createElement("img");
                img.src = previewDataUrl;
                img.className = "attachment-thumb";
                img.alt = attachmentLabel || "Uploaded preview";
                wrapper.appendChild(img);
            }

            renderSafeContent(body, content);

            const metricsEl = document.createElement("div");
            metricsEl.className = "msg-metrics hidden";

            wrapper.append(body, metricsEl);
            messagesContainer.appendChild(wrapper);
            messagesContainer.scrollTop = messagesContainer.scrollHeight;
            return { wrapper, body, metricsEl };
        }

        return { appendMessageBubble };
    }

    window.FaridChatMessages = { createMessageRenderer };
})();
