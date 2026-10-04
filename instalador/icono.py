"""Icono verde de Papa Field, sin dependencias externas."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path


def _chunk(etiqueta: bytes, datos: bytes) -> bytes:
    crc = zlib.crc32(etiqueta + datos) & 0xFFFFFFFF
    return struct.pack(">I", len(datos)) + etiqueta + datos + struct.pack(">I", crc)


def _png(lado: int) -> bytes:
    filas = bytearray()
    for y in range(lado):
        filas.append(0)
        for x in range(lado):
            filas.extend(_pixel(x, y, lado))
    ihdr = struct.pack(">IIBBBBB", lado, lado, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(filas), 9))
        + _chunk(b"IEND", b"")
    )


def _pixel(x: int, y: int, lado: int) -> tuple[int, int, int, int]:
    nx = (x + 0.5) / lado * 2 - 1
    ny = (y + 0.5) / lado * 2 - 1
    borde = nx * nx + ny * ny
    if borde > 1:
        return (0, 0, 0, 0)
    if borde > 0.82:
        return (13, 51, 18, 255)
    # Letra P, gruesa, legible también en 16 px.
    margen_x = 0.18
    if -0.42 < nx < -0.08 and -0.55 < ny < 0.55:
        return (255, 255, 255, 255)
    if -0.08 <= nx < 0.34 and -0.55 < ny < -0.05:
        panza = (nx - 0.08) ** 2 / 0.20 + (ny + 0.28) ** 2 / 0.09
        if panza <= 1 or nx < margen_x:
            return (255, 255, 255, 255)
    return (27, 94, 32, 255)


def escribir_icono(destino: Path) -> None:
    imagenes = [_png(lado) for lado in (16, 32, 48, 256)]
    cabecera = struct.pack("<HHH", 0, 1, len(imagenes))
    directorio = bytearray()
    desplazamiento = 6 + 16 * len(imagenes)
    blobs = bytearray()
    for lado, png in zip((16, 32, 48, 256), imagenes):
        ancho = 0 if lado >= 256 else lado
        alto = 0 if lado >= 256 else lado
        directorio.extend(struct.pack("<BBBBHHII", ancho, alto, 0, 0, 1, 32, len(png), desplazamiento))
        blobs.extend(png)
        desplazamiento += len(png)
    destino.write_bytes(cabecera + directorio + blobs)


def escribir_icns(destino: Path) -> None:
    """El ícono de Mac: cada tamaño es un PNG con su código de 4 letras."""
    tipos = (("icp4", 16), ("icp5", 32), ("ic11", 32), ("ic12", 64), ("ic07", 128), ("ic13", 256), ("ic08", 256), ("ic14", 512), ("ic09", 512), ("ic10", 1024))
    pngs: dict[int, bytes] = {}
    cuerpo = bytearray()
    for tipo, lado in tipos:
        png = pngs.setdefault(lado, _png(lado))
        cuerpo.extend(tipo.encode("ascii") + struct.pack(">I", 8 + len(png)) + png)
    destino.write_bytes(b"icns" + struct.pack(">I", 8 + len(cuerpo)) + cuerpo)


if __name__ == "__main__":
    import sys

    if "--mac" in sys.argv:
        salida = Path(__file__).with_name("papa-field.icns")
        escribir_icns(salida)
    else:
        salida = Path(__file__).with_name("papa-field.ico")
        escribir_icono(salida)
    print(salida)
