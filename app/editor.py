"""Edicao de fotos (Luz, Curva e Cor) com o motor do LightCraft (lightcraft-cli, o mesmo da conversao de RAW).

- Previa ao vivo: o lightcraft-cli revela uma copia reduzida da foto (JPEG) ou o proprio RAW com os ajustes; o que
  aparece na tela e o mesmo motor da foto final.
- Salvar: revela a foto em tamanho cheio no lugar dela (RAW vira JPEG). A original vai para a pasta oculta
  `.originais` ao lado, com os ajustes em `<foto editada>.ajustes.json`: da para continuar editando ou restaurar.
- Os salvamentos rodam em segundo plano, um por vez; o envio ao Drive espera terminarem.
- Perfis criativos (tabelas de cor .cube em app/luts, ex.: os dos presets prontos) vao como "perfil" nos ajustes.
Foto sem nenhum ajuste nunca e regravada."""
import hashlib
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict

from PIL import Image

from . import core, metadados, raw
from .core import E

PASTA_ORIGINAIS = ".originais"
QUALIDADE = 92
LADO_COPIA = 2048            # copia reduzida usada nas previas de JPEG (previa em ~0,2 s)
TEMPO_MAXIMO = 300

# id do LightCraft: (secao, rotulo, minimo, maximo, padrao, passo). Rotulos como no Lightroom em portugues.
CONTROLES = {
    "light.exposure": ("luz", "Exposição", -5.0, 5.0, 0.0, 0.01),
    "light.contrast": ("luz", "Contraste", -100, 100, 0, 1),
    "light.highlights": ("luz", "Realces", -100, 100, 0, 1),
    "light.shadows": ("luz", "Sombras", -100, 100, 0, 1),
    "light.whites": ("luz", "Brancos", -100, 100, 0, 1),
    "light.blacks": ("luz", "Pretos", -100, 100, 0, 1),
    "curve.highlights": ("curva", "Realces", -100, 100, 0, 1),
    "curve.lights": ("curva", "Claros", -100, 100, 0, 1),
    "curve.darks": ("curva", "Escuros", -100, 100, 0, 1),
    "curve.shadows": ("curva", "Sombras", -100, 100, 0, 1),
    "wb.temp": ("cor", "Temperatura", 2000, 50000, None, 50),
    "wb.tint": ("cor", "Matiz", -150, 150, None, 1),
    "color.vibrance": ("cor", "Vibratilidade", -100, 100, 0, 1),
    "color.saturation": ("cor", "Saturação", -100, 100, 0, 1),
}
MODOS_WB = {"asShot": "Como fotografado", "auto": "Automático", "daylight": "Luz do dia", "cloudy": "Nublado",
            "shade": "Sombra", "tungsten": "Tungstênio", "fluorescent": "Fluorescente", "flash": "Flash",
            "custom": "Personalizado"}

_lock_render = threading.Semaphore(2)     # previas: no maximo duas ao mesmo tempo
_lock_cache = threading.Lock()
_previas = OrderedDict()                  # ultimas previas reveladas: desfazer, Antes/Depois e o mesmo preset de novo
_MAX_PREVIAS = 16                         # voltam na hora, sem chamar o motor outra vez
_segundo_plano = threading.local()        # marcado na thread que salva: o motor roda com prioridade baixa
_como_fotografado = {}                    # original -> {"temp", "tint"}
_fila = queue.Queue()
SALVANDO = {}                             # caminho atual da foto -> "salvando" | "erro: ..."
_worker = None


# ---------- ajustes ----------

CANAIS_CURVA = ("master", "red", "green", "blue")     # curva de pontos: RGB e cada cor
GRUPOS = {"luz": "Luz", "curva": "Curva de tons", "cor": "Cor (equilíbrio de branco e perfil)",
          "corte": "Corte e endireitar"}                                            # para copiar/colar
CORTE_INTEIRO = [0.0, 0.0, 1.0, 1.0]


def ajustes_padrao():
    return {"valores": {c: v[4] for c, v in CONTROLES.items() if v[4] is not None}, "wb": {"modo": "asShot"},
            "curva": {}, "corte": None, "perfil": None}


