"""Licencia de Papa Field: 30 días de prueba desde la instalación y después solo lectura.

La licencia completa la firma el portal (Ed25519) y llega al ingresar o al buscar
actualización; acá solo se verifica con la clave pública, así que funciona sin internet.
Vencida, se pueden abrir los proyectos y exportar, pero no crear, editar, calcular ni coser:
nadie pierde lo que hizo en el campo.

El inicio de la prueba queda en licencia.json (la carpeta de datos no se borra al desinstalar)
y en Windows también en el registro; vale la fecha más vieja. La fecha que se usa nunca vuelve
para atrás: atrasar el reloj no alarga la prueba.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

from papa_field import ed25519
from papa_field.rutas import carpeta_datos

DIAS_PRUEBA = 30
ARCHIVO = "licencia.json"
CLAVE_REGISTRO = r"Software\Papa Field"
# La privada está solo en el .env del portal (LICENCIA_CLAVE_PRIVADA).
CLAVE_PORTAL = bytes.fromhex("be3489f9996f63572d78f1ddf51f08241b51ab82a5172409b9336caa6300d14d")

SOLO_LECTURA = (
    "Papa Field está en solo lectura: terminó la prueba de {dias} días. Podés abrir los proyectos y "
    "exportar. Para seguir editando, pedí la licencia e ingresá con tu usuario en Configuración."
)


@dataclass(frozen=True)
class Estado:
    tipo: str  # licencia | prueba | vencida
    vence: date | None = None  # None en una licencia sin vencimiento
    dias: int | None = None  # días que quedan
    usuario: str = ""

    @property
    def solo_lectura(self) -> bool:
        return self.tipo == "vencida"

    def texto(self) -> str:
        """Para la barra: corto. Vacío con licencia sin vencimiento cerca."""
        if self.tipo == "vencida":
            return "Solo lectura: venció la prueba"
        if self.tipo == "prueba":
            return "Prueba: queda 1 día" if self.dias == 1 else f"Prueba: quedan {self.dias} días"
        if self.dias is not None and self.dias <= 15:
            return "Licencia: vence mañana" if self.dias <= 1 else f"Licencia: vence en {self.dias} días"
        return ""

    def detalle(self) -> str:
        """Para Configuración."""
        if self.tipo == "licencia":
            quien = f" de {self.usuario}" if self.usuario else ""
            hasta = f" hasta el {self.vence:%d/%m/%Y}" if self.vence else ", sin vencimiento"
            return f"Licencia{quien}{hasta}."
        if self.tipo == "prueba":
            quedan = "queda 1 día" if self.dias == 1 else f"quedan {self.dias} días"
            return (
                f"Prueba de {DIAS_PRUEBA} días: {quedan}, hasta el {self.vence:%d/%m/%Y}. "
                "Después queda en solo lectura hasta que ingreses con un usuario con licencia."
            )
        return SOLO_LECTURA.format(dias=DIAS_PRUEBA)


class SoloLectura(Exception):
    pass


# La autoprueba revisa la instalación en una carpeta temporal, con o sin prueba vencida.
_sin_control = False


def sin_control() -> None:
    global _sin_control
    _sin_control = True


# --- archivo y registro --------------------------------------------------------------------


def _leer() -> dict:
    try:
        datos = json.loads((carpeta_datos() / ARCHIVO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return datos if isinstance(datos, dict) else {}


def _guardar(datos: dict) -> None:
    ruta = carpeta_datos() / ARCHIVO
    temporal = ruta.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    temporal.replace(ruta)


def _fecha(texto) -> date | None:
    try:
        return date.fromisoformat(str(texto))
    except ValueError:
        return None


def _usa_registro() -> bool:
    """Solo con la carpeta de datos de verdad: los tests usan PAPA_FIELD_HOME."""
    return sys.platform == "win32" and not os.environ.get("PAPA_FIELD_HOME")


def _registro() -> date | None:
    if not _usa_registro():
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLAVE_REGISTRO) as clave:
            return _fecha(winreg.QueryValueEx(clave, "PruebaDesde")[0])
    except OSError:
        return None


def _anotar_registro(desde: date) -> None:
    if not _usa_registro():
        return
    import winreg

    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, CLAVE_REGISTRO) as clave:
            winreg.SetValueEx(clave, "PruebaDesde", 0, winreg.REG_SZ, desde.isoformat())
    except OSError:
        logging.exception("No se pudo anotar la prueba en el registro")


# --- licencia firmada ----------------------------------------------------------------------


def _b64(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


@lru_cache(maxsize=8)
def leer_licencia(token: str) -> dict | None:
    """El contenido si la firma es del portal; None si no. Formato: base64(json).base64(firma)."""
    try:
        cuerpo, firma = token.split(".")
        mensaje = _b64(cuerpo)
        if not ed25519.verificar(CLAVE_PORTAL, mensaje, _b64(firma)):
            return None
        datos = json.loads(mensaje)
    except (ValueError, binascii.Error):
        return None
    return datos if isinstance(datos, dict) else None


def _instalacion_id() -> str:
    from papa_field import portal

    return portal.leer()["instalacion_id"]


def guardar_licencia(token: str | None) -> None:
    """Lo que manda el portal: una licencia para esta instalación, o None si el usuario no tiene
    (o se la sacaron). Una licencia que no es de esta instalación no se guarda."""
    datos = _leer()
    if token:
        contenido = leer_licencia(token)
        if not contenido or contenido.get("instalacion") != _instalacion_id():
            logging.warning("El portal mandó una licencia que no es de esta instalación")
            return
        if datos.get("licencia") == token:
            return
        datos["licencia"] = token
    elif "licencia" in datos:
        del datos["licencia"]
    else:
        return
    _guardar(datos)


# --- estado --------------------------------------------------------------------------------


def estado(hoy: date | None = None) -> Estado:
    hoy = hoy or date.today()
    datos = _leer()
    guardadas = [fecha for fecha in (_fecha(datos.get("desde")), _registro()) if fecha]
    desde = min(guardadas) if guardadas else hoy
    visto = _fecha(datos.get("visto"))
    efectivo = max(hoy, visto) if visto else hoy
    if datos.get("desde") != desde.isoformat() or visto != efectivo:
        datos.update(desde=desde.isoformat(), visto=efectivo.isoformat())
        _guardar(datos)
    if _usa_registro() and _registro() != desde:
        _anotar_registro(desde)

    contenido = leer_licencia(datos["licencia"]) if datos.get("licencia") else None
    if contenido and contenido.get("instalacion") == _instalacion_id():
        hasta = _fecha(contenido.get("hasta")) if contenido.get("hasta") else None
        if hasta is None or efectivo <= hasta:
            dias = (hasta - efectivo).days if hasta else None
            return Estado("licencia", hasta, dias, str(contenido.get("usuario", "")))

    vence = desde + timedelta(days=DIAS_PRUEBA)
    if efectivo < vence:
        return Estado("prueba", vence, (vence - efectivo).days)
    return Estado("vencida", vence, 0)


def exigir_escritura() -> None:
    """Antes de crear, editar, calcular o coser."""
    if not _sin_control and estado().solo_lectura:
        raise SoloLectura(SOLO_LECTURA.format(dias=DIAS_PRUEBA))
