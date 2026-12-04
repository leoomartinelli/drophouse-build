"""Deteccao de cartao, planejamento e copia de fotos (equivale a processar_copia)."""
import concurrent.futures
import os
import threading
import time

import psutil

from . import core, ejetar, lan, metadados, painel, raw, stats
from .core import E


# ---------- origem (cartao SD / pasta manual) ----------

_part = {"t": float("-inf"), "lista": []}
_lock_part = threading.Lock()


def _listar_particoes():
    """psutil.disk_partitions reaproveitado por 1 s: a vigia do cartao (1,5 s) e a tela de origem (2 s) dividem a
    mesma leitura. No Windows ela passa por cada unidade e pode acordar leitor de CD/DVD."""
    with _lock_part:
        if time.monotonic() - _part["t"] > 1.0:
            _part.update(t=time.monotonic(), lista=psutil.disk_partitions())
        return _part["lista"]


def _particoes():
    return {p.device: p.mountpoint for p in _listar_particoes() if p.mountpoint}


def _candidatos():
    """Pontos de montagem que parecem midia removivel."""
    saida = []
    for p in _listar_particoes():
        mp = p.mountpoint
        if not mp:
            continue
        removivel = ('removable' in p.opts) or mp.startswith(('/media/', '/run/media/', '/Volumes/'))
        if os.name == 'nt' and p.device and not p.device.upper().startswith('C:'):
            removivel = True
        if removivel and os.path.isdir(mp):
            saida.append({"device": p.device, "mountpoint": mp, **_volume(mp)})
    return saida


_vol_cache = {}


def _volume(mp):
    """Nome e espaco do volume, para a tela mostrar cada cartao como um card. Guardado por 15 s: a tela pergunta a
    origem a cada 2 s, e ler o espaco toda vez pode acordar o disco (ou travar num leitor vazio, no Windows)."""
    agora = time.monotonic()
    t, v = _vol_cache.get(mp, (0.0, None))
    if v is not None and agora - t < 15:
        return v
    nome = os.path.basename(mp.rstrip("\\/")) or mp
    try:
        u = psutil.disk_usage(mp)
        v = {"nome": nome, "total": u.total, "usado": u.used}
    except Exception:
        v = {"nome": nome, "total": 0, "usado": 0}
    _vol_cache[mp] = (agora, v)
    return v


def monitorar_cartao():
    iniciais = _particoes()
    while True:
        time.sleep(1.5)
        atuais = _particoes()
        novos = [d for d in atuais if d not in iniciais]
        if novos:
            E.drive_path = atuais[novos[0]]
            E.cartao_detectado = True
            E.origem_manual = False
            iniciais = atuais
        elif len(atuais) < len(iniciais):
            if E.origem_manual:
                iniciais = atuais
            else:
                E.drive_path = ""
                E.cartao_detectado = False
                iniciais = atuais


def _cartao_da_origem():
    """O cartao de onde as fotos vieram, se a origem for a raiz de uma midia removivel (nao uma pasta qualquer)."""
    alvo = os.path.normcase(os.path.normpath(E.drive_path or ""))
    if not alvo or alvo == ".":
        return None
    for c in _candidatos():
        if os.path.normcase(os.path.normpath(c["mountpoint"])) == alvo:
            return c
    return None


def ejetar_cartao():
    """Ejeta o cartao da origem. Devolve "ejetado", "falhou" ou "" (origem nao e um cartao)."""
    c = _cartao_da_origem()
    if not c:
        return ""
    if not ejetar.ejetar(c["device"], c["mountpoint"]):
        return "falhou"
    _part["t"] = float("-inf")
    E.drive_path, E.cartao_detectado, E.origem_manual = "", False, False
    return "ejetado"


def definir_origem(pasta):
    E.drive_path = pasta
    E.cartao_detectado = True
    E.origem_manual = True