# ---------- perfis criativos (LUT .cube) ----------
PASTA_LUTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "luts")


def perfis():
    """[{"lut": arquivo, "nome": TITLE do .cube}] dos perfis que vem com o programa."""
    saida = []
    try:
        arquivos = sorted(a for a in os.listdir(PASTA_LUTS) if a.lower().endswith(".cube"))
    except OSError:
        return []
    for a in arquivos:
        nome = os.path.splitext(a)[0].replace("-", " ").title()
        try:
            with open(os.path.join(PASTA_LUTS, a), encoding="utf-8") as f:
                for linha in f:
                    if linha.startswith("TITLE"):
                        nome = linha.split(None, 1)[1].strip().strip('"') or nome
                        break
                    if linha[:1].isdigit():
                        break
        except OSError:
            continue
        saida.append({"lut": a, "nome": nome})
    return saida


def _perfil(p):
    """{"lut": arquivo em app/luts, "intensidade": 0..200 (%)}; sem perfil (ou intensidade 0) vira None."""
    if not isinstance(p, dict) or not isinstance(p.get("lut"), str):
        return None
    lut = os.path.basename(p["lut"])
    if lut != p["lut"] or not lut.lower().endswith(".cube") or not os.path.isfile(os.path.join(PASTA_LUTS, lut)):
        return None
    try:
        intensidade = min(200.0, max(0.0, float(p.get("intensidade", 100))))
    except (TypeError, ValueError):
        intensidade = 100.0
    return {"lut": lut, "intensidade": round(intensidade, 1)} if intensidade > 0 else None


def _corte(c):
    """Corte: {"rect": [x0, y0, x1, y1] de 0 a 1 (na foto ja endireitada), "angulo": -45..45, "proporcao": nome}.
    Sem corte (foto inteira e reta) vira None."""
    if not isinstance(c, dict):
        return None
    try:
        x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in c.get("rect") or CORTE_INTEIRO)
        angulo = min(45.0, max(-45.0, float(c.get("angulo") or 0)))
    except (TypeError, ValueError):
        return None
    if x1 - x0 < 0.02 or y1 - y0 < 0.02:          # retangulo invertido ou minusculo: ignora
        return None
    rect = [round(v, 5) for v in (x0, y0, x1, y1)]
    if abs(angulo) < 0.01 and rect == CORTE_INTEIRO:
        return None
    return {"rect": rect, "angulo": round(angulo, 2), "proporcao": str(c.get("proporcao") or "livre")[:12]}


def _pontos(pts):
    """Pontos da curva (0..1), ordenados por x, sem x repetido; linha reta (sem efeito) vira lista vazia."""
    saida = {}
    for p in (pts or [])[:16]:
        try:
            x, y = min(1.0, max(0.0, float(p[0]))), min(1.0, max(0.0, float(p[1])))
        except (TypeError, ValueError, IndexError):
            continue
        saida[round(x, 4)] = round(y, 4)
    pts = sorted(saida.items())
    if len(pts) < 2 or all(abs(x - y) < 1e-4 for x, y in pts):
        return []
    return [list(p) for p in pts]


def limpar(aj):
    """Ajustes vindos da tela: so os controles conhecidos, dentro da faixa."""
    aj = aj or {}
    valores = {}
    for c, v in (aj.get("valores") or {}).items():
        if c in CONTROLES and c not in ("wb.temp", "wb.tint"):
            _, _, mn, mx, _, _ = CONTROLES[c]
            valores[c] = min(mx, max(mn, float(v)))
    wb = aj.get("wb") or {}
    modo = wb.get("modo") if wb.get("modo") in MODOS_WB else "asShot"
    curva = {c: _pontos((aj.get("curva") or {}).get(c)) for c in CANAIS_CURVA}
    saida = {"valores": valores, "wb": {"modo": modo}, "curva": {c: p for c, p in curva.items() if p},
             "corte": _corte(aj.get("corte")), "perfil": _perfil(aj.get("perfil"))}
    # os modos prontos (Tungstenio, Nublado...) tambem levam temperatura e matiz: o LightCraft revela pelos numeros,
    # o modo e so o nome. "Como fotografado" usa os da propria foto.
    if modo != "asShot" and wb.get("temp") is not None:
        saida["wb"]["temp"] = min(50000.0, max(2000.0, float(wb["temp"])))
        saida["wb"]["tint"] = min(150.0, max(-150.0, float(wb.get("tint") or 0)))
    elif modo == "custom":
        saida["wb"].update(temp=5500.0, tint=0.0)
    return saida


