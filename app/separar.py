"""Separar no PC: quando o fotografo fotografou em varios lugares (ex.: Voltz e GHS), o "Enviar separado" tambem
move cada foto para a pasta da sua categoria no computador (<Servir>/<Categoria data>/<Fotografo>). Assim o PC fica
igual ao Drive e as estatisticas (que leem a categoria pela pasta) contam cada foto na categoria certa.

Junto com a foto vao: a original e os ajustes do editor (.originais), o registro de "ja enviada ao Drive" e a parte
desse descarregamento nas estatisticas (.descarregamentos.json). A copia do cartao nunca e tocada."""
import json
import os
import shutil

from . import core, editor
from .core import E


def categoria_do_link(servir, link):
    """Categoria da pasta do Drive escolhida no "Enviar separado" (as pastas criadas para cada categoria guardam
    qual e); None para a pasta base, a raiz ou outra pasta qualquer: essas fotos ficam onde estao no PC."""
    for d in (servir or {}).get("drive_folders", []):
        if d.get("auto") and d.get("categoria") and d.get("link") == link:
            return d["categoria"]
    return None


def _dentro(caminho, pasta):
    caminho, pasta = os.path.abspath(caminho), os.path.abspath(pasta)
    return os.path.commonpath([caminho, pasta]) == pasta


def _nome_livre(pasta, nome):
    alvo = os.path.join(pasta, nome)
    base, ext = os.path.splitext(nome)
    n = 2
    while os.path.exists(alvo):
        alvo = os.path.join(pasta, f"{base} ({n}){ext}")
        n += 1
    return alvo


def _mover_foto(foto, pasta):
    """Move a foto (e a original/ajustes do editor, se foi editada) para `pasta`. Devolve o novo caminho."""
    reg = editor.registro(foto)
    novo = _nome_livre(pasta, os.path.basename(foto))
    shutil.move(foto, novo)
    if reg:
        orig_dir = os.path.join(pasta, editor.PASTA_ORIGINAIS)
        os.makedirs(orig_dir, exist_ok=True)
        antiga = os.path.join(os.path.dirname(foto), editor.PASTA_ORIGINAIS, reg["original"])
        nova_orig = _nome_livre(orig_dir, reg["original"])
        shutil.move(antiga, nova_orig)
        reg["original"] = os.path.basename(nova_orig)
        with open(os.path.join(orig_dir, os.path.basename(novo) + ".ajustes.json"), "w", encoding="utf-8") as f:
            json.dump(reg, f, ensure_ascii=False)
        try:
            os.remove(os.path.join(os.path.dirname(foto), editor.PASTA_ORIGINAIS, os.path.basename(foto) + ".ajustes.json"))
        except OSError:
            pass
    return novo


def _limpar_vazias(pastas, raiz):
    """Apaga as pastas que ficaram vazias (inclusive .originais vazia), sem subir alem da pasta do Servir."""
    for p in sorted(pastas, key=len, reverse=True):
        while p and _dentro(p, raiz) and os.path.abspath(p) != os.path.abspath(raiz):
            orig = os.path.join(p, editor.PASTA_ORIGINAIS)
            if os.path.isdir(orig) and not os.listdir(orig):
                os.rmdir(orig)
            if not os.path.isdir(p) or os.listdir(p):
                break
            os.rmdir(p)
            p = os.path.dirname(p)


def _mover_enviados(raiz, trocas):
    if not trocas:
        return
    with core._lock_enviados:
        todos = core._ler_enviados(raiz)
        mudou = False
        for antigo, novo in trocas.items():
            chave = core._chave_arquivo(raiz, antigo)
            if chave in todos:
                todos[core._chave_arquivo(raiz, novo)] = todos.pop(chave)
                mudou = True
        if mudou:
            with open(os.path.join(raiz, core.ARQ_ENVIADOS), "w", encoding="utf-8") as f:
                json.dump(todos, f)


