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
