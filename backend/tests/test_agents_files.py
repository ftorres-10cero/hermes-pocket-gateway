"""Agentes elegibles (doc 39 §2.1), continuar conversaciones (§2.2) y ficheros (§11)."""

import os

from agentia_gateway.agents import parse_agents
from agentia_gateway.files import safe_name

from .conftest import HEADERS, INTERNAL_HEADERS, make_client, sse

AGENTS = "default | Hermes | General\nvigia | Vigía | Supervisa\nredactor | Redactor | Escribe"


def _client(hermes, tmp_path, **overrides):
    files, work = tmp_path / "files", tmp_path / "workspace"
    files.mkdir()
    work.mkdir()
    c = make_client(hermes, files_dir=str(files), workspace_dir=str(work), **overrides)
    return c, files, work


def test_parse_agents_incluye_default_y_descarta_ids_malos():
    agents = parse_agents("vigia | Vigía | Supervisa\nMalo/Id | x\nvigia | otra\n\n# comentario")
    assert [a["id"] for a in agents] == ["default", "vigia"]
    assert agents[1] == {"id": "vigia", "name": "Vigía", "description": "Supervisa"}


def test_lista_de_agentes_y_sesion_con_agente(hermes, tmp_path):
    c, _, _ = _client(hermes, tmp_path)
    with c:
        c.app.state.agents.replace([{**a, "enabled": True} for a in parse_agents(AGENTS)])
        body = c.get("/api/v1/agents", headers=HEADERS).json()
        assert [a["id"] for a in body["agents"]] == ["default", "vigia", "redactor"] and body["default"] == "default"
        resp = c.post("/api/v1/sessions", headers=HEADERS, json={"agent": "vigia"})
        assert resp.status_code == 200 and resp.json()["agent"] == "vigia"
        assert ("POST", "/p/vigia/api/sessions") in [call[:2] for call in hermes.calls]
        assert c.post("/api/v1/sessions", headers=HEADERS, json={"agent": "noexiste"}).json()["code"] == "unknown_agent"

        hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "hola"}), ("done", {}))
        sid = resp.json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()  # ready
            ws.send_json({"type": "message.user", "id": "u1", "session_id": sid, "content": {"text": "hola"}})
            while ws.receive_json().get("state") != "idle":
                pass
        assert hermes.chat_paths() == [f"/p/vigia/api/sessions/{sid}/chat/stream"]


def test_sesion_que_continua_lleva_el_contexto_en_el_primer_mensaje(hermes, tmp_path):
    c, _, _ = _client(hermes, tmp_path)
    with c:
        sid = c.post("/api/v1/sessions", headers=HEADERS, json={"context": "Usuario: hola\nAgente: qué tal"}).json()["id"]
        hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "ok"}), ("done", {}))
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            for n in (1, 2):
                ws.send_json({"type": "message.user", "id": f"u{n}", "session_id": sid, "content": {"text": f"sigue {n}"}})
                while ws.receive_json().get("state") != "idle":
                    pass
        first, second = (call["message"] for call in hermes.chat_calls())
        assert first.startswith("[Contexto: la conversación anterior") and "Agente: qué tal" in first and first.endswith("sigue 1")
        assert second == "sigue 2"


