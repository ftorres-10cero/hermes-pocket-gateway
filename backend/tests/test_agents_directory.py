"""Gestión de agentes (/admin › Agentes): migración, sincronización con Hermes, edición e iconos."""

import json
import time

import pytest

from agentia_gateway.admin import hash_password
from agentia_gateway.agents import AgentDirectory

from .conftest import HEADERS, make_client
from .test_admin import ADMIN, PASSWORD, basic

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 40


class FakeRegistry:
    def __init__(self):
        self.data = {}

    def setting(self, key, default=None):
        return self.data.get(key, default)

    def set_setting(self, key, value):
        self.data[key] = json.loads(json.dumps(value))


def write_export(folder, profiles, age=0.0, avatars=None):
    (folder / "avatars").mkdir(parents=True, exist_ok=True)
    for pid, data in (avatars or {}).items():
        (folder / "avatars" / f"{pid}.png").write_bytes(data)
    (folder / "profiles.json").write_text(json.dumps({
        "exported_at": time.time() - age,
        "profiles": [
            {"id": pid, "name": name, "description": desc,
             "avatar": f"avatars/{pid}.png" if pid in (avatars or {}) else None}
            for pid, name, desc in profiles
        ],
    }))


HERMES = [("default", "Hermes", "General"), ("vigia", "Vigía", "Supervisa"), ("blog", "Blog", "Blog")]


def test_migra_el_ajuste_de_texto_antiguo():
    d = AgentDirectory(FakeRegistry(), legacy_agents="vigia | Vigía | Supervisa\nredactor | Redactor | Escribe")
    assert [a["id"] for a in d.public()] == ["default", "vigia", "redactor"]
    assert d.public()[1] == {"id": "vigia", "name": "Vigía", "description": "Supervisa"}


def test_sincroniza_altas_y_bajas_con_hermes(tmp_path):
    reg = FakeRegistry()
    d = AgentDirectory(reg, export_dir=str(tmp_path), legacy_agents="vigia | V | x\nborrado | B | y")
    write_export(tmp_path, HERMES)
    result = d.sync()
    assert result["added"] == ["blog"] and result["removed"] == ["borrado"]
    assert [a["id"] for a in d.public()] == ["default", "vigia", "blog"]
    assert d.public()[2]["name"] == "Blog"
    # Lo guardado sobrevive a un reinicio.
    assert [a["id"] for a in AgentDirectory(reg, export_dir=str(tmp_path)).public()] == ["default", "vigia", "blog"]


def test_exportacion_caducada_o_ausente_no_borra_nada(tmp_path):
    d = AgentDirectory(FakeRegistry(), export_dir=str(tmp_path), legacy_agents="vigia | V | x\nredactor | R | y")
    assert d.sync()["ok"] is False  # no hay profiles.json
    write_export(tmp_path, [("default", "Hermes", "")], age=3600)
    assert d.sync()["ok"] is False
    write_export(tmp_path, [("vigia", "V", "")])  # sin el profile principal: sospechosa
    assert d.sync()["ok"] is False
    assert [a["id"] for a in d.public()] == ["default", "vigia", "redactor"]


def test_sin_sincronizacion_automatica_solo_propone(tmp_path):
    d = AgentDirectory(FakeRegistry(), export_dir=str(tmp_path), legacy_agents="vigia | V | x")
    d.replace([{"id": "default", "name": "Hermes"}, {"id": "vigia", "name": "V"}], autosync=False)
    write_export(tmp_path, HERMES)
    assert [a["id"] for a in d.public()] == ["default", "vigia"]
    assert [n["id"] for n in d.describe()["new"]] == ["blog"]


def test_editar_deja_de_seguir_a_hermes(tmp_path):
    d = AgentDirectory(FakeRegistry(), export_dir=str(tmp_path))
    write_export(tmp_path, HERMES)
    d.sync()
    entries = d.describe()["entries"]
    for e in entries:
        if e["id"] == "vigia":
            e["name"] = "Vigilante"
    d.replace(entries)
    write_export(tmp_path, [("default", "Hermes", "G"), ("vigia", "Vigía 2", "Otra"), ("blog", "Blog v2", "B")])
    d.sync()
    names = {a["id"]: a["name"] for a in d.public()}
    assert names["vigia"] == "Vigilante" and names["blog"] == "Blog v2"


def test_ocultar_reordenar_y_validar():
    d = AgentDirectory(FakeRegistry(), legacy_agents="vigia | V | x\nredactor | R | y")
    d.replace([{"id": "redactor", "name": "R"}, {"id": "default", "name": "H"}, {"id": "vigia", "name": "V", "enabled": False}])
    assert [a["id"] for a in d.public()] == ["redactor", "default"]
    assert d.ids() == {"redactor", "default"}
    with pytest.raises(ValueError):
        d.replace([{"id": "vigia"}])  # sin el principal
    with pytest.raises(ValueError):
        d.replace([{"id": "default"}, {"id": "Malo/Id"}])
    with pytest.raises(ValueError):
        d.replace([{"id": "default"}, {"id": "x"}, {"id": "x"}])


