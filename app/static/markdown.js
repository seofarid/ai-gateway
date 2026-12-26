(() => {
    function isSafeHttpUrl(rawUrl) {
        try {
            const parsed = new URL(rawUrl);
            return parsed.protocol === "http:" || parsed.protocol === "https:";
        } catch {
            return false;
        }
    }

    function appendInlineFormatted(parent, text) {
        const tokenRegex = /(`[^`]+`|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\)|\*\*[^*\n]+\*\*|\*[^*\n]+\*|https?:\/\/[^\s<>()]+)/g;
        let lastIdx = 0;
        let match;
        while ((match = tokenRegex.exec(text)) !== null) {
            if (match.index > lastIdx) {
                parent.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
            }
            const tok = match[0];
            if (tok.startsWith("`") && tok.endsWith("`")) {
                const code = document.createElement("code");
                code.className = "inline-code";
                code.textContent = tok.slice(1, -1);
                parent.appendChild(code);
            } else if (tok.startsWith("[")) {
                const mid = tok.indexOf("](");
                const label = tok.slice(1, mid);
                const url = tok.slice(mid + 2, -1);
                if (isSafeHttpUrl(url)) {
                    const a = document.createElement("a");
                    a.href = url;
                    a.target = "_blank";
                    a.rel = "noopener noreferrer";
                    a.className = "md-link";
                    a.textContent = label;
                    parent.appendChild(a);
                } else {
                    parent.appendChild(document.createTextNode(tok));
                }
            } else if (tok.startsWith("**") && tok.endsWith("**")) {
                const strong = document.createElement("strong");
                strong.textContent = tok.slice(2, -2);
                parent.appendChild(strong);
            } else if (tok.startsWith("*") && tok.endsWith("*")) {
                const em = document.createElement("em");
                em.textContent = tok.slice(1, -1);
                parent.appendChild(em);
            } else if (tok.startsWith("http://") || tok.startsWith("https://")) {
                const cleanUrl = tok.replace(/[.,;:!?)]+$/, "");
                const trailing = tok.slice(cleanUrl.length);
                if (isSafeHttpUrl(cleanUrl)) {
                    const a = document.createElement("a");
                    a.href = cleanUrl;
                    a.target = "_blank";
                    a.rel = "noopener noreferrer";
                    a.className = "md-link";
                    a.textContent = cleanUrl;
                    parent.appendChild(a);
                    if (trailing) parent.appendChild(document.createTextNode(trailing));
                } else {
                    parent.appendChild(document.createTextNode(tok));
                }
            }
            lastIdx = tokenRegex.lastIndex;
        }
        if (lastIdx < text.length) {
            parent.appendChild(document.createTextNode(text.slice(lastIdx)));
        }
    }

    function renderMarkdownProse(container, prose) {
        const lines = prose.split("\n");
        let i = 0;

        while (i < lines.length) {
            const line = lines[i];
            const trimmed = line.trim();
            if (!trimmed) { i++; continue; }

            if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
                const hr = document.createElement("hr");
                hr.className = "md-hr";
                container.appendChild(hr);
                i++;
                continue;
            }

            if (trimmed.startsWith("|") && trimmed.includes("|", 1)) {
                const tableLines = [];
                while (i < lines.length && lines[i].trim().startsWith("|")) {
                    tableLines.push(lines[i].trim());
                    i++;
                }
                const wrap = document.createElement("div");
                wrap.className = "md-table-wrap";
                const table = document.createElement("table");
                table.className = "md-table";
                let headerDone = false;
                const thead = document.createElement("thead");
                const tbody = document.createElement("tbody");

                for (const tLine of tableLines) {
                    if (/^\|[\s:-]+\|/.test(tLine) && !/[a-zA-Z0-9\u0980-\u09FF]/.test(tLine)) continue;
                    const cells = tLine.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
                    const tr = document.createElement("tr");
                    for (const cellText of cells) {
                        const cell = document.createElement(headerDone ? "td" : "th");
                        appendInlineFormatted(cell, cellText);
                        tr.appendChild(cell);
                    }
                    if (!headerDone) { thead.appendChild(tr); headerDone = true; }
                    else { tbody.appendChild(tr); }
                }
                table.append(thead, tbody);
                wrap.appendChild(table);
                container.appendChild(wrap);
                continue;
            }

            const hMatch = trimmed.match(/^#{1,4}\s+(.+)$/);
            if (hMatch) {
                const h = document.createElement("h4");
                h.className = "md-h";
                appendInlineFormatted(h, hMatch[1]);
                container.appendChild(h);
                i++;
                continue;
            }

            if (trimmed.startsWith(">")) {
                const quoteLines = [];
                while (i < lines.length && lines[i].trim().startsWith(">")) {
                    quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
                    i++;
                }
                const bq = document.createElement("blockquote");
                bq.className = "md-quote";
                quoteLines.forEach((ql, idx) => {
                    if (idx > 0) bq.appendChild(document.createElement("br"));
                    appendInlineFormatted(bq, ql);
                });
                container.appendChild(bq);
                continue;
            }

            if (/^[-*]\s+/.test(trimmed)) {
                const ul = document.createElement("ul");
                ul.className = "md-list";
                while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
                    const li = document.createElement("li");
                    appendInlineFormatted(li, lines[i].trim().replace(/^[-*]\s+/, ""));
                    ul.appendChild(li);
                    i++;
                }
                container.appendChild(ul);
                continue;
            }

            if (/^\d+\.\s+/.test(trimmed)) {
                const ol = document.createElement("ol");
                ol.className = "md-list";
                while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
                    const li = document.createElement("li");
                    appendInlineFormatted(li, lines[i].trim().replace(/^\d+\.\s+/, ""));
                    ol.appendChild(li);
                    i++;
                }
                container.appendChild(ol);
                continue;
            }

            const p = document.createElement("p");
            p.className = "msg-p";
            appendInlineFormatted(p, line);
            container.appendChild(p);
            i++;
        }
    }

    function splitThinkingAndBody(rawText, explicitReasoning = "") {
        const thoughts = [];
        if (explicitReasoning && explicitReasoning.trim()) {
            thoughts.push(explicitReasoning.trim());
        }
        let remaining = String(rawText || "");
        const closedThink = /<think>([\s\S]*?)<\/think>/gi;
        remaining = remaining.replace(closedThink, (_, inner) => {
            if (inner && inner.trim()) thoughts.push(inner.trim());
            return "";
        });
        const openIdx = remaining.search(/<think>/i);
        let isThinkingOpen = false;
        if (openIdx !== -1) {
            isThinkingOpen = true;
            const tailThought = remaining.slice(openIdx + 7).trim();
            if (tailThought) thoughts.push(tailThought);
            remaining = remaining.slice(0, openIdx);
        }
        return {
            thinkingText: thoughts.join("\n\n").trim(),
            bodyText: remaining.trim(),
            isThinkingOpen,
        };
    }

    function renderSafeContent(container, rawText, explicitReasoning = "") {
        container.textContent = "";
        const { thinkingText, bodyText, isThinkingOpen } = splitThinkingAndBody(rawText, explicitReasoning);

        if (thinkingText) {
            const details = document.createElement("details");
            details.className = "thinking-box";
            if (isThinkingOpen && !bodyText) details.open = true;
            const summary = document.createElement("summary");
            summary.textContent = isThinkingOpen && !bodyText ? "Thinking..." : "Thinking Process";
            const body = document.createElement("div");
            body.className = "thinking-body";
            renderMarkdownProse(body, thinkingText);
            details.append(summary, body);
            container.appendChild(details);
        }

        const parts = bodyText.split(/```/);
        parts.forEach((part, index) => {
            if (index % 2 === 0) {
                if (part.trim()) renderMarkdownProse(container, part);
            } else {
                const firstNewline = part.indexOf("\n");
                let lang = "code";
                let codeText = part;
                if (firstNewline !== -1) {
                    const maybeLang = part.slice(0, firstNewline).trim();
                    if (maybeLang && maybeLang.length <= 20) lang = maybeLang;
                    codeText = part.slice(firstNewline + 1);
                }

                const block = document.createElement("div");
                block.className = "code-block";

                const header = document.createElement("div");
                header.className = "code-header";

                const langLabel = document.createElement("span");
                langLabel.textContent = lang;

                const copyBtn = document.createElement("button");
                copyBtn.type = "button";
                copyBtn.className = "btn btn-small";
                copyBtn.textContent = "Copy";
                copyBtn.addEventListener("click", async () => {
                    await navigator.clipboard.writeText(codeText);
                    copyBtn.textContent = "Copied";
                    setTimeout(() => { copyBtn.textContent = "Copy"; }, 1500);
                });

                header.append(langLabel, copyBtn);

                const pre = document.createElement("pre");
                const code = document.createElement("code");
                code.textContent = codeText;
                pre.appendChild(code);

                block.append(header, pre);
                container.appendChild(block);
            }
        });
    }

    window.FaridMarkdown = { renderSafeContent, splitThinkingAndBody };
})();
