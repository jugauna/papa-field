import pytest

from papa_field import api, cosido


def test_hacen_falta_tres_fotos():
    project = api.crear_proyecto("Sin fotos")
    api.crear_vuelo("2026-09-18-vacio")
    with pytest.raises(api.ErrorUsuario, match="3 fotos"):
        cosido.empezar(project.id, "2026-09-18-vacio", "rapido", "rgb")
