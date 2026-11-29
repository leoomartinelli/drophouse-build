"""'Enviar separado' (issue #30): cada grupo de fotos vai para a pasta da sua categoria no Drive.
O Google e simulado (login e pastas); o que cada envio mandaria e capturado. Rodar: .venv/bin/python -m pytest tests -q"""
import os
import time

import test_painel  # noqa: F401  (configura DATA_DIR/FOTOS_DIR temporarios antes de importar o app)
from test_painel import TMP, criar_servir, descarregar, estado_limpo, local  # noqa: F401 (fixture)

import pytest

from app import core, drive, editor
from app.core import E

PASTA_X = "https://drive.google.com/drive/folders/1CultoDasNoveXYZ"
PASTA_Y = "https://drive.google.com/drive/folders/2CultoDasOnzeABC"


@pytest.fixture
def drive_falso(monkeypatch):
    """Google simulado: login ok, toda pasta existe (menos as "QUEBRADA") e cada envio so e anotado."""
    enviados = []
    cred = os.path.join(TMP, "credentials-teste.json")
    open(cred, "w").write("{}")
    monkeypatch.setattr(core, "PATH_CRED", cred)
    monkeypatch.setattr(drive, "DISPONIVEL", True)
    monkeypatch.setattr(drive, "_credenciais", lambda: "credenciais")

    def destino(creds, link):
        if "QUEBRADA" in link:
            raise RuntimeError("Não foi possível acessar a pasta no Google Drive.")
        fid = drive.extrair_id_pasta(link)
        return fid, "a raiz do Google Drive" if fid == "root" else f"a pasta '{fid}'"

    def enviar(job, creds, folder_id, arquivos, raiz=None):
        enviados.append((folder_id, sorted(os.path.basename(a) for a in arquivos)))
        job.update(estado="concluido", feitos=len(arquivos), progresso=1)
        drive._em_envio.difference_update(arquivos)
    monkeypatch.setattr(drive, "_destino", destino)
    monkeypatch.setattr(drive, "_enviar", enviar)
    return enviados


def esperar(enviados, quantos):
    for _ in range(100):
        if len(enviados) >= quantos:
            return
        time.sleep(0.05)
    raise AssertionError(f"esperava {quantos} envio(s), veio {enviados}")


def nomes(*indices):
    return sorted(os.path.basename(E.arquivos_transferidos[i]) for i in indices)


def test_cada_grupo_vai_para_a_pasta_da_sua_categoria(drive_falso):
    criar_servir()
    descarregar("Ana", 5)
    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_X, "indices": [0, 1, 2]},
                                                            {"link": PASTA_Y, "indices": [3, 4]}]})
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 5 and len(r.json()["envios"]) == 2
    esperar(drive_falso, 2)
    assert sorted(drive_falso) == sorted([("1CultoDasNoveXYZ", nomes(0, 1, 2)), ("2CultoDasOnzeABC", nomes(3, 4))])


def test_todas_as_fotos_precisam_de_categoria(drive_falso):
    criar_servir()
    descarregar("Ana", 4)
    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_X, "indices": [1, 2]}]})
    assert r.status_code == 400 and "faltam 2" in r.json()["detail"]
    time.sleep(0.2)
    assert drive_falso == []                                   # nada foi enviado


def test_envio_normal_continua_igual(drive_falso):
    criar_servir()
    descarregar("Ana", 3)
    r = local.post("/api/upload/iniciar", json={"link": PASTA_X})
    assert r.status_code == 200 and r.json()["total"] == 3
    esperar(drive_falso, 1)
    assert drive_falso == [("1CultoDasNoveXYZ", nomes(0, 1, 2))]


def test_pasta_quebrada_nao_deixa_envio_pela_metade(drive_falso):
    criar_servir()
    descarregar("Ana", 3)
    antes = len(E.uploads)
    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_X, "indices": [0]},
                                                            {"link": PASTA_X + "QUEBRADA", "indices": [1, 2]}]})  # todas
    assert r.status_code == 400 and "acessar a pasta" in r.json()["detail"]
    time.sleep(0.2)
    assert drive_falso == [] and len(E.uploads) == antes      # nem o grupo da pasta boa foi enfileirado


def test_grupos_invalidos_sao_recusados(drive_falso):
    criar_servir()
    descarregar("Ana", 3)
    casos = [
        ({"grupos": [{"link": PASTA_X, "indices": [0, 1]}, {"link": PASTA_Y, "indices": [1, 2]}]}, "uma categoria"),
        ({"grupos": [{"link": PASTA_X, "indices": [0, 1, 2, 9]}]}, "inexistente"),
        ({"grupos": [{"link": PASTA_X, "indices": []}]}, "pelo menos uma foto"),
        ({"grupos": []}, "pelo menos uma foto"),
    ]
    for corpo, motivo in casos:
        r = local.post("/api/upload/separado", json=corpo)
        assert r.status_code == 400 and motivo in r.json()["detail"], (corpo, r.text)
    assert drive_falso == []


