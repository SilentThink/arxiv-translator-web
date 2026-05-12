#!/usr/bin/env python3
"""
arXiv Translator Web - 将 arXiv 论文翻译为中文 PDF 的在线服务
"""
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime

from flask import Flask, render_template, request, jsonify, send_file, session

# Add scripts directory to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "scripts"))
from download import download_and_extract, find_main_tex, fetch_arxiv_title, pdf_name_from_title
from compile import compile_online
from cleanup import cleanup as cleanup_workdir
from inspect_tex import scan as inspect_scan
import xml.etree.ElementTree as ET
import urllib.parse
import urllib.request

app = Flask(__name__)
app.secret_key = os.urandom(24)

# Configuration
BASE_DIR = os.path.dirname(__file__)
OUTPUT_DIR = os.path.join(BASE_DIR, "translations")
TASKS_DIR = os.path.join(BASE_DIR, "tasks")
os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(TASKS_DIR, exist_ok=True)

# AI API Configuration - defaults to mimo
AI_API_BASE = os.environ.get("AI_API_BASE", "https://token-plan-cn.xiaomimimo.com/v1")
AI_API_KEY = os.environ.get("AI_API_KEY", "tp-c1f1i5hju77lzm5esgas4wkczismtdiknvl4f516l797a68e")
AI_MODEL = os.environ.get("AI_MODEL", "mimo-v2.5")


# ── Task persistence (file-based) ──────────────────────────────────────

def _task_path(task_id):
    return os.path.join(TASKS_DIR, f"{task_id}.json")


def save_task(task):
    with open(_task_path(task["id"]), "w", encoding="utf-8") as f:
        json.dump(task, f, ensure_ascii=False, indent=2)


def load_task(task_id):
    path = _task_path(task_id)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ── AI translation ─────────────────────────────────────────────────────

def get_ai_client():
    try:
        from openai import OpenAI
        return OpenAI(base_url=AI_API_BASE, api_key=AI_API_KEY)
    except ImportError:
        return None