def e_padrao(aj):
    aj = limpar(aj)
    return aj["wb"]["modo"] == "asShot" and not aj["curva"] and not aj["corte"] and not aj["perfil"] and \
        all(abs(v - CONTROLES[c][4]) < 1e-9 for c, v in aj["valores"].items())


def para_lightcraft(aj):
    """Ajustes -> JSON parcial de DevelopSettings do LightCraft (render --settings)."""
    aj = limpar(aj)
    s = {"light": {}, "curve": {}, "color": {}}
    for c, v in aj["valores"].items():
        secao, campo = c.split(".")
        s[secao][campo] = v
    s["curve"].update(aj["curva"])                      # curva de pontos: {"master": [[x, y], ...], ...}
    if aj["corte"]:                                     # o LightCraft corta na resolucao original (sem reduzir a foto)
        x0, y0, x1, y1 = aj["corte"]["rect"]
        s["crop"] = {"geometry": {"angle": aj["corte"]["angulo"], "rect": {"x0": x0, "y0": y0, "x1": x1, "y1": y1}}}
    s["wb"] = {"mode": aj["wb"]["modo"]}
    if "temp" in aj["wb"]:
        s["wb"].update(temp=aj["wb"]["temp"], tint=aj["wb"]["tint"])
    return s


# ---------- onde ficam a original e os ajustes ----------

def _pasta_originais(foto):
    return os.path.join(os.path.dirname(foto), PASTA_ORIGINAIS)


def _arquivo_ajustes(foto):
    return os.path.join(_pasta_originais(foto), os.path.basename(foto) + ".ajustes.json")


def registro(foto):
    """{"original": nome, "ajustes": {...}} se a foto foi editada; senao None."""
    try:
        with open(_arquivo_ajustes(foto), encoding="utf-8") as f:
            d = json.load(f)
        if os.path.isfile(os.path.join(_pasta_originais(foto), d["original"])):
            return d
    except (OSError, ValueError, KeyError):
        pass
    return None


def original_de(foto):
    """Arquivo original (o guardado em .originais, se a foto ja foi editada)."""
    reg = registro(foto)
    return os.path.join(_pasta_originais(foto), reg["original"]) if reg else foto


def ajustes_de(foto):
    reg = registro(foto)
    return limpar(reg["ajustes"]) if reg else ajustes_padrao()


# ---------- motor (lightcraft-cli) ----------

def _cli():
    cli = raw.localizar_cli()
    if not cli:
        raise RuntimeError("O motor de edição (lightcraft-cli) não está disponível neste computador.")
    return cli


def _rodar(args, entrada=None):
    cmd, extra = [_cli(), *args], dict(core.SEM_JANELA)
    if getattr(_segundo_plano, "ativo", False):      # salvamento em segundo plano: cede o processador para a previa
        if os.name == "nt":
            extra["creationflags"] = extra.get("creationflags", 0) | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        elif shutil.which("nice"):
            cmd = ["nice", "-n", "10", *cmd]
    if entrada is None:
        extra["stdin"] = subprocess.DEVNULL
    r = subprocess.run(cmd, input=entrada, capture_output=True, timeout=TEMPO_MAXIMO, env=raw.ambiente_cli(),
                       **raw.SAIDA_TEXTO, **extra)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "").strip()[-300:] or f"lightcraft-cli: código {r.returncode}")
    return r.stdout


def _render(origem, destino, aj, lado=None, qualidade=QUALIDADE):
    if limpar(aj)["perfil"]:
        return _render_com_perfil(origem, destino, limpar(aj), lado, qualidade)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(para_lightcraft(aj), f)
        arq = f.name
    try:
        args = ["render", origem, "-o", destino, "--quality", str(qualidade), "--settings", arq]
        if lado:
            args += ["--size", str(int(lado))]
        _rodar(args)
    finally:
        os.remove(arq)