def listar_pastas_origem():
    """Itens do checklist: pasta completa + subpastas de DCIM (ou pastas da raiz)."""
    drive = E.drive_path
    itens = [{"valor": ".", "rotulo": "Importar a pasta inteira"}]
    if not drive or not os.path.isdir(drive):
        return itens
    dcim = os.path.join(drive, "DCIM")
    try:
        if os.path.isdir(dcim):
            for sub in sorted(os.listdir(dcim)):
                if os.path.isdir(os.path.join(dcim, sub)):
                    itens.append({"valor": f"DCIM/{sub}", "rotulo": f"DCIM/{sub}"})
        else:
            for item in sorted(os.listdir(drive)):
                if os.path.isdir(os.path.join(drive, item)) and not item.startswith('$'):
                    itens.append({"valor": item, "rotulo": item})
    except Exception as e:
        print(f"Erro ao ler cartao: {e}")
    return itens


# ---------- coleta de arquivos ----------

def _ordenar_por_data(arquivos):
    try:
        arquivos.sort(key=lambda x: os.path.getmtime(x))
    except Exception:
        arquivos.sort()


def _ler_marker(marker):
    nome, mtime = None, None
    try:
        with open(marker, 'r', encoding='utf-8') as f:
            for linha in f:
                if linha.startswith("Último arquivo importado:"):
                    nome = linha.split(":", 1)[1].strip()
                elif linha.startswith("Timestamp do último arquivo:"):
                    mtime = float(linha.split(":", 1)[1].strip())
    except Exception as e:
        print(f"Erro ao ler marker em {marker}: {e}")
    if mtime is None:
        try:
            mtime = os.path.getmtime(marker)
        except Exception:
            pass
    return nome, mtime


def _fotos_por_pasta(origem):
    """(pasta, [(nome, mtime, tamanho)]) de cada pasta com fotos, recursivo. os.scandir traz a data junto da listagem
    (no Windows sem acesso extra ao disco): no cartao SD, que e lento, isso pesa."""
    pilha = [origem]
    while pilha:
        pasta = pilha.pop()
        try:
            it = os.scandir(pasta)
        except OSError:
            continue
        fotos = []
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        pilha.append(e.path)
                        continue
                except OSError:
                    continue
                if e.name.lower().endswith(core.EXT_TODAS) and e.name != core.MARKER_NAME:
                    try:
                        st = e.stat()
                        mt, tam = st.st_mtime, st.st_size
                    except OSError:
                        mt, tam = None, 0
                    fotos.append((e.name, mt, tam))
        if fotos:
            yield pasta, fotos


def _pastas_seguras(pastas):
    """As pastas marcadas, como caminhos absolutos DENTRO do cartao/origem e sem repeticao:
    - "../..", caminho absoluto ou link que aponta para fora sao ignorados;
    - "." (a pasta inteira) engole as outras; uma pasta dentro de outra marcada tambem sai
      (antes, marcar "Importar a pasta inteira" + "DCIM/100" contava e copiava as fotos duas vezes)."""
    if not E.drive_path or not os.path.isdir(E.drive_path):
        return []
    raiz = os.path.realpath(E.drive_path)
    alvos = []
    for rel in dict.fromkeys(pastas or []):
        alvo = os.path.realpath(os.path.join(raiz, os.path.normpath(str(rel))))
        if os.path.commonpath([raiz, alvo]) == raiz and os.path.isdir(alvo):
            alvos.append(alvo)
    alvos.sort(key=len)
    saida = []
    for a in alvos:
        if not any(os.path.commonpath([s, a]) == s for s in saida):
            saida.append(a)
    return saida


def _varrer(pastas):
    """Uma passada pelo cartao: [(subpasta, [(nome, mtime, tamanho)] em ordem de data)]."""
    grupos = []
    for origem in _pastas_seguras(pastas):
        for subdir, fotos in _fotos_por_pasta(origem):
            if any(mt is None for _, mt, _ in fotos):
                fotos.sort(key=lambda x: x[0])         # sem a data de alguma: ordem do nome, como antes
            else:
                fotos.sort(key=lambda x: x[1])
            grupos.append((subdir, fotos))
    return grupos