def ai_chat(messages, temperature=0.3, max_tokens=8000):
    """Call AI API with messages."""
    client = get_ai_client()
    if not client:
        return None
    try:
        resp = client.chat.completions.create(
            model=AI_MODEL,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return resp.choices[0].message.content
    except Exception as e:
        print(f"AI API error: {e}", file=sys.stderr)
        return None


def translate_tex_file(work_dir, tex_file, task_id):
    """
    Translate a single .tex file in-place.
    Sends the whole file to AI, preserving LaTeX structure.
    """
    file_path = os.path.join(work_dir, tex_file)
    if not os.path.exists(file_path):
        return False

    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()

    if not content.strip():
        return False

    # Split into chunks if too large (keep under ~6000 chars per chunk)
    chunks = split_tex_into_chunks(content, max_chars=5000)
    if not chunks:
        return False

    translated_chunks = []
    for i, chunk in enumerate(chunks):
        result = translate_chunk(chunk)
        translated_chunks.append(result if result else chunk)

    # Reassemble
    translated = "\n".join(translated_chunks)

    with open(file_path, "w", encoding="utf-8") as f:
        f.write(translated)

    return True


def split_tex_into_chunks(content, max_chars=5000):
    """Split LaTeX content into translatable chunks by paragraphs/sections."""
    # Split on double newlines or section boundaries
    parts = re.split(r'(\n\s*\n|\n\\(?:section|subsection|paragraph)\{)', content)

    chunks = []
    current = ""
    for part in parts:
        if len(current) + len(part) > max_chars and current:
            chunks.append(current)
            current = part
        else:
            current += part
    if current:
        chunks.append(current)

    return chunks


def translate_chunk(chunk):
    """Translate a chunk of LaTeX text."""
    # Skip chunks that are mostly commands/math
    text_content = re.sub(r'\\[A-Za-z@]+\*?(?:\[[^\]]*\])?(?:\{[^}]*\})*', '', chunk)
    text_content = re.sub(r'\$[^$]*\$', '', text_content)
    text_content = re.sub(r'[{}\\%\[\]]', '', text_content).strip()

    # If less than 30 chars of actual text, skip
    if len(text_content) < 30:
        return chunk
    # If mostly non-ASCII (already Chinese), skip
    cjk_count = sum(1 for c in text_content if '\u4e00' <= c <= '\u9fff')
    if cjk_count > len(text_content) * 0.3:
        return chunk

    prompt = """你是专业的学术论文翻译助手。将以下 LaTeX 片段翻译为中文。

严格规则：
1. 保留所有 LaTeX 命令、数学公式、\\cite{}、\\ref{}、\\label{}、\\includegraphics{} 原样不动
2. 保留人名、机构名、模型名、数据集名不翻译
3. 保留学术术语如 Transformer、Attention、Softmax、Token、Embedding 等不翻译
4. 只翻译英文自然语言叙述部分
5. 保持 LaTeX 结构完整，不要添加或删除任何命令
6. 不要添加解释，直接输出翻译后的 LaTeX

原文：
""" + chunk

    result = ai_chat([
        {"role": "system", "content": "你是专业的学术论文 LaTeX 翻译助手。只输出翻译后的 LaTeX，不要加任何解释。"},
        {"role": "user", "content": prompt}
    ])

    return result if result else chunk


def process_paper(task_id, paper_id, translate_full=False):
    """Main processing pipeline."""
    task = load_task(task_id)
    if not task:
        return

    work_dir = os.path.join(OUTPUT_DIR, ".tmp_arxiv", paper_id)

    try:
        # Step 1: Download
        task["status"] = "downloading"
        task["status_text"] = "正在下载论文源码..."
        task["progress"] = 5
        save_task(task)

        tex_files = download_and_extract(paper_id, work_dir)
        rel_path, _ = find_main_tex(work_dir, tex_files)
        rel_path = rel_path.replace("\\", "/")
        fallback = os.path.splitext(os.path.basename(rel_path))[0]
        pdf_name = pdf_name_from_title(fetch_arxiv_title(paper_id), fallback)

        task["pdf_name"] = pdf_name
        task["main_tex"] = rel_path
        task["work_dir"] = os.path.abspath(work_dir)
        task["progress"] = 15
        task["status_text"] = f"论文: {pdf_name}"
        save_task(task)

        # Step 2: Collect all tex files to translate
        task["status"] = "translating"
        task["status_text"] = "AI 翻译中..."
        task["progress"] = 20
        save_task(task)

        # Find all included tex files
        input_re = re.compile(r"\\(?:input|include)\{([^}]+)\}")
        main_path = os.path.join(work_dir, rel_path)
        with open(main_path, "r", encoding="utf-8", errors="ignore") as f:
            main_content = f.read()

        all_files = [rel_path]
        for m in input_re.finditer(main_content):
            inc = m.group(1)
            if not inc.endswith(".tex"):
                inc += ".tex"
            inc_path = os.path.join(work_dir, inc)
            if os.path.exists(inc_path):
                all_files.append(inc)

        # Translate each file
        total = len(all_files)
        for idx, tex_file in enumerate(all_files):
            task["status_text"] = f"翻译中: {tex_file} ({idx+1}/{total})"
            task["progress"] = 20 + int(50 * idx / total)
            save_task(task)
            translate_tex_file(work_dir, tex_file, task_id)

        # Translate title in main file
        with open(main_path, "r", encoding="utf-8", errors="ignore") as f:
            main_content = f.read()
        title_match = re.search(r"\\title\{(.+?)\}", main_content)
        if title_match:
            title_en = title_match.group(1)
            title_zh = ai_chat([
                {"role": "system", "content": "将学术论文标题翻译为中文，只输出翻译结果。"},
                {"role": "user", "content": title_en}
            ])
            if title_zh:
                title_zh = title_zh.strip().strip('"').strip("'")
                main_content = main_content.replace(title_match.group(0), f"\\title{{{title_zh}}}", 1)
                with open(main_path, "w", encoding="utf-8") as f:
                    f.write(main_content)

        task["progress"] = 75
        task["status_text"] = "翻译完成，检查中..."
        save_task(task)

        # Step 3: Inspect
        scope = "full" if translate_full else "body"
        suspects = inspect_scan(work_dir, rel_path, scope)
        task["suspect_count"] = len(suspects)
        task["progress"] = 80
        save_task(task)

        # Step 4: Compile
        task["status"] = "compiling"
        task["status_text"] = "正在编译 PDF..."
        task["progress"] = 85
        save_task(task)

        output_pdf = os.path.join(OUTPUT_DIR, f"{task_id}.pdf")
        compile_online(work_dir, rel_path, output_pdf)

        task["output_pdf"] = output_pdf
        task["progress"] = 100
        task["status"] = "done"
        task["status_text"] = "翻译完成！"
        task["completed_at"] = datetime.now().isoformat()
        save_task(task)

        # Cleanup
        try:
            cleanup_workdir(OUTPUT_DIR)
        except Exception:
            pass

    except Exception as e:
        task["status"] = "error"
        task["status_text"] = f"错误: {str(e)}"
        task["error"] = str(e)
        save_task(task)
        import traceback
        traceback.print_exc()


# ── arXiv search ────────────────────────────────────────────────────────

def search_arxiv(query, max_results=5):
    """Search by paper title. Try Semantic Scholar first (reliable), fallback to arXiv."""
    results = _search_semantic_scholar(query, max_results)
    if not results:
        results = _search_arxiv_api(query, max_results)
    return results


def _search_semantic_scholar(query, max_results=5):
    """Search via Semantic Scholar API (reliable, no rate limit)."""
    params = urllib.parse.urlencode({
        "query": query,
        "limit": max_results,
        "fields": "title,authors,year,externalIds,abstract",
    })
    url = f"https://api.semanticscholar.org/graph/v1/paper/search?{params}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "arxiv-translator-web/1.0"
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"Semantic Scholar error: {e}", file=sys.stderr)
        return []
    results = []
    for paper in data.get("data", []):
        title = paper.get("title", "")
        if not title:
            continue
        arxiv_id = None
        ext_ids = paper.get("externalIds", {})
        if ext_ids:
            arxiv_id = ext_ids.get("ArXiv")
        authors_list = [a.get("name", "") for a in paper.get("authors", [])]
        year = paper.get("year", "")
        abstract = (paper.get("abstract") or "")[:300]
        results.append({
            "id": arxiv_id or "",
            "title": title,
            "authors": authors_list[:5],
            "summary": abstract,
            "published": str(year) if year else "",
            "url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "",
        })
    return results


