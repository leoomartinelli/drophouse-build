"""Ejetar o cartao depois de descarregar. Rodar: .venv/bin/python -m pytest tests -q"""
import os
import time

import test_painel  # noqa: F401  (configura DATA_DIR/FOTOS_DIR temporarios antes de importar o app)

import pytest

from app import core, ejetar, transfer
from app.core import E


@pytest.fixture
def cartao(tmp_path, monkeypatch):
    raiz = tmp_path / "CARTAO"
    pasta = raiz / "DCIM" / "100CANON"
    pasta.mkdir(parents=True)
    for i in range(3):
        (pasta / f"IMG_{i}.JPG").write_bytes(b"foto")
    pedidos = []
    monkeypatch.setattr(transfer, "_candidatos", lambda: [{"device": "/dev/disk9s1", "mountpoint": str(raiz)}])
    transfer.definir_origem(str(raiz))
    core.ativar_servir(None)
    E.transfer = {"estado": "idle", "progresso": 0, "total": 0, "feitos": 0, "msg": ""}
    yield tmp_path, raiz, pedidos
    E.drive_path = ""


def copiar(tmp):
    transfer.iniciar("Ana", str(tmp / "pc"), ["."], "Raiz (Nenhuma)", False, "todas")
    for _ in range(200):
        if E.transfer["estado"] != "rodando":
            break
        time.sleep(0.05)
    assert E.transfer["estado"] == "concluido", E.transfer


def test_ejeta_o_cartao_ao_terminar(cartao, monkeypatch):
    tmp, raiz, pedidos = cartao
    monkeypatch.setattr(ejetar, "ejetar", lambda d, m: pedidos.append((d, m)) or True)
    copiar(tmp)
    assert pedidos == [("/dev/disk9s1", str(raiz))]
    assert E.transfer["cartao"] == "ejetado" and "já pode tirar" in E.transfer["msg"]
    assert E.drive_path == "" and not E.cartao_detectado
    assert len(os.listdir(tmp / "pc")) == 3


def test_se_nao_ejetar_avisa_e_a_copia_segue_concluida(cartao, monkeypatch):
    tmp, raiz, _ = cartao
    monkeypatch.setattr(ejetar, "ejetar", lambda d, m: False)
    copiar(tmp)
    assert E.transfer["cartao"] == "falhou" and "ejete pelo computador" in E.transfer["msg"]
    assert E.drive_path == str(raiz)


def test_pasta_do_computador_nao_e_ejetada(cartao, monkeypatch):
    tmp, raiz, pedidos = cartao
    transfer.definir_origem(str(raiz / "DCIM"))          # uma pasta, nao a raiz do cartao
    monkeypatch.setattr(ejetar, "ejetar", lambda d, m: pedidos.append(m) or True)
    copiar(tmp)
    assert pedidos == [] and E.transfer["cartao"] == ""