def test_iconos_avatar_de_hermes_y_propio(tmp_path):
    exp, icons = tmp_path / "export", tmp_path / "icons"
    d = AgentDirectory(FakeRegistry(), export_dir=str(exp), icons_dir=str(icons))
    write_export(exp, HERMES, avatars={"vigia": PNG})
    d.sync()
    vigia = next(a for a in d.public() if a["id"] == "vigia")
    assert vigia["icon_url"].startswith("/api/v1/agents/vigia/icon?v=")
    assert "icon_url" not in next(a for a in d.public() if a["id"] == "blog")
    assert d.icon("vigia") == (PNG, "image/png")
    d.set_icon("vigia", JPEG)
    assert d.icon("vigia") == (JPEG, "image/jpeg") and (icons / "vigia.jpg").is_file()
    assert next(a for a in d.public() if a["id"] == "vigia")["icon_url"] != vigia["icon_url"]
    d.delete_icon("vigia")
    assert d.icon("vigia") == (PNG, "image/png")
    with pytest.raises(ValueError):
        d.set_icon("vigia", b"GIF89a....")
    with pytest.raises(ValueError):
        d.set_icon("noexiste", PNG)


def test_avatar_fuera_de_la_exportacion_se_ignora(tmp_path):
    exp = tmp_path / "export"
    exp.mkdir()
    (tmp_path / "secreto.png").write_bytes(PNG)
    (exp / "profiles.json").write_text(json.dumps({"exported_at": time.time(), "profiles": [
        {"id": "default", "name": "H"}, {"id": "vigia", "name": "V", "avatar": "../secreto.png"}]}))
    d = AgentDirectory(FakeRegistry(), export_dir=str(exp))
    d.sync()
    assert d.icon("vigia") is None


def test_api_de_la_app_y_del_admin(hermes, tmp_path):
    exp = tmp_path / "export"
    write_export(exp, HERMES, avatars={"blog": PNG})
    with make_client(hermes, admin_password_hash=hash_password(PASSWORD), hermes_export_dir=str(exp),
                     agent_icons_dir=str(tmp_path / "icons")) as c:
        body = c.get("/api/v1/agents", headers=HEADERS).json()
        assert [a["id"] for a in body["agents"]] == ["default", "vigia", "blog"]  # autosync de serie
        icon = c.get(body["agents"][2]["icon_url"], headers=HEADERS)
        assert icon.status_code == 200 and icon.content == PNG and icon.headers["content-type"] == "image/png"
        assert c.get("/api/v1/agents/vigia/icon", headers=HEADERS).status_code == 404
        assert c.get("/api/v1/agents/blog/icon").status_code == 401

        # Admin: lectura, escritura (con X-Admin), icono propio y sincronización.
        state = c.get("/admin/api/agents", headers=basic(PASSWORD)).json()
        assert state["export"]["ok"] and state["autosync"] is True
        entries = state["entries"]
        for e in entries:
            e["enabled"] = e["id"] != "vigia"
        assert c.post("/admin/api/agents", headers=basic(PASSWORD), json={"entries": entries}).status_code == 403
        saved = c.post("/admin/api/agents", headers=ADMIN, json={"entries": entries}).json()
        assert [e["enabled"] for e in saved["entries"]] == [True, False, True]
        assert "vigia" not in [a["id"] for a in c.get("/api/v1/agents", headers=HEADERS).json()["agents"]]
        assert c.post("/api/v1/sessions", headers=HEADERS, json={"agent": "vigia"}).json()["code"] == "unknown_agent"

        r = c.post("/admin/api/agents/icon?id=vigia", headers={**ADMIN, "Content-Type": "image/jpeg"}, content=JPEG)
        assert r.status_code == 200 and next(e for e in r.json()["entries"] if e["id"] == "vigia")["icon"] == "custom"
        bad = c.post("/admin/api/agents/icon?id=vigia", headers=ADMIN, content=b"no es imagen")
        assert bad.status_code == 400
        assert c.post("/admin/api/agents", headers=ADMIN, json={"entries": [{"id": "vigia"}]}).status_code == 400

        write_export(exp, HERMES[:2])  # se borra blog en Hermes
        synced = c.post("/admin/api/agents/sync", headers=ADMIN, json={}).json()
        assert synced["sync"]["removed"] == ["blog"]
        assert [e["id"] for e in synced["entries"]] == ["default", "vigia"]
        changes = c.get("/admin/api/config", headers=basic(PASSWORD)).json()["changes"]
        assert any(ch["key"] == "agents" for ch in changes)


def test_default_vale_aunque_este_oculto(hermes):
    with make_client(hermes) as c:
        c.app.state.agents.replace([{"id": "default", "name": "H", "enabled": False}])
        assert c.get("/api/v1/agents", headers=HEADERS).json()["agents"] == []
        assert c.post("/api/v1/sessions", headers=HEADERS, json={}).status_code == 200
