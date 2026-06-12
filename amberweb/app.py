"""
AmberWeb — app.py  v4.0
Mejoras v4.0:
  ✅ /api/traducir  — traductor via IA (Gemini/Groq, backend)
  ✅ /api/bin       — BIN lookup multi-fuente (binlist.net + fallback IA)
  ✅ /api/proxy/check   — proxy checker real via backend (HTTP CONNECT)
  ✅ /api/proxy/fetch   — generador de proxies de fuentes públicas
  ✅ /admin         — panel de administración (solo usuario ADMIN_USER)
  ✅ /admin/usuarios, /admin/config, /admin/logs, /admin/editar
  ✅ Decorador @admin_required
  ✅ Todo lo anterior intacto (chat, galería, IA studio, memoria, etc.)
"""

from flask import (Flask, render_template, request, session,
                   redirect, abort, jsonify, send_from_directory)
from functools import wraps
from groq import Groq
from dotenv import load_dotenv
from datetime import datetime, timedelta
import json, os, io, shutil, logging, sqlite3, threading
import secrets, math, re, time
import requests as http_requests
import google.generativeai as genai
from rembg import remove as rembg_remove
from PIL import Image, ImageEnhance, ImageFilter, ImageOps
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from markupsafe import escape
import numpy as np

# ═══════════════════════════════════════════════════════════
# LOGGING
# ═══════════════════════════════════════════════════════════
logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s - %(levelname)s - %(message)s')
_fh = logging.FileHandler('amber_errors.log')
_fh.setLevel(logging.ERROR)
_fh.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logging.getLogger().addHandler(_fh)

load_dotenv()

# ═══════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════
_secret = os.getenv("SECRET_KEY", "")
if not _secret:
    _env = os.getenv("FLASK_ENV", "production")
    if _env == "production":
        raise RuntimeError(
            "❌ SECRET_KEY no definida. Genera: "
            "python -c \"import secrets; print(secrets.token_hex(32))\""
        )
    _secret = secrets.token_hex(32)
    logging.warning("⚠️  SECRET_KEY temporal — solo desarrollo.")

# Usuario admin (cambia en .env: ADMIN_USER=tuusuario)
ADMIN_USER = os.getenv("ADMIN_USER", "admin").lower()

app = Flask(__name__)
app.secret_key = _secret
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024
app.permanent_session_lifetime = timedelta(days=7)
INICIO_AMBER = datetime.now()

# ═══════════════════════════════════════════════════════════
# CLIENTES IA
# ═══════════════════════════════════════════════════════════
try:
    _groq_client = Groq(api_key=os.getenv("GROQ_API_KEY"))
    logging.info("✅ Groq inicializado.")
except Exception as e:
    _groq_client = None
    logging.warning(f"⚠️ Falló Groq: {e}")

try:
    genai.configure(api_key=os.getenv("GEMINI_API_KEY"))
    _gemini_model = genai.GenerativeModel("gemini-1.5-flash")
    logging.info("✅ Gemini inicializado.")
except Exception as e:
    _gemini_model = None
    logging.warning(f"⚠️ Falló Gemini: {e}")

# ═══════════════════════════════════════════════════════════
# BASE DE DATOS
# ═══════════════════════════════════════════════════════════
DB_PATH  = "amber.db"
_db_lock = threading.Lock()

