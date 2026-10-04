"""Windows instalado sin .exe propio: el Python oficial en python\ y el código en src\ y web\."""

import sys

from papa_field import portal, rutas


def _armar(tmp_path):
    (tmp_path / "python").mkdir()
    (tmp_path / "src" / "papa_field").mkdir(parents=True)
    (tmp_path / "web_commit.txt").write_text("6e09271\n", encoding="utf-8")
    return tmp_path / "src" / "papa_field" / "rutas.py"


def test_reconoce_la_app_instalada(monkeypatch, tmp_path):
    monkeypatch.setattr(rutas, "__file__", str(_armar(tmp_path)))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "python"))
    assert rutas.raiz_instalada() == tmp_path.resolve()


def test_la_copia_de_desarrollo_no_es_instalada(monkeypatch, tmp_path):
    monkeypatch.setattr(rutas, "__file__", str(_armar(tmp_path)))
    # Otro Python (el del .venv): aunque estén las carpetas, no es la app instalada.
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "otro"))
    assert rutas.raiz_instalada() is None


def test_el_script_de_actualizacion_reabre_con_pythonw_si_falla(tmp_path):
    texto = portal.SCRIPT.format(
        log=tmp_path / "a.log", log_setup=tmp_path / "s.log", marca="m", pid=1, setup=tmp_path / "setup.exe",
        exe=r"C:\Programs\Papa Field\python\pythonw.exe", argumentos='-ArgumentList "-m", "papa_field"', tarea="t",
    )
    assert 'if ($proceso.ExitCode -ne 0) { Start-Process -FilePath "C:\Programs\Papa Field\python\pythonw.exe" -ArgumentList "-m", "papa_field" }' in texto


def _version(carpeta, texto):
    from papa_field import instalar

    for nombre in instalar.CARPETAS:
        (carpeta / nombre).mkdir(parents=True, exist_ok=True)
        (carpeta / nombre / "version.txt").write_text(texto, encoding="utf-8")
    for nombre in instalar.ARCHIVOS:
        (carpeta / nombre).write_text(texto, encoding="utf-8")


def test_instalar_reemplaza_la_version_y_borra_lo_de_inno(tmp_path):
    from papa_field import instalar

    nueva, destino = tmp_path / "nueva", tmp_path / "Papa Field"
    _version(nueva, "0.9.3")
    _version(destino, "0.9.2")
    (destino / "unins000.exe").write_text("viejo", encoding="utf-8")
    (destino / "_internal").mkdir()
    instalar.copiar(nueva, destino)
    assert (destino / "src" / "version.txt").read_text(encoding="utf-8") == "0.9.3"
    assert not (destino / "unins000.exe").exists() and not (destino / "_internal").exists()
    assert not list(destino.glob(".anterior*"))


def test_si_la_copia_falla_vuelve_la_version_anterior(tmp_path, monkeypatch):
    import shutil

    from papa_field import instalar

    nueva, destino = tmp_path / "nueva", tmp_path / "Papa Field"
    _version(nueva, "0.9.3")
    _version(destino, "0.9.2")

    def fallar(*_args, **_kwargs):
        raise OSError("disco lleno")

    monkeypatch.setattr(shutil, "copy2", fallar)
    import pytest

    with pytest.raises(OSError):
        instalar.copiar(nueva, destino)
    assert (destino / "python" / "version.txt").read_text(encoding="utf-8") == "0.9.2"
    assert (destino / "web_commit.txt").read_text(encoding="utf-8") == "0.9.2"
    assert not list(destino.glob(".anterior*"))


def test_una_sobra_de_la_vez_anterior_no_frena_la_instalacion(tmp_path):
    """Windows a veces deja la carpeta de respaldo anterior a medio borrar."""
    from papa_field import instalar

    nueva, destino = tmp_path / "nueva", tmp_path / "Papa Field"
    _version(nueva, "0.9.4")
    _version(destino, "0.9.3")
    (destino / ".anterior").mkdir()
    instalar.copiar(nueva, destino)
    assert (destino / "src" / "version.txt").read_text(encoding="utf-8") == "0.9.4"
