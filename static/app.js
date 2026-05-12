// arXiv Translator Web - Frontend JS

let currentTaskId = null;
let pollInterval = null;
let searchTimeout = null;

const paperInput = document.getElementById("paperInput");

// ── Init: restore task from URL hash ──────────────────────────────
window.addEventListener("load", () => {
    const hash = window.location.hash.slice(1);
    if (hash && /^[a-f0-9]{8}$/.test(hash)) {
        currentTaskId = hash;
        restoreTask(hash);
    }
    paperInput.focus();
});

function restoreTask(taskId) {
    fetch(`/api/status/${taskId}`)
        .then(res => res.json())
        .then(data => {
            if (data.error) {
                window.location.hash = "";
                return;
            }
            if (data.status === "done") {
                showResult(data);
            } else if (data.status === "error") {
                showError(data.error || "翻译失败");
            } else {
                // Still in progress
                showSection("progressSection");
                updateProgress(data);
                startPolling();
            }
        })
        .catch(() => {
            window.location.hash = "";
        });
}

// ── Input handling ────────────────────────────────────────────────
paperInput.addEventListener("input", () => {
    clearTimeout(searchTimeout);
    const val = paperInput.value.trim();

    if (isArxivIdOrUrl(val)) {
        hideSearchResults();
        return;
    }

    if (val.length >= 3) {
        searchTimeout = setTimeout(() => searchPapers(val), 600);
    } else {
        hideSearchResults();
    }
});

paperInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
        if (document.getElementById("searchResults").style.display !== "none") {
            return;
        }
        handleSubmit();
    }
});

function isArxivIdOrUrl(val) {
    return /arxiv\.org/.test(val) || /^\d{4}\.\d{4,5}(v\d+)?$/.test(val);
}

// ── Search ────────────────────────────────────────────────────────
function searchPapers(query) {
    const container = document.getElementById("searchResults");
    const list = document.getElementById("searchList");
    list.innerHTML = '<div class="search-loading">🔍 搜索中...</div>';
    container.style.display = "block";

    fetch(`/api/search?q=${encodeURIComponent(query)}`)
        .then(res => res.json())
        .then(data => {
            if (data.error || !data.results || data.results.length === 0) {
                list.innerHTML = '<div class="search-empty">未找到相关论文，请尝试其他关键词</div>';
                return;
            }
            showSearchResults(data.results);
        })
        .catch(() => {
            list.innerHTML = '<div class="search-empty">搜索出错，请重试</div>';
        });
}

function showSearchResults(results) {
    const list = document.getElementById("searchList");

    list.innerHTML = results.map(paper => `
        <div class="search-item" onclick="selectPaper('${paper.id}')">
            <div class="search-item-title">${escapeHtml(paper.title)}</div>
            <div class="search-item-meta">
                ${paper.authors.length > 0 ? '<span>👤 ' + escapeHtml(paper.authors.join(', ')) + '</span>' : ''}
                ${paper.published ? '<span>📅 ' + paper.published + '</span>' : ''}
                <span>📎 ${paper.id}</span>
            </div>
            ${paper.summary ? '<div class="search-item-summary">' + escapeHtml(paper.summary) + '</div>' : ''}
        </div>
    `).join('');

    document.getElementById("searchResults").style.display = "block";
}

function hideSearchResults() {
    document.getElementById("searchResults").style.display = "none";
}

