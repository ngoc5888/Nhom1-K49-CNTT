import hashlib
import json
import math
import os
import re
from flask import current_app, has_app_context
from database import execute_db, query_db
from services.ai_gateway import call_ai


def chunk_text(text, chunk_size=350, overlap=50):
    """Splits raw text into overlapping chunks."""
    words = text.split()
    chunks = []
    if not words:
        return chunks
    i = 0
    while i < len(words):
        chunk_words = words[i : i + chunk_size]
        chunks.append(" ".join(chunk_words))
        i += max(1, chunk_size - overlap)
    return chunks


def extract_keywords(text):
    """Extract normalized alphanumeric/Unicode keywords for lexical boosting."""
    words = re.findall(r"\b[a-zA-ZÀ-ỹ0-9_]{3,}\b", (text or "").lower())
    stop_words = {"cho", "các", "của", "trong", "với", "được", "những", "này", "theo", "trên", "hoặc", "và", "là", "có", "thì"}
    seen = []
    for w in words:
        if w not in stop_words and w not in seen:
            seen.append(w)
        if len(seen) >= 24:
            break
    return seen


def scrub_pii(text):
    """Mask email addresses, phone numbers, and student IDs before calling external AI providers."""
    if not text:
        return ""
    cleaned = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[EMAIL_AN]", text)
    cleaned = re.sub(r"\b0[0-9]{8,10}\b", "[SDT_AN]", cleaned)
    cleaned = re.sub(r"\bK\d{2}[A-Z]{2,6}\d{2,4}\b", "[MASV_AN]", cleaned)
    return cleaned


def compute_text_embedding(text, dims=128):
    """
    Compute a deterministic L2-normalized semantic feature-hashing vector (unigram + char trigram)
    for fast offline/SQLite cosine similarity search without external model requirements.
    """
    vec = [0.0] * dims
    tokens = re.findall(r"[a-zA-ZÀ-ỹ0-9_]{2,}", (text or "").lower())
    if not tokens:
        return vec

    features = list(tokens)
    for idx in range(len(tokens) - 1):
        features.append(f"{tokens[idx]}_{tokens[idx + 1]}")
    for tok in tokens:
        if len(tok) >= 4:
            for j in range(len(tok) - 2):
                features.append(f"#{tok[j : j + 3]}")

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h_int = int.from_bytes(digest, "little")
        bucket = h_int % dims
        sign = 1.0 if ((h_int >> 8) & 1) == 0 else -1.0
        vec[bucket] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def cosine_similarity(vec_a, vec_b):
    """Compute cosine similarity between two equal-length float vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    na = math.sqrt(sum(a * a for a in vec_a))
    nb = math.sqrt(sum(b * b for b in vec_b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _resolve_material_file_path(stored_path):
    """Resolve uploaded file safely from UPLOAD_FOLDER or legacy static/uploads."""
    if not stored_path:
        return None
    clean_rel = stored_path.lstrip("/")
    if clean_rel.startswith("static/uploads/") and has_app_context():
        candidate = os.path.abspath(os.path.join(current_app.root_path, clean_rel))
        allowed_root = os.path.abspath(os.path.join(current_app.root_path, "static", "uploads"))
        if candidate.startswith(allowed_root + os.sep) and os.path.isfile(candidate):
            return candidate
    if has_app_context() and current_app.config.get("UPLOAD_FOLDER"):
        upload_root = os.path.abspath(current_app.config["UPLOAD_FOLDER"])
        norm = os.path.normpath(clean_rel)
        if not norm.startswith("..") and not os.path.isabs(norm):
            candidate = os.path.abspath(os.path.join(upload_root, norm))
            if candidate.startswith(upload_root + os.sep) and os.path.isfile(candidate):
                return candidate
    if os.path.isfile(stored_path):
        return os.path.abspath(stored_path)
    return None


def extract_text_from_file(real_path, fallback_label=""):
    """Extract plain text from PDF, DOCX, or text/code files cleanly."""
    if not real_path or not os.path.isfile(real_path):
        return ""
    lower = real_path.lower()
    try:
        if lower.endswith(".pdf"):
            from pypdf import PdfReader

            reader = PdfReader(real_path)
            pages = [page.extract_text() or "" for page in reader.pages[:40]]
            return "\n".join(p.strip() for p in pages if p and p.strip())
        if lower.endswith(".docx"):
            from docx import Document

            doc = Document(real_path)
            parts = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
            for tbl in doc.tables:
                for row in tbl.rows:
                    cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
            return "\n".join(parts)
        if lower.endswith((".txt", ".md", ".py", ".sql", ".html", ".csv", ".json", ".xml")):
            with open(real_path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
    except Exception:
        return fallback_label
    return fallback_label


def index_material_document(material_id):
    """
    Index a course material (PDF, DOCX, text/code) into ai_document_chunks with vector embeddings.
    """
    material = query_db("SELECT * FROM materials WHERE id = ?", (material_id,), one=True)
    if not material:
        return 0

    execute_db("DELETE FROM ai_document_chunks WHERE material_id = ?", (material_id,))

    content_parts = [material["title"], material["description"] or ""]
    real_path = _resolve_material_file_path(material["file_path"])
    if real_path:
        extracted = extract_text_from_file(
            real_path,
            fallback_label=f"Tài liệu môn học: {material['title']} ({material['file_type']}).",
        )
        if extracted:
            content_parts.append(extracted)

    full_text = "\n\n".join(p for p in content_parts if p)
    chunks = chunk_text(full_text)
    if not chunks:
        chunks = [full_text]

    for idx, c in enumerate(chunks):
        kws = extract_keywords(c)
        emb = compute_text_embedding(c)
        execute_db(
            """
            INSERT INTO ai_document_chunks (material_id, course_id, chunk_index, content, keywords_json, char_count, embedding_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                material["id"],
                material["course_id"],
                idx + 1,
                c,
                json.dumps(kws, ensure_ascii=False),
                len(c),
                json.dumps(emb),
            ),
        )

    return len(chunks)


