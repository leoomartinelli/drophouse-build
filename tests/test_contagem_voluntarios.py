"""Contagem do voluntarios.txt: fotos descarregadas sem categoria ("Várias categorias" ou Servir sem pastas) ficam em
<Servir>/<Fotografo> e tambem contam, mesmo enviadas a pastas do Drive que o DropHouse nao criou (so o link colado)."""
import os

import test_painel  # noqa: F401  (configura DATA_DIR/FOTOS_DIR temporarios antes de importar o app)
from test_painel import criar_servir, descarregar, estado_limpo, local  # noqa: F401 (fixture)
from test_envio_separado import PASTA_X, PASTA_Y, drive_falso, esperar  # noqa: F401 (fixture)

from app import core, stats
from app.core import E

SEM = "Raiz (Nenhuma)"


def linhas():
    """voluntarios.txt como seria gravado agora: {nome: linha}."""
    info = stats.resumo_por_voluntario(stats.obter_estatisticas_locais())
    texto = core.texto_voluntarios(E.active_servir["voluntarios"], info)
    return {l.split(" - ")[0]: l for l in texto.splitlines()}


def test_sem_categoria_conta_com_links_do_drive_colados(drive_falso):
    s = criar_servir()
    s["drive_folders"] = [{"link": PASTA_X, "nome": "Abertas"}, {"link": PASTA_Y, "nome": "Público"}]
    assert local.put(f"/api/servir/{s['id']}", json=s).status_code == 200
    descarregar("Ana", 5, SEM)
    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_X, "indices": [0, 1, 2]},
                                                            {"link": PASTA_Y, "indices": [3, 4]}]})
    assert r.status_code == 200, r.text
    esperar(drive_falso, 2)
    core.marcar_enviados(core.raiz_servir(E.active_servir), E.arquivos_transferidos, "x")   # o envio e simulado
    txt = linhas()
    assert txt["Ana"].startswith("Ana - Descarregadas: 5 | No Drive: 5 | Categoria: Sem categoria (5)")
    assert txt["Bia"] == "Bia - Descarregadas: 0 | No Drive: 0"


def test_segundo_descarregamento_soma_no_mesmo_voluntario():
    criar_servir()
    descarregar("Ana", 3, SEM)
    descarregar("Ana", 2, SEM)               # vai para Ana/Ana_2: nao pode virar categoria "Ana" / fotografo "Ana_2"
    cats = stats.obter_estatisticas_locais()
    assert {f["nome_fotografo"] for c in cats for f in c["fotografos"]} == {"Ana"}
    assert linhas()["Ana"].startswith("Ana - Descarregadas: 5 ")


def test_com_e_sem_categoria_somam():
    criar_servir()
    descarregar("Ana", 3, "Louvor")
    descarregar("Ana", 2, SEM)
    assert "Descarregadas: 5 " in linhas()["Ana"]
    assert "Louvor (3), Sem categoria (2)" in linhas()["Ana"]


def test_fotos_apagadas_na_revisao_continuam_descarregadas():
    criar_servir()
    descarregar("Ana", 3, SEM)
    for f in list(E.arquivos_transferidos):
        os.remove(f)
    assert linhas()["Ana"].startswith("Ana - Descarregadas: 3 | No Drive: 0")


def test_pasta_de_categoria_antiga_sem_data_continua_categoria():
    criar_servir()
    pasta = os.path.join(core.raiz_servir(E.active_servir), "Batismo", "Ana")
    os.makedirs(pasta)
    open(os.path.join(pasta, "Ana_001.jpg"), "wb").close()
    assert "Batismo (1)" in linhas()["Ana"]
