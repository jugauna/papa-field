import pytest

from papa_field import api


def test_el_nombre_del_vuelo_sigue_las_reglas_de_la_web():
    assert api.crear_vuelo("2026-09-18 lote norte")["name"] == "2026-09-18-lote-norte"
    for malo in ("lote/../x", "x" * 90):
        with pytest.raises((api.ErrorUsuario, ValueError)):
            api.crear_vuelo(malo)


def test_subir_fotos_mrk_y_rechazar_zip(fixtures, tmp_path):
    api.crear_vuelo("2026-09-18-ruta")
    for archivo in (fixtures / "vuelo").iterdir():
        assert not api.subir_archivo("2026-09-18-ruta", archivo)["skipped"]
    zip_falso = tmp_path / "todo.zip"
    zip_falso.write_bytes(b"PK")
    with pytest.raises(api.ErrorUsuario, match="no permitido"):
        api.subir_archivo("2026-09-18-ruta", zip_falso)
    vuelo = api.vuelos()[0]
    assert (vuelo["rgb"], vuelo["ms"], vuelo["files"]) == (3, 0, 4)
    repetida = next((fixtures / "vuelo").glob("*.JPG"))
    assert api.subir_archivo("2026-09-18-ruta", repetida)["skipped"]


def test_los_vuelos_se_ordenan_por_fecha_como_en_la_web():
    for nombre in ("2026-09-01-a", "sin-fecha", "2026-09-18-b"):
        api.crear_vuelo(nombre)
    assert [v["name"] for v in api.vuelos()] == ["2026-09-18-b", "2026-09-01-a", "sin-fecha"]
    api.borrar_vuelo("sin-fecha")
    assert "sin-fecha" not in [v["name"] for v in api.vuelos()]


def test_un_archivo_ilegible_no_corta_la_copia(monkeypatch, tmp_path):
    """El disco de red (P:) se cortó con un archivo en medio de la copia (FileNotFoundError, 0.10.0):
    se reintenta y, si sigue sin leerse, es un aviso de ese archivo y no un error de toda la copia."""
    from papa_field import api

    api.crear_vuelo("ruta-red")
    bueno, malo = tmp_path / "DJI_0001_D.JPG", tmp_path / "DJI_0002_D.JPG"
    bueno.write_bytes(b"\xff\xd8\xff\xd9")
    malo.write_bytes(b"\xff\xd8\xff\xd9")
    intentos = []
    original = api._archivo

    def archivo(ruta):
        if ruta == malo:
            intentos.append(1)
            raise FileNotFoundError(2, "No such file or directory", str(ruta))
        return original(ruta)

    monkeypatch.setattr(api, "_archivo", archivo)
    monkeypatch.setattr(api.time, "sleep", lambda _s: None)
    monkeypatch.setattr(api, "_enlazar", lambda *_a, **_k: None)  # un disco de red no se enlaza: se copia
    assert api.subir_archivo("ruta-red", bueno)
    with pytest.raises(api.ErrorUsuario, match="disco de red"):
        api.subir_archivo("ruta-red", malo)
    assert len(intentos) == 3


def test_las_fotos_del_mismo_disco_se_enlazan_y_si_no_se_copian(monkeypatch, tmp_path):
    """Un vuelo con las dos cámaras son ~80 GB: si las fotos ya están en el disco del Depósito se
    enlazan (sin ocupar lugar ni tardar); si no se puede, se copia como siempre."""
    import os

    api.crear_vuelo("ruta-enlace")
    foto = tmp_path / "DJI_0001_D.JPG"
    foto.write_bytes(b"\xff\xd8\xff\xd9" * 100)
    fila = api.subir_archivo("ruta-enlace", foto)
    assert fila["enlazado"] and not fila["skipped"]
    from app.services.deposito import resolve_flight

    ruta = resolve_flight("ruta-enlace") / "DJI_0001_D.JPG"
    assert os.path.samefile(ruta, foto) and ruta.stat().st_nlink >= 2
    # Repetir salta la que ya está, y sobrescribir la reemplaza.
    assert api.subir_archivo("ruta-enlace", foto)["skipped"] is True
    assert api.subir_archivo("ruta-enlace", foto, sobrescribir=True)["enlazado"] is True
    # Borrar la carpeta del Depósito no toca el original.
    api.borrar_vuelo("ruta-enlace")
    assert foto.read_bytes() == b"\xff\xd8\xff\xd9" * 100

    # Si el sistema no deja enlazar (otro tipo de disco), se copia.
    api.crear_vuelo("ruta-copia")
    monkeypatch.setattr(os, "link", lambda *_a, **_k: (_ for _ in ()).throw(OSError("sin enlaces")))
    copiada = api.subir_archivo("ruta-copia", foto)
    assert not copiada.get("enlazado") and not copiada["skipped"]
    assert not os.path.samefile(resolve_flight("ruta-copia") / "DJI_0001_D.JPG", foto)
    # Un tipo o un tamaño que la copia normal rechaza no se cuela por el enlace.
    with pytest.raises(api.ErrorUsuario, match="Tipo no permitido"):
        api.subir_archivo("ruta-copia", _escribir(tmp_path / "datos.nav", b"x"))


def _escribir(ruta, contenido: bytes):
    ruta.write_bytes(contenido)
    return ruta
