"""Lider muda o Servir (nome/link das pastas do Drive, categorias): os PCs auxiliares atualizam.
Rodar: .venv/bin/python -m pytest tests -q"""
import time

import test_painel  # noqa: F401  (configura DATA_DIR/FOTOS_DIR temporarios antes de importar o app)
from test_painel import local

import pytest

from app import core, lan
from app.core import E

SERVIR = {"id": "77", "nome": "Culto", "voluntarios": ["Ana"], "pastas_predefinidas": ["Louvor", "Kids"],
          "drive_folders": [{"link": "https://drive.google.com/drive/folders/AAA", "nome": "Pasta antiga"}],
          "local_path": "/pasta/deste/pc"}


class Resposta:
    def __init__(self, dados, status=200):
        self.dados, self.status_code = dados, status

    def json(self):
        return self.dados


@pytest.fixture
def auxiliar(monkeypatch):
    antes = (E.network_mode, E.lider_detectado)
    E.network_mode = "auxiliar"
    E.lider_detectado = {"ip": "10.0.0.5", "port": 50007}
    E.active_servir = dict(SERVIR)
    criadas = []
    monkeypatch.setattr(core, "criar_estrutura_servir", lambda s: criadas.append(list(s["pastas_predefinidas"])))
    lider = {"servir": dict(SERVIR)}
    monkeypatch.setattr(lan.requests, "get", lambda url, timeout: Resposta(lider["servir"]))
    yield lider, criadas
    E.network_mode, E.lider_detectado = antes
    E.active_servir = None


def test_nome_e_link_da_pasta_do_drive_mudam_no_auxiliar(auxiliar):
    lider, _ = auxiliar
    lider["servir"] = {**SERVIR, "drive_folders": [{"link": "https://drive.google.com/drive/folders/BBB",
                                                     "nome": "Culto 11h"}], "local_path": "/pasta/do/lider"}
    assert lan.atualizar_do_lider() is True
    assert E.active_servir["drive_folders"] == [{"link": "https://drive.google.com/drive/folders/BBB",
                                                 "nome": "Culto 11h"}]
    assert E.active_servir["local_path"] == "/pasta/deste/pc"          # a pasta local e de cada PC


def test_categorias_renomeadas_mudam_e_criam_as_pastas(auxiliar):
    lider, criadas = auxiliar
    lider["servir"] = {**SERVIR, "pastas_predefinidas": ["Louvor", "Infantil"]}
    assert lan.atualizar_do_lider() is True
    assert E.active_servir["pastas_predefinidas"] == ["Louvor", "Infantil"]
    assert criadas == [["Louvor", "Infantil"]]


def test_sem_mudanca_ou_outro_servir_nao_mexe(auxiliar):
    lider, _ = auxiliar
    assert lan.atualizar_do_lider() is False
    lider["servir"] = {**SERVIR, "id": "99", "nome": "Outro"}
    assert lan.atualizar_do_lider() is False
    assert E.active_servir["nome"] == "Culto"


def test_atualizar_nao_reinicia_copia_em_andamento(auxiliar):
    lider, _ = auxiliar
    E.transfer = {"estado": "rodando", "feitos": 3, "total": 10}
    lider["servir"] = {**SERVIR, "nome": "Culto da Noite"}
    lan.atualizar_do_lider()
    assert E.transfer["estado"] == "rodando" and E.transfer["feitos"] == 3
    E.transfer = {"estado": "idle", "progresso": 0, "total": 0, "feitos": 0, "msg": ""}


def test_aviso_do_lider_faz_o_auxiliar_buscar(auxiliar):
    lider, _ = auxiliar
    lider["servir"] = {**SERVIR, "pastas_predefinidas": ["Recepção"]}
    r = local.post("/servir-atualizado")
    assert r.status_code == 200
    for _ in range(50):
        if E.active_servir["pastas_predefinidas"] == ["Recepção"]:
            break
        time.sleep(0.02)
    assert E.active_servir["pastas_predefinidas"] == ["Recepção"]


def test_lider_avisa_os_auxiliares_ao_editar(monkeypatch):
    avisos = []
    monkeypatch.setattr(lan.requests, "post", lambda url, timeout: avisos.append(url))
    antes = E.network_mode
    E.network_mode = "lider"
    E.auxiliar_stations.clear()
    E.auxiliar_stations["10.0.0.9"] = {"nome": "PC 2", "port": 50007}
    try:
        lan.avisar_auxiliares()
        for _ in range(50):
            if avisos:
                break
            time.sleep(0.02)
        assert avisos == ["http://10.0.0.9:50007/servir-atualizado"]
    finally:
        E.network_mode = antes
        E.auxiliar_stations.clear()