_ids_perfil = {}          # arquivo .cube -> id que o LightCraft da ao importar (ex.: "lut:imported-lareira")


def _id_perfil(lut):
    if lut not in _ids_perfil:
        r = json.loads(_rodar(["run", "--demo", "profile.import", json.dumps({"paths": [os.path.join(PASTA_LUTS, lut)]})
                               ]).splitlines()[0])["result"]
        if not r.get("imported"):
            raise RuntimeError(f"perfil {lut} não pôde ser carregado: {r.get('failed')}")
        _ids_perfil[lut] = r["imported"][0]["id"]
    return _ids_perfil[lut]


def _render_com_perfil(origem, destino, aj, lado, qualidade):
    """O perfil (LUT) so existe dentro de uma execucao do motor: importa, aplica e exporta na mesma.
    lado=None: tamanho cheio (o app.export sozinho reduziria para 3000 px)."""
    lut = aj["perfil"]["lut"]
    _comandos(origem, [
        ("profile.import", {"paths": [os.path.join(PASTA_LUTS, lut)]}),
        ("develop.merge", {"settings": para_lightcraft(aj)}),
        ("develop.profile", {"id": _id_perfil(lut), "amount": aj["perfil"]["intensidade"]}),
        ("app.export", {"path": destino, "longEdge": int(lado or 0), "quality": int(qualidade), "conflict": "overwrite"}),
    ])


def _comandos(origem, comandos):
    """Roda comandos do LightCraft na foto e devolve o resultado de cada um."""
    script = "\n".join(json.dumps({"command": c, "params": p}) for c, p in comandos)
    saida = []
    for linha in _rodar(["run", "--import", origem, "--script", "-"], entrada=script).splitlines():
        try:
            d = json.loads(linha)
        except ValueError:
            continue
        if not d.get("ok"):
            raise RuntimeError(f"{d.get('command')}: {d.get('error')}")
        saida.append(d.get("result"))
    return saida


def _copia_reduzida(origem):
    """Previas de JPEG saem de uma copia de 2048 px (rapida); RAW e revelado direto (precisa do arquivo RAW)."""
    if origem.lower().endswith(core.EXT_RAW):
        return origem
    chave = hashlib.sha1(f"{origem}|{os.path.getmtime(origem)}".encode()).hexdigest()
    pasta = os.path.join(core.DATA_DIR, "cache_editor")
    destino = os.path.join(pasta, chave + ".jpg")
    with _lock_cache:
        if not os.path.exists(destino):
            os.makedirs(pasta, exist_ok=True)
            with Image.open(origem) as im:
                exif = im.getexif()
                im = im.convert("RGB")
                im.thumbnail((LADO_COPIA, LADO_COPIA))
                im.save(destino + ".tmp", "JPEG", quality=95, exif=exif)   # mantem a rotacao (EXIF)
            os.replace(destino + ".tmp", destino)
    return destino


def como_fotografado(foto):
    """Temperatura e matiz originais da foto (o "Como fotografado" do balanco de branco)."""
    origem = original_de(foto)
    if origem not in _como_fotografado:
        wb = _comandos(origem, [("develop.get", {})])[-1]["wb"]
        _como_fotografado[origem] = {"temp": round(wb["temp"]), "tint": round(wb["tint"])}
    return _como_fotografado[origem]


def balanco(foto, modo=None, x=None, y=None, aj=None):
    """Temperatura/matiz de um modo do balanco de branco, ou do conta-gotas no ponto (x, y) de 0 a 1."""
    origem = _copia_reduzida(original_de(foto))
    cmds = [("develop.merge", {"settings": para_lightcraft(aj)})]
    if x is not None:
        cmds.append(("develop.wbPick", {"x": min(1.0, max(0.0, float(x))), "y": min(1.0, max(0.0, float(y)))}))
    else:
        cmds.append(("develop.wb", {"mode": modo if modo in MODOS_WB else "asShot"}))
    wb = _comandos(origem, cmds + [("develop.get", {})])[-1]["wb"]
    return {"modo": wb["mode"], "temp": round(wb["temp"]), "tint": round(wb["tint"])}


