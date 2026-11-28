"""DOCUTRAD - Traducteur de documents (Flask) avec plusieurs moteurs de traduction.

Les moteurs sont essayés dans l'ordre ; si l'un échoue (quota, panne, langue non
gérée), le suivant prend automatiquement le relais.
Lancer en local : python app.py
"""
import os, io, re, json, time, base64, zipfile, html, threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import requests
from flask import Flask, request, Response, render_template, jsonify
from werkzeug.middleware.proxy_fix import ProxyFix
from langdetect import detect as ld
from pypdf import PdfReader
from docx import Document

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 Mo
# Derrière Render (proxy) : récupère la vraie IP du visiteur au lieu de celle du proxy
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)

LT_URL = os.getenv("LIBRETRANSLATE_URL", "").rstrip("/")
LT_KEY = os.getenv("LIBRETRANSLATE_KEY", "")
DEEPL_KEY = os.getenv("DEEPL_API_KEY", "")
GOOGLE_KEY = os.getenv("GOOGLE_API_KEY", "")
MM_MAIL = os.getenv("MYMEMORY_EMAIL", "")
# Validation Google Search Console : coller ici la balise <meta ...> complète (ou seulement sa valeur)
_gv = os.getenv("GOOGLE_SITE_VERIFICATION", "").strip()
_m = re.search(r'content\s*=\s*["\']([^"\']+)["\']', _gv)
GOOGLE_VERIF = _m.group(1) if _m else _gv
ORDER = [n.strip() for n in os.getenv("ENGINES_ORDER", "libretranslate,deepl,google,mymemory").split(",") if n.strip()]
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
hits = defaultdict(list)


# ----------------------------------------------------------------------------
# Moteurs de traduction
# ----------------------------------------------------------------------------
class QuotaError(RuntimeError):
    """Quota dépassé : le moteur est mis en pause longtemps."""

class Unsupported(RuntimeError):
    """Langue non gérée par ce moteur : on passe au suivant, sans pause."""


def _json(r, nom):
    try:
        return r.json()
    except ValueError:
        raise RuntimeError(f"{nom} : réponse invalide ({r.status_code})")


def eng_libretranslate(q, src, tgt):
    r = requests.post(LT_URL + "/translate", timeout=60,
                      json={"q": q, "source": src, "target": tgt, "api_key": LT_KEY or None})
    j = _json(r, "LibreTranslate")
    if r.status_code in (403, 429):
        raise QuotaError("LibreTranslate : limite atteinte")
    if not r.ok:
        raise RuntimeError("LibreTranslate : " + str(j.get("error", r.status_code)))
    return j["translatedText"]


DEEPL_LANGS = {"ar", "de", "en", "es", "fr", "it", "ja", "ko", "nl", "pt", "ru", "tr", "zh"}
DEEPL_TARGET = {"en": "EN-US", "pt": "PT-PT"}

def eng_deepl(q, src, tgt):
    if src not in DEEPL_LANGS or tgt not in DEEPL_LANGS:
        raise Unsupported("DeepL : langue non gérée")
    host = "api-free.deepl.com" if DEEPL_KEY.endswith(":fx") else "api.deepl.com"
    r = requests.post(f"https://{host}/v2/translate", timeout=30,
                      headers={"Authorization": "DeepL-Auth-Key " + DEEPL_KEY},
                      json={"text": [q], "source_lang": src.upper(),
                            "target_lang": DEEPL_TARGET.get(tgt, tgt.upper())})
    if r.status_code in (429, 456):
        raise QuotaError("DeepL : quota atteint")
    if r.status_code == 403:
        raise QuotaError("DeepL : clé API refusée")
    if not r.ok:
        raise RuntimeError(f"DeepL : erreur {r.status_code}")
    return _json(r, "DeepL")["translations"][0]["text"]


def eng_google(q, src, tgt):
    g = lambda l: "zh-CN" if l == "zh" else l
    r = requests.post("https://translation.googleapis.com/language/translate/v2", timeout=30,
                      params={"key": GOOGLE_KEY},
                      data={"q": q, "source": g(src), "target": g(tgt), "format": "text"})
    if r.status_code in (403, 429):
        raise QuotaError("Google : quota ou clé refusée")
    if not r.ok:
        raise RuntimeError(f"Google : erreur {r.status_code}")
    return html.unescape(_json(r, "Google")["data"]["translations"][0]["translatedText"])


def eng_mymemory(q, src, tgt):
    m = lambda l: "zh-CN" if l == "zh" else l
    p = {"q": q, "langpair": f"{m(src)}|{m(tgt)}"}
    if MM_MAIL:
        p["de"] = MM_MAIL
    j = _json(requests.get("https://api.mymemory.translated.net/get", params=p, timeout=30), "MyMemory")
    texte = (j.get("responseData") or {}).get("translatedText") or ""
    # MyMemory renvoie parfois l'avertissement de quota comme s'il s'agissait de la traduction
    if "MYMEMORY WARNING" in texte.upper() or str(j.get("responseStatus")) == "429":
        raise QuotaError("MyMemory : quota quotidien atteint")
    if str(j.get("responseStatus")) != "200":
        raise RuntimeError("MyMemory : " + str(j.get("responseDetails") or "erreur"))
    return texte


