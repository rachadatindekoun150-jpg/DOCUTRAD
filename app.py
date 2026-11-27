"""DOCUTRAD - Traducteur de documents gratuit (Flask). Lancer : python app.py"""
import os, io, re, json, time, base64, zipfile, html
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import requests
from flask import Flask, request, Response, render_template, jsonify
from langdetect import detect as ld
from pypdf import PdfReader
from docx import Document

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 Mo
LT_URL = os.getenv("LIBRETRANSLATE_URL", "").rstrip("/")
LT_KEY = os.getenv("LIBRETRANSLATE_KEY", "")
MM_MAIL = os.getenv("MYMEMORY_EMAIL", "")
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
hits = defaultdict(list)

def detect(text):
    try:
        c = ld(text[:3000]).split("-")[0]
        return c
    except Exception:
        return "en"

def mm(l): return "zh-CN" if l == "zh" else l

def one(q, src, tgt):
    if LT_URL:
        r = requests.post(LT_URL + "/translate", timeout=60,
            json={"q": q, "source": src, "target": tgt, "api_key": LT_KEY or None})
        j = r.json()
        if not r.ok: raise RuntimeError(j.get("error", "LibreTranslate indisponible"))
        return j["translatedText"]
    p = {"q": q, "langpair": f"{mm(src)}|{mm(tgt)}"}
    if MM_MAIL: p["de"] = MM_MAIL
    j = requests.get("https://api.mymemory.translated.net/get", params=p, timeout=30).json()
    if str(j.get("responseStatus")) != "200":
        raise RuntimeError(j.get("responseDetails") or "Quota de traduction atteint")
    return j["responseData"]["translatedText"]

def chunks(t, mx=450):
    out, cur = [], ""
    for s in re.split(r"(?<=[.!?。؟\n])\s*", t):
        if cur and len(cur) + len(s) > mx: out.append(cur); cur = ""
        if len(s) > mx: out += [s[i:i+mx] for i in range(0, len(s), mx)]
        elif s: cur += (" " if cur else "") + s
    if cur: out.append(cur)
    return out

def tr(text, src, tgt):
    if not text.strip() or src == tgt: return text
    return " ".join(one(c, src, tgt) for c in chunks(text))

def tr_many(items, src, tgt):
    """Générateur : yield (index, texte traduit) au fur et à mesure."""
    with ThreadPoolExecutor(4) as ex:
        for i, r in enumerate(ex.map(lambda t: tr(t, src, tgt), items)):
            yield i, r

def process(data, name, src, tgt):
    ext = name.rsplit(".", 1)[-1].lower()
    if ext == "docx":  # traduction en place du XML -> mise en page conservée
        zin = zipfile.ZipFile(io.BytesIO(data))
        xml = zin.read("word/document.xml").decode("utf8")
        para_re = re.compile(r"<w:p[ >].*?</w:p>", re.S)
        t_re = re.compile(r"(<w:t(?:\s[^>]*)?>)(.*?)(</w:t>)", re.S)
        paras = para_re.findall(xml)
        texts = [html.unescape("".join(m[1] for m in t_re.findall(p))) for p in paras]
        if src == "auto": src = detect(" ".join(texts))
        res = [""] * len(texts)
        for i, r in tr_many(texts, src, tgt):
            res[i] = r
            yield {"p": (i + 1) / len(texts)}
        idx = iter(range(len(paras)))
        def fix(m):
            i, first = next(idx), [True]
            if not texts[i].strip(): return m.group(0)
            def rt(mm_):
                if first[0]:
                    first[0] = False
                    return f'<w:t xml:space="preserve">{html.escape(res[i], quote=False)}</w:t>'
                return mm_.group(1) + mm_.group(3)
            return t_re.sub(rt, m.group(0))
        new_xml = para_re.sub(fix, xml)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for it in zin.infolist():
                zout.writestr(it, new_xml.encode("utf8") if it.filename == "word/document.xml" else zin.read(it.filename))
        yield {"done": {"text": "\n".join(res), "ext": "docx", "mime": DOCX_MIME,
                        "data": base64.b64encode(out.getvalue()).decode(), "detected": src}}
        return
    if ext == "txt": raw = data.decode("utf8", errors="replace")
    elif ext == "pdf":
        raw = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
        if not raw.strip(): raise RuntimeError("PDF sans texte (scan/image) : OCR non supporté")
    else: raise RuntimeError("Format non supporté (PDF, DOCX, TXT)")
    lines = raw.split("\n")
    if src == "auto": src = detect(raw)
    res = [""] * len(lines)
    for i, r in tr_many(lines, src, tgt):
        res[i] = r
        yield {"p": (i + 1) / len(lines)}
    text = "\n".join(res)
    if ext == "txt":
        payload = {"ext": "txt", "mime": "text/plain", "data": base64.b64encode(text.encode()).decode()}
    else:  # PDF -> DOCX
        d = Document()
        for l in res: d.add_paragraph(l)
        b = io.BytesIO(); d.save(b)
        payload = {"ext": "docx", "mime": DOCX_MIME, "data": base64.b64encode(b.getvalue()).decode()}
    yield {"done": {"text": text, "detected": src, **payload}}

@app.route("/")
def index(): return render_template("index.html")

@app.post("/api/translate")
def api_translate():
    ip, now = request.remote_addr, time.time()
    hits[ip] = [t for t in hits[ip] if now - t < 600]
    if len(hits[ip]) >= 10: return jsonify(error="Trop de requêtes, réessayez dans quelques minutes."), 429
    hits[ip].append(now)
    f = request.files.get("file")
    if not f: return jsonify(error="Aucun fichier"), 400
    data = f.read()  # en mémoire uniquement : jamais écrit sur disque
    name, src, tgt = f.filename, request.form.get("src", "auto"), request.form.get("tgt", "en")
    base = name.rsplit(".", 1)[0]
    def gen():
        try:
            for m in process(data, name, src, tgt):
                if "done" in m: m["name"] = base
                yield json.dumps(m) + "\n"
        except Exception as e:
            yield json.dumps({"error": str(e)}) + "\n"
    return Response(gen(), mimetype="application/x-ndjson", headers={"Cache-Control": "no-store"})

@app.errorhandler(413)
def too_big(_): return jsonify(error="Fichier trop lourd (10 Mo max)"), 413

if __name__ == "__main__":
    app.run(debug=True, port=5000)