def test_proximo_voluntario_nao_interrompe_o_envio(drive_falso, monkeypatch):
    """Issue #38: limpar a sessao libera o PC para o proximo cartao, e o envio anterior termina com as fotos dele."""
    import threading
    criar_servir()
    descarregar("Ana", 2)
    caminhos = list(E.arquivos_transferidos)
    fotos = [os.path.basename(p) for p in caminhos]
    servir_id = E.active_servir["id"]
    segurar = threading.Event()

    def devagar(job, creds, folder_id, arquivos, raiz=None):
        assert job["fotografo"] == "Ana"
        segurar.wait(5)
        drive_falso.append((folder_id, sorted(os.path.basename(a) for a in arquivos)))
        job.update(estado="concluido", feitos=len(arquivos), progresso=1, msg="enviado")
        drive._em_envio.difference_update(arquivos)
    monkeypatch.setattr(drive, "_enviar", devagar)

    assert local.post("/api/upload/iniciar", json={"link": PASTA_X}).status_code == 200
    assert local.post("/api/transferencia/nova").status_code == 200
    assert E.arquivos_transferidos == [] and E.sessao_fotografo is None and E.transfer["estado"] == "idle"
    assert E.active_servir["id"] == servir_id          # culto, pasta base e link do Drive continuam
    assert any(j["estado"] in ("fila", "rodando") and j["fotografo"] == "Ana" for j in E.uploads)
    descarregar("Bia", 1)                              # o proximo voluntario ja copia, com o envio da Ana parado no meio
    segurar.set()
    esperar(drive_falso, 1)
    assert drive_falso[0][1] == sorted(fotos)
    for p in caminhos:                                 # trocar de voluntario nao apaga as fotos que ja estavam no computador
        assert os.path.exists(p)


def test_envio_separado_espera_o_preset_terminar(drive_falso, monkeypatch):
    criar_servir()
    descarregar("Ana", 2)
    monkeypatch.setattr(editor, "pendentes", lambda: 2)
    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_X, "indices": [0, 1]}]})
    assert r.status_code == 400 and "salvando" in r.json()["detail"]


def test_lista_traz_a_hora_de_cada_foto():
    criar_servir()
    descarregar("Ana", 3)
    r = local.get("/api/revisor").json()
    assert len(r["momentos"]) == len(r["arquivos"]) == 3
    assert r["momentos"] == [int(os.path.getmtime(p)) for p in E.arquivos_transferidos]


# ---------- separar no PC: a foto vai tambem para a pasta da categoria no computador ----------

PASTA_VOLTZ = "https://drive.google.com/drive/folders/3VoltzDeHojeXYZ"
PASTA_GHS = "https://drive.google.com/drive/folders/4GhsDeHojeABCDE"


@pytest.fixture(autouse=True)
def sem_voluntarios_txt(monkeypatch):
    monkeypatch.setattr(drive, "gravar_voluntarios", lambda *a, **k: [])   # Google simulado: nada de voluntarios.txt


def servir_com_categorias():
    r = local.post("/api/servir", json={
        "nome": f"Eleve {time.time_ns()}", "voluntarios": ["Ana"], "pastas_predefinidas": ["Voltz", "GHS"],
        "drive_folders": [{"link": PASTA_X, "nome": "Eleve"},
                          {"link": PASTA_VOLTZ, "nome": core.nome_pasta_categoria("Voltz"), "auto": True,
                           "categoria": "Voltz", "data": core.hoje()},
                          {"link": PASTA_GHS, "nome": core.nome_pasta_categoria("GHS"), "auto": True,
                           "categoria": "GHS", "data": core.hoje()}]})
    assert r.status_code == 200, r.text
    return core.raiz_servir(r.json())


def fotos_em(pasta):
    return sorted(f for f in os.listdir(pasta) if not f.startswith(".")) if os.path.isdir(pasta) else []