def _separar(grupos, so_novas):
    """so_novas=True descarta o que ja foi importado segundo o arquivo marcador de cada subpasta."""
    arquivos, ja, total = [], 0, 0
    for subdir, fotos in grupos:
        total += len(fotos)
        nomes = [n for n, _, _ in fotos]
        marker = os.path.join(subdir, core.MARKER_NAME)
        if not (so_novas and os.path.exists(marker)):
            arquivos.extend(os.path.join(subdir, n) for n in nomes)
            continue
        ultimo_nome, ultimo_mtime = _ler_marker(marker)
        if ultimo_nome and ultimo_nome in nomes:
            idx = nomes.index(ultimo_nome)
            ja += idx + 1
            arquivos.extend(os.path.join(subdir, n) for n in nomes[idx + 1:])
        else:
            for n, mt, _ in fotos:
                if ultimo_mtime is None or (mt or 0) > ultimo_mtime:
                    arquivos.append(os.path.join(subdir, n))
                else:
                    ja += 1
    return arquivos, ja, total


def coletar(pastas, so_novas, tamanhos=None):
    """Retorna (arquivos, ja_descarregados, total_encontrados). `tamanhos` (dict opcional) recebe caminho -> bytes."""
    grupos = _varrer(pastas)
    if tamanhos is not None:
        for subdir, fotos in grupos:
            for n, _, tam in fotos:
                tamanhos[os.path.join(subdir, n)] = tam
    return _separar(grupos, so_novas)


# ---------- data de cada foto (fotos de dias diferentes no mesmo cartao) ----------
# O voluntario usa o proprio cartao sem formatar: fotos pessoais antigas chegam junto com as do culto. Antes de copiar,
# a tela agrupa por dia e sugere descarregar so as do dia mais recente.

_datas = {}                     # (caminho, mtime, tamanho) -> "AAAA-MM-DD" (o cartao e lento: le cada foto uma vez)
_lock_datas = threading.Lock()
TAG_EXIF, TAG_DATA_ORIGINAL, TAG_DATA = 0x8769, 36867, 306


def _data_exif(caminho):
    """Data em que a foto foi tirada (EXIF DateTimeOriginal; senao DateTime), "AAAA-MM-DD"; None se nao houver.
    So o cabecalho e lido (o Pillow nao decodifica a imagem). CR3 e video nao tem EXIF legivel aqui."""
    from PIL import Image
    try:
        with Image.open(caminho) as im:
            exif = im.getexif()
            texto = exif.get_ifd(TAG_EXIF).get(TAG_DATA_ORIGINAL) or exif.get(TAG_DATA)
    except Exception:
        return None
    texto = str(texto or "").strip()
    if len(texto) >= 10 and texto[4] in ":-" and texto[7] in ":-" and texto[:4].isdigit() and texto[:4] != "0000":
        return f"{texto[:4]}-{texto[5:7]}-{texto[8:10]}"
    return None


def data_da_foto(caminho, mtime=None, tamanho=None):
    """Dia da foto: o do EXIF e, sem EXIF, o da data do arquivo (hora local)."""
    if mtime is None:
        try:
            st = os.stat(caminho)
            mtime, tamanho = st.st_mtime, st.st_size
        except OSError:
            return None
    chave = (caminho, mtime, tamanho)
    with _lock_datas:
        if chave in _datas:
            return _datas[chave]
    data = None if caminho.lower().endswith(".mp4") else _data_exif(caminho)
    if data is None and mtime:
        data = time.strftime("%Y-%m-%d", time.localtime(mtime))
    with _lock_datas:
        _datas[chave] = data
    return data


def _info(grupos):
    return {os.path.join(subdir, n): (mt, tam) for subdir, fotos in grupos for n, mt, tam in fotos}


