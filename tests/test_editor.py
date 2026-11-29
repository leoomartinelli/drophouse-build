"""Editor de fotos (motor do LightCraft). Rodar: .venv/bin/python -m pytest tests -q

Os testes que revelam fotos usam o lightcraft-cli de verdade (packaging/baixar_lightcraft.py); sem ele sao pulados."""
import io
import json
import os
import threading
import time

import test_painel  # noqa: F401  (configura DATA_DIR/FOTOS_DIR temporarios antes de importar o app)
from test_painel import TMP, criar_servir, estado_limpo, local  # noqa: F401 (fixture)

import numpy as np
import pytest
from PIL import Image

from app import core, editor, raw, stats
from app.core import E

motor = pytest.mark.skipif(not raw.disponivel(), reason="lightcraft-cli não instalado (packaging/baixar_lightcraft.py)")


def brilho(dados):
    return np.asarray(Image.open(io.BytesIO(dados)).convert("L"), float).mean()


def descarregar(n=2):
    criar_servir()
    pasta = os.path.join(TMP, f"cartao-editor-{time.time_ns()}", "DCIM", "100CANON")
    os.makedirs(pasta)
    for k in range(n):
        y, x = np.mgrid[0:1200, 0:1800]
        img = np.dstack([x / 1800 * 220, y / 1200 * 180 + 20, np.full_like(x, 90.0)]).astype("uint8")
        Image.fromarray(img).save(os.path.join(pasta, f"IMG_{k:04d}.JPG"), quality=92)
    local.post("/api/origem", json={"path": os.path.dirname(os.path.dirname(pasta))})
    r = local.post("/api/transferencia/iniciar", json={"fotografo": "Ana", "destino_base": E.destino_base,
                                                      "pastas": ["."], "categoria": "Louvor"})
    assert r.status_code == 200, r.text
    for _ in range(200):
        if E.transfer["estado"] != "rodando":
            break
        time.sleep(0.05)
    return list(E.arquivos_transferidos)


def esperar_salvar():
    for _ in range(300):
        if not editor.pendentes():
            return
        time.sleep(0.05)
    raise AssertionError("salvamento não terminou")


# ---------- sem o motor ----------

def test_ajustes_fora_da_faixa_e_controles_desconhecidos():
    aj = editor.limpar({"valores": {"light.exposure": 9, "light.contrast": -500, "hack.x": 1, "wb.temp": 1},
                        "wb": {"modo": "custom", "temp": 999999, "tint": -999}})
    assert aj["valores"] == {"light.exposure": 5.0, "light.contrast": -100}
    assert aj["wb"] == {"modo": "custom", "temp": 50000.0, "tint": -150.0}
    assert editor.limpar({"wb": {"modo": "qualquer"}})["wb"] == {"modo": "asShot"}
    # modo pronto leva os numeros (o LightCraft revela por eles); "Como fotografado" nao
    assert editor.limpar({"wb": {"modo": "tungsten", "temp": 3368, "tint": 2}})["wb"] == {
        "modo": "tungsten", "temp": 3368.0, "tint": 2.0}
    assert editor.limpar({"wb": {"modo": "asShot", "temp": 3000, "tint": 9}})["wb"] == {"modo": "asShot"}


def test_formato_do_lightcraft():
    s = editor.para_lightcraft({"valores": {"light.exposure": 0.5, "curve.darks": -10, "color.vibrance": 20},
                                "wb": {"modo": "custom", "temp": 4800, "tint": 5}})
    assert s == {"light": {"exposure": 0.5}, "curve": {"darks": -10.0}, "color": {"vibrance": 20.0},
                 "wb": {"mode": "custom", "temp": 4800.0, "tint": 5.0}}
    assert editor.para_lightcraft(editor.ajustes_padrao())["wb"] == {"mode": "asShot"}


def test_sem_ajuste_e_padrao():
    assert editor.e_padrao(editor.ajustes_padrao())
    assert not editor.e_padrao({"valores": {"light.exposure": 0.01}})
    assert not editor.e_padrao({"wb": {"modo": "auto"}})


