"""Firmas Ed25519 (RFC 8032) en Python puro, para verificar la licencia que firma el portal.

Sin `cryptography` ni PyNaCl: traen una DLL propia y el Control inteligente de aplicaciones de
Windows bloquea las DLL sin reputación, como le pasó a pycolmap 3.12.6. Verificar una firma
tarda unos milisegundos, y se hace una vez por licencia nueva.
"""

from __future__ import annotations

import hashlib

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _h(dato: bytes) -> int:
    return int.from_bytes(hashlib.sha512(dato).digest(), "little")


def _sumar(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    pa = (y1 - x1) * (y2 - x2) % _P
    pb = (y1 + x1) * (y2 + x2) % _P
    pc = t1 * 2 * _D * t2 % _P
    pd = z1 * 2 * z2 % _P
    e, f, g, h = pb - pa, pd - pc, pd + pc, pb + pa
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _por(s: int, punto):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _sumar(q, punto)
        punto = _sumar(punto, punto)
        s >>= 1
    return q


def _iguales(a, b) -> bool:
    x1, y1, z1, _ = a
    x2, y2, z2, _ = b
    return (x1 * z2 - x2 * z1) % _P == 0 and (y1 * z2 - y2 * z1) % _P == 0


def _x(y: int, signo: int) -> int | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    if x2 == 0:
        return None if signo else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _I % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != signo:
        x = _P - x
    return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _comprimir(punto) -> bytes:
    x, y, z, _ = punto
    zi = pow(z, _P - 2, _P)
    x, y = x * zi % _P, y * zi % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _descomprimir(dato: bytes):
    if len(dato) != 32:
        return None
    y = int.from_bytes(dato, "little")
    signo = y >> 255
    y &= (1 << 255) - 1
    x = _x(y, signo)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _secreto(semilla: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(semilla).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def clave_publica(semilla: bytes) -> bytes:
    a, _ = _secreto(semilla)
    return _comprimir(_por(a, _G))


def firmar(semilla: bytes, mensaje: bytes) -> bytes:
    """Para los tests: el portal firma con `cryptography`."""
    a, prefijo = _secreto(semilla)
    publica = _comprimir(_por(a, _G))
    r = _h(prefijo + mensaje) % _L
    rs = _comprimir(_por(r, _G))
    s = (r + _h(rs + publica + mensaje) * a) % _L
    return rs + int.to_bytes(s, 32, "little")


def verificar(publica: bytes, mensaje: bytes, firma: bytes) -> bool:
    if len(publica) != 32 or len(firma) != 64:
        return False
    a = _descomprimir(publica)
    r = _descomprimir(firma[:32])
    if a is None or r is None:
        return False
    s = int.from_bytes(firma[32:], "little")
    if s >= _L:
        return False
    k = _h(firma[:32] + publica + mensaje) % _L
    return _iguales(_por(s, _G), _sumar(r, _por(k, a)))