def dias(arquivos, info=None):
    """[{"data", "fotos", "exemplo"}] do dia mais antigo ao mais recente. "exemplo": caminho de uma foto daquele dia
    relativo ao cartao (a tela mostra a miniatura); fotos sem data nenhuma ficam fora da contagem."""
    info = info or {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:     # cartao lento: le varios cabecalhos juntos
        datas = list(ex.map(lambda a: data_da_foto(a, *info.get(a, (None, None))), arquivos))
    por_dia = {}
    for a, d in zip(arquivos, datas):
        if not d:
            continue
        dia = por_dia.setdefault(d, {"data": d, "fotos": 0, "exemplo": None})
        dia["fotos"] += 1
        if dia["exemplo"] is None and a.lower().endswith(core.EXT_IMG):
            dia["exemplo"] = _relativo_do_cartao(a) or None     # realpath dos dois lados: no Mac /var e atalho de /private/var
    return [por_dia[d] for d in sorted(por_dia)]


def _relativo_do_cartao(origem):
    """Caminho da foto relativo a origem; vazio se estiver fora dela."""
    raiz = os.path.realpath(E.drive_path or "")
    if not raiz or not origem:
        return ""
    alvo = os.path.realpath(origem)
    try:
        if os.path.commonpath([raiz, alvo]) != raiz:
            return ""
    except ValueError:
        return ""
    return os.path.relpath(alvo, raiz)


def miniatura_do_cartao(relativo):
    """Caminho de uma foto do cartao para a miniatura de exemplo; None se estiver fora do cartao ou nao for foto."""
    if not E.drive_path or not relativo:
        return None
    raiz = os.path.realpath(E.drive_path)
    alvo = os.path.realpath(os.path.join(raiz, os.path.normpath(str(relativo))))
    if os.path.commonpath([raiz, alvo]) != raiz or not alvo.lower().endswith(core.EXT_IMG) or not os.path.isfile(alvo):
        return None
    return alvo


EXT_JPEG = ('.jpg', '.jpeg')
FORMATOS = ("todos", "jpeg", "raw")


def _pares(arquivos):
    """Fotos tiradas em RAW + JPEG (mesma pasta e mesmo nome, ex.: IMG_0001.CR3 e IMG_0001.JPG).
    Devolve (RAWs que tem um JPEG gemeo, JPEGs que tem um RAW gemeo)."""
    por_nome = {}
    for a in arquivos:
        base, ext = os.path.splitext(a)
        ext = ext.lower()
        if ext in core.EXT_RAW or ext in EXT_JPEG:
            por_nome.setdefault(base.lower(), []).append((a, ext in core.EXT_RAW))
    raws, jpegs = set(), set()
    for grupo in por_nome.values():
        if any(r for _, r in grupo) and any(not r for _, r in grupo):
            raws.update(a for a, r in grupo if r)
            jpegs.update(a for a, r in grupo if not r)
    return raws, jpegs


def filtrar_formato(arquivos, formato):
    """Cartao com RAW + JPEG da mesma foto: "jpeg" fica so com o JPEG dela, "raw" so com o RAW, "todos" com os dois.
    Foto que so existe num formato vai sempre (nao some foto nenhuma)."""
    if formato not in FORMATOS:
        raise ValueError(f"formato invalido: {formato}")
    if formato == "todos":
        return list(arquivos)
    raws, jpegs = _pares(arquivos)
    fora = raws if formato == "jpeg" else jpegs
    return [a for a in arquivos if a not in fora]


def _formatos(arquivos):
    """{"raw": RAWs, "pares": fotos em RAW + JPEG} para a tela perguntar qual formato levar."""
    raws, _ = _pares(arquivos)
    return {"raw": sum(1 for f in arquivos if f.lower().endswith(core.EXT_RAW)), "pares": len(raws)}


def planejar(pastas):
    grupos = _varrer(pastas)                           # uma varredura so para as duas contagens
    novas, ja, total = _separar(grupos, so_novas=True)
    todas, _, _ = _separar(grupos, so_novas=False)
    info = _info(grupos)
    return {
        # fotos por dia (do mais antigo ao mais recente): mais de um dia = a tela pergunta quais descarregar
        "dias_novas": dias(novas, info), "dias_todas": dias(todas, info),
        "total_encontrados": total,
        "ja_descarregados": ja,
        "novas": len(novas),
        "todas": len(todas),
        "tem_raw": any(f.lower().endswith(core.EXT_RAW) for f in todas),
        "tem_raw_novas": any(f.lower().endswith(core.EXT_RAW) for f in novas),
        "pode_converter_raw": raw.disponivel(),
        # fotos em RAW + JPEG: a tela pergunta se leva so o JPEG, so o RAW ou os dois
        "formatos_novas": _formatos(novas), "formatos_todas": _formatos(todas),
    }


_previa_geracao = 0


def previa(pastas, teto_seg=4.0, teto_itens=200_000):
    """Quantas fotos, quantos bytes e quais formatos ha nas pastas marcadas (sem copiar nada).
    Cada pedido novo encerra o anterior (a tela pede de novo a cada caixa marcada) e a varredura tem teto de tempo
    e de itens: num HD externo inteiro ela para e devolve "parcial", em vez de prender as threads da API."""
    global _previa_geracao
    _previa_geracao += 1
    minha, t0, vistos = _previa_geracao, time.monotonic(), 0
    fotos, tam, tipos = 0, 0, set()

    def resultado(parcial=False):
        return {"fotos": fotos, "bytes": tam, "tipos": sorted(tipos, key=lambda t: (t == "RAW", t)), "parcial": parcial}
    for origem in _pastas_seguras(pastas):
        pilha = [origem]
        while pilha:
            pasta = pilha.pop()
            try:
                it = os.scandir(pasta)
            except OSError:
                continue
            with it:
                for e in it:
                    vistos += 1
                    if minha != _previa_geracao:
                        return None                                  # ja chegou um pedido mais novo
                    if vistos > teto_itens or time.monotonic() - t0 > teto_seg:
                        return resultado(parcial=True)
                    try:
                        if e.is_dir(follow_symlinks=False):
                            pilha.append(e.path)
                            continue
                        n = e.name.lower()
                        if not n.endswith(core.EXT_TODAS) or e.name == core.MARKER_NAME:
                            continue
                        fotos += 1
                        tam += e.stat().st_size
                        tipos.add("RAW" if n.endswith(core.EXT_RAW) else os.path.splitext(n)[1][1:].upper().replace("JPEG", "JPG"))
                    except OSError:
                        continue
    return resultado()


def cancelar():
    """Pede para a copia parar: os arquivos que ainda nao comecaram sao pulados."""
    if E.transfer.get("estado") == "rodando" and E.transfer.get("fase") != "convertendo":
        E.transfer["cancelar"] = True
        return True
    return False


# ---------- copia ----------

def iniciar(fotografo, destino_base, pastas, categoria, criar_subpasta, modo, converter_raw=False, so_dias=None,
            formato="todos"):
    """modo: 'novas' (apenas apos o ultimo marcador) ou 'todas'.

    converter_raw: depois de copiar, transforma as copias RAW do PC em JPEG e apaga essas copias RAW.
    so_dias: lista de "AAAA-MM-DD"; se vier, copia so as fotos desses dias (cartao com fotos de dias diferentes).
    formato: "jpeg" ou "raw" leva so um formato das fotos tiradas em RAW + JPEG; "todos" leva os dois."""
    if E.transfer["estado"] == "rodando":
        raise RuntimeError("Ja existe uma transferencia em andamento.")
    destino = core.calcular_caminho_final(destino_base, fotografo, categoria, criar_subpasta)
    base_fotografo = os.path.dirname(destino) if os.path.basename(destino).startswith(f"{fotografo}_") \
        and os.path.basename(destino) != fotografo and core.tem_midia(os.path.dirname(destino)) else destino
    tamanhos = {}
    arquivos, _, _ = coletar(pastas, so_novas=(modo == "novas"), tamanhos=tamanhos)
    if not arquivos:
        raise RuntimeError("Nenhuma imagem encontrada nas pastas selecionadas.")
    if so_dias:
        escolhidos = set(so_dias)
        arquivos = [a for a in arquivos if data_da_foto(a) in escolhidos]
        if not arquivos:
            raise RuntimeError("Nenhuma foto nas datas escolhidas.")
    arquivos = filtrar_formato(arquivos, formato)
    if converter_raw and not raw.disponivel():
        raise RuntimeError("O conversor de RAW para JPEG não está instalado neste computador.")
    E.arquivos_transferidos = []
    # resumo: origem, fotografo e destino ficam no status para a tela de concluido mostrar o que foi feito
    E.transfer = {"estado": "rodando", "progresso": 0, "total": len(arquivos), "feitos": 0,
                  "msg": "Copiando...", "destino": destino, "bytes_total": 0, "bytes_feitos": 0, "atual": "",
                  "inicio_ts": time.time(),
                  "resumo": {"origem": E.drive_path, "pastas": list(pastas), "fotografo": fotografo,
                             "categoria": categoria, "destino": destino}}
    painel.copiando(fotografo)
    threading.Thread(target=_copiar, args=(fotografo, destino, base_fotografo, arquivos, converter_raw, tamanhos),
                     daemon=True).start()
    return {"total": len(arquivos), "destino": destino}


def _copiar(fotografo, destino, base_fotografo, arquivos, converter_raw=False, tamanhos=None):
    t0 = time.time()
    # marca do DropHouse nos metadados de cada JPEG copiado (issue #34): gravada durante a copia, num passe so
    categoria = (E.transfer.get("resumo") or {}).get("categoria") or ""
    marca = {"voluntario": fotografo, "servir": (E.active_servir or {}).get("nome", ""),
             "categoria": "" if categoria == "Raiz (Nenhuma)" else categoria}
    try:
        os.makedirs(destino, exist_ok=True)
        _ordenar_por_data(arquivos)
        total = len(arquivos)
        inicio, aviso = 1, None
        try:
            if E.active_servir:
                inicio, aviso = lan.numero_inicial(core.raiz_servir(E.active_servir), base_fotografo, fotografo, total)
            else:
                inicio = core.maior_numero(base_fotografo, fotografo) + 1
        except Exception as e:
            print(f"Erro ao calcular offset de numeracao: {e}")
        if aviso:
            E.transfer["aviso"] = aviso
        digitos = max(3, len(str(inicio + total)))

        # tamanhos vieram da propria varredura (scandir): nada de ler o cartao de novo antes de copiar
        tamanhos = tamanhos or {}
        E.transfer["bytes_total"] = sum(tamanhos.get(a, 0) for a in arquivos)

        lock = threading.Lock()
        pulados = [0]
        copiados = []
        transferidos = []

        def processar(item):
            idx, origem = item
            if E.transfer.get("cancelar"):
                with lock:
                    pulados[0] += 1                      # so conta como cancelada se alguma foto ficou de fora
                return
            nome_orig = os.path.basename(origem)
            E.transfer["atual"] = nome_orig
            # caminho relativo no cartao: a tela pede uma miniatura pequena desta foto (no maximo uma por segundo)
            E.transfer["mini"] = _relativo_do_cartao(origem) if origem.lower().endswith(core.EXT_IMG) else ""
            ext = os.path.splitext(nome_orig)[1].lower()
            novo = f"{fotografo}_{idx + inicio:0{digitos}d}{ext}"
            alvo = os.path.join(destino, novo)
            c = 1
            while os.path.exists(alvo):
                base, e2 = os.path.splitext(novo)
                alvo = os.path.join(destino, f"{base}_{c}{e2}")
                c += 1
            try:
                metadados.copiar_marcando(origem, alvo, marca)    # JPEG sai marcado; outro formato copia como esta
                with lock:
                    copiados.append(origem)
                    if alvo.lower().endswith(core.EXT_IMG):
                        transferidos.append(alvo)
            except Exception as e:
                print(f"Erro ao processar {nome_orig}: {e}")
            with lock:
                E.transfer["feitos"] += 1
                E.transfer["bytes_feitos"] += tamanhos.get(origem, 0)
                E.transfer["progresso"] = E.transfer["feitos"] / total

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(processar, enumerate(arquivos)))
        E.transfer.pop("cancelar", None)                 # pedido tarde demais (tudo ja copiado) segue como concluida

        if pulados[0]:
            # sem marcador nem historico: as copias terminaram fora de ordem, entao o proximo descarregamento
            # precisa olhar o cartao inteiro de novo. O que ja foi copiado fica na pasta.
            E.transfer.update(estado="cancelado", atual="", mini="",
                              msg=f"Cópia cancelada: {len(copiados)} de {total} arquivo(s) já estavam copiados e ficaram na pasta.")
            painel.liberar()
            return

        _gravar_markers(copiados)
        if copiados and E.active_servir:
            try:
                E.descarregamento_atual = core.registrar_descarregamento(
                    core.raiz_servir(E.active_servir), base_fotografo, len(copiados), time.time() - t0)
            except Exception as e:
                print(f"Erro ao registrar tempo de descarregamento: {e}")
        # o cartao ja nao e mais preciso (a conversao de RAW usa as copias do PC): ejeta para o voluntario tirar
        cartao = ""
        if copiados and E.transfer.get("ejetar", True):
            E.transfer["msg"] = "Ejetando o cartão..."
            try:
                cartao = ejetar_cartao()
            except Exception as e:
                print(f"Erro ao ejetar o cartao: {e}")
                cartao = "falhou"
        falhas_raw = []
        if converter_raw:
            transferidos, falhas_raw = _converter_raws(destino, transferidos, marca)
        # as copias terminam fora de ordem (4 threads): ordena pelo nome para o revisor
        transferidos.sort(key=lambda p: os.path.basename(p).lower())
        E.arquivos_transferidos = transferidos
        if transferidos:
            core.registrar_historico(fotografo, base_fotografo, len(transferidos))
        falhas = total - len(copiados)
        msg = f"{len(copiados)} arquivo(s) copiados" + (f", {falhas} com erro (veja o log)" if falhas else "")
        if falhas_raw:
            msg += f" · {len(falhas_raw)} RAW não convertido(s), ficaram em RAW (veja o log)"
        if cartao == "ejetado":
            msg += " · cartão ejetado, já pode tirar"
        elif cartao == "falhou":
            msg += " · não deu para ejetar o cartão, ejete pelo computador antes de tirar"
        E.transfer.update(estado="concluido", progresso=1, mini="", msg=msg, cartao=cartao,
                          revisaveis=len(transferidos), falhas=falhas, falhas_raw=len(falhas_raw))
        painel.concluido()
        stats.atualizar_voluntarios_em_segundo_plano()
    except Exception as e:
        E.transfer.update(estado="erro", mini="", msg=str(e))
        painel.erro_copia()


