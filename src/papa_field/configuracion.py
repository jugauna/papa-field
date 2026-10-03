"""Preferencias de esta computadora (configuracion.json en la carpeta de datos)."""

from __future__ import annotations

import json

from papa_field.rutas import carpeta_datos

ARCHIVO = "configuracion.json"
POR_DEFECTO = {
    "report_org": "Papa Analytics",
    "report_contact": "",
    # Igual que la web: el mapa base es satelital.
    "mapa_satelital": True,
    "capas_ocultas": [],
    "enviar_errores": True,
    "ultimo_proyecto_id": "",
}


def leer() -> dict:
    ruta = carpeta_datos() / ARCHIVO
    datos = dict(POR_DEFECTO)
    if ruta.is_file():
        try:
            guardado = json.loads(ruta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            guardado = {}
        if isinstance(guardado, dict):
            datos.update({clave: valor for clave, valor in guardado.items() if clave in POR_DEFECTO})
    return datos


def guardar(**cambios) -> dict:
    datos = leer()
    datos.update({clave: valor for clave, valor in cambios.items() if clave in POR_DEFECTO})
    ruta = carpeta_datos() / ARCHIVO
    temporal = ruta.with_suffix(".json.tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporal.replace(ruta)
    return datos