def _dividir_descarregamento(raiz, movidas, total):
    """O descarregamento atual foi registrado na pasta de origem (ex.: '<Servir>/Ana'); a parte de cada categoria
    (fotos e tempo, proporcionais ao que foi para la) passa para a chave dela ('Voltz 2026-11-08/Ana')."""
    atual = E.descarregamento_atual
    if not atual or atual.get("raiz") != raiz or not movidas or not total:
        return
    with core._lock_enviados:
        dados = core.carregar_descarregamentos(raiz)
        origem = dados.get(atual["chave"])
        ev = next((e for e in (origem or {}).get("eventos", []) if e.get("fim_ts") == atual["fim_ts"]), None)
        if not ev:
            return
        chaves, fotos_ev, seg_ev = [], ev.get("fotos", 0), ev.get("segundos", 0.0)
        tirou_fotos, tirou_seg = 0, 0.0
        for chave, n in movidas.items():
            fotos = round(fotos_ev * n / total)
            seg = round(seg_ev * n / total, 1)
            tirou_fotos += fotos
            tirou_seg += seg
            d = dados.setdefault(chave, {"fotos": 0, "segundos": 0.0})
            d["fotos"] += fotos
            d["segundos"] = round(d["segundos"] + seg, 1)
            d.setdefault("eventos", []).append({**ev, "fotos": fotos, "segundos": seg})
            chaves.append(chave)
        if sum(movidas.values()) >= total:            # tudo saiu: o que sobrou do arredondamento vai junto
            ultimo = dados[chaves[-1]]
            ultimo["fotos"] += fotos_ev - tirou_fotos
            ultimo["eventos"][-1]["fotos"] += fotos_ev - tirou_fotos
            tirou_fotos = fotos_ev
        ev["fotos"] -= tirou_fotos
        ev["segundos"] = round(seg_ev - tirou_seg, 1)
        origem["fotos"] = max(0, origem.get("fotos", 0) - tirou_fotos)
        origem["segundos"] = max(0.0, round(origem.get("segundos", 0.0) - tirou_seg, 1))
        if ev["fotos"] <= 0:
            origem["eventos"].remove(ev)
        else:
            chaves.insert(0, atual["chave"])
        if not origem.get("eventos") and origem["fotos"] <= 0:
            del dados[atual["chave"]]
        with open(os.path.join(raiz, core.ARQ_DESCARREGAMENTOS), "w", encoding="utf-8") as f:
            json.dump(dados, f)
    atual["chaves"] = chaves                           # o tempo ate o envio ao Drive vale para todas as partes


def separar_no_pc(grupos, fotografo):
    """grupos: [(categoria ou None, [fotos])]. Move cada foto com categoria para <Servir>/<Categoria data>/<Fotografo>
    (com _2, _3 se a pasta ja tem fotos de outro descarregamento). Foto sem categoria, ou que ja esta na pasta da
    categoria, fica onde esta. Devolve {caminho antigo: caminho novo} so das que mudaram de lugar."""
    servir = E.active_servir
    if not servir or not fotografo:
        return {}
    raiz = core.raiz_servir(servir)
    total = len(E.arquivos_transferidos)
    trocas, movidas, origens = {}, {}, set()
    try:
        for categoria, fotos in grupos:
            if not categoria:
                continue
            base = core.pasta_fotografo(E.destino_base, fotografo, categoria)
            mover = [f for f in fotos if not _dentro(f, base) and os.path.isfile(f)]
            if not mover:
                continue
            destino = core.calcular_caminho_final(E.destino_base, fotografo, categoria)
            os.makedirs(destino, exist_ok=True)
            chave = core._chave_arquivo(raiz, base)
            for foto in mover:
                trocas[foto] = _mover_foto(foto, destino)
                origens.add(os.path.dirname(foto))
                movidas[chave] = movidas.get(chave, 0) + 1
    finally:
        # mesmo se uma foto falhar no meio, as que ja mudaram de lugar ficam registradas certinho
        if trocas:
            _mover_enviados(raiz, trocas)
            _dividir_descarregamento(raiz, movidas, total)
            E.arquivos_transferidos = [trocas.get(p, p) for p in E.arquivos_transferidos]
            _limpar_vazias(origens, raiz)
    return trocas