def corte_valido(foto, rect=None, angulo=0.0):
    """O LightCraft confere o corte: com a foto endireitada nao pode sobrar canto vazio. Devolve a maior area
    possivel com esse angulo ("maximo") e o retangulo pedido ajustado para caber nela ("rect")."""
    angulo = min(45.0, max(-45.0, float(angulo or 0)))
    rect = [min(1.0, max(0.0, float(v))) for v in (rect or CORTE_INTEIRO)]
    res = _comandos(_copia_reduzida(original_de(foto)), [
        ("crop.set", {"rect": CORTE_INTEIRO, "angle": angulo}), ("develop.get", {}),
        ("crop.set", {"rect": rect, "angle": angulo}), ("develop.get", {})])
    para_lista = lambda r: [round(r["x0"], 5), round(r["y0"], 5), round(r["x1"], 5), round(r["y1"], 5)]  # noqa: E731
    return {"maximo": para_lista(res[1]["crop"]["geometry"]["rect"]), "rect": para_lista(res[3]["crop"]["geometry"]["rect"]),
            "angulo": angulo}


def previa(foto, aj, lado=1400):
    """lado=0: tamanho cheio a partir da original (zoom do editor, ~1 s); senao da copia reduzida (~0,2 s)."""
    if int(lado) == 0:
        origem, lado = original_de(foto), None
    else:
        lado = max(200, min(int(lado), LADO_COPIA))
        origem = _copia_reduzida(original_de(foto))
    chave = None
    if lado:                                          # tamanho cheio (zoom) e grande demais para guardar na memoria
        chave = (origem, os.path.getmtime(origem), lado, json.dumps(limpar(aj), sort_keys=True))
        with _lock_cache:
            if chave in _previas:
                _previas.move_to_end(chave)
                return _previas[chave]
    with _lock_render:
        fd, saida = tempfile.mkstemp(suffix=".jpg")
        os.close(fd)
        try:
            _render(origem, saida, aj, lado=lado, qualidade=85 if lado else 90)
            with open(saida, "rb") as f:
                dados = f.read()
        finally:
            os.remove(saida)
    if chave:
        with _lock_cache:
            _previas[chave] = dados
            while len(_previas) > _MAX_PREVIAS:
                _previas.popitem(last=False)
    return dados


# ---------- copiar/colar e predefinicoes ----------

def _grupo(controle):
    return "cor" if controle.startswith(("wb.", "color.")) else "curva" if controle.startswith("curve.") else "luz"


def mesclar(base, copiados, grupos):
    """Ajustes de `base` com os grupos escolhidos (luz, curva, cor) trocados pelos de `copiados`."""
    base, copiados = limpar(base), limpar(copiados)
    grupos = set(grupos or ("luz", "curva", "cor"))
    novo = {"valores": {c: v for c, v in base["valores"].items() if _grupo(c) not in grupos},
            "wb": base["wb"], "curva": {} if "curva" in grupos else base["curva"]}
    novo["valores"].update({c: v for c, v in copiados["valores"].items() if _grupo(c) in grupos})
    if "cor" in grupos:
        novo["wb"] = copiados["wb"]
    if "curva" in grupos:
        novo["curva"] = copiados["curva"]
    novo["corte"] = copiados["corte"] if "corte" in grupos else base["corte"]
    novo["perfil"] = copiados["perfil"] if "cor" in grupos else base["perfil"]      # perfil faz parte da Cor
    return limpar(novo)


def aplicar_em(fotos, copiados, grupos, nome=""):
    """Cola os ajustes em varias fotos (cada uma mantem o que nao foi copiado) e salva em segundo plano.
    nome: o preset aplicado (a tela de loading mostra), vazio quando sao ajustes colados."""
    fotos = list(fotos)
    # como cada foto estava antes (None = sem edicao): "Cancelar" volta para isso
    antes = {f: (registro(f) or {}).get("ajustes") for f in fotos}
    with _lock_fila:
        LOTE.clear()
        LOTE.update(nome=str(nome or "")[:60], fotos=fotos, total=len(fotos), antes=antes)
    for foto in fotos:
        salvar(foto, mesclar(ajustes_de(foto), copiados, grupos))