def test_enviar_separado_tambem_separa_no_pc(drive_falso):
    from app import stats
    raiz = servir_com_categorias()
    descarregar("Ana", 5, categoria="Raiz (Nenhuma)")         # "Várias categorias": tudo em <Servir>/Ana
    antes = [os.path.basename(p) for p in E.arquivos_transferidos]
    # uma foto ja tinha sido editada (original e ajustes em .originais) e outra ja tinha ido ao Drive
    editada = E.arquivos_transferidos[4]
    orig_dir = os.path.join(os.path.dirname(editada), editor.PASTA_ORIGINAIS)
    os.makedirs(orig_dir)
    open(os.path.join(orig_dir, "original.jpg"), "wb").write(b"\xff\xd8\xff\xd9")
    with open(os.path.join(orig_dir, os.path.basename(editada) + ".ajustes.json"), "w") as f:
        f.write('{"original": "original.jpg", "ajustes": {}}')
    core.marcar_enviados(raiz, [E.arquivos_transferidos[0]], "outra")

    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_VOLTZ, "indices": [0, 1, 2]},
                                                            {"link": PASTA_GHS, "indices": [3, 4]}]})
    assert r.status_code == 200, r.text
    assert r.json()["movidas"] == 5
    voltz = os.path.join(raiz, core.nome_pasta_categoria("Voltz"), "Ana")
    ghs = os.path.join(raiz, core.nome_pasta_categoria("GHS"), "Ana")
    assert fotos_em(voltz) == antes[:3] and fotos_em(ghs) == antes[3:]
    assert not os.path.exists(os.path.join(raiz, "Ana"))     # a pasta de origem vazia sai
    # a lista da sessao aponta para os novos lugares e o envio sobe os arquivos de la
    assert [os.path.dirname(p) for p in E.arquivos_transferidos] == [voltz] * 3 + [ghs] * 2
    esperar(drive_falso, 2)
    assert sorted(drive_falso) == sorted([("3VoltzDeHojeXYZ", antes[:3]), ("4GhsDeHojeABCDE", antes[3:])])
    # a edicao vai junto (da para continuar editando ou restaurar)
    nova = os.path.join(ghs, antes[4])
    assert editor.registro(nova) and editor.original_de(nova) == os.path.join(ghs, editor.PASTA_ORIGINAIS, "original.jpg")
    # o registro de "ja enviada" acompanha a foto
    assert core._chave_arquivo(raiz, os.path.join(voltz, antes[0])) in core.carregar_enviados(raiz)
    # estatisticas: cada foto na sua categoria, sem contar duas vezes o que foi descarregado
    cats = {c["nome"]: {f["nome_fotografo"]: f for f in c["fotografos"]} for c in stats.obter_estatisticas_locais()}
    assert set(cats) == {"Voltz", "GHS"}
    assert cats["Voltz"]["Ana"]["total_fotos"] == 3 and cats["Voltz"]["Ana"]["descarregadas"] == 3
    assert cats["GHS"]["Ana"]["total_fotos"] == 2 and cats["GHS"]["Ana"]["descarregadas"] == 2
    # o tempo ate o envio ao Drive fica marcado nas duas partes
    assert all(ev["segundos_ate_envio"] is not None
               for c in ("Voltz", "GHS") for ev in cats[c]["Ana"]["descarregamentos"])


def test_pasta_que_nao_e_de_categoria_nao_move(drive_falso):
    raiz = servir_com_categorias()
    descarregar("Ana", 3, categoria="Voltz")
    voltz = os.path.join(raiz, core.nome_pasta_categoria("Voltz"), "Ana")
    # Voltz: ja esta na pasta certa; pasta base do Eleve: nao e de categoria, fica onde esta
    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_VOLTZ, "indices": [0]},
                                                            {"link": PASTA_X, "indices": [1, 2]}]})
    assert r.status_code == 200, r.text
    assert r.json()["movidas"] == 0 and len(fotos_em(voltz)) == 3


def test_categoria_que_ja_tem_fotos_ganha_subpasta(drive_falso):
    raiz = servir_com_categorias()
    descarregar("Ana", 2, categoria="GHS")                    # descarregamento anterior, ja em GHS/Ana
    assert local.post("/api/transferencia/nova").status_code == 200
    descarregar("Ana", 2, categoria="Raiz (Nenhuma)")
    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_GHS, "indices": [0, 1]}]})
    assert r.status_code == 200, r.text
    ghs = os.path.join(raiz, core.nome_pasta_categoria("GHS"), "Ana")
    assert len(fotos_em(ghs)) == 2 + 1 and len(fotos_em(os.path.join(ghs, "Ana_2"))) == 2   # 2 fotos + subpasta Ana_2


def test_sem_login_nao_move_nada(drive_falso, monkeypatch):
    raiz = servir_com_categorias()
    descarregar("Ana", 2, categoria="Raiz (Nenhuma)")
    monkeypatch.setattr(drive, "_credenciais", lambda: None)
    r = local.post("/api/upload/separado", json={"grupos": [{"link": PASTA_GHS, "indices": [0, 1]}]})
    assert r.status_code == 400 and "logado" in r.json()["detail"]
    assert len(fotos_em(os.path.join(raiz, "Ana"))) == 2      # as fotos continuam onde estavam
