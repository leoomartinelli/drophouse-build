"""Categorias por pasta do Drive: com dois links (ex.: Eleve e GHS), cada categoria so e criada dentro do Drive
escolhido para ela, nunca em todos. O Google e simulado. Rodar: .venv/bin/python -m pytest tests -q"""
import time

import test_painel  # noqa: F401  (configura DATA_DIR/FOTOS_DIR temporarios antes de importar o app)
from test_painel import estado_limpo, local  # noqa: F401 (fixture)

import pytest

from app import core, drive

ELEVE = "https://drive.google.com/drive/folders/1PastaDoEleveXYZ"
GHS = "https://drive.google.com/drive/folders/2PastaDoGhsABCDE"


@pytest.fixture(autouse=True)
def sem_outros_servir():
    core.salvar_dias([])     # o id do Servir e o segundo da criacao: dois no mesmo segundo teriam o mesmo id


@pytest.fixture
def drive_falso(monkeypatch):
    """Login ok; cada pasta "criada" e anotada como (id da pasta base, nome da pasta)."""
    criadas = []
    monkeypatch.setattr(drive, "DISPONIVEL", True)
    monkeypatch.setattr(drive, "_credenciais", lambda: "credenciais")
    monkeypatch.setattr(drive, "build", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(drive, "gravar_voluntarios", lambda *a, **k: [])

    def pasta_filha(svc, nome, pai):
        criadas.append((pai, nome.rsplit(" ", 1)[0]))
        return f"{pai}-{len(criadas)}"
    monkeypatch.setattr(drive, "_pasta_filha", pasta_filha)
    return criadas


def servir(pastas, drives):
    r = local.post("/api/servir", json={"nome": f"Eleve {time.time_ns()}", "voluntarios": ["Ana"],
                                        "pastas_predefinidas": pastas, "drive_folders": drives})
    assert r.status_code == 200, r.text
    return r.json()


def test_cada_categoria_vai_so_para_o_seu_drive(drive_falso):
    sv = servir(["Eleven", "Voltz", "Bold", "Burn", "GHS"],
                [{"link": ELEVE, "nome": "Eleve", "categorias": ["Eleven", "Voltz", "Bold", "Burn"]},
                 {"link": GHS, "nome": "GHS", "categorias": ["GHS"]}])
    r = local.post(f"/api/servir/{sv['id']}/drive-pastas", json={})
    assert r.status_code == 200, r.text
    assert sorted(drive_falso) == sorted([("1PastaDoEleveXYZ", c) for c in ("Eleven", "Voltz", "Bold", "Burn")]
                                         + [("2PastaDoGhsABCDE", "GHS")])
    # as pastas criadas entram na lista do Servir ligadas a sua categoria
    auto = {f["categoria"]: f["link"] for f in r.json()["servir"]["drive_folders"] if f.get("auto")}
    assert auto["GHS"].split("/")[-1].startswith("2PastaDoGhsABCDE")
    assert auto["Voltz"].split("/")[-1].startswith("1PastaDoEleveXYZ")


def test_sem_escolha_vai_para_todos_como_antes(drive_falso):
    sv = servir(["Louvor"], [{"link": ELEVE, "nome": "Eleve"}, {"link": GHS, "nome": "GHS"}])
    assert all("categorias" not in d for d in sv["drive_folders"])
    assert local.post(f"/api/servir/{sv['id']}/drive-pastas", json={}).status_code == 200
    assert sorted(drive_falso) == [("1PastaDoEleveXYZ", "Louvor"), ("2PastaDoGhsABCDE", "Louvor")]


def test_lista_de_categorias_e_limpa_ao_salvar():
    # categoria que saiu do Servir sai tambem da lista do Drive; a ordem segue a das categorias
    sv = servir(["A", "B"], [{"link": ELEVE, "nome": "Eleve", "categorias": ["B", "Removida", " A "]}])
    assert sv["drive_folders"][0]["categorias"] == ["A", "B"]


def test_nenhuma_categoria_ligada_a_um_drive_e_recusado(drive_falso):
    sv = servir(["GHS"], [{"link": ELEVE, "nome": "Eleve", "categorias": []}])
    r = local.post(f"/api/servir/{sv['id']}/drive-pastas", json={})
    assert r.status_code == 400 and "Nenhuma categoria" in r.json()["detail"]
    assert drive_falso == []