ARQ_PREDEFINICOES = os.path.join(core.DATA_DIR, "predefinicoes_edicao.json")
# presets prontos: vao junto do programa e aparecem no editor. Para adicionar um, crie no editor ("Salvar ajustes
# atuais") e copie o item de data/predefinicoes_edicao.json para este arquivo (com uma "descricao").
ARQ_PRONTAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "predefinicoes_prontas.json")


def _ler_predefinicoes(arquivo, pronta):
    dados = core.ler_json(arquivo, [])
    return [{"nome": str(p["nome"])[:60], "descricao": str(p.get("descricao") or "")[:200], "pronta": pronta,
             "ajustes": limpar(p.get("ajustes"))}
            for p in (dados if isinstance(dados, list) else []) if isinstance(p, dict) and p.get("nome")]


def predefinicoes_prontas():
    return _ler_predefinicoes(ARQ_PRONTAS, True)


def _do_usuario():
    return _ler_predefinicoes(ARQ_PREDEFINICOES, False)


def predefinicoes():
    """As prontas (na ordem do arquivo) e depois as salvas neste computador."""
    return predefinicoes_prontas() + _do_usuario()


def salvar_predefinicao(nome, aj):
    nome = (nome or "").strip()[:60]
    if not nome:
        raise ValueError("Dê um nome para a predefinição.")
    if any(p["nome"].lower() == nome.lower() for p in predefinicoes_prontas()):
        raise ValueError(f'"{nome}" é o nome de um preset pronto. Escolha outro nome.')
    lista = [p for p in _do_usuario() if p["nome"].lower() != nome.lower()]
    lista.append({"nome": nome, "ajustes": limpar(aj)})
    lista.sort(key=lambda p: p["nome"].lower())
    core.gravar_json(ARQ_PREDEFINICOES, [{"nome": p["nome"], "ajustes": p["ajustes"]} for p in lista])
    return predefinicoes()


def excluir_predefinicao(nome):
    """So apaga as salvas neste computador (as prontas vem com o programa)."""
    lista = [p for p in _do_usuario() if p["nome"] != nome]
    core.gravar_json(ARQ_PREDEFINICOES, [{"nome": p["nome"], "ajustes": p["ajustes"]} for p in lista])
    return predefinicoes()


def curvas_prontas():
    """Curvas de pontos que vem com o LightCraft (Linear, Contraste medio, Contraste forte)."""
    global _curvas
    if _curvas is None:
        nomes = {"Linear": "Linear", "Medium Contrast": "Contraste médio", "Strong Contrast": "Contraste forte"}
        try:
            r = _rodar(["run", "--demo", "curve.presets"]).splitlines()[0]
            lista = json.loads(r)["result"]["presets"]
            _curvas = [{"nome": nomes.get(p["name"], p["name"]), "curva": {c: _pontos(p.get(c)) for c in CANAIS_CURVA}}
                       for p in lista if p.get("builtin")]
        except Exception as e:
            print(f"Curvas prontas do LightCraft indisponiveis: {e}")
            return [{"nome": "Linear", "curva": {}}]
    return _curvas


_curvas = None


# ---------- salvar / restaurar ----------

def _jpeg_ok(caminho):
    try:
        with Image.open(caminho) as im:
            im.verify()
        return os.path.getsize(caminho) > 0
    except Exception:
        return False


def _trocar_na_lista(antigo, novo):
    E.arquivos_transferidos = [novo if p == antigo else p for p in E.arquivos_transferidos]


def _desmarcar_envio(foto):
    """Foto editada depois de enviada: pode ser enviada de novo (com a edicao)."""
    if E.active_servir:
        core.desmarcar_enviado(core.raiz_servir(E.active_servir), foto)