def _converter_raws(destino, transferidos, marca=None):
    """Troca as copias RAW do PC por JPEG. Devolve (lista atualizada, RAWs que nao converteram)."""
    raws = [p for p in transferidos if p.lower().endswith(core.EXT_RAW)]
    if not raws:
        return transferidos, []

    def avancar(feitos, total):
        E.transfer.update(feitos=feitos, total=total, progresso=feitos / total)

    E.transfer.update(fase="convertendo", feitos=0, total=len(raws), progresso=0, mini="",
                      msg="Convertendo RAW para JPEG...")
    convertidos, falhas = raw.converter_todos(raws, destino, avancar, marca)
    return [convertidos.get(p, p) for p in transferidos], falhas


def _gravar_markers(copiados):
    por_dir = {}
    for p in copiados:
        por_dir.setdefault(os.path.dirname(p), []).append(p)
    for subdir, paths in por_dir.items():
        _ordenar_por_data(paths)
        ultimo = paths[-1]
        try:
            mtime = os.path.getmtime(ultimo)
        except Exception:
            mtime = time.time()
        marker = os.path.join(subdir, core.MARKER_NAME)
        try:
            with open(marker, 'w', encoding='utf-8') as f:
                f.write("=====================================================\n")
                f.write(" FOTOS DESCARREGADAS ATÉ ESTE PONTO\n")
                f.write("=====================================================\n")
                f.write("Este arquivo indica que as fotos anteriores a ele\n")
                f.write("já foram importadas para o computador.\n\n")
                f.write(f"Último arquivo importado: {os.path.basename(ultimo)}\n")
                f.write(f"Data do descarregamento: {time.strftime('%d/%m/%Y %H:%M:%S')}\n")
                f.write(f"Timestamp do último arquivo: {mtime}\n")
                f.write("=====================================================\n")
            os.utime(marker, (mtime + 1.0, mtime + 1.0))
        except Exception as e:
            print(f"Erro ao criar marker em {subdir}: {e}")