def ensure_course_materials_indexed(course_id):
    """Ensure all materials in a course have chunks and embeddings indexed."""
    mats = query_db("SELECT id FROM materials WHERE course_id = ?", (course_id,))
    for m in mats:
        row = query_db(
            "SELECT COUNT(*) as c, SUM(CASE WHEN embedding_json IS NULL THEN 1 ELSE 0 END) as missing_emb FROM ai_document_chunks WHERE material_id = ?",
            (m["id"],),
            one=True,
        )
        if row["c"] == 0 or (row["missing_emb"] or 0) > 0:
            index_material_document(m["id"])


def search_relevant_chunks(course_id, query_text, top_k=3):
    """
    Hybrid vector cosine similarity + lexical ranking strictly scoped to course_id.
    """
    ensure_course_materials_indexed(course_id)
    chunks = query_db(
        """
        SELECT adc.*, m.title as material_title, m.file_type
        FROM ai_document_chunks adc
        JOIN materials m ON adc.material_id = m.id
        WHERE adc.course_id = ?
        """,
        (course_id,),
    )

    q_vec = compute_text_embedding(query_text)
    query_kws = set(extract_keywords(query_text))
    query_words = [w for w in (query_text or "").lower().split() if len(w) > 2]
    scored = []
    for c in chunks:
        try:
            c_vec = json.loads(c["embedding_json"]) if c["embedding_json"] else compute_text_embedding(c["content"])
        except Exception:
            c_vec = compute_text_embedding(c["content"])

        cos_score = max(0.0, cosine_similarity(q_vec, c_vec))
        c_kws = set(json.loads(c["keywords_json"]) if c["keywords_json"] else [])
        lex_overlap = len(query_kws.intersection(c_kws))
        content_lower = (c["content"] or "").lower()
        for w in query_words:
            if w in content_lower:
                lex_overlap += 1.0

        total_score = cos_score * 3.0 + lex_overlap * 0.6
        scored.append((total_score, c))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item[1] for item in scored[:top_k] if item[0] > 0.15]


def query_rag_learning_assistant(user_id, role, course_id, user_question, ip="127.0.0.1"):
    """
    RAG Assistant: Enforces enrollment/ownership RBAC, performs course-scoped vector retrieval,
    scrubs PII, cites exact document sources, and logs usage quota.
    """
    if role == "student":
        enrolled = query_db(
            "SELECT id FROM enrollments WHERE course_id = ? AND student_id = ?",
            (course_id, user_id),
            one=True,
        )
        if not enrolled:
            return {
                "success": False,
                "status": "FORBIDDEN",
                "content": "Bảo mật: Bạn không có quyền truy cập vào tài liệu của lớp học phần này.",
                "sources": [],
            }
    elif role == "teacher":
        owned = query_db(
            "SELECT id FROM courses WHERE id = ? AND teacher_id = ?",
            (course_id, user_id),
            one=True,
        )
        if not owned:
            return {
                "success": False,
                "status": "FORBIDDEN",
                "content": "Bảo mật: Bạn không phụ trách lớp học phần này.",
                "sources": [],
            }

    course = query_db("SELECT name, code FROM courses WHERE id = ?", (course_id,), one=True)
    course_name = course["name"] if course else f"Môn học #{course_id}"

    matched_chunks = search_relevant_chunks(course_id, user_question, top_k=3)

    sources = []
    context_str = ""
    if matched_chunks:
        for idx, ch in enumerate(matched_chunks):
            sources.append(
                {
                    "material_title": ch["material_title"],
                    "file_type": ch["file_type"],
                    "chunk_index": ch["chunk_index"],
                    "snippet": ch["content"][:180] + ("..." if len(ch["content"]) > 180 else ""),
                }
            )
            context_str += (
                f"\n[TRÍCH DẪN NGUỒN {idx + 1}: {ch['material_title']} (Đoạn {ch['chunk_index']})]:\n"
                f"{scrub_pii(ch['content'])}\n"
            )
    else:
        context_str = "KHÔNG TÌM THẤY ĐOẠN TÀI LIỆU NÀO PHÙ HỢP TRONG LỚP HỌC PHẦN."

    system_instruction = (
        f"Bạn là Trợ lý Học tập AI thông minh cho học phần '{course_name}'. "
        "Hãy giải thích rõ ràng, chi tiết, sư phạm, khuyến khích tư duy. "
        "QUY TẮC RAG BẮT BUỘC: Trả lời dựa trên [TRÍCH DẪN NGUỒN] bên dưới và ghi rõ tên tài liệu nguồn."
    )
    sanitized_question = scrub_pii(user_question)
    full_prompt = f"TÀI LIỆU HỌC PHẦN:\n{context_str}\n\nCÂU HỎI CỦA NGƯỜI HỌC:\n{sanitized_question}"

    ai_res = call_ai(
        prompt=full_prompt,
        system_instruction=system_instruction,
        user_id=user_id,
        role=role,
        service_name="rag",
        ip=ip,
    )

    ai_res["sources"] = sources
    return ai_res