def salvar_agora(foto, aj):
    """Revela a foto em tamanho cheio com os ajustes. Retorna o caminho da foto editada (RAW vira .jpg)."""
    aj = limpar(aj)
    if e_padrao(aj):
        return restaurar(foto)
    origem = original_de(foto)
    pasta = os.path.dirname(foto)
    editada = os.path.join(pasta, os.path.splitext(os.path.basename(origem))[0] + ".jpg")
    if editada != foto and os.path.exists(editada):       # RAW + JPEG com o mesmo nome: nao sobrescreve
        editada = os.path.join(pasta, os.path.splitext(os.path.basename(origem))[0] + "_editada.jpg")
    temporario = editada + ".editando.jpg"
    try:
        _render(origem, temporario, aj)                   # primeiro revela: se falhar, nada foi mexido
        if not _jpeg_ok(temporario):
            raise RuntimeError("o arquivo editado saiu inválido")
        metadados.marcar(temporario, metadados.info_de(origem))   # a foto editada leva a marca (e os dados) da original
        st = os.stat(origem)
        os.utime(temporario, (st.st_atime, st.st_mtime))  # a ordem das fotos e pela data
        if origem == foto:                                # primeira edicao: guarda a original
            os.makedirs(_pasta_originais(foto), exist_ok=True)
            guardada = os.path.join(_pasta_originais(foto), os.path.basename(foto))
            os.replace(foto, guardada)
            origem = guardada
        elif editada != foto and os.path.exists(foto):    # nome mudou (edicao anterior com outro nome)
            os.remove(foto)
            _remover(_arquivo_ajustes(foto))
        os.replace(temporario, editada)
    except BaseException:
        _remover(temporario)
        raise
    with open(_arquivo_ajustes(editada), "w", encoding="utf-8") as f:
        json.dump({"original": os.path.basename(origem), "ajustes": aj}, f, ensure_ascii=False)
    _trocar_na_lista(foto, editada)
    _desmarcar_envio(editada)
    return editada


def restaurar(foto):
    """Volta a foto original (desfaz a edicao). Retorna o caminho da original."""
    reg = registro(foto)
    if not reg:
        return foto
    guardada = os.path.join(_pasta_originais(foto), reg["original"])
    destino = os.path.join(os.path.dirname(foto), reg["original"])
    if destino != foto:
        _remover(foto)
    os.replace(guardada, destino)
    _remover(_arquivo_ajustes(foto))
    _trocar_na_lista(foto, destino)
    _desmarcar_envio(destino)
    return destino


def apagar(foto):
    """A foto foi descartada na selecao: apaga tambem a original guardada e os ajustes."""
    reg = registro(foto)
    if reg:
        _remover(os.path.join(_pasta_originais(foto), reg["original"]))
        _remover(_arquivo_ajustes(foto))


def _remover(caminho):
    try:
        os.remove(caminho)
    except OSError:
        pass


# ---------- fila de salvamento ----------
_ultimo = {}            # foto -> ajustes mais recentes ainda nao salvos (varios pedidos da mesma foto viram um)
_renomeadas = {}        # RAW salvo vira .jpg: pedidos que ainda usam o nome antigo seguem para o novo
_lock_fila = threading.Lock()


def _atual(foto):
    while foto in _renomeadas and not os.path.exists(foto):
        foto = _renomeadas[foto]
    return foto


def salvar(foto, aj):
    """Enfileira o salvamento (a tela segue para a proxima foto na hora)."""
    global _worker
    with _lock_fila:
        foto = _atual(foto)
        SALVANDO[foto] = "salvando"
        novo = foto not in _ultimo
        _ultimo[foto] = aj
        if novo:
            _fila.put(foto)
        if not _worker or not _worker.is_alive():
            _worker = threading.Thread(target=_trabalhar, daemon=True)
            _worker.start()


def cancelar(foto):
    """A foto vai ser apagada (selecao): tira da fila o que ainda nao comecou a salvar."""
    with _lock_fila:
        foto = _atual(foto)
        _ultimo.pop(foto, None)
        SALVANDO.pop(foto, None)