def test_pastas_ocultas_nao_contam(tmp_path):
    (tmp_path / "Ana" / ".originais").mkdir(parents=True)
    (tmp_path / "Ana" / "Ana_001.jpg").write_bytes(b"x")
    (tmp_path / "Ana" / ".originais" / "Ana_009.jpg").write_bytes(b"x")
    assert core.maior_numero(str(tmp_path), "Ana") == 1
    assert core.tem_midia(str(tmp_path / "Ana"))
    (tmp_path / "Ana" / "Ana_001.jpg").unlink()
    assert not core.tem_midia(str(tmp_path / "Ana"))


# ---------- com o motor de verdade ----------

@motor
def test_previa_ao_vivo_com_ajustes():
    descarregar(1)
    base = local.get("/api/editor/0/previa", params={"aj": "{}", "lado": 600})
    assert base.status_code == 200 and base.headers["content-type"] == "image/jpeg"
    assert max(Image.open(io.BytesIO(base.content)).size) == 600
    clara = local.get("/api/editor/0/previa", params={"aj": '{"valores": {"light.exposure": 1.5}}', "lado": 600})
    assert brilho(clara.content) > brilho(base.content) + 15
    quente = local.get("/api/editor/0/previa", params={
        "aj": '{"wb": {"modo": "custom", "temp": 3000, "tint": 0}}', "lado": 600})
    assert quente.status_code == 200


@motor
def test_salvar_guarda_a_original_e_restaurar_volta():
    fotos = descarregar(2)
    original = open(fotos[0], "rb").read()
    aj = {"valores": {"light.exposure": 1.0, "color.saturation": 30}, "wb": {"modo": "asShot"}}
    assert local.post("/api/editor/0/salvar", json={"ajustes": aj}).json() == {"ok": True}
    esperar_salvar()
    editada = open(fotos[0], "rb").read()
    assert editada != original and Image.open(fotos[0]).size == (1800, 1200)     # tamanho cheio, mesmo nome
    guardada = os.path.join(os.path.dirname(fotos[0]), ".originais", os.path.basename(fotos[0]))
    assert open(guardada, "rb").read() == original
    assert E.arquivos_transferidos == fotos
    info = local.get("/api/editor/0").json()
    assert info["editada"] and info["ajustes"]["valores"]["light.exposure"] == 1.0
    assert [f["editada"] for f in local.get("/api/editor").json()["fotos"]] == [True, False]
    # estatisticas e numeracao nao contam a original guardada
    s = stats.obter_estatisticas_locais()
    assert sum(f["total_fotos"] for c in s for f in c["fotografos"]) == 2
    # editar de novo parte da ORIGINAL (nao acumula sobre a editada)
    previa_nova = local.get("/api/editor/0/previa", params={"aj": '{"valores": {"light.exposure": 1.0}}', "lado": 400})
    assert previa_nova.status_code == 200
    assert local.post("/api/editor/0/restaurar").json() == {"ok": True}
    assert open(fotos[0], "rb").read() == original and not os.path.exists(guardada)
    assert not local.get("/api/editor/0").json()["editada"]


@motor
def test_salvar_sem_ajuste_nao_regrava():
    fotos = descarregar(1)
    antes = os.stat(fotos[0]).st_mtime_ns, open(fotos[0], "rb").read()
    local.post("/api/editor/0/salvar", json={"ajustes": editor.ajustes_padrao()})
    esperar_salvar()
    assert (os.stat(fotos[0]).st_mtime_ns, open(fotos[0], "rb").read()) == antes
    assert not os.path.exists(os.path.join(os.path.dirname(fotos[0]), ".originais"))


@motor
def test_balanco_de_branco_e_conta_gotas():
    descarregar(1)
    cf = local.get("/api/editor/0").json()["como_fotografado"]
    assert cf == {"temp": 6500, "tint": 0}                  # JPEG: referencia neutra
    auto = local.post("/api/editor/0/balanco", json={"modo": "auto"}).json()
    assert auto["modo"] == "auto" and 2000 <= auto["temp"] <= 50000
    pick = local.post("/api/editor/0/balanco", json={"x": 0.1, "y": 0.9}).json()
    assert pick["modo"] == "custom"
    # Tungstenio deixa a foto mais azul de verdade (nao so o numero na tela)
    tung = local.post("/api/editor/0/balanco", json={"modo": "tungsten"}).json()
    def cor(wb):
        r = local.get("/api/editor/0/previa", params={"aj": json.dumps({"wb": wb}), "lado": 300})
        return np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB"), float).mean((0, 1))
    normal, azul = cor({"modo": "asShot"}), cor({"modo": "tungsten", "temp": tung["temp"], "tint": tung["tint"]})
    assert azul[2] - azul[0] > normal[2] - normal[0] + 20


