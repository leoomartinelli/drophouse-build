"""Cartao com RAW + JPEG (so um formato) e "Trocar pasta" de um envio ao Drive.
Rodar: .venv/bin/python -m pytest tests -q"""
import os
import threading
import time

import test_painel  # noqa: F401  (configura DATA_DIR/FOTOS_DIR temporarios antes de importar o app)

import pytest

from app import core, drive, transfer
from app.core import E


# ---------- RAW + JPEG ----------

@pytest.fixture
def cartao_duplo(tmp_path):
    """IMG_1 e IMG_4 em RAW + JPEG; IMG_2 so JPEG; IMG_3 so RAW."""
    pasta = tmp_path / "cartao" / "DCIM" / "100CANON"
    pasta.mkdir(parents=True)
    for i, nome in enumerate(("IMG_1.CR3", "IMG_1.JPG", "IMG_2.JPG", "IMG_3.ARW", "IMG_4.NEF", "img_4.jpeg")):
        (pasta / nome).write_bytes(b"conteudo " + nome.encode())
        os.utime(pasta / nome, (1_700_000_000 + i, 1_700_000_000 + i))
    transfer.definir_origem(str(tmp_path / "cartao"))
    core.ativar_servir(None)
    E.transfer = {"estado": "idle", "progresso": 0, "total": 0, "feitos": 0, "msg": ""}
    yield tmp_path
    E.drive_path = ""


def copiar(tmp, formato):
    transfer.iniciar("Ana", str(tmp / "pc"), ["."], "Raiz (Nenhuma)", False, "todas", formato=formato)
    for _ in range(200):
        if E.transfer["estado"] != "rodando":
            break
        time.sleep(0.05)
    assert E.transfer["estado"] == "concluido", E.transfer
    # a copia renomeia (Ana_001.jpg...): confere pelos formatos que chegaram
    return sorted(os.path.splitext(a)[1].upper() for a in E.arquivos_transferidos)


def test_plano_conta_fotos_em_raw_e_jpeg(cartao_duplo):
    p = transfer.planejar(["."])
    assert p["formatos_todas"] == {"raw": 3, "pares": 2}


def test_so_jpeg_leva_o_jpeg_e_a_foto_que_so_tem_raw(cartao_duplo):
    assert copiar(cartao_duplo, "jpeg") == [".ARW", ".JPEG", ".JPG", ".JPG"]


def test_so_raw_leva_o_raw_e_a_foto_que_so_tem_jpeg(cartao_duplo):
    assert copiar(cartao_duplo, "raw") == [".ARW", ".CR3", ".JPG", ".NEF"]


def test_os_dois_leva_tudo(cartao_duplo):
    assert len(copiar(cartao_duplo, "todos")) == 6


def test_formato_invalido_e_recusado(cartao_duplo):
    with pytest.raises(ValueError):
        transfer.iniciar("Ana", str(cartao_duplo / "pc"), ["."], "Raiz (Nenhuma)", False, "todas", formato="png")


# ---------- Trocar pasta ----------

class DriveFalso:
    """Imita o pedaco da API do Drive usado no envio: cria arquivos e move entre pastas."""

    def __init__(self):
        self.pais, self.lock, self.n = {}, threading.Lock(), 0

    def files(self):
        return self

    def create(self, body, media_body, fields):
        with self.lock:
            self.n += 1
            fid = f"arq{self.n}"
            self.pais[fid] = (body.get("parents") or ["root"])[:]
        return _Pronto({"id": fid}, chunk=True)

    def get(self, fileId, fields):
        return _Pronto({"parents": self.pais[fileId][:]})

    def update(self, fileId, addParents, removeParents, fields):
        with self.lock:
            fora = removeParents.split(",")
            self.pais[fileId] = [p for p in self.pais[fileId] if p not in fora] + [addParents]
        return _Pronto({"id": fileId})


class _Pronto:
    def __init__(self, resp, chunk=False):
        self.resp = resp

    def next_chunk(self):
        return None, self.resp

    def execute(self):
        return self.resp


@pytest.fixture
def google(monkeypatch, tmp_path):
    svc = DriveFalso()
    monkeypatch.setattr(drive, "build", lambda *a, **k: svc, raising=False)
    monkeypatch.setattr(drive, "MediaFileUpload", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(drive, "_credenciais", lambda: "credenciais")
    monkeypatch.setattr(drive, "_destino", lambda creds, link: (drive.extrair_id_pasta(link), f"a pasta '{link}'"))
    fotos = []
    for i in range(3):
        f = tmp_path / f"F{i}.jpg"
        f.write_bytes(b"x")
        fotos.append(str(f))
    core.ativar_servir(None)
    E.uploads.clear()
    return svc, fotos


def criar_envio(fotos, pasta, monkeypatch):
    monkeypatch.setattr(drive, "_worker_ativo", True)      # nao sobe a thread: o teste chama _enviar
    job, _ = drive._enfileirar("credenciais", pasta, f"a pasta '{pasta}'", fotos, "Ana")
    item = drive._fila.get_nowait()
    return job, item


def test_trocar_antes_de_subir_manda_tudo_para_a_nova_pasta(google, monkeypatch):
    svc, fotos = google
    job, item = criar_envio(fotos, "PASTA_ERRADA", monkeypatch)
    r = drive.trocar_pasta(job["id"], "PASTA_CERTA")
    assert r["movendo"] == 0 and job["destino"] == "a pasta 'PASTA_CERTA'"
    drive._enviar(*item)
    assert job["estado"] == "concluido"
    assert sorted(svc.pais.values()) == [["PASTA_CERTA"]] * 3


def test_trocar_depois_de_subir_move_o_que_ja_foi(google, monkeypatch):
    svc, fotos = google
    job, item = criar_envio(fotos, "PASTA_ERRADA", monkeypatch)
    drive._enviar(*item)
    assert sorted(svc.pais.values()) == [["PASTA_ERRADA"]] * 3
    r = drive.trocar_pasta(job["id"], "PASTA_CERTA")
    assert r["movendo"] == 3
    for _ in range(100):
        if not job.get("movendo"):
            break
        time.sleep(0.02)
    assert sorted(svc.pais.values()) == [["PASTA_CERTA"]] * 3
    assert "PASTA_CERTA" in job["msg"]


def test_trocar_para_a_mesma_pasta_ou_envio_que_nao_existe(google, monkeypatch):
    _, fotos = google
    job, _ = criar_envio(fotos, "PASTA_X", monkeypatch)
    with pytest.raises(RuntimeError, match="já vai"):
        drive.trocar_pasta(job["id"], "PASTA_X")
    with pytest.raises(RuntimeError, match="não existe"):
        drive.trocar_pasta(9999, "PASTA_Y")
    drive._em_envio.clear()