def _trabalhar():
    _segundo_plano.ativo = True
    while True:
        try:
            foto = _fila.get(timeout=5)
        except queue.Empty:
            return
        with _lock_fila:
            aj = _ultimo.pop(foto, None)
        if aj is None:
            continue
        if not os.path.exists(_atual(foto)):          # apagada na selecao enquanto esperava
            SALVANDO.pop(foto, None)
            continue
        try:
            nova = salvar_agora(_atual(foto), aj)
            with _lock_fila:
                if nova != foto:
                    _renomeadas[foto] = nova
                if foto not in _ultimo:
                    SALVANDO.pop(foto, None)
                SALVANDO.pop(nova, None)
                # a tela pede a miniatura desta foto (uma por vez); erro de salvamento nao troca o quadradinho
                if LOTE and foto not in SALVANDO and nova not in SALVANDO:
                    try:
                        LOTE["pronta"] = E.arquivos_transferidos.index(nova)
                    except ValueError:
                        pass
        except Exception as e:
            print(f"Erro ao salvar edição de {os.path.basename(foto)}: {e}")
            SALVANDO[foto] = f"erro: {e}"


def pendentes():
    return sum(1 for v in SALVANDO.values() if v == "salvando")


# o ultimo "aplicar em varias fotos" (preset em todas as fotos ou colar em varias): a tela mostra o loading com o
# progresso dele e so libera o envio ao Drive no fim
LOTE = {}


def situacao_lote():
    """{"nome", "total", "feitos", "erros", "rodando", "pronta"} do ultimo lote; None se nenhum foi aplicado.
    pronta: indice da ultima foto que terminou de salvar (a tela pede so a miniatura dela); None se nenhuma."""
    with _lock_fila:
        if not LOTE:
            return None
        fotos, nome, total, pronta = LOTE["fotos"], LOTE["nome"], LOTE["total"], LOTE.get("pronta")
        estados = [SALVANDO.get(_atual(f), "") for f in fotos]
        cancelando, cancelado = bool(LOTE.get("cancelando")), bool(LOTE.get("cancelado"))
    faltam = sum(1 for e in estados if e == "salvando")
    return {"nome": nome, "total": total, "feitos": total - faltam,
            "erros": sum(1 for e in estados if e.startswith("erro")), "rodando": faltam > 0 or cancelando,
            "pronta": pronta, "cancelando": cancelando, "cancelado": cancelado}


def cancelar_lote():
    """"Cancelar" no loading do preset: o que ainda nao comecou nem e salvo e as fotos que ja ficaram prontas voltam
    a ser como eram antes do preset (a original, ou a edicao que ja tinham). Roda em segundo plano; a tela segue
    mostrando o loading ("Desfazendo...") ate terminar. Levanta RuntimeError se nao ha preset em andamento."""
    with _lock_fila:
        if not LOTE or LOTE.get("cancelando") or LOTE.get("cancelado"):
            raise RuntimeError("Não há preset sendo aplicado para cancelar.")
        fotos, antes = list(LOTE["fotos"]), dict(LOTE.get("antes") or {})
        if not any(SALVANDO.get(_atual(f)) == "salvando" for f in fotos):
            raise RuntimeError("O preset já terminou de ser aplicado.")
        LOTE["cancelando"] = True
        for f in fotos:                               # tira da fila o que ainda nao comecou
            a = _atual(f)
            if _ultimo.pop(a, None) is not None:
                SALVANDO.pop(a, None)

    def desfazer():
        try:
            limite = time.monotonic() + raw.TEMPO_MAXIMO + 30
            while time.monotonic() < limite:          # a foto que estava salvando termina antes de desfazer
                with _lock_fila:
                    if not any(SALVANDO.get(_atual(f)) == "salvando" for f in fotos):
                        break
                time.sleep(0.1)
            for f in fotos:
                a = _atual(f)
                try:
                    anterior = antes.get(f)
                    if anterior is None:
                        if registro(a):
                            restaurar(a)
                    elif ajustes_de(a) != limpar(anterior):
                        salvar(a, anterior)          # ja tinha uma edicao antes do preset: volta para ela
                except Exception as e:
                    print(f"Erro ao desfazer o preset em {os.path.basename(a)}: {e}")
        finally:
            with _lock_fila:
                LOTE["cancelando"] = False
                LOTE["cancelado"] = True
    threading.Thread(target=desfazer, daemon=True).start()


def situacao():
    """Lista para a tela: nome, se foi editada e se esta salvando."""
    return [{"nome": os.path.basename(p), "editada": registro(p) is not None, "estado": SALVANDO.get(p, "")}
            for p in E.arquivos_transferidos]