@motor
def test_envio_ao_drive_espera_salvar(monkeypatch):
    descarregar(1)
    monkeypatch.setattr(editor, "pendentes", lambda: 1)
    r = local.post("/api/upload/iniciar", json={"link": ""})
    assert r.status_code == 400 and "salvando" in r.json()["detail"]


@motor
def test_descartar_foto_editada_apaga_a_original_guardada():
    fotos = descarregar(2)
    local.post("/api/editor/1/salvar", json={"ajustes": {"valores": {"light.contrast": 40}}})
    esperar_salvar()
    guardada = os.path.join(os.path.dirname(fotos[1]), ".originais", os.path.basename(fotos[1]))
    assert os.path.exists(guardada)
    r = local.post("/api/revisor/finalizar", json={"descartar": [1]}).json()
    assert r["apagadas"] == 1 and not os.path.exists(guardada) and not os.path.exists(fotos[1])


@motor
def test_editar_raw_vira_jpeg_e_o_raw_fica_guardado(tmp_path):
    # RAW de verdade: o LightCraft gera DNGs de teste (lidos pelo conteudo, entao servem como .arw)
    import subprocess
    subprocess.run([raw.localizar_cli(), "synth-merge", "hdr", "-o", str(tmp_path / "s")], check=True, capture_output=True)
    pasta = tmp_path / "Ana"
    pasta.mkdir()
    foto = pasta / "Ana_001.arw"
    foto.write_bytes((tmp_path / "s" / "bracket-1.dng").read_bytes())
    original = foto.read_bytes()
    E.arquivos_transferidos = [str(foto)]
    assert brilho(local.get("/api/editor/0/previa", params={"aj": "{}", "lado": 400}).content) > 0   # previa do RAW
    editada = editor.salvar_agora(str(foto), {"valores": {"light.exposure": 0.5}})
    assert editada == str(pasta / "Ana_001.jpg") and E.arquivos_transferidos == [editada]
    assert Image.open(editada).format == "JPEG" and not foto.exists()
    assert (pasta / ".originais" / "Ana_001.arw").read_bytes() == original
    # editar de novo continua revelando a partir do RAW
    assert editor.original_de(editada) == str(pasta / ".originais" / "Ana_001.arw")
    assert editor.salvar_agora(editada, {"valores": {"light.exposure": -0.5}}) == editada
    assert editor.restaurar(editada) == str(foto) and foto.read_bytes() == original
    assert not (pasta / "Ana_001.jpg").exists() and E.arquivos_transferidos == [str(foto)]


# ---------- curva de pontos, copiar/colar, predefinicoes, zoom ----------

def test_curva_de_pontos_validada():
    aj = editor.limpar({"curva": {"master": [[1.2, 1], [0, -1], [0.5, 0.7], [0.5, 0.6]], "red": [[0, 0], [1, 1]],
                                  "hack": [[0, 1]]}})
    assert aj["curva"] == {"master": [[0.0, 0.0], [0.5, 0.6], [1.0, 1.0]]}          # ordenada, sem x repetido
    assert editor.e_padrao({"curva": {"master": [[0, 0], [0.5, 0.5], [1, 1]]}})      # linha reta = sem curva
    assert editor.para_lightcraft({"curva": {"blue": [[0, 0], [0.5, 0.4], [1, 1]]}})["curve"]["blue"] == \
        [[0.0, 0.0], [0.5, 0.4], [1.0, 1.0]]


def test_colar_so_os_grupos_escolhidos():
    base = {"valores": {"light.exposure": 1, "color.saturation": 10, "curve.darks": 5}, "wb": {"modo": "auto", "temp": 5000, "tint": 3}}
    copia = {"valores": {"light.exposure": -1, "color.saturation": 50, "curve.darks": -20}, "wb": {"modo": "asShot"},
             "curva": {"master": [[0, 0], [0.5, 0.6], [1, 1]]}}
    so_luz = editor.mesclar(base, copia, ["luz"])
    assert so_luz["valores"]["light.exposure"] == -1 and so_luz["valores"]["color.saturation"] == 10
    assert so_luz["wb"]["modo"] == "auto" and so_luz["curva"] == {}
    tudo = editor.mesclar(base, copia, ["luz", "curva", "cor"])
    assert tudo["wb"] == {"modo": "asShot"} and tudo["curva"]["master"][1] == [0.5, 0.6]
    assert tudo["valores"]["curve.darks"] == -20