function selectPaper(paperId) {
    paperInput.value = paperId;
    hideSearchResults();
    startTranslation(paperId);
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

// ── Translation ───────────────────────────────────────────────────
function handleSubmit() {
    const val = paperInput.value.trim();
    if (!val) {
        alert("请输入论文链接、ID 或论文名称");
        return;
    }

    if (!isArxivIdOrUrl(val)) {
        searchPapers(val);
        return;
    }

    startTranslation(val);
}

function startTranslation(paperId) {
    if (!paperId) paperId = paperInput.value.trim();

    const translateFull = document.getElementById("translateFull").checked;
    const btn = document.getElementById("translateBtn");

    btn.disabled = true;
    btn.querySelector(".btn-text").style.display = "none";
    btn.querySelector(".btn-loading").style.display = "inline";

    showSection("progressSection");
    hideSection("resultSection");
    hideSection("errorSection");
    hideSearchResults();
    resetSteps();

    fetch("/api/translate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
            paper_id: paperId,
            translate_full: translateFull,
        }),
    })
    .then(res => res.json())
    .then(data => {
        if (data.error) {
            showError(data.error);
            return;
        }
        currentTaskId = data.task_id;
        window.location.hash = data.task_id;  // persist in URL
        startPolling();
    })
    .catch(() => showError("网络错误，请重试"));
}

// ── Polling ───────────────────────────────────────────────────────
function startPolling() {
    if (pollInterval) clearInterval(pollInterval);
    pollInterval = setInterval(pollStatus, 2000);
    pollStatus();
}

function pollStatus() {
    if (!currentTaskId) return;

    fetch(`/api/status/${currentTaskId}`)
        .then(res => res.json())
        .then(data => {
            if (data.error) {
                showError(data.error);
                stopPolling();
                return;
            }
            updateProgress(data);
            if (data.status === "done") {
                stopPolling();
                showResult(data);
            } else if (data.status === "error") {
                stopPolling();
                showError(data.error || "翻译失败");
            }
        })
        .catch(() => {});
}

function stopPolling() {
    if (pollInterval) {
        clearInterval(pollInterval);
        pollInterval = null;
    }
    resetButton();
}

// ── UI updates ────────────────────────────────────────────────────
function updateProgress(data) {
    const progress = data.progress || 0;
    document.getElementById("progressFill").style.width = `${progress}%`;
    document.getElementById("progressPercent").textContent = `${progress}%`;
    document.getElementById("statusText").textContent = data.status_text || "处理中...";

    const status = data.status;
    setStep("step1", ["translating", "compiling", "done"].includes(status));
    setStep("step2", ["translating", "compiling", "done"].includes(status));
    setStep("step3", ["compiling", "done"].includes(status));
    setStep("step4", status === "done");

    document.querySelectorAll(".step").forEach(el => el.classList.remove("active"));
    if (status === "downloading") document.getElementById("step1").classList.add("active");
    else if (status === "translating") document.getElementById("step2").classList.add("active");
    else if (status === "compiling") document.getElementById("step3").classList.add("active");
}

function setStep(id, done) {
    const el = document.getElementById(id);
    el.classList.toggle("done", done);
}

function resetSteps() {
    ["step1", "step2", "step3", "step4"].forEach(id => {
        const el = document.getElementById(id);
        el.classList.remove("done", "active");
    });
}

function showResult(data) {
    hideSection("progressSection");
    showSection("resultSection");
    document.getElementById("resultPaperName").textContent = data.pdf_name || data.paper_id;
    document.getElementById("downloadBtn").href = `/api/download/${currentTaskId}`;
}

function showError(message) {
    hideSection("progressSection");
    showSection("errorSection");
    document.getElementById("errorText").textContent = message;
    resetButton();
}

function resetButton() {
    const btn = document.getElementById("translateBtn");
    btn.disabled = false;
    btn.querySelector(".btn-text").style.display = "inline";
    btn.querySelector(".btn-loading").style.display = "none";
}

function resetUI() {
    hideSection("progressSection");
    hideSection("resultSection");
    hideSection("errorSection");
    hideSearchResults();
    resetButton();
    resetSteps();
    currentTaskId = null;
    window.location.hash = "";
    paperInput.value = "";
    paperInput.focus();
}

function showSection(id) {
    document.getElementById(id).style.display = "block";
}

function hideSection(id) {
    document.getElementById(id).style.display = "none";
}
