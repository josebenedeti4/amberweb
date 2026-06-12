"""
passenger_wsgi.py — Punto de entrada para Hostinger Shared Hosting
Coloca este archivo en la raíz de tu dominio (public_html o carpeta del proyecto)
"""
import sys
import os

# Ruta al proyecto (ajusta según donde lo subas en Hostinger)
PROYECTO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROYECTO)

# Activa el virtualenv si existe
VENV = os.path.join(PROYECTO, 'venv', 'lib')
if os.path.exists(VENV):
    for d in os.listdir(VENV):
        site = os.path.join(VENV, d, 'site-packages')
        if os.path.exists(site):
            sys.path.insert(0, site)

from app import app as application