def test_predefinicoes_com_nome():
    for p in editor.predefinicoes():
        editor.excluir_predefinicao(p["nome"])
    minhas = lambda r: [p for p in r.json()["predefinicoes"] if not p["pronta"]]  # noqa: E731
    r = local.post("/api/editor-predefinicoes", json={"nome": "Louvor palco", "ajustes": {"valores": {"light.exposure": 0.7}}})
    assert [p["nome"] for p in minhas(r)] == ["Louvor palco"]
    local.post("/api/editor-predefinicoes", json={"nome": "louvor PALCO", "ajustes": {"valores": {"light.exposure": 0.3}}})
    lista = minhas(local.get("/api/editor-predefinicoes"))
    assert len(lista) == 1 and lista[0]["ajustes"]["valores"]["light.exposure"] == 0.3
    assert local.post("/api/editor-predefinicoes", json={"nome": "  "}).status_code == 400
    assert minhas(local.delete("/api/editor-predefinicoes", params={"nome": "louvor PALCO"})) == []


def test_presets_prontos_vem_com_o_programa():
    prontas = editor.predefinicoes_prontas()
    assert prontas and all(p["pronta"] and p["descricao"] for p in prontas)
    with open(editor.ARQ_PRONTAS, encoding="utf-8") as f:
        brutas = json.load(f)
    for bruta, p in zip(brutas, prontas):              # nenhum controle digitado errado ou fora da faixa
        assert p["ajustes"]["valores"] == bruta["ajustes"]["valores"], p["nome"]
        assert not editor.e_padrao(p["ajustes"]) and p["ajustes"]["corte"] is None
    nome = prontas[0]["nome"]
    lista = local.get("/api/editor-predefinicoes").json()["predefinicoes"]
    assert lista[0] == prontas[0]                     # o editor mostra os prontos primeiro
    # nao da para sobrescrever nem excluir um preset pronto
    assert local.post("/api/editor-predefinicoes", json={"nome": nome.upper(), "ajustes": {}}).status_code == 400
    local.delete("/api/editor-predefinicoes", params={"nome": nome})
    assert any(p["nome"] == nome and p["pronta"] for p in editor.predefinicoes())


def test_foto_apagada_sai_da_fila_do_preset(monkeypatch, tmp_path):
    reveladas = []
    if editor._worker:                                # o worker de um teste anterior ainda espera a fila (ate 5 s):
        editor._worker.join()                         # se ficasse vivo, disputaria as fotos com o _trabalhar daqui
    monkeypatch.setattr(editor, "salvar_agora", lambda foto, aj: reveladas.append(foto) or foto)
    fotos = [str(tmp_path / f"f{k}.jpg") for k in range(3)]
    for f in fotos:
        Image.new("RGB", (20, 20)).save(f)
    E.arquivos_transferidos = list(fotos)
    with editor._lock_fila:                           # segura o salvamento ate a "selecao" apagar uma foto
        editor._ultimo.update({f: {} for f in fotos})
        for f in fotos:
            editor.SALVANDO[f] = "salvando"
            editor._fila.put(f)
    editor.cancelar(fotos[1])
    os.remove(fotos[2])                               # apagada antes de chegar a vez dela
    editor._trabalhar()
    assert reveladas == [fotos[0]] and editor.pendentes() == 0


@motor
def test_curvas_prontas_do_lightcraft():
    nomes = [c["nome"] for c in local.get("/api/editor-predefinicoes").json()["curvas"]]
    assert nomes[:3] == ["Linear", "Contraste médio", "Contraste forte"]


@motor
def test_curva_de_pontos_muda_a_foto():
    descarregar(1)
    def media(aj):
        r = local.get("/api/editor/0/previa", params={"aj": json.dumps(aj), "lado": 300})
        return np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB"), float).mean((0, 1))
    normal = media({})
    assert media({"curva": {"master": [[0, 0], [0.5, 0.75], [1, 1]]}}).mean() > normal.mean() + 15   # clareia
    vermelho = media({"curva": {"red": [[0, 0], [0.5, 0.75], [1, 1]]}})
    assert vermelho[0] > normal[0] + 15 and abs(vermelho[2] - normal[2]) < 5


