(() => {
    const { apiFetch, copyText } = window.FaridUI;
    const apiBaseUrlEl = document.getElementById("api-base-url");
    const tutorialKeyInput = document.getElementById("tutorial-key-input");
    const tutorialModelSelect = document.getElementById("tutorial-model-select");
    const tutorialCodeBox = document.getElementById("tutorial-code-box");
    let activeLang = "curl";

    apiBaseUrlEl.textContent = `${window.location.origin}/v1`;

    function renderCode() {
        const base = window.location.origin;
        const model = tutorialModelSelect.value || "gemma4:e2b-it-qat";
        const key = tutorialKeyInput.value.trim() || "YOUR_FARID_API_KEY";

        if (activeLang === "curl") {
            tutorialCodeBox.textContent =
                `curl -X POST "${base}/v1/chat/completions" \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer ${key}" \\
  -d '{
    "model": "${model}",
    "messages": [
      {"role": "system", "content": "You are Farid AI Assistant."},
      {"role": "user", "content": "Explain Laravel queues briefly."}
    ],
    "temperature": 0.7,
    "stream": false
  }'`;
        } else if (activeLang === "laravel") {
            tutorialCodeBox.textContent =
                `use Illuminate\\Support\\Facades\\Http;

$response = Http::withToken('${key}')
    ->timeout(120)
    ->post('${base}/v1/chat/completions', [
        'model' => '${model}',
        'messages' => [
            ['role' => 'system', 'content' => 'You are Farid AI Assistant.'],
            ['role' => 'user', 'content' => 'Write a clean Laravel API controller example.'],
        ],
        'temperature' => 0.7,
        'stream' => false,
    ]);

$reply = $response->json('choices.0.message.content');`;
        } else if (activeLang === "python") {
            tutorialCodeBox.textContent =
                `# pip install openai
from openai import OpenAI

client = OpenAI(base_url="${base}/v1", api_key="${key}")

stream = client.chat.completions.create(
    model="${model}",
    messages=[
        {"role": "system", "content": "You are Farid AI Assistant."},
        {"role": "user", "content": "Hello Gemma 4!"}
    ],
    stream=True,
)

for chunk in stream:
    print(chunk.choices[0].delta.content or "", end="", flush=True)`;
        } else if (activeLang === "javascript") {
            tutorialCodeBox.textContent =
                `const res = await fetch("${base}/v1/chat/completions", {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "Authorization": "Bearer ${key}"
  },
  body: JSON.stringify({
    model: "${model}",
    messages: [
      { role: "system", content: "You are Farid AI Assistant." },
      { role: "user", content: "Hello Gemma 4!" }
    ],
    stream: false
  })
});

const data = await res.json();
console.log(data.choices[0].message.content);`;
        } else if (activeLang === "vision") {
            tutorialCodeBox.textContent =
                `import base64
from openai import OpenAI

with open("photo.jpg", "rb") as f:
    b64 = base64.b64encode(f.read()).decode("ascii")

client = OpenAI(base_url="${base}/v1", api_key="${key}")

res = client.chat.completions.create(
    model="${model}",
    messages=[
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "What is inside this image? Reply in Bengali."},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
            ]
        }
    ]
)

print(res.choices[0].message.content)`;
        } else if (activeLang === "embeddings") {
            tutorialCodeBox.textContent =
                `from openai import OpenAI

client = OpenAI(base_url="${base}/v1", api_key="${key}")

res = client.embeddings.create(
    model="${model}",
    input="Self-hosted AI gateway for RAG applications"
)

print(len(res.data[0].embedding))`;
        } else if (activeLang === "completions") {
            tutorialCodeBox.textContent =
                `curl -X POST "${base}/v1/completions" \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer ${key}" \\
  -d '{
    "model": "${model}",
    "prompt": "def fibonacci(n):",
    "max_tokens": 128,
    "temperature": 0.2
  }'`;
        }
    }

    async function loadModels() {
        const res = await apiFetch("/admin/models");
        const data = await res.json();
        tutorialModelSelect.textContent = "";
        const models = data.models || [];
        if (!models.length) {
            const opt = document.createElement("option");
            opt.value = "gemma4:e2b-it-qat";
            opt.textContent = "gemma4:e2b-it-qat (not installed)";
            tutorialModelSelect.appendChild(opt);
        } else {
            for (const m of models) {
                const opt = document.createElement("option");
                opt.value = m.name;
                opt.textContent = m.name;
                tutorialModelSelect.appendChild(opt);
            }
        }
        renderCode();
    }

    document.querySelectorAll(".tab-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
            document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
            btn.classList.add("active");
            activeLang = btn.getAttribute("data-lang") || "curl";
            renderCode();
        });
    });

    tutorialKeyInput.addEventListener("input", renderCode);
    tutorialModelSelect.addEventListener("change", renderCode);
    document.getElementById("copy-tutorial-btn").addEventListener("click", () => {
        copyText(tutorialCodeBox.textContent, "Code snippet copied.");
    });

    renderCode();
    loadModels();
})();
