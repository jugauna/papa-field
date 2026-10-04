"""Surco con la API de NodeODM: el cliente de la web (services/odm.py) contra este servidor."""

import socket
import threading
import time

import pytest

from papa_field import nodo


@pytest.fixture
def servidor(tmp_path, surco_simulado, monkeypatch):
    import uvicorn

    from app.core.config import settings

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
    tareas = nodo.Tareas(tmp_path / "nodo")
    tareas.raiz.mkdir()
    threading.Thread(target=tareas.trabajar, daemon=True).start()
    server = uvicorn.Server(uvicorn.Config(nodo.crear_app(tareas), host="127.0.0.1", port=puerto, log_config=None))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    monkeypatch.setattr(settings, "nodeodm_url", f"http://127.0.0.1:{puerto}")
    yield tareas
    server.should_exit = True


def _esperar(odm, uuid, limite=30):
    fin = time.monotonic() + limite
    while time.monotonic() < fin:
        estado, progreso, mensaje = odm.normalize_info(odm.task_info(uuid))
        if estado in {"completed", "failed", "canceled"}:
            return estado, mensaje
        time.sleep(0.3)
    raise AssertionError("La tarea no terminó")


def test_la_web_cose_con_surco_como_con_nodeodm(servidor, fixtures, tmp_path):
    from app.services import odm

    ok, detalle = odm.odm_available()
    assert ok, detalle
    assert odm.odm_engine() == "surco"
    opciones = odm.job_options("notebook", "rgb")
    uuid = odm.create_task(opciones)
    fotos = sorted((fixtures / "vuelo").glob("*.JPG"))
    odm.upload_images(uuid, fotos)
    odm.commit_task(uuid)
    odm.assert_preset_applied(odm.task_info(uuid), opciones)  # devuelve las opciones como NodeODM
    estado, mensaje = _esperar(odm, uuid)
    assert estado == "completed", mensaje
    assert odm.task_info(uuid)["progress"] == 100
    orto, dsm = odm.fetch_odm_rasters(uuid, tmp_path / "resultado")
    assert orto.stat().st_size > 1000 and dsm is not None and dsm.is_file()
    assert servidor.leer(uuid)["preset"] == "rapido"  # fast-orthophoto → Surco rápido


def test_el_error_de_surco_llega_a_la_web(servidor, fixtures, surco_simulado):
    from app.services import odm

    # El Surco simulado termina con error si el pedido no tiene fotos con GPS.
    surco_simulado.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "Path(sys.argv[1], 'fin.json').write_text(json.dumps({'codigo': 1, 'mensaje': 'Las fotos no traen GPS'}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    uuid = odm.create_task(odm.job_options("calidad", "rgb"))
    odm.upload_images(uuid, sorted((fixtures / "vuelo").glob("*.JPG")))
    odm.commit_task(uuid)
    estado, mensaje = _esperar(odm, uuid)
    assert estado == "failed"
    assert odm.explain_failure(uuid) == "Las fotos no traen GPS"
    assert servidor.leer(uuid)["preset"] == "calidad"


def test_cancelar(servidor, fixtures):
    from app.services import odm

    uuid = odm.create_task(odm.job_options("rapido", "rgb"))
    odm.upload_images(uuid, sorted((fixtures / "vuelo").glob("*.JPG")))
    (servidor.ruta(uuid) / "surco").mkdir(parents=True)
    (servidor.ruta(uuid) / "surco" / "colgar").write_text("", encoding="utf-8")  # el simulado espera 60 s
    odm.commit_task(uuid)
    fin = time.monotonic() + 15
    while odm.task_info(uuid)["status"]["code"] != nodo.CORRIENDO and time.monotonic() < fin:
        time.sleep(0.2)
    odm.cancel_task(uuid)
    assert odm.normalize_info(odm.task_info(uuid))[0] == "canceled"