def _search_arxiv_api(query, max_results=5):
    """Fallback: arXiv API search."""
    _ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
    params = urllib.parse.urlencode({
        "search_query": f"ti:{query}",
        "start": 0,
        "max_results": max_results,
        "sortBy": "relevance",
        "sortOrder": "descending",
    })
    url = f"https://arxiv.org/api/query?{params}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "arxiv-translator-web/1.0 (+https://arxiv.org/help/api/user-manual)"
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
    except Exception:
        return []
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []
    results = []
    for entry in root.findall("atom:entry", _ATOM_NS):
        title_el = entry.find("atom:title", _ATOM_NS)
        id_el = entry.find("atom:id", _ATOM_NS)
        published_el = entry.find("atom:published", _ATOM_NS)
        summary_el = entry.find("atom:summary", _ATOM_NS)
        authors = []
        for a in entry.findall("atom:author", _ATOM_NS):
            n = a.find("atom:name", _ATOM_NS)
            if n is not None:
                authors.append(n.text.strip())
        if title_el is None or id_el is None:
            continue
        title = " ".join(title_el.itertext()).strip()
        title = re.sub(r"\s+", " ", title)
        arxiv_url = id_el.text.strip()
        m = re.search(r"/(\d+\.\d+)", arxiv_url)
        pid = m.group(1) if m else ""
        summary = ""
        if summary_el is not None:
            summary = " ".join(summary_el.itertext()).strip()[:300]
        published = published_el.text[:10] if published_el is not None else ""
        results.append({
            "id": pid, "title": title, "authors": authors[:5],
            "summary": summary, "published": published,
            "url": f"https://arxiv.org/abs/{pid}" if pid else "",
        })
    return results


# ── Routes ──────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/search")
def api_search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"error": "请输入搜索关键词"}), 400
    results = search_arxiv(query)
    return jsonify({"results": results})


@app.route("/api/translate", methods=["POST"])
def api_translate():
    data = request.json
    paper_input = data.get("paper_id", "").strip()
    translate_full = data.get("translate_full", False)

    if not paper_input:
        return jsonify({"error": "请输入论文 ID 或 arXiv 链接"}), 400

    paper_id = paper_input
    url_match = re.search(r"arxiv\.org/(?:abs|pdf)/(\d+\.\d+)", paper_input)
    if url_match:
        paper_id = url_match.group(1)
    paper_id = re.sub(r"v\d+$", "", paper_id)

    task_id = str(uuid.uuid4())[:8]
    task = {
        "id": task_id,
        "paper_id": paper_id,
        "status": "queued",
        "status_text": "排队中...",
        "progress": 0,
        "created_at": datetime.now().isoformat(),
    }
    save_task(task)

    thread = threading.Thread(
        target=process_paper,
        args=(task_id, paper_id, translate_full),
        daemon=True,
    )
    thread.start()

    return jsonify({"task_id": task_id})


@app.route("/api/status/<task_id>")
def api_status(task_id):
    task = load_task(task_id)
    if not task:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify(task)


@app.route("/api/download/<task_id>")
def api_download(task_id):
    task = load_task(task_id)
    if not task or task.get("status") != "done":
        return jsonify({"error": "PDF 未就绪"}), 404
    pdf_path = task.get("output_pdf", "")
    if not os.path.exists(pdf_path):
        return jsonify({"error": "PDF 文件不存在"}), 404
    return send_file(
        pdf_path,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"{task.get('pdf_name', task['paper_id'])}.pdf",
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=True)
