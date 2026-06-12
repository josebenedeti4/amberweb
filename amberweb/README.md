# 🤖 AmberWeb v4.0 — Guía de instalación en Hostinger

## ── Requisitos ───────────────────────────────────────
- Hostinger VPS o Shared Hosting con Python 3.10+
- Al menos una API key: Google Gemini o Groq
- Acceso SSH (recomendado para VPS)

## ── Pasos para VPS Hostinger ────────────────────────

### 1. Subir archivos
```bash
# Conectarse por SSH
ssh usuario@tu-ip

# Crear carpeta del proyecto
mkdir -p /var/www/amberweb
cd /var/www/amberweb

# Subir el ZIP por SFTP (FileZilla o Hostinger File Manager)
# y descomprimirlo aquí
unzip amberweb.zip
```

### 2. Crear entorno virtual e instalar dependencias
```bash
cd /var/www/amberweb
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 3. Configurar variables de entorno
```bash
cp .env.example .env
nano .env
# Edita y guarda con tus API keys reales
```

Variables obligatorias en .env:
```
SECRET_KEY=clave_larga_aleatoria_32_chars
GEMINI_API_KEY=tu_key_de_gemini
GROQ_API_KEY=tu_key_de_groq
ADMIN_USER=tunombredeusuario   ← el username que usarás como admin
FLASK_ENV=production
```

Generar SECRET_KEY segura:
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

### 4. Crear el usuario admin
Registra una cuenta en /register con el mismo username que pusiste en ADMIN_USER.
Ese usuario tendrá acceso al panel /admin automáticamente.

### 5. Ejecutar con Gunicorn (recomendado producción)
```bash
source venv/bin/activate
gunicorn --bind 0.0.0.0:5001 --workers 2 --timeout 120 app:app
```

### 6. Configurar como servicio (systemd)
```bash
sudo nano /etc/systemd/system/amberweb.service
```
Contenido:
```ini
[Unit]
Description=AmberWeb Flask App
After=network.target

[Service]
User=www-data
WorkingDirectory=/var/www/amberweb
Environment="PATH=/var/www/amberweb/venv/bin"
ExecStart=/var/www/amberweb/venv/bin/gunicorn --bind 0.0.0.0:5001 --workers 2 --timeout 120 app:app
Restart=always

[Install]
WantedBy=multi-user.target
```
```bash
sudo systemctl daemon-reload
sudo systemctl enable amberweb
sudo systemctl start amberweb
sudo systemctl status amberweb
```

### 7. Nginx como proxy inverso (opcional pero recomendado)
```nginx
server {
    listen 80;
    server_name tudominio.com www.tudominio.com;

    location / {
        proxy_pass http://127.0.0.1:5001;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        client_max_body_size 20M;
    }
}
```

## ── Pasos para Shared Hosting Hostinger ─────────────
1. Subir todos los archivos al directorio de tu dominio
2. Asegúrate de tener Python 3.10+ en el panel de Hostinger
3. Instalar dependencias: pip install -r requirements.txt --user
4. El archivo passenger_wsgi.py ya está configurado como punto de entrada
5. Crear el .env con tus keys

## ── Estructura de carpetas ──────────────────────────
```
amberweb/
├── app.py                  ← Backend principal
├── requirements.txt
├── passenger_wsgi.py       ← Para Hostinger Shared
├── .env.example            ← Renombrar a .env
├── amber.db                ← Se crea automáticamente
├── amber_errors.log        ← Se crea automáticamente
├── data/                   ← Imágenes usuarios (auto)
├── static/
│   └── style.css
└── templates/
    ├── index.html          ← Chat
    ├── login.html
    ├── register.html
    ├── menu.html
    ├── dashboard.html
    ├── galeria.html
    ├── ia_studio.html
    ├── herramientas.html
    ├── memoria.html
    ├── perfil.html
    ├── config.html
    ├── recuperar.html
    ├── admin.html          ← Panel admin (solo admin)
    ├── admin_usuario.html
    ├── admin_config.html
    ├── admin_logs.html
    ├── 404.html
    └── 403.html
```

## ── URLs del sistema ────────────────────────────────
- /           → Redirige al chat
- /menu       → Menú principal
- /chat       → Chat con Amber
- /ia-studio  → Editor de imágenes con IA
- /herramientas → BIN checker, proxy, traductor, etc.
- /galeria    → Galería de imágenes
- /dashboard  → Estadísticas
- /configuracion → Modelo e personalidad de Amber
- /perfil     → Perfil de usuario
- /memoria    → Recuerdos guardados
- /admin      → Panel administrador (solo ADMIN_USER)

## ── APIs usadas (gratuitas) ─────────────────────────
- Google Gemini: https://aistudio.google.com/apikey
- Groq: https://console.groq.com/keys
- BIN: binlist.net (sin key)
- Divisas: exchangerate-api.com (sin key)
- Proxies: proxyscrape.com, geonode.com (sin key)

## ── Creado por Yaw — AmberWeb v4.0 ─────────────────