ENGINES = {
    "libretranslate": {"label": "LibreTranslate", "fn": eng_libretranslate, "on": bool(LT_URL)},
    "deepl":          {"label": "DeepL",          "fn": eng_deepl,          "on": bool(DEEPL_KEY)},
    "google":         {"label": "Google",         "fn": eng_google,         "on": bool(GOOGLE_KEY)},
    "mymemory":       {"label": "MyMemory",       "fn": eng_mymemory,       "on": True},
}
ACTIVE = [n for n in ORDER if n in ENGINES and ENGINES[n]["on"]] or ["mymemory"]

_down = {}              # moteur -> timestamp jusqu'auquel il est mis en pause
_lock = threading.Lock()

def _is_down(n):
    with _lock:
        return _down.get(n, 0) > time.time()

def _pause(n, secs):
    with _lock:
        _down[n] = time.time() + secs


def one(q, src, tgt, pref, used):
    """Traduit un morceau de texte : essaie le moteur préféré puis les autres."""
    order = ([pref] if pref in ACTIVE else []) + [n for n in ACTIVE if n != pref]
    candidates = [n for n in order if not _is_down(n)] or order  # dernier recours : tout réessayer
    errors = []
    for n in candidates:
        try:
            out = ENGINES[n]["fn"](q, src, tgt)
            used.add(ENGINES[n]["label"])
            return out
        except Unsupported as e:
            errors.append(str(e))
        except QuotaError as e:
            _pause(n, 30 * 60)
            errors.append(str(e))
        except Exception as e:  # panne réseau, timeout, erreur serveur...
            _pause(n, 60)
            errors.append(str(e) or n)
    raise RuntimeError("Tous les moteurs de traduction ont échoué. " + " | ".join(dict.fromkeys(errors)))


# ----------------------------------------------------------------------------
# Traitement des documents
# ----------------------------------------------------------------------------
def detect(text):
    try:
        return ld(text[:3000]).split("-")[0]
    except Exception:
        return "en"


def chunks(t, mx=450):
    out, cur = [], ""
    for s in re.split(r"(?<=[.!?。؟\n])\s*", t):
        if cur and len(cur) + len(s) > mx: out.append(cur); cur = ""
        if len(s) > mx: out += [s[i:i+mx] for i in range(0, len(s), mx)]
        elif s: cur += (" " if cur else "") + s
    if cur: out.append(cur)
    return out


def tr(text, src, tgt, pref, used):
    if not text.strip() or src == tgt: return text
    return " ".join(one(c, src, tgt, pref, used) for c in chunks(text))


def tr_many(items, src, tgt, pref, used):
    """Générateur : yield (index, texte traduit) au fur et à mesure."""
    with ThreadPoolExecutor(4) as ex:
        for i, r in enumerate(ex.map(lambda t: tr(t, src, tgt, pref, used), items)):
            yield i, r


def process(data, name, src, tgt, pref):
    used = set()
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
        for i, r in tr_many(texts, src, tgt, pref, used):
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
                        "data": base64.b64encode(out.getvalue()).decode(), "detected": src,
                        "engines": sorted(used)}}
        return
    if ext == "txt": raw = data.decode("utf8", errors="replace")
    elif ext == "pdf":
        raw = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
        if not raw.strip(): raise RuntimeError("PDF sans texte (scan/image) : OCR non supporté")
    else: raise RuntimeError("Format non supporté (PDF, DOCX, TXT)")
    lines = raw.split("\n")
    if src == "auto": src = detect(raw)
    res = [""] * len(lines)
    for i, r in tr_many(lines, src, tgt, pref, used):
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
    yield {"done": {"text": text, "detected": src, "engines": sorted(used), **payload}}


# ----------------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------------
@app.route("/")
def index(): return render_template("index.html", gv=GOOGLE_VERIF)


@app.get("/api/engines")
def api_engines():
    return jsonify([{"id": n, "label": ENGINES[n]["label"]} for n in ACTIVE])


@app.get("/health")
def health(): return "ok"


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
    pref = request.form.get("engine", "auto")
    base = name.rsplit(".", 1)[0]
    def gen():
        try:
            for m in process(data, name, src, tgt, pref):
                if "done" in m: m["name"] = base
                yield json.dumps(m) + "\n"
        except Exception as e:
            yield json.dumps({"error": str(e)}) + "\n"
    return Response(gen(), mimetype="application/x-ndjson", headers={"Cache-Control": "no-store"})


@app.errorhandler(413)
def too_big(_): return jsonify(error="Fichier trop lourd (10 Mo max)"), 413


@app.route("/google3bf1601d43962b34.html")
def google_verification():
    return "google-site-verification: google3bf1601d43962b34.html"


@app.route("/sitemap.xml")
def sitemap():
    xml = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://docutrad.onrender.com/</loc></url></urlset>'
    return Response(xml, mimetype="application/xml")


@app.route("/robots.txt")
def robots():
    return Response("User-agent: *\nAllow: /\nSitemap: https://docutrad.onrender.com/sitemap.xml\n", mimetype="text/plain")


if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG") == "1", port=int(os.getenv("PORT", 5000)))