@motor
def test_colar_em_varias_fotos():
    fotos = descarregar(3)
    copia = {"valores": {"light.exposure": 0.8, "color.saturation": 25}, "wb": {"modo": "asShot"}}
    r = local.post("/api/editor/aplicar", json={"indices": [1, 2], "ajustes": copia, "grupos": ["luz"]})
    assert r.json() == {"ok": True, "fotos": 2}
    esperar_salvar()
    info = local.get("/api/editor").json()["fotos"]
    assert [f["editada"] for f in info] == [False, True, True]
    aj = local.get("/api/editor/2").json()["ajustes"]["valores"]
    assert aj["light.exposure"] == 0.8 and aj["color.saturation"] == 0          # so o grupo Luz foi colado
    assert os.path.exists(os.path.join(os.path.dirname(fotos[1]), ".originais", os.path.basename(fotos[1])))


@motor
def test_preset_em_todas_as_fotos_mantem_o_corte():
    # o botao "Aplicar em todas" do editor manda o preset com os grupos Luz, Curva e Cor
    descarregar(2)
    corte = {"rect": [0.1, 0.1, 0.9, 0.9], "angulo": 0, "proporcao": "livre"}
    local.post("/api/editor/0/salvar", json={"ajustes": {"corte": corte}})
    esperar_salvar()
    pb = next(p for p in editor.predefinicoes_prontas() if p["nome"] == "Preto e branco")
    r = local.post("/api/editor/aplicar", json={"indices": [0, 1], "ajustes": pb["ajustes"], "grupos": ["luz", "curva", "cor"]})
    assert r.json() == {"ok": True, "fotos": 2}
    esperar_salvar()
    aj = local.get("/api/editor/0").json()["ajustes"]
    assert aj["valores"]["color.saturation"] == -100 and aj["corte"]["rect"] == corte["rect"]
    assert local.get("/api/editor/1").json()["ajustes"]["valores"] == pb["ajustes"]["valores"]


@motor
def test_zoom_do_editor_revela_em_tamanho_cheio():
    descarregar(1)
    r = local.get("/api/editor/0/previa", params={"aj": '{"valores": {"light.exposure": 0.5}}', "lado": 0})
    assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size == (1800, 1200)


# ---------- corte e endireitar ----------

