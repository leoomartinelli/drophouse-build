"""Finalizar Servir: so no PC lider e so com os outros PCs livres (com desbloqueio manual pelo lider).
Rodar: .venv/bin/python -m pytest tests -q"""
import pytest

import test_painel  # noqa: F401  (configura DATA_DIR/FOTOS_DIR temporarios antes de importar o app)
from test_painel import criar_servir, estado_limpo, local  # noqa: F401

from app import lan, painel
from app.core import E

IP = "10.0.0.8"


class Resposta:
    def __init__(self, dados, status=200):
        self.dados, self.status_code = dados, status

    def json(self):
        return self.dados


@pytest.fixture
def rede(monkeypatch):
    """Um auxiliar simulado; 'atividade' None = nao respondeu. Guarda os POSTs (webhook e /finalize)."""
    r = {"atividade": {"estado": "livre"}, "posts": []}
    criar_servir()
    E.auxiliar_stations[IP] = {"nome": "PC-2", "port": 50007}

    def get(url, timeout):
        if url.endswith("/stats"):
            return Resposta({"categorias": []})
        if r["atividade"] is None:
            raise lan.requests.exceptions.ConnectTimeout()
        return Resposta({"atividade": r["atividade"]})

    def post(url, **kw):
        r["posts"].append(url)
        return Resposta({})
    monkeypatch.setattr(lan.requests, "get", get)
    monkeypatch.setattr(lan.requests, "post", post)
    return r


def finalizar(**corpo):
    return local.post("/api/servir/finalizar", json=corpo)


def test_auxiliar_nao_finaliza(rede):
    E.network_mode = "auxiliar"
    r = finalizar(ignorar_erros=True, desbloqueados=[IP])
    assert r.status_code == 403 and "Líder" in r.json()["detail"]
    assert E.active_servir and rede["posts"] == []


def test_todos_livres_finaliza_e_avisa_o_auxiliar(rede):
    assert finalizar().json() == {"status": "ok"}
    assert E.active_servir is None
    assert len(rede["posts"]) == 2 and rede["posts"][1] == f"http://{IP}:50007/finalize"


@pytest.mark.parametrize("fase", ["selecionando", "concluido"])
def test_ocupado_bloqueia_ate_liberar_ou_desbloquear(rede, fase):
    rede["atividade"] = {"estado": "ocupado", "fase": fase, "voluntario": "Ana", "segundos": 90}
    r = finalizar(ignorar_erros=True).json()
    assert r["status"] == "bloqueado" and r["pode_desbloquear"] is True
    assert r["estacoes"][0]["nome"] == "PC-2" and r["estacoes"][0]["voluntario"] == "Ana"
    assert E.active_servir and rede["posts"] == []
    assert finalizar(desbloqueados=["10.0.0.9"]).json()["status"] == "bloqueado"     # liberou outro PC
    assert finalizar(desbloqueados=[IP]).json() == {"status": "ok"}


def test_copia_em_andamento_nao_desbloqueia(rede):
    rede["atividade"] = {"estado": "ocupado", "fase": "copiando", "feitos": 3, "total": 10}
    r = finalizar(desbloqueados=[IP], ignorar_erros=True).json()
    assert r["status"] == "bloqueado" and r["pode_desbloquear"] is False
    rede["atividade"] = {"estado": "livre"}                     # terminou: libera sozinho
    assert finalizar().json() == {"status": "ok"}


def test_auxiliar_sem_resposta_pede_confirmacao(rede):
    rede["atividade"] = None
    assert finalizar().json() == {"status": "confirmar", "estacoes_com_erro": ["PC-2"]}
    assert E.active_servir
    assert finalizar(ignorar_erros=True).json() == {"status": "ok"}


def test_lider_so_bloqueia_com_a_propria_copia_rodando(rede):
    E.transfer = {"estado": "rodando", "feitos": 1, "total": 5}
    assert finalizar().json()["estacoes"][0]["papel"] == "lider"
    E.transfer = {"estado": "idle"}
    local.post("/api/atividade", json={"acao": "ocupar", "voluntario": "Ana"})
    assert finalizar().json() == {"status": "ok"}


def test_voltar_ao_inicio_no_meio_da_copia_continua_ocupado():
    criar_servir()
    E.transfer = {"estado": "rodando", "feitos": 1, "total": 5, "resumo": {"fotografo": "Ana"}}
    local.post("/api/atividade", json={"acao": "liberar"})
    a = painel.atividade_local()["atividade"]
    assert (a["estado"], a["fase"], a["voluntario"], a["feitos"]) == ("ocupado", "copiando", "Ana", 1)
