(() => {
    let activeAudio = null;
    let activeAudioUrl = null;
    let activeSpeakBtn = null;
    let recognition = null;
    let isRecording = false;

    function stopSpeaking() {
        if (activeAudio) { activeAudio.pause(); activeAudio = null; }
        if (activeAudioUrl) { URL.revokeObjectURL(activeAudioUrl); activeAudioUrl = null; }
        if ("speechSynthesis" in window) window.speechSynthesis.cancel();
        if (activeSpeakBtn) {
            activeSpeakBtn.textContent = "Speak";
            activeSpeakBtn.disabled = false;
            activeSpeakBtn = null;
        }
    }

    function stripMarkdownForSpeech(text) {
        return text
            .replace(/<think>[\s\S]*?<\/think>/gi, " ")
            .replace(/```[\s\S]*?```/g, " ")
            .replace(/[`*_#>\[\]|~]+/g, " ")
            .replace(/\s+/g, " ")
            .trim();
    }

    function playBrowserSpeechFallback(cleanText, btn) {
        if (!("speechSynthesis" in window)) { btn.textContent = "Speak"; return; }
        const hasBengali = /[\u0980-\u09FF]/.test(cleanText);
        const voices = window.speechSynthesis.getVoices();
        const targetLang = hasBengali ? "bn" : "en";
        const matchedVoice = voices.find((v) => v.lang.toLowerCase().startsWith(targetLang));

        if (hasBengali && !matchedVoice) {
            btn.textContent = "Speak";
            alert("Server TTS unavailable and this browser has no Bengali voice installed.");
            return;
        }

        const utter = new SpeechSynthesisUtterance(cleanText.slice(0, 1500));
        if (matchedVoice) utter.voice = matchedVoice;
        utter.lang = matchedVoice ? matchedVoice.lang : (hasBengali ? "bn-BD" : "en-US");
        utter.onend = () => { if (activeSpeakBtn === btn) { btn.textContent = "Speak"; activeSpeakBtn = null; } };
        utter.onerror = () => { if (activeSpeakBtn === btn) { btn.textContent = "Speak"; activeSpeakBtn = null; } };

        activeSpeakBtn = btn;
        btn.textContent = "Stop";
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(utter);
    }

    async function speakText(rawText, btn, apiFetch) {
        if (activeSpeakBtn === btn) { stopSpeaking(); return; }
        stopSpeaking();

        const cleanText = stripMarkdownForSpeech(rawText);
        if (!cleanText) return;

        activeSpeakBtn = btn;
        btn.textContent = "Loading...";
        btn.disabled = true;

        try {
            const res = await apiFetch("/admin/tts", {
                method: "POST",
                body: JSON.stringify({ text: cleanText }),
            });
            if (!res.ok) throw new Error("TTS failed");
            const blob = await res.blob();
            if (activeSpeakBtn !== btn) return;

            activeAudioUrl = URL.createObjectURL(blob);
            activeAudio = new Audio(activeAudioUrl);
            btn.disabled = false;
            btn.textContent = "Stop";
            activeAudio.onended = () => stopSpeaking();
            activeAudio.onerror = () => stopSpeaking();
            await activeAudio.play();
        } catch {
            btn.disabled = false;
            if (activeSpeakBtn === btn) playBrowserSpeechFallback(cleanText, btn);
        }
    }

    function setupVoiceInput(micBtn, voiceLangSelect, promptInput) {
        const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (!SpeechRec) {
            micBtn.classList.add("hidden");
            voiceLangSelect.classList.add("hidden");
            return;
        }
        micBtn.addEventListener("click", () => {
            if (isRecording && recognition) { recognition.stop(); return; }
            recognition = new SpeechRec();
            recognition.lang = voiceLangSelect.value || "bn-BD";
            recognition.interimResults = false;
            isRecording = true;
            micBtn.classList.add("btn-recording");
            micBtn.textContent = "Listening...";
            recognition.onresult = (event) => {
                const transcript = event.results?.[0]?.[0]?.transcript || "";
                if (transcript) promptInput.value = promptInput.value ? `${promptInput.value} ${transcript}` : transcript;
            };
            recognition.onend = () => { isRecording = false; micBtn.classList.remove("btn-recording"); micBtn.textContent = "Mic"; };
            recognition.onerror = () => { isRecording = false; micBtn.classList.remove("btn-recording"); micBtn.textContent = "Mic"; };
            recognition.start();
        });
    }

    window.FaridVoice = { speakText, stopSpeaking, setupVoiceInput };
})();