def test_corte_validado():
    assert editor.limpar({"corte": {"rect": [0, 0, 1, 1], "angulo": 0}})["corte"] is None        # inteira e reta
    assert editor.e_padrao({"corte": {"rect": [0, 0, 1, 1]}})
    c = editor.limpar({"corte": {"rect": [0.1, -3, 0.9, 0.8], "angulo": 99, "proporcao": "4x5"}})["corte"]
    assert c == {"rect": [0.1, 0.0, 0.9, 0.8], "angulo": 45.0, "proporcao": "4x5"}
    assert editor.limpar({"corte": {"rect": [0.8, 0, 0.2, 1]}})["corte"] is None                 # invertido
    assert editor.para_lightcraft({"corte": {"rect": [0.1, 0.2, 0.9, 0.8], "angulo": 3}})["crop"] == {
        "geometry": {"angle": 3.0, "rect": {"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.8}}}


def test_colar_leva_o_corte_so_se_marcado():
    base = {"corte": {"rect": [0.1, 0.1, 0.9, 0.9], "angulo": 0}}
    copia = {"valores": {"light.exposure": 1}, "corte": {"rect": [0, 0, 0.5, 0.5], "angulo": 2}}
    assert editor.mesclar(base, copia, ["luz"])["corte"]["rect"] == [0.1, 0.1, 0.9, 0.9]
    assert editor.mesclar(base, copia, ["luz", "corte"])["corte"]["rect"] == [0.0, 0.0, 0.5, 0.5]
    assert editor.mesclar(base, copia, None)["corte"]["rect"] == [0.1, 0.1, 0.9, 0.9]        # padrao: sem corte


@motor
def test_corte_sai_na_resolucao_original():
    fotos = descarregar(1)                                   # 1800 x 1200
    original = np.asarray(Image.open(fotos[0]).convert("RGB"), float)
    editada = editor.salvar_agora(fotos[0], {"corte": {"rect": [0.5, 0.0, 1.0, 0.5], "angulo": 0}})
    img = Image.open(editada)
    assert img.size == (900, 600)                            # pedaco exato da foto, sem reduzir
    # e o conteudo e o canto de cima a direita da foto original
    assert abs(np.asarray(img.convert("RGB"), float).mean((0, 1)) - original[:600, 900:].mean((0, 1))).max() < 6
    # previa do corte tambem vem cortada
    r = local.get("/api/editor/0/previa", params={"aj": json.dumps({"corte": {"rect": [0, 0, 0.5, 1], "angulo": 0}}), "lado": 600})
    assert Image.open(io.BytesIO(r.content)).size == (450, 600)        # 900 x 1200 reduzida para 600 no lado maior


@motor
def test_endireitar_nao_deixa_canto_vazio():
    descarregar(1)
    d = local.post("/api/editor/0/corte", json={"rect": [0, 0, 1, 1], "angulo": 10}).json()
    x0, y0, x1, y1 = d["maximo"]
    assert 0.05 < x0 < 0.2 and 0.8 < x1 < 0.95 and d["rect"] == d["maximo"] and d["angulo"] == 10
    fora = local.post("/api/editor/0/corte", json={"rect": [-0.3, 0.1, 0.6, 0.9], "angulo": 0}).json()
    assert fora["rect"][0] == 0.0 and fora["maximo"] == [0.0, 0.0, 1.0, 1.0]


# ---------- perfis criativos (LUT .cube) ----------

def test_perfil_validado():
    lut = editor.perfis()[0]["lut"]
    assert editor.limpar({"perfil": {"lut": lut, "intensidade": 999}})["perfil"] == {"lut": lut, "intensidade": 200.0}
    assert editor.limpar({"perfil": {"lut": lut}})["perfil"] == {"lut": lut, "intensidade": 100.0}
    assert editor.limpar({"perfil": {"lut": lut, "intensidade": 0}})["perfil"] is None
    for ruim in ("../../etc/passwd", "/etc/passwd", "nao-existe.cube", "luts/" + lut, 5):
        assert editor.limpar({"perfil": {"lut": ruim}})["perfil"] is None
    assert not editor.e_padrao({"perfil": {"lut": lut}})
    # o perfil faz parte do grupo Cor no copiar/colar
    assert editor.mesclar({}, {"perfil": {"lut": lut}}, ["cor"])["perfil"]["lut"] == lut
    assert editor.mesclar({"perfil": {"lut": lut}}, {}, ["luz"])["perfil"]["lut"] == lut


def test_presets_da_casa_usam_perfis_do_programa():
    luts = {p["lut"] for p in editor.perfis()}
    com_perfil = [p for p in editor.predefinicoes_prontas() if p["ajustes"]["perfil"]]
    assert len(com_perfil) >= 4 and all(p["ajustes"]["perfil"]["lut"] in luts for p in com_perfil)
    assert local.get("/api/editor").json()["perfis"] == editor.perfis()


def test_conversor_de_perfil_do_lightroom(tmp_path):
    """Monta um .xmp como o Lightroom grava (tabela em base85 da Adobe + zlib) e confere o .cube gerado."""
    import importlib.util, struct, zlib
    spec = importlib.util.spec_from_file_location("conv", os.path.join(os.path.dirname(__file__), "..", "packaging",
                                                                      "converter_perfil_lightroom.py"))
    conv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conv)
    n = 5
    alvo = np.random.default_rng(1).integers(0, 65536, (n, n, n, 3))
    ident = (np.arange(n) * 0xFFFF + (n - 1) // 2) // (n - 1)
    r, g, b = np.meshgrid(ident, ident, ident, indexing="ij")
    deltas = ((alvo - np.stack([r, g, b], -1)) & 0xFFFF).astype("<u2")
    dados = struct.pack("<4I", 1, 1, 3, n) + deltas.tobytes() + struct.pack("<3I2d", 0, 1, 0, 0.0, 2.0)
    bruto = struct.pack("<I", len(dados)) + zlib.compress(dados)
    texto = ""
    for k in range(0, len(bruto), 4):
        pedaco = bruto[k:k + 4]
        v = struct.unpack("<I", pedaco.ljust(4, b"\0"))[0]
        digs = []
        for _ in range(5):
            digs.append(conv.ALFABETO[v % 85])
            v //= 85
        texto += "".join(digs[:len(pedaco) + 1])
    texto = texto.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    xmp = tmp_path / "perfil.xmp"
    xmp.write_text(f'<x crs:RGBTable="ABC" crs:Table_ABC="{texto}"/>', encoding="utf-8")
    assert np.allclose(conv.tabela_do_xmp(str(xmp)), alvo / 65535)
    cube = tmp_path / "p.cube"
    conv.gravar_cube(conv.tabela_do_xmp(str(xmp)), str(cube), "Teste")
    linhas = cube.read_text(encoding="utf-8").splitlines()
    assert linhas[:2] == ['TITLE "Teste"', f"LUT_3D_SIZE {n}"] and len(linhas) == 4 + n ** 3
    assert np.allclose([float(x) for x in linhas[5].split()], alvo[1, 0, 0] / 65535, atol=1e-6)   # vermelho varia primeiro


@motor
def test_preset_com_perfil_muda_a_foto():
    descarregar(1)
    casa = next(p for p in editor.predefinicoes_prontas() if p["ajustes"]["perfil"])
    normal = brilho(local.get("/api/editor/0/previa", params={"aj": "{}", "lado": 300}).content)
    previa = lambda i: local.get("/api/editor/0/previa", params={  # noqa: E731
        "aj": json.dumps({**casa["ajustes"], "perfil": {**casa["ajustes"]["perfil"], "intensidade": i}}), "lado": 300})
    assert previa(100).status_code == 200
    cheio, metade = brilho(previa(100).content), brilho(previa(50).content)
    assert abs(cheio - normal) > 1 and min(cheio, normal) - 0.5 <= metade <= max(cheio, normal) + 0.5
    local.post("/api/editor/0/salvar", json={"ajustes": casa["ajustes"]})
    esperar_salvar()
    assert local.get("/api/editor/0").json()["ajustes"]["perfil"] == casa["ajustes"]["perfil"]


@motor
def test_perfil_revela_na_resolucao_original(tmp_path):
    # o app.export do LightCraft reduz para 3000 px se nao receber longEdge=0
    origem, destino = str(tmp_path / "grande.jpg"), str(tmp_path / "saida.jpg")
    Image.new("RGB", (4000, 2600), (120, 140, 160)).save(origem, quality=90)
    editor._render(origem, destino, {"perfil": {"lut": editor.perfis()[0]["lut"]}})
    with Image.open(destino) as im:
        assert im.size == (4000, 2600)


@motor
def test_preset_em_todas_pela_tela_de_concluido():
    # a tela de concluido manda o preset para todas as fotos e acompanha pelo status da transferencia
    fotos = descarregar(3)
    casa = next(p for p in editor.predefinicoes_prontas() if p["ajustes"]["perfil"])
    r = local.post("/api/editor/aplicar", json={"indices": list(range(len(fotos))), "ajustes": casa["ajustes"],
                                                "grupos": ["luz", "curva", "cor"]})
    assert r.json() == {"ok": True, "fotos": 3}
    assert "edicoes_pendentes" in local.get("/api/transferencia/status").json()
    esperar_salvar()
    assert local.get("/api/transferencia/status").json()["edicoes_pendentes"] == 0
    assert all(f["editada"] for f in local.get("/api/editor").json()["fotos"])


# ---------- tela de loading do "preset em todas as fotos" (issue #26) ----------

def _fila_vazia():
    if editor._worker:                                # worker de um teste anterior ainda vivo: espera ele sair
        editor._worker.join()
    editor.SALVANDO.clear()


def _status():
    return local.get("/api/transferencia/status").json()


def test_loading_do_preset_bloqueia_o_drive_ate_terminar(monkeypatch, tmp_path):
    from app import drive
    _fila_vazia()
    liberar = threading.Event()
    monkeypatch.setattr(editor, "salvar_agora", lambda foto, aj: liberar.wait(10) and foto)
    monkeypatch.setattr(drive, "iniciar_upload", lambda link, fotografo="": {"ok": True})
    fotos = [str(tmp_path / f"p{k}.jpg") for k in range(3)]
    for f in fotos:
        Image.new("RGB", (20, 20)).save(f)
    E.arquivos_transferidos = list(fotos)

    r = local.post("/api/editor/aplicar", json={"indices": [0, 1, 2], "ajustes": {"valores": {"light.exposure": 0.5}},
                                                "grupos": ["luz", "curva", "cor"], "nome": "Lareira"})
    assert r.status_code == 200
    p = _status()["preset"]                           # a tela abre o loading com o progresso
    assert p["rodando"] and p["nome"] == "Lareira" and p["total"] == 3 and p["feitos"] < 3 and p["erros"] == 0
    assert p["pronta"] is None                       # nenhuma foto terminou: a tela ainda nao pede miniatura
    r = local.post("/api/upload/iniciar", json={"link": ""})   # durante o loading o Drive fica bloqueado
    assert r.status_code == 400 and "salvando" in r.json()["detail"]

    liberar.set()
    for _ in range(100):
        if not _status()["preset"]["rodando"]:
            break
        time.sleep(0.05)
    assert _status()["preset"] == {"nome": "Lareira", "total": 3, "feitos": 3, "erros": 0, "rodando": False, "pronta": 2,
                                     "cancelando": False, "cancelado": False}
    assert local.post("/api/upload/iniciar", json={"link": ""}).status_code == 200   # terminou: o Drive libera
    local.post("/api/transferencia/nova", json={})
    assert _status()["preset"] is None                # o lote terminado nao aparece no proximo descarregamento


def test_sem_preset_nao_tem_loading_e_o_drive_libera(monkeypatch, tmp_path):
    from app import drive
    _fila_vazia()
    editor.LOTE.clear()
    monkeypatch.setattr(drive, "iniciar_upload", lambda link, fotografo="": {"ok": True})
    foto = str(tmp_path / "s.jpg")
    Image.new("RGB", (20, 20)).save(foto)
    E.arquivos_transferidos = [foto]
    assert _status()["preset"] is None and _status()["edicoes_pendentes"] == 0
    assert local.post("/api/upload/iniciar", json={"link": ""}).status_code == 200


# ---------- cancelar o preset em todas as fotos ----------

def _esperar_lote(condicao):
    for _ in range(400):
        lote = editor.situacao_lote()
        if lote and condicao(lote):
            return lote
        time.sleep(0.05)
    raise AssertionError(f"lote nao chegou no estado esperado: {editor.situacao_lote()}")


def test_cancelar_preset_sem_preset_rodando_e_recusado():
    _fila_vazia()
    editor.LOTE.clear()
    r = local.post("/api/editor/aplicar/cancelar", json={})
    assert r.status_code == 400 and "Não há preset" in r.json()["detail"]


@motor
def test_cancelar_preset_volta_todas_as_fotos(monkeypatch):
    fotos = descarregar(4)
    _fila_vazia()
    # ja tinha uma edicao na primeira foto: depois de cancelar, volta para ela (e nao para a original)
    editor.salvar(fotos[0], {"valores": {"light.exposure": 0.6}})
    esperar_salvar()
    ajuste_antes = editor.ajustes_de(E.arquivos_transferidos[0])
    nomes_antes = [os.path.basename(f) for f in E.arquivos_transferidos]
    segurar, original = threading.Event(), editor.salvar_agora
    monkeypatch.setattr(editor, "salvar_agora", lambda foto, aj: (segurar.wait(10), original(foto, aj))[1])
    casa = next(p for p in editor.predefinicoes_prontas() if p["ajustes"]["perfil"])
    assert local.post("/api/editor/aplicar", json={"indices": list(range(4)), "ajustes": casa["ajustes"],
                                                   "grupos": ["luz", "curva", "cor"], "nome": casa["nome"]}).status_code == 200
    time.sleep(0.3)                                   # a 1a foto ja comecou a salvar (presa no "segurar")
    assert local.post("/api/editor/aplicar/cancelar", json={}).status_code == 200
    assert editor.situacao_lote()["rodando"] and editor.situacao_lote()["cancelando"]
    segurar.set()
    _esperar_lote(lambda l: l["cancelado"] and not l["rodando"])
    esperar_salvar()
    lista = E.arquivos_transferidos
    assert [os.path.basename(f) for f in lista] == nomes_antes
    assert editor.ajustes_de(lista[0]) == ajuste_antes          # a edicao de antes do preset
    assert all(editor.registro(f) is None for f in lista[1:])  # as outras voltaram a ser a original
    assert local.post("/api/editor/aplicar/cancelar", json={}).status_code == 400   # nao cancela duas vezes
