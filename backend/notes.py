# -*- coding: utf-8 -*-
"""本地课程资料/错题本检索（轻量 RAG，零依赖）。

用户把课程笔记、错题整理等放入 data/notes/（支持 .md/.txt，可含子目录），
AI 学习教练（智能体模式）即可通过 search_notes 工具按关键词检索相关段落，
把"哪里不懂问哪里"落成可用的本地知识库。

检索策略（可解释、无外部依赖）：
  · 按段落切块（约 600 字），文件名 + 标题行参与加权；
  · 分词 = 连续中英数字片段 + 中文二元组（2-gram），无需词典；
  · 得分 = 问题词在块中的命中频次 × 词长权重，取 Top-K 段落；
  · 文件列表带 30 秒 mtime 缓存，新增/修改资料自动生效。
"""
import json
import re
import threading
import time
from pathlib import Path

import config as app_config

_NOTES_DIR = app_config.DATA_DIR / "notes"
_INDEX_LOCK = threading.Lock()
_CACHE = {"mtime": 0.0, "chunks": []}
_CHUNK = 600          # 段落切块目标长度
_TOP_K = 3            # 返回段落数
_TTL = 30.0           # 文件列表缓存秒数

_SAMPLE = """# 示例 · 二次函数错题本

## 例 1 · 顶点式与配方法
题目：求 y = x² - 4x + 3 的顶点坐标与对称轴。
错因：配方时漏除常数项的一半的平方。
正解：y = (x-2)² - 1，顶点 (2, -1)，对称轴 x = 2。
要点：a>0 开口向上，顶点处取最小值。

## 例 2 · 判别式与交点个数
题目：y = x² + 2x + 5 与 x 轴有几个交点？
错因：只看 a>0 就断言有两个交点。
正解：Δ = 4 - 20 = -12 < 0，与 x 轴无交点。
要点：Δ>0 两个交点；Δ=0 相切；Δ<0 无交点。
"""


def notes_dir():
    """资料目录（首次访问时自动创建并写入示例错题本）。"""
    try:
        if not _NOTES_DIR.is_dir():
            _NOTES_DIR.mkdir(parents=True, exist_ok=True)
            (_NOTES_DIR / "示例-二次函数错题.md").write_text(_SAMPLE, encoding="utf-8")
    except Exception:
        pass
    return _NOTES_DIR


def _terms(text):
    """极简分词：连续中英数字片段 + 中文 2-gram（覆盖"顶点/判别式"等词）。"""
    out = []
    for run in re.findall(r"[0-9A-Za-z_]{2,}|[\u4e00-\u9fff]{2,}", str(text or "")):
        out.append(run.lower())
        if re.match(r"^[\u4e00-\u9fff]+$", run):
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


def _scan(force=False):
    """扫描资料目录，返回段落块列表（带 30s mtime 缓存）。"""
    now = time.time()
    with _INDEX_LOCK:
        if not force and _CACHE["chunks"] and now - _CACHE["mtime"] < _TTL:
            return _CACHE["chunks"]
        root = notes_dir()
        chunks = []
        try:
            files = sorted(root.rglob("*"))
        except Exception:
            files = []
        for f in files:
            try:
                if not f.is_file() or f.suffix.lower() not in (".md", ".txt"):
                    continue
                text = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            title = f.stem
            m = re.search(r"^#\s+(.+)$", text, re.M)
            if m:
                title = m.group(1).strip()[:60]
            # 按空行/标题行切块，超长段落再按句切
            paras = [p.strip() for p in re.split(r"\n\s*\n|^#\s+", text, flags=re.M) if p.strip()]
            buf = ""
            for para in paras:
                if buf and len(buf) + len(para) > _CHUNK:
                    chunks.append({"file": f.name, "title": title, "text": buf[:_CHUNK]})
                    buf = para
                else:
                    buf = (buf + "\n" + para).strip()
            if buf:
                chunks.append({"file": f.name, "title": title, "text": buf[:_CHUNK]})
        _CACHE["chunks"] = chunks
        _CACHE["mtime"] = now
        return chunks


def search(query, top_k=_TOP_K):
    """按关键词检索资料段落，返回 [{file, title, score, text}]；无资料/无命中返回 []。"""
    chunks = _scan()
    if not chunks:
        return []
    q_terms = [t for t in _terms(query) if len(t) >= 2]
    if not q_terms:
        return []
    q_set = set(q_terms)
    scored = []
    for c in chunks:
        c_terms = _terms(c["text"] + " " + c["title"])
        if not c_terms:
            continue
        score = 0.0
        for t in q_set:
            n = c_terms.count(t)
            if n:
                score += n * min(3.0, 1.0 + 0.5 * len(t))
        if score > 0:
            scored.append((score, c))
    scored.sort(key=lambda x: -x[0])
    return [{"file": c["file"], "title": c["title"],
             "score": round(s, 2), "text": c["text"][:400]}
            for s, c in scored[:max(1, min(5, int(top_k)))]]


def status():
    """资料库概况（模型卡片/教练状态展示用）。"""
    chunks = _scan()
    files = sorted({c["file"] for c in chunks})
    return {"dir": str(_NOTES_DIR), "files": files, "chunks": len(chunks)}


if __name__ == "__main__":
    print(json.dumps(status(), ensure_ascii=False, indent=2))