def test_subir_adjuntar_y_descargar(hermes, tmp_path):
    c, files, _ = _client(hermes, tmp_path)
    with c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        up = c.post(f"/api/v1/sessions/{sid}/files", headers={**HEADERS, "X-File-Name": "informe%20final.pdf",
                                                             "Content-Type": "application/pdf"}, content=b"%PDF-1.4 hola")
        assert up.status_code == 200, up.text
        meta = up.json()
        assert meta["name"] == "informe final.pdf" and meta["mime"] == "application/pdf" and meta["size"] == 13
        stored = files / safe_name(sid) / "informe final.pdf"
        assert stored.read_bytes() == b"%PDF-1.4 hola" and oct(stored.stat().st_mode)[-3:] == "644"

        hermes.stream_body = sse(("assistant.completed", {"message_id": "m1", "content": "visto"}), ("done", {}))
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json({"type": "message.user", "id": "u1", "session_id": sid,
                          "content": {"text": "revísalo", "attachments": [{"id": meta["id"]}]}})
            while ws.receive_json().get("state") != "idle":
                pass
        sent = hermes.chat_calls()[0]["message"]
        assert sent.startswith("revísalo") and f"/movil/{safe_name(sid)}/informe final.pdf (application/pdf, 13 B)" in sent

        got = c.get(f"/api/v1/files/{meta['id']}", headers=HEADERS)
        assert got.status_code == 200 and got.content == b"%PDF-1.4 hola"
        assert c.get("/api/v1/files/f_noexiste", headers=HEADERS).status_code == 404


def test_subida_sin_carpeta_configurada_o_demasiado_grande(hermes, tmp_path):
    with make_client(hermes) as c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        r = c.post(f"/api/v1/sessions/{sid}/files", headers={**HEADERS, "X-File-Name": "a.txt"}, content=b"x")
        assert r.status_code == 503 and r.json()["code"] == "files_unavailable"
    c, files, _ = _client(hermes, tmp_path)
    with c:
        c.app.state.config.set("upload_max_mb", 1)
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        r = c.post(f"/api/v1/sessions/{sid}/files", headers={**HEADERS, "X-File-Name": "a.bin"}, content=b"x" * (1_048_576 + 1))
        assert r.status_code == 413  # lo corta el filtro de red por Content-Length, antes de escribir nada
        folder = files / safe_name(sid)
        assert not folder.exists() or not any(folder.iterdir())


def test_adjunto_de_otra_sesion_se_rechaza(hermes, tmp_path):
    c, _, _ = _client(hermes, tmp_path)
    with c:
        a = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        b = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        fid = c.post(f"/api/v1/sessions/{a}/files", headers={**HEADERS, "X-File-Name": "x.txt"}, content=b"x").json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{b}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ws.send_json({"type": "message.user", "id": "u1", "session_id": b, "content": {"text": "", "attachments": [{"id": fid}]}})
            msgs = [ws.receive_json(), ws.receive_json()]
        assert msgs[1]["type"] == "error" and msgs[1]["code"] == "file_not_found"
        assert hermes.chat_calls() == []


def test_el_agente_comparte_un_fichero(hermes, tmp_path):
    c, _, work = _client(hermes, tmp_path)
    (work / "salida").mkdir()
    (work / "salida" / "tabla.csv").write_text("a,b\n1,2\n")
    os.symlink("/etc/passwd", work / "fuga")
    with c:
        sid = c.post("/api/v1/sessions", headers=HEADERS).json()["id"]
        with c.websocket_connect(f"/api/v1/sessions/{sid}/stream", headers=HEADERS) as ws:
            ws.receive_json()
            ok = c.post("/internal/v1/share-file", headers=INTERNAL_HEADERS,
                        json={"path": f"{work}/salida/tabla.csv", "title": "Resultados"}).json()
            assert ok["shared"] is True and ok["name"] == "tabla.csv"
            msg = ws.receive_json()
        assert msg["type"] == "file.shared" and msg["title"] == "Resultados"
        assert msg["file"] == {"id": ok["id"], "name": "tabla.csv", "mime": "text/csv", "size": 8}
        assert c.get(f"/api/v1/files/{ok['id']}", headers=HEADERS).content == b"a,b\n1,2\n"

        for bad in (f"{work}/../secreto", f"{work}/fuga", "/etc/passwd", f"{work}/salida", "relativa.txt"):
            r = c.post("/internal/v1/share-file", headers=INTERNAL_HEADERS, json={"path": bad}).json()
            assert r["shared"] is False, bad
        assert c.post("/internal/v1/share-file", json={"path": f"{work}/salida/tabla.csv"}).status_code == 403
