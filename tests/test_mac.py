"""Lo propio de Mac que se puede probar desde cualquier sistema."""

import sys
import tkinter as tk
from pathlib import Path

import pytest

from papa_field import portal, rutas, widgets


def test_carpeta_de_datos_en_mac(monkeypatch, tmp_path):
    monkeypatch.delenv("PAPA_FIELD_HOME", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert rutas.carpeta_datos() == tmp_path / "Library" / "Application Support" / "Papa Field"


def test_boton_de_mac_respeta_colores_y_estado():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("sin pantalla")
    try:
        clics = []
        b = widgets._BotonMac(root, command=lambda: clics.append(1), text="Generar índice", bg=widgets.AZUL, fg=widgets.BLANCO)
        b.invoke()
        assert clics == [1] and b.cget("bg") == widgets.AZUL
        b.configure(state="disabled")
        b.invoke()
        assert clics == [1]
        b.configure(state="normal", command=lambda: clics.append(2))
        b.invoke()
        assert clics == [1, 2] and b["command"] is not None
    finally:
        root.destroy()


def test_script_de_actualizacion_de_mac(tmp_path):
    texto = portal.SCRIPT_MAC.format(
        log=tmp_path / "actualizacion.log", marca="abc", pid=123, carpeta=tmp_path,
        zip=tmp_path / "PapaField-0.9.0-macos.zip", app="/Applications/Papa Field.app",
    )
    assert 'anotar "Arrancó abc"' in texto and "kill -0 123" in texto
    assert 'ditto -x -k "' in texto and 'open "/Applications/Papa Field.app"' in texto
    # La app vieja trabada se cierra antes de cambiarla: si no, `open` la traería al frente.
    assert texto.index("kill -9 123") < texto.index("ditto -x -k")
    # Si el cambio falla, vuelve la app anterior antes de abrirla.
    assert texto.index('mv "/Applications/Papa Field.app.anterior" "/Applications/Papa Field.app"') < texto.index("open ")


def test_letras_mas_grandes_en_mac(monkeypatch):
    # Tk en Mac: 9 pt = 9 píxeles. Se agranda a 13, como las apps de Mac; en Windows queda igual.
    monkeypatch.setattr(widgets, "ESCALA_LETRA", 1.4)
    assert widgets.tam_letra(9) == 13 and widgets.tam_letra(8) == 11
    monkeypatch.setattr(widgets, "ESCALA_LETRA", 1.0)
    assert widgets.tam_letra(9) == 9