def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def init_db():
    with _db_lock, get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS usuarios (
            username        TEXT PRIMARY KEY,
            password_hash   TEXT NOT NULL,
            pregunta        TEXT,
            respuesta       TEXT,
            intentos        INTEGER DEFAULT 0,
            bloqueado_hasta TEXT,
            ultimo_acceso   TEXT,
            creado          TEXT DEFAULT (datetime('now','localtime')),
            es_admin        INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS memoria (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            username  TEXT NOT NULL,
            rol       TEXT NOT NULL,
            contenido TEXT NOT NULL,
            ts        TEXT DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(username) REFERENCES usuarios(username) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS recuerdos (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            username  TEXT NOT NULL,
            texto     TEXT NOT NULL,
            ts        TEXT DEFAULT (datetime('now','localtime')),
            FOREIGN KEY(username) REFERENCES usuarios(username) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS config (
            username     TEXT PRIMARY KEY,
            modelo       TEXT DEFAULT 'gemini',
            personalidad TEXT DEFAULT 'amigable',
            FOREIGN KEY(username) REFERENCES usuarios(username) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS rate_limit (
            username TEXT NOT NULL,
            ventana  TEXT NOT NULL,
            contador INTEGER DEFAULT 0,
            PRIMARY KEY(username, ventana)
        );
        """)
        # Migraciones seguras
        for col, tipo in [
            ("pregunta",      "TEXT"),
            ("ultimo_acceso", "TEXT"),
            ("es_admin",      "INTEGER DEFAULT 0"),
        ]:
            try:
                conn.execute(f"ALTER TABLE usuarios ADD COLUMN {col} {tipo}")
                conn.commit()
                logging.info(f"Migración: columna '{col}' agregada.")
            except sqlite3.OperationalError:
                pass
        conn.commit()
    logging.info("✅ Base de datos lista.")

# ── Helpers usuario ──────────────────────────────────────
def db_get_user(username: str):
    with get_db() as conn:
        return conn.execute(
            "SELECT * FROM usuarios WHERE username=?", (username,)
        ).fetchone()

def db_create_user(username, password_hash, pregunta, respuesta):
    is_admin = 1 if username == ADMIN_USER else 0
    with _db_lock, get_db() as conn:
        conn.execute(
            "INSERT INTO usuarios(username,password_hash,pregunta,respuesta,es_admin) "
            "VALUES(?,?,?,?,?)",
            (username, password_hash, pregunta, respuesta, is_admin)
        )
        conn.execute("INSERT INTO config(username) VALUES(?)", (username,))
        conn.commit()

def db_update_user(username: str, **fields):
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values()) + [username]
    with _db_lock, get_db() as conn:
        conn.execute(f"UPDATE usuarios SET {sets} WHERE username=?", vals)
        conn.commit()

def db_list_users():
    with get_db() as conn:
        return conn.execute(
            "SELECT username, creado, ultimo_acceso, es_admin, intentos FROM usuarios ORDER BY creado DESC"
        ).fetchall()

# ── Helpers memoria ──────────────────────────────────────
MAX_MEMORIA   = 100
MAX_RECUERDOS = 50

def db_get_memoria(username: str, limit: int = MAX_MEMORIA) -> list:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT rol, contenido FROM memoria WHERE username=? ORDER BY id DESC LIMIT ?",
            (username, limit)
        ).fetchall()
    return [{"rol": r["rol"], "contenido": r["contenido"]} for r in reversed(rows)]

def db_add_mensaje(username: str, rol: str, contenido: str):
    with _db_lock, get_db() as conn:
        conn.execute(
            "INSERT INTO memoria(username,rol,contenido) VALUES(?,?,?)",
            (username, rol, contenido)
        )
        conn.execute("""
            DELETE FROM memoria WHERE username=? AND id NOT IN (
                SELECT id FROM memoria WHERE username=? ORDER BY id DESC LIMIT ?
            )
        """, (username, username, MAX_MEMORIA))
        conn.commit()

def db_clear_memoria(username: str):
    with _db_lock, get_db() as conn:
        conn.execute("DELETE FROM memoria WHERE username=?", (username,))
        conn.commit()

def db_get_recuerdos(username: str) -> list:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT texto FROM recuerdos WHERE username=? ORDER BY id DESC LIMIT ?",
            (username, MAX_RECUERDOS)
        ).fetchall()
    return [r["texto"] for r in rows]

def db_add_recuerdo(username: str, texto: str):
    with _db_lock, get_db() as conn:
        conn.execute(
            "INSERT INTO recuerdos(username,texto) VALUES(?,?)",
            (username, texto)
        )
        conn.execute("""
            DELETE FROM recuerdos WHERE username=? AND id NOT IN (
                SELECT id FROM recuerdos WHERE username=? ORDER BY id DESC LIMIT ?
            )
        """, (username, username, MAX_RECUERDOS))
        conn.commit()

def db_get_config(username: str) -> dict:
    with get_db() as conn:
        row = conn.execute(
            "SELECT modelo, personalidad FROM config WHERE username=?", (username,)
        ).fetchone()
    if row:
        return {"modelo": row["modelo"], "personalidad": row["personalidad"]}
    return {"modelo": "gemini", "personalidad": "amigable"}

def db_set_config(username: str, modelo: str, personalidad: str):
    with _db_lock, get_db() as conn:
        conn.execute(
            "INSERT INTO config(username,modelo,personalidad) VALUES(?,?,?) "
            "ON CONFLICT(username) DO UPDATE SET modelo=excluded.modelo, personalidad=excluded.personalidad",
            (username, modelo, personalidad)
        )
        conn.commit()

def db_count_mensajes(username: str) -> dict:
    with get_db() as conn:
        total   = conn.execute("SELECT COUNT(*) FROM memoria WHERE username=?", (username,)).fetchone()[0]
        usuario = conn.execute("SELECT COUNT(*) FROM memoria WHERE username=? AND rol='usuario'", (username,)).fetchone()[0]
        amber   = conn.execute("SELECT COUNT(*) FROM memoria WHERE username=? AND rol='amber'", (username,)).fetchone()[0]
    return {"total": total, "usuario": usuario, "amber": amber}

# ═══════════════════════════════════════════════════════════
# RATE LIMIT
# ═══════════════════════════════════════════════════════════
MSG_POR_HORA = 60

def rate_limit_ok(username: str) -> bool:
    ventana = datetime.now().strftime("%Y-%m-%d %H")
    with _db_lock, get_db() as conn:
        row = conn.execute(
            "SELECT contador FROM rate_limit WHERE username=? AND ventana=?",
            (username, ventana)
        ).fetchone()
        contador = row["contador"] if row else 0
        if contador >= MSG_POR_HORA:
            return False
        if row:
            conn.execute("UPDATE rate_limit SET contador=contador+1 WHERE username=? AND ventana=?",
                         (username, ventana))
        else:
            conn.execute("INSERT INTO rate_limit(username,ventana,contador) VALUES(?,?,1)",
                         (username, ventana))
        conn.commit()
    return True

# ═══════════════════════════════════════════════════════════
# ALMACENAMIENTO
# ═══════════════════════════════════════════════════════════
MAX_STORAGE_MB = 50

def carpeta_size_mb(path: str) -> float:
    total = 0
    if os.path.exists(path):
        for f in os.scandir(path):
            if f.is_file():
                total += f.stat().st_size
    return total / (1024 * 1024)

def usuario_storage_ok(username: str) -> tuple:
    base = os.path.join("data", username)
    uso  = sum(carpeta_size_mb(os.path.join(base, d)) for d in ("imagenes", "ediciones", "galeria"))
    return uso < MAX_STORAGE_MB, round(uso, 2)

# ═══════════════════════════════════════════════════════════
# CSRF
# ═══════════════════════════════════════════════════════════
def generar_csrf() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]

def validar_csrf():
    token_form    = request.form.get("csrf_token", "")
    token_session = session.get("csrf_token", "")
    if not token_form or not secrets.compare_digest(token_form, token_session):
        logging.warning(f"CSRF inválido — {session.get('usuario', '?')}")
        abort(403)

@app.context_processor
def inject_csrf():
    u = session.get("usuario", "")
    return {
        "csrf_token": generar_csrf(),
        "es_admin":   u == ADMIN_USER,
        "usuario":    u,
    }

# ═══════════════════════════════════════════════════════════
# DECORADORES
# ═══════════════════════════════════════════════════════════
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "usuario" not in session:
            return redirect("/login")
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "usuario" not in session:
            return redirect("/login")
        if session["usuario"] != ADMIN_USER:
            abort(403)
        return f(*args, **kwargs)
    return decorated

# ═══════════════════════════════════════════════════════════
# TF-IDF RECUERDOS
# ═══════════════════════════════════════════════════════════
def _tokenizar(texto: str) -> list:
    stopwords_es = {
        "de","la","el","en","que","y","a","los","del","se","las","por","un","para",
        "con","una","su","al","lo","como","más","pero","sus","le","ya","o","este",
        "sí","porque","esta","entre","cuando","muy","sin","sobre","también","me",
    }
    palabras = texto.lower().split()
    return [p.strip(".,;:!?\"'()[]") for p in palabras
            if len(p) > 2 and p not in stopwords_es]

def buscar_recuerdos_relevantes(query: str, recuerdos: list, top_n: int = 3) -> list:
    if not recuerdos:
        return []
    tokens_query = set(_tokenizar(query))
    if not tokens_query:
        return recuerdos[:top_n]
    N  = len(recuerdos)
    df = {}
    docs_tokens = []
    for rec in recuerdos:
        toks = _tokenizar(rec)
        docs_tokens.append(toks)
        for t in set(toks):
            df[t] = df.get(t, 0) + 1
    def idf(t):
        return math.log((N + 1) / (df.get(t, 0) + 1)) + 1
    scores = []
    for i, (rec, toks) in enumerate(zip(recuerdos, docs_tokens)):
        if not toks:
            scores.append((0.0, i)); continue
        tf_total = len(toks)
        score = sum(
            (toks.count(t) / tf_total) * idf(t)
            for t in tokens_query if t in toks
        )
        scores.append((score, i))
    scores.sort(reverse=True)
    return [recuerdos[i] for s, i in scores[:top_n] if s > 0]

# ═══════════════════════════════════════════════════════════
# HELPER IA
# ═══════════════════════════════════════════════════════════
def llamar_ia(prompt: str, modelo_pref: str = "gemini") -> str:
    orden = [modelo_pref] + (["gemini"] if modelo_pref == "groq" else ["groq"])
    for modelo in orden:
        if modelo == "groq" and _groq_client:
            try:
                resp = _groq_client.chat.completions.create(
                    messages=[{"role": "user", "content": prompt}],
                    model="llama-3.3-70b-versatile"
                )
                return resp.choices[0].message.content
            except Exception as e:
                logging.warning(f"Groq falló: {e}")
        elif modelo == "gemini" and _gemini_model:
            try:
                response = _gemini_model.generate_content(prompt)
                return response.text
            except Exception as e:
                logging.warning(f"Gemini falló: {e}")
    return "⚠️ No hay modelos de IA disponibles en este momento."

# ═══════════════════════════════════════════════════════════
# RUTAS — AUTENTICACIÓN
# ═══════════════════════════════════════════════════════════
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        validar_csrf()
        u        = request.form.get("usuario", "").strip().lower()
        p        = request.form.get("password", "")
        pregunta = request.form.get("pregunta", "").strip()
        r        = request.form.get("respuesta", "").strip().lower()

        if not u or len(u) < 3:
            return render_template("register.html", error="Usuario mínimo 3 caracteres.")
        if len(p) < 6:
            return render_template("register.html", error="Contraseña mínimo 6 caracteres.")
        if not pregunta:
            return render_template("register.html", error="Selecciona una pregunta de seguridad.")
        if not r:
            return render_template("register.html", error="Escribe tu respuesta de seguridad.")
        if db_get_user(u):
            return render_template("register.html", error="Ese usuario ya está en uso.")

        try:
            db_create_user(u, generate_password_hash(p), pregunta, r)
        except sqlite3.IntegrityError:
            return render_template("register.html", error="Ese usuario ya está en uso.")

        paths = _get_paths(u)
        for d in ("imagenes", "ediciones", "galeria"):
            os.makedirs(paths[d], exist_ok=True)

        session.permanent = True
        session["usuario"] = u
        return redirect("/menu")

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        validar_csrf()
        u    = request.form.get("usuario", "").strip().lower()
        p    = request.form.get("password", "")
        user = db_get_user(u)

        if not user:
            return render_template("login.html", error="Usuario no encontrado.")

        if user["bloqueado_hasta"]:
            b = datetime.fromisoformat(user["bloqueado_hasta"])
            if datetime.now() < b:
                return render_template("login.html",
                    error=f"Cuenta bloqueada hasta las {b.strftime('%H:%M')}.")
            db_update_user(u, intentos=0, bloqueado_hasta=None)

        if check_password_hash(user["password_hash"], p):
            db_update_user(u, intentos=0,
                           ultimo_acceso=datetime.now().strftime("%d/%m/%Y %H:%M"))
            session.permanent = True
            session["usuario"] = u
            if u == ADMIN_USER:
                return redirect("/admin")
            return redirect("/menu")

        nuevos = (user["intentos"] or 0) + 1
        if nuevos >= 3:
            bloqueo = (datetime.now() + timedelta(minutes=15)).isoformat()
            db_update_user(u, intentos=nuevos, bloqueado_hasta=bloqueo)
            return render_template("login.html",
                error="Demasiados intentos. Cuenta bloqueada 15 min.")
        db_update_user(u, intentos=nuevos)
        return render_template("login.html",
            error=f"Contraseña incorrecta. Intentos restantes: {3 - nuevos}")

    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    session.clear()
    return redirect("/login")


@app.route("/recuperar", methods=["GET", "POST"])
@app.route("/recover",   methods=["GET", "POST"])
def recuperar():
    if request.method == "GET":
        return render_template("recuperar.html", paso2=False)
    validar_csrf()
    paso = request.form.get("paso", "1")

    if paso == "1":
        u = request.form.get("usuario", "").strip().lower()
        r = request.form.get("respuesta", "").strip().lower()
        user = db_get_user(u)
        if not user or (user["respuesta"] or "").strip().lower() != r:
            return render_template("recuperar.html", paso2=False,
                                   error="Usuario o respuesta incorrectos.")
        return render_template("recuperar.html", paso2=True,
                               usuario_verificado=u, pregunta=user["pregunta"] or "")

    elif paso == "2":
        u  = request.form.get("usuario", "").strip().lower()
        p1 = request.form.get("password",  "")
        p2 = request.form.get("password2", "")
        if not db_get_user(u):
            return render_template("recuperar.html", paso2=False,
                                   error="Sesión expirada. Empieza de nuevo.")
        if len(p1) < 6:
            return render_template("recuperar.html", paso2=True,
                                   usuario_verificado=u,
                                   error="Contraseña mínimo 6 caracteres.")
        if p1 != p2:
            return render_template("recuperar.html", paso2=True,
                                   usuario_verificado=u,
                                   error="Las contraseñas no coinciden.")
        db_update_user(u, password_hash=generate_password_hash(p1),
                       intentos=0, bloqueado_hasta=None)
        return render_template("recuperar.html", paso2=True,
                               usuario_verificado=u,
                               ok="✅ Contraseña actualizada. Ya puedes iniciar sesión.")

    return redirect("/recuperar")

# ═══════════════════════════════════════════════════════════
# RUTAS — NAVEGACIÓN
# ═══════════════════════════════════════════════════════════
@app.route("/")
@login_required
def inicio():
    return redirect("/chat")

@app.route("/menu")
@login_required
def menu():
    return render_template("menu.html", usuario=session["usuario"])

@app.route("/perfil")
@login_required
def perfil():
    u    = session["usuario"]
    user = db_get_user(u)
    datos = {
        "fecha_creacion": user["creado"][:10] if user["creado"] else "—",
        "ultimo_acceso":  user["ultimo_acceso"] or "—",
    }
    return render_template("perfil.html", usuario=u, datos=datos)

@app.route("/memoria")
@login_required
def memoria():
    u = session["usuario"]
    recuerdos = db_get_recuerdos(u)
    return render_template("memoria.html",
                           chat=recuerdos,
                           total_recuerdos=len(recuerdos),
                           usuario=u)

@app.route("/memoria/borrar/<int:idx>", methods=["POST"])
@login_required
def borrar_recuerdo(idx):
    validar_csrf()
    u = session["usuario"]
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id FROM recuerdos WHERE username=? ORDER BY id DESC LIMIT ?",
            (u, MAX_RECUERDOS)
        ).fetchall()
    if 0 <= idx < len(rows):
        rid = rows[idx]["id"]
        with _db_lock, get_db() as conn:
            conn.execute("DELETE FROM recuerdos WHERE id=?", (rid,))
            conn.commit()
    return redirect("/memoria")

@app.route("/memoria/limpiar", methods=["POST"])
@login_required
def limpiar_memoria():
    validar_csrf()
    u = session["usuario"]
    with _db_lock, get_db() as conn:
        conn.execute("DELETE FROM recuerdos WHERE username=?", (u,))
        conn.commit()
    return redirect("/memoria")

# ═══════════════════════════════════════════════════════════
# RUTA — CHAT
# ═══════════════════════════════════════════════════════════
@app.route("/chat", methods=["GET", "POST"])
@login_required
def chat():
    u      = session["usuario"]
    config = db_get_config(u)

    if request.method == "POST":
        validar_csrf()
        msg = str(escape(request.form.get("mensaje", "").strip()))
        if not msg:
            return redirect("/chat")
        if len(msg) > 2000:
            db_add_mensaje(u, "sistema", "⚠️ Mensaje demasiado largo (máx 2000).")
            return redirect("/chat")

        if msg.lower().startswith("recuerda "):
            db_add_recuerdo(u, msg[9:])
            db_add_mensaje(u, "sistema", "🧠 Recuerdo guardado.")
            return redirect("/chat")

        if not rate_limit_ok(u):
            db_add_mensaje(u, "sistema", "⚠️ Límite de mensajes alcanzado (60/hora).")
            return redirect("/chat")

        db_add_mensaje(u, "usuario", msg)
        recuerdos     = db_get_recuerdos(u)
        ctx_relevante = buscar_recuerdos_relevantes(msg, recuerdos, top_n=3)
        ctx           = "\n".join(ctx_relevante)
        historial     = db_get_memoria(u, limit=6)
        hist_texto    = "\n".join(
            f"{'Usuario' if m['rol']=='usuario' else 'Amber'}: {m['contenido']}"
            for m in historial[-5:]
        )
        prompt = (
            f"Eres Amber, asistente IA con personalidad: {config.get('personalidad','amigable')}.\n"
            f"Recuerdos relevantes del usuario:\n{ctx}\n\n"
            f"Conversación reciente:\n{hist_texto}\n\n"
            f"Usuario: {msg}"
        )
        try:
            ans = llamar_ia(prompt, config.get("modelo", "gemini"))
            db_add_mensaje(u, "amber", ans)
        except Exception as e:
            logging.error(f"Error IA: {e}")
            db_add_mensaje(u, "amber", "Error técnico. Inténtalo de nuevo.")
        return redirect("/chat")

    mensajes = db_get_memoria(u, limit=100)
    return render_template("index.html", chat=mensajes, usuario=u)


@app.route("/limpiar-chat", methods=["POST"])
@login_required
def limpiar_chat():
    validar_csrf()
    db_clear_memoria(session["usuario"])
    return redirect("/chat")

# ═══════════════════════════════════════════════════════════
# RUTA — DASHBOARD
# ═══════════════════════════════════════════════════════════
@app.route("/dashboard")
@login_required
def dashboard():
    u        = session["usuario"]
    recuerdos = db_get_recuerdos(u)
    config    = db_get_config(u)
    counts    = db_count_mensajes(u)
    paths     = _get_paths(u)
    imagenes_galeria = _listar_imagenes(paths["galeria"])
    total_ediciones  = len(_listar_imagenes(paths["ediciones"]))
    storage_ok, uso_mb = usuario_storage_ok(u)

    stats = {
        "msgs_usuario":   counts["usuario"],
        "msgs_amber":     counts["amber"],
        "total_mensajes": counts["total"],
        "recuerdos":      len(recuerdos),
        "fotos_galeria":  len(imagenes_galeria),
        "ediciones":      total_ediciones,
        "modelo_activo":  config.get("modelo", "gemini"),
        "personalidad":   config.get("personalidad", "amigable"),
        "uptime":         str(datetime.now() - INICIO_AMBER).split(".")[0],
        "storage_mb":     uso_mb,
        "storage_max_mb": MAX_STORAGE_MB,
    }
    galeria_data = [
        {"url": f"/imagen/galeria/{f}", "nombre": f}
        for f in imagenes_galeria[:6]
    ]
    return render_template("dashboard.html",
                           stats=stats, usuario=u,
                           recuerdos=recuerdos[:5], galeria=galeria_data)

# ═══════════════════════════════════════════════════════════
# RUTA — GALERÍA
# ═══════════════════════════════════════════════════════════
def _listar_imagenes(carpeta: str) -> list:
    if not os.path.exists(carpeta):
        return []
    return sorted(
        [f for f in os.listdir(carpeta)
         if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp'))],
        reverse=True
    )

def _get_paths(u: str) -> dict:
    base = os.path.join("data", u)
    return {
        "base":      base,
        "imagenes":  os.path.join(base, "imagenes"),
        "ediciones": os.path.join(base, "ediciones"),
        "galeria":   os.path.join(base, "galeria"),
    }

EXTENSIONES_PERMITIDAS = {'.png', '.jpg', '.jpeg', '.webp'}

@app.route("/galeria")
@login_required
def galeria():
    u     = session["usuario"]
    paths = _get_paths(u)
    imagenes = []
    for carpeta, label, tipo in (
        ("galeria",   "Galería",    "ia"),
        ("ediciones", "Editadas",   "editada"),
        ("imagenes",  "Originales", "orig"),
    ):
        for fname in _listar_imagenes(paths[carpeta]):
            imagenes.append({
                "nombre": fname,
                "tipo":   tipo,
                "label":  label,
                "url":    f"/imagen/{carpeta}/{fname}",
            })
    return render_template("galeria.html", imagenes=imagenes, usuario=u)


@app.route("/imagen/<carpeta>/<nombre>")
@login_required
def servir_imagen(carpeta, nombre):
    if carpeta not in ("galeria", "ediciones", "imagenes"):
        abort(403)
    path     = _get_paths(session["usuario"])[carpeta]
    nombre_s = secure_filename(nombre)
    if not os.path.exists(os.path.join(path, nombre_s)):
        abort(404)
    return send_from_directory(path, nombre_s)


@app.route("/galeria/delete", methods=["POST"])
@login_required
def galeria_delete_json():
    data    = request.get_json(silent=True) or {}
    archivo = data.get("archivo", "")
    if not archivo:
        return jsonify({"ok": False, "error": "archivo requerido"}), 400
    u        = session["usuario"]
    paths    = _get_paths(u)
    nombre_s = secure_filename(archivo)
    eliminado = False
    for carpeta in ("galeria", "ediciones", "imagenes"):
        full = os.path.join(paths[carpeta], nombre_s)
        if os.path.exists(full):
            os.remove(full)
            eliminado = True
    if eliminado:
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Archivo no encontrado"}), 404


@app.route("/galeria/upload", methods=["POST"])
@login_required
def galeria_upload():
    u     = session["usuario"]
    paths = _get_paths(u)
    os.makedirs(paths["galeria"],  exist_ok=True)
    os.makedirs(paths["imagenes"], exist_ok=True)

    storage_ok, uso_mb = usuario_storage_ok(u)
    if not storage_ok:
        return jsonify({"ok": False,
                        "error": f"Almacenamiento lleno ({uso_mb}/{MAX_STORAGE_MB} MB)"}), 400

    archivos  = request.files.getlist("archivos")
    guardados = []
    errores   = []

    for f in archivos:
        if not f or not f.filename:
            continue
        ext = os.path.splitext(f.filename)[1].lower()
        if ext not in EXTENSIONES_PERMITIDAS:
            errores.append(f"{f.filename}: formato no permitido")
            continue
        f.seek(0, os.SEEK_END); size = f.tell(); f.seek(0)
        if size > 5 * 1024 * 1024:
            errores.append(f"{f.filename}: supera 5 MB")
            continue
        nombre_s = secure_filename(f.filename)
        base_name, ext_name = os.path.splitext(nombre_s)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        nombre_final = f"{base_name}_{ts}{ext_name}"
        dest = os.path.join(paths["galeria"], nombre_final)
        f.save(dest)
        try:
            with Image.open(dest) as img:
                img.verify()
        except Exception:
            os.remove(dest)
            errores.append(f"{f.filename}: archivo corrupto")
            continue
        guardados.append(nombre_final)

    if not guardados and errores:
        return jsonify({"ok": False, "error": "; ".join(errores)}), 400
    return jsonify({"ok": True, "guardados": guardados, "errores": errores})


@app.route("/galeria/eliminar/<nombre>", methods=["POST"])
@login_required
def eliminar_imagen(nombre):
    validar_csrf()
    u        = session["usuario"]
    paths    = _get_paths(u)
    nombre_s = secure_filename(nombre)
    for carpeta in ("galeria", "ediciones", "imagenes"):
        full = os.path.join(paths[carpeta], nombre_s)
        if os.path.exists(full):
            os.remove(full)
            return redirect("/galeria")
    abort(404)

# ═══════════════════════════════════════════════════════════
# IA STUDIO
# ═══════════════════════════════════════════════════════════
EFECTOS_DISPONIBLES = {
    "original":     "Sin efecto",
    "quitar_fondo": "Quitar fondo",
    "youtube":      "Miniatura YouTube",
    "anime":        "Estilo Anime",
    "boceto":       "Boceto a lápiz",
    "vintage":      "Vintage / Sepia",
    "hdr":          "HDR Mejorado",
    "brillo":       "Brillo aumentado",
    "byn":          "Blanco y negro",
    "invertir":     "Colores invertidos",
    "nitidez":      "Nitidez máxima",
    "blur":         "Desenfoque artístico",
    "espejo":       "Efecto espejo",
}

def _rembg_safe(img: Image.Image) -> Image.Image:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    resultado_bytes = rembg_remove(buf.getvalue())
    return Image.open(io.BytesIO(resultado_bytes)).convert("RGBA")

def aplicar_efecto(img: Image.Image, efecto: str) -> Image.Image:
    if efecto == "quitar_fondo":
        return _rembg_safe(img)
    img = img.convert("RGB")
    if efecto == "youtube":
        img = img.resize((1280, 720), Image.LANCZOS)
        img = ImageEnhance.Contrast(img).enhance(1.4)
        img = ImageEnhance.Color(img).enhance(1.6)
        return ImageEnhance.Brightness(img).enhance(1.1)
    elif efecto == "anime":
        img = img.filter(ImageFilter.EDGE_ENHANCE_MORE)
        img = ImageEnhance.Color(img).enhance(2.0)
        return ImageEnhance.Contrast(img).enhance(1.3)
    elif efecto == "boceto":
        gris  = ImageOps.grayscale(img)
        inv   = ImageOps.invert(gris)
        blur  = inv.filter(ImageFilter.GaussianBlur(radius=10))
        arr_g = np.array(gris, dtype=np.float32)
        arr_b = np.array(blur, dtype=np.float32)
        out   = np.clip((arr_g * 255.0) / (255.0 - arr_b + 1e-6), 0, 255).astype("uint8")
        return Image.fromarray(out).convert("RGB")
    elif efecto == "vintage":
        gris = ImageOps.grayscale(img).convert("RGB")
        r, g, b = gris.split()
        r = r.point(lambda i: min(255, int(i * 1.1)))
        b = b.point(lambda i: int(i * 0.85))
        return ImageEnhance.Contrast(Image.merge("RGB", (r, g, b))).enhance(0.85)
    elif efecto == "hdr":
        img = ImageEnhance.Contrast(img).enhance(1.5)
        img = ImageEnhance.Color(img).enhance(1.4)
        img = ImageEnhance.Sharpness(img).enhance(2.0)
        return ImageEnhance.Brightness(img).enhance(1.05)
    elif efecto == "brillo":
        return ImageEnhance.Brightness(img).enhance(1.5)
    elif efecto == "byn":
        return ImageOps.grayscale(img).convert("RGB")
    elif efecto == "invertir":
        return ImageOps.invert(img)
    elif efecto == "nitidez":
        return ImageEnhance.Sharpness(img).enhance(3.0).filter(ImageFilter.DETAIL)
    elif efecto == "blur":
        return img.filter(ImageFilter.GaussianBlur(radius=5))
    elif efecto == "espejo":
        return ImageOps.mirror(img)
    return img


@app.route("/ia-studio", methods=["GET", "POST"])
@login_required
def ia_studio():
    u         = session["usuario"]
    resultado = None
    error     = None

    if request.method == "POST":
        validar_csrf()
        f      = request.files.get("imagen")
        efecto = request.form.get("efecto", "original")
        if efecto not in EFECTOS_DISPONIBLES:
            efecto = "original"

        if not f or not f.filename:
            error = "No se recibió ningún archivo."
        elif not f.filename.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')):
            error = "Formato inválido. Usa PNG, JPG o WEBP."
        else:
            f.seek(0, os.SEEK_END); size = f.tell(); f.seek(0)
            if size > 5 * 1024 * 1024:
                error = "La imagen supera 5 MB."

        if not error:
            storage_ok, uso_mb = usuario_storage_ok(u)
            if not storage_ok:
                error = f"Almacenamiento lleno ({uso_mb}/{MAX_STORAGE_MB} MB)."

        if not error:
            paths = _get_paths(u)
            for d in ("imagenes", "ediciones", "galeria"):
                os.makedirs(paths[d], exist_ok=True)
            nombre_s  = secure_filename(f.filename)
            path_orig = os.path.join(paths["imagenes"], nombre_s)
            f.save(path_orig)
            try:
                with Image.open(path_orig) as test:
                    test.verify()
            except Exception:
                os.remove(path_orig)
                error = "Archivo corrupto o imagen inválida."

        if not error:
            try:
                with Image.open(path_orig) as img:
                    img_copia = img.copy()
                img_out    = aplicar_efecto(img_copia, efecto)
                ext        = "png" if efecto == "quitar_fondo" else "jpg"
                nombre_out = f"{efecto}_{nombre_s.rsplit('.', 1)[0]}.{ext}"
                path_out   = os.path.join(paths["ediciones"], nombre_out)
                if ext == "png":
                    img_out.save(path_out, format="PNG")
                else:
                    img_out.convert("RGB").save(path_out, format="JPEG", quality=90)
                shutil.copy(path_out, os.path.join(paths["galeria"], nombre_out))
                resultado = {
                    "nombre":   nombre_out,
                    "efecto":   EFECTOS_DISPONIBLES[efecto],
                    "url":      f"/imagen/ediciones/{nombre_out}",
                    "original": f"/imagen/imagenes/{nombre_s}",
                }
            except Exception as e:
                logging.error(f"[ia_studio] Error: {e}")
                error = "Error al procesar la imagen."

    return render_template("ia_studio.html",
                           efectos=EFECTOS_DISPONIBLES,
                           resultado=resultado,
                           error=error)

# ═══════════════════════════════════════════════════════════
# RUTA — HERRAMIENTAS
# ═══════════════════════════════════════════════════════════
@app.route("/herramientas")
@login_required
def herramientas():
    return render_template("herramientas.html", efectos=EFECTOS_DISPONIBLES)

# ═══════════════════════════════════════════════════════════
# RUTA — CONFIGURACIÓN
# ═══════════════════════════════════════════════════════════
@app.route("/configuracion", methods=["GET", "POST"])
@login_required
def configuracion():
    u = session["usuario"]
    if request.method == "POST":
        validar_csrf()
        modelo       = request.form.get("modelo", "gemini")
        personalidad = request.form.get("personalidad", "amigable").strip()[:200]
        if modelo not in ("gemini", "groq"):
            modelo = "gemini"
        db_set_config(u, modelo, personalidad)
        return redirect("/configuracion?ok=1")
    return render_template("config.html",
                           config=db_get_config(u),
                           ok=request.args.get("ok"))

# ═══════════════════════════════════════════════════════════
# API — TRADUCTOR (backend, usa IA)
# ═══════════════════════════════════════════════════════════
@app.route("/api/traducir", methods=["POST"])
@login_required
def api_traducir():
    data   = request.get_json(silent=True) or {}
    texto  = str(data.get("texto", "")).strip()[:3000]
    desde  = str(data.get("desde", "auto")).strip()
    hacia  = str(data.get("hacia", "es")).strip()

    if not texto:
        return jsonify({"ok": False, "error": "Texto vacío"}), 400

    IDIOMAS = {
        "auto": "detectar automáticamente",
        "es": "Español", "en": "Inglés", "fr": "Francés",
        "de": "Alemán",  "pt": "Portugués", "it": "Italiano",
        "ja": "Japonés", "zh": "Chino", "ru": "Ruso",
        "ar": "Árabe",   "ko": "Coreano", "nl": "Holandés",
        "pl": "Polaco",  "tr": "Turco", "hi": "Hindi",
        "sv": "Sueco",   "da": "Danés", "no": "Noruego",
    }

    desde_label = IDIOMAS.get(desde, desde)
    hacia_label = IDIOMAS.get(hacia, hacia)

    if desde == "auto":
        prompt = (
            f"Traduce el siguiente texto al {hacia_label}. "
            f"Responde ÚNICAMENTE con la traducción, sin explicaciones ni texto adicional:\n\n{texto}"
        )
    else:
        prompt = (
            f"Traduce el siguiente texto del {desde_label} al {hacia_label}. "
            f"Responde ÚNICAMENTE con la traducción, sin explicaciones ni texto adicional:\n\n{texto}"
        )

    try:
        config = db_get_config(session["usuario"])
        traduccion = llamar_ia(prompt, config.get("modelo", "gemini"))
        if traduccion.startswith("⚠️"):
            return jsonify({"ok": False, "error": traduccion}), 500
        return jsonify({"ok": True, "traduccion": traduccion.strip()})
    except Exception as e:
        logging.error(f"[api/traducir] {e}")
        return jsonify({"ok": False, "error": "Error interno al traducir"}), 500

# ═══════════════════════════════════════════════════════════
# API — BIN INFO (multi-fuente)
# ═══════════════════════════════════════════════════════════
@app.route("/api/bin", methods=["POST"])
@login_required
def api_bin():
    data = request.get_json(silent=True) or {}
    bin_num = re.sub(r"\D", "", str(data.get("bin", "")))[:8]

    if len(bin_num) < 6:
        return jsonify({"ok": False, "error": "BIN debe tener 6-8 dígitos"}), 400

    # Fuente 1: binlist.net
    try:
        r = http_requests.get(
            f"https://lookup.binlist.net/{bin_num}",
            headers={"Accept-Version": "3", "User-Agent": "AmberWeb/4.0"},
            timeout=5
        )
        if r.status_code == 200:
            d = r.json()
            return jsonify({
                "ok":      True,
                "fuente":  "binlist.net",
                "banco":   d.get("bank", {}).get("name", "—"),
                "pais":    d.get("country", {}).get("name", "—"),
                "emoji":   d.get("country", {}).get("emoji", ""),
                "tipo":    d.get("type", "—").upper(),
                "nivel":   d.get("scheme", "—").upper(),
                "prepago": "Sí" if d.get("prepaid") else "No",
            })
    except Exception as e:
        logging.warning(f"[bin] binlist.net falló: {e}")

    # Fuente 2: bincheck.io
    try:
        r2 = http_requests.get(
            f"https://api.bincheck.io/v2/{bin_num}",
            timeout=5
        )
        if r2.status_code == 200:
            d2 = r2.json()
            return jsonify({
                "ok":      True,
                "fuente":  "bincheck.io",
                "banco":   d2.get("bank", "—"),
                "pais":    d2.get("country_name", "—"),
                "emoji":   "",
                "tipo":    d2.get("card_type", "—").upper(),
                "nivel":   d2.get("card_brand", "—").upper(),
                "prepago": d2.get("prepaid", "—"),
            })
    except Exception as e:
        logging.warning(f"[bin] bincheck.io falló: {e}")

    # Fuente 3: Fallback via IA
    try:
        prompt = (
            f"Dame información sobre el BIN bancario {bin_num}. "
            f"Responde SOLO en este formato JSON exacto (sin texto extra):\n"
            f'{"{"}"banco": "nombre del banco o Desconocido", "pais": "país o Desconocido", '
            f'"tipo": "CREDIT o DEBIT o Desconocido", "nivel": "VISA o MASTERCARD o Desconocido", '
            f'"prepago": "Sí o No o Desconocido"{"}"}'
        )
        config = db_get_config(session["usuario"])
        resp_ia = llamar_ia(prompt, config.get("modelo", "gemini"))
        # Extraer JSON de la respuesta
        match = re.search(r'\{[^}]+\}', resp_ia, re.DOTALL)
        if match:
            d3 = json.loads(match.group())
            return jsonify({
                "ok":      True,
                "fuente":  "IA (estimado)",
                "banco":   d3.get("banco", "—"),
                "pais":    d3.get("pais", "—"),
                "emoji":   "",
                "tipo":    d3.get("tipo", "—"),
                "nivel":   d3.get("nivel", "—"),
                "prepago": d3.get("prepago", "—"),
            })
    except Exception as e:
        logging.warning(f"[bin] IA falló: {e}")

    return jsonify({"ok": False, "error": "No se pudo obtener información del BIN"}), 503

# ═══════════════════════════════════════════════════════════
# API — PROXY CHECKER (real, via backend)
# ═══════════════════════════════════════════════════════════
@app.route("/api/proxy/check", methods=["POST"])
@login_required
def api_proxy_check():
    """
    Recibe lista de proxies, los verifica desde el servidor.
    Body JSON: { "proxies": ["ip:port", ...], "tipo": "http" }
    """
    data    = request.get_json(silent=True) or {}
    proxies = data.get("proxies", [])
    tipo    = data.get("tipo", "http").lower()

    if not proxies or len(proxies) > 200:
        return jsonify({"ok": False, "error": "Envía entre 1 y 200 proxies"}), 400

    TEST_URL = "http://httpbin.org/ip"
    TIMEOUT  = 8
    resultados = []

    for proxy_str in proxies[:200]:
        proxy_str = proxy_str.strip()
        if not proxy_str or ":" not in proxy_str:
            continue

        partes = proxy_str.split(":")
        if len(partes) < 2:
            continue

        ip   = partes[0].strip()
        port = partes[1].strip()

        # Validar IP básica
        if not re.match(r'^\d{1,3}(\.\d{1,3}){3}$', ip):
            continue

        inicio = time.time()
        try:
            if tipo in ("http", "https"):
                proxy_dict = {
                    "http":  f"http://{ip}:{port}",
                    "https": f"http://{ip}:{port}",
                }
            elif tipo == "socks4":
                proxy_dict = {
                    "http":  f"socks4://{ip}:{port}",
                    "https": f"socks4://{ip}:{port}",
                }
            elif tipo == "socks5":
                proxy_dict = {
                    "http":  f"socks5://{ip}:{port}",
                    "https": f"socks5://{ip}:{port}",
                }
            else:
                proxy_dict = {
                    "http":  f"http://{ip}:{port}",
                    "https": f"http://{ip}:{port}",
                }

            r = http_requests.get(
                TEST_URL,
                proxies=proxy_dict,
                timeout=TIMEOUT,
                headers={"User-Agent": "Mozilla/5.0"}
            )
            ms = int((time.time() - inicio) * 1000)
            if r.status_code == 200:
                resultados.append({
                    "proxy": proxy_str,
                    "ok":    True,
                    "ms":    ms,
                    "ip_real": r.json().get("origin", ""),
                })
            else:
                resultados.append({"proxy": proxy_str, "ok": False, "ms": ms, "error": f"HTTP {r.status_code}"})
        except http_requests.exceptions.ProxyError:
            ms = int((time.time() - inicio) * 1000)
            resultados.append({"proxy": proxy_str, "ok": False, "ms": ms, "error": "Proxy rechazado"})
        except http_requests.exceptions.ConnectTimeout:
            ms = int((time.time() - inicio) * 1000)
            resultados.append({"proxy": proxy_str, "ok": False, "ms": ms, "error": "Timeout"})
        except Exception as e:
            ms = int((time.time() - inicio) * 1000)
            resultados.append({"proxy": proxy_str, "ok": False, "ms": ms, "error": "Sin respuesta"})

    vivos = [r for r in resultados if r["ok"]]
    return jsonify({
        "ok":        True,
        "total":     len(resultados),
        "vivos":     len(vivos),
        "muertos":   len(resultados) - len(vivos),
        "resultados": resultados,
    })


@app.route("/api/proxy/fetch", methods=["POST"])
@login_required
def api_proxy_fetch():
    """
    Obtiene proxies de fuentes públicas gratuitas.
    Body JSON: { "tipo": "http", "fuente": "proxyscrape" }
    """
    data   = request.get_json(silent=True) or {}
    tipo   = data.get("tipo", "http").lower()
    fuente = data.get("fuente", "proxyscrape").lower()

    FUENTES = {
        "proxyscrape": {
            "http":   "https://api.proxyscrape.com/v3/free-proxy-list/get?request=displayproxies&protocol=http&timeout=5000&country=all&ssl=all&anonymity=all&limit=300",
            "socks4": "https://api.proxyscrape.com/v3/free-proxy-list/get?request=displayproxies&protocol=socks4&timeout=5000&country=all&limit=300",
            "socks5": "https://api.proxyscrape.com/v3/free-proxy-list/get?request=displayproxies&protocol=socks5&timeout=5000&country=all&limit=300",
        },
        "proxylist":  {
            "http":   "https://www.proxy-list.download/api/v1/get?type=http",
            "socks4": "https://www.proxy-list.download/api/v1/get?type=socks4",
            "socks5": "https://www.proxy-list.download/api/v1/get?type=socks5",
        },
        "geonode": {
            "http":   "https://proxylist.geonode.com/api/proxy-list?limit=200&page=1&sort_by=lastChecked&sort_type=desc&protocols=http",
            "socks4": "https://proxylist.geonode.com/api/proxy-list?limit=200&page=1&sort_by=lastChecked&sort_type=desc&protocols=socks4",
            "socks5": "https://proxylist.geonode.com/api/proxy-list?limit=200&page=1&sort_by=lastChecked&sort_type=desc&protocols=socks5",
        },
        "openproxylist": {
            "http":   "https://openproxylist.xyz/http.txt",
            "socks4": "https://openproxylist.xyz/socks4.txt",
            "socks5": "https://openproxylist.xyz/socks5.txt",
        },
    }

    if fuente not in FUENTES:
        fuente = "proxyscrape"
    if tipo not in ("http", "socks4", "socks5"):
        tipo = "http"

    url = FUENTES[fuente][tipo]

    try:
        r = http_requests.get(url, timeout=10,
                              headers={"User-Agent": "Mozilla/5.0 AmberWeb/4.0"})
        texto = r.text.strip()

        proxies = []

        # Geonode devuelve JSON
        if fuente == "geonode":
            try:
                datos = r.json()
                for item in datos.get("data", []):
                    ip   = item.get("ip", "")
                    port = item.get("port", "")
                    if ip and port:
                        proxies.append(f"{ip}:{port}")
            except Exception:
                pass
        else:
            # Texto plano IP:PORT
            for linea in texto.split("\n"):
                linea = linea.strip()
                if re.match(r'^\d{1,3}(\.\d{1,3}){3}:\d+$', linea):
                    proxies.append(linea)

        return jsonify({
            "ok":      True,
            "fuente":  fuente,
            "tipo":    tipo,
            "total":   len(proxies),
            "proxies": proxies[:300],
        })

    except Exception as e:
        logging.error(f"[proxy/fetch] {e}")
        return jsonify({"ok": False, "error": f"No se pudo obtener proxies de {fuente}"}), 503

# ═══════════════════════════════════════════════════════════
# PANEL ADMIN
# ═══════════════════════════════════════════════════════════
@app.route("/admin")
@admin_required
def admin_panel():
    usuarios = db_list_users()
    # Estadísticas globales
    with get_db() as conn:
        total_mensajes = conn.execute("SELECT COUNT(*) FROM memoria").fetchone()[0]
        total_recuerdos = conn.execute("SELECT COUNT(*) FROM recuerdos").fetchone()[0]
        total_usuarios  = conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]

    # Logs recientes
    logs = []
    try:
        with open("amber_errors.log", "r") as f:
            lines = f.readlines()[-20:]
            logs = [l.strip() for l in reversed(lines) if l.strip()]
    except Exception:
        pass

    stats_globales = {
        "total_usuarios":  total_usuarios,
        "total_mensajes":  total_mensajes,
        "total_recuerdos": total_recuerdos,
        "uptime":          str(datetime.now() - INICIO_AMBER).split(".")[0],
        "admin_user":      ADMIN_USER,
    }

    return render_template("admin.html",
                           usuarios=usuarios,
                           stats=stats_globales,
                           logs=logs)


@app.route("/admin/usuario/<username>")
@admin_required
def admin_ver_usuario(username):
    user = db_get_user(username)
    if not user:
        abort(404)
    config = db_get_config(username)
    recuerdos = db_get_recuerdos(username)
    counts = db_count_mensajes(username)
    return render_template("admin_usuario.html",
                           u=user, config=config,
                           recuerdos=recuerdos, counts=counts)


@app.route("/admin/usuario/<username>/resetpass", methods=["POST"])
@admin_required
def admin_reset_pass(username):
    validar_csrf()
    nueva = request.form.get("nueva_pass", "").strip()
    if len(nueva) < 6:
        return redirect(f"/admin/usuario/{username}?error=pass_corta")
    db_update_user(username,
                   password_hash=generate_password_hash(nueva),
                   intentos=0,
                   bloqueado_hasta=None)
    logging.info(f"[admin] Contraseña reseteada para {username}")
    return redirect(f"/admin/usuario/{username}?ok=pass_reseteada")


@app.route("/admin/usuario/<username>/desbloquear", methods=["POST"])
@admin_required
def admin_desbloquear(username):
    validar_csrf()
    db_update_user(username, intentos=0, bloqueado_hasta=None)
    return redirect(f"/admin/usuario/{username}?ok=desbloqueado")


@app.route("/admin/usuario/<username>/borrar", methods=["POST"])
@admin_required
def admin_borrar_usuario(username):
    validar_csrf()
    if username == ADMIN_USER:
        return redirect("/admin?error=no_borrar_admin")
    with _db_lock, get_db() as conn:
        conn.execute("DELETE FROM usuarios WHERE username=?", (username,))
        conn.commit()
    # Borrar carpeta de datos
    carpeta = os.path.join("data", username)
    if os.path.exists(carpeta):
        shutil.rmtree(carpeta, ignore_errors=True)
    logging.info(f"[admin] Usuario {username} eliminado.")
    return redirect("/admin?ok=usuario_eliminado")


@app.route("/admin/usuario/<username>/limpiar_chat", methods=["POST"])
@admin_required
def admin_limpiar_chat(username):
    validar_csrf()
    db_clear_memoria(username)
    return redirect(f"/admin/usuario/{username}?ok=chat_limpiado")


@app.route("/admin/config", methods=["GET", "POST"])
@admin_required
def admin_config():
    """Editar configuración global del sistema."""
    mensaje = None
    if request.method == "POST":
        validar_csrf()
        nueva_personalidad = request.form.get("personalidad_global", "").strip()[:500]
        nuevo_modelo       = request.form.get("modelo_global", "gemini")
        # Aplicar a todos los usuarios
        if nuevo_modelo in ("gemini", "groq") and nueva_personalidad:
            with get_db() as conn:
                usuarios = conn.execute("SELECT username FROM usuarios").fetchall()
            for u_row in usuarios:
                db_set_config(u_row["username"], nuevo_modelo, nueva_personalidad)
            mensaje = f"✅ Config global aplicada a {len(usuarios)} usuarios."
        else:
            mensaje = "⚠️ Selecciona modelo y escribe una personalidad."
    return render_template("admin_config.html", mensaje=mensaje)


@app.route("/admin/logs")
@admin_required
def admin_logs():
    logs = []
    try:
        with open("amber_errors.log", "r") as f:
            lines = f.readlines()[-100:]
            logs = [l.strip() for l in reversed(lines) if l.strip()]
    except Exception:
        pass
    return render_template("admin_logs.html", logs=logs)

# ═══════════════════════════════════════════════════════════
# MANEJO DE ERRORES
# ═══════════════════════════════════════════════════════════
@app.errorhandler(403)
def forbidden(e):
    return render_template("403.html"), 403

@app.errorhandler(404)
def not_found(e):
    return render_template("404.html"), 404

@app.errorhandler(413)
def too_large(e):
    return "⚠️ Archivo demasiado grande. Máximo 16 MB.", 413

@app.errorhandler(500)
def server_error(e):
    logging.error(f"Error 500: {e}")
    return "⚠️ Error interno del servidor.", 500

# ═══════════════════════════════════════════════════════════
# ARRANQUE
# ═══════════════════════════════════════════════════════════
if __name__ == "__main__":
    os.makedirs("data", exist_ok=True)
    init_db()
    app.run(host="0.0.0.0", port=5001, debug=False)
