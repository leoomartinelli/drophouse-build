"""Google Drive: credenciais, login OAuth, teste de conexao, nome de pasta e upload."""
import concurrent.futures
import importlib.util
import json
import os
import queue
import threading

from . import core
from .core import E

# As bibliotecas do Google pesam ~24 MB e ~0,1 s para carregar: so sao importadas na primeira vez que o Drive e
# usado (login ou envio). Estacao que nunca envia nao paga esse custo. Aqui so confere se estao instaladas.
try:
    DISPONIVEL = all(importlib.util.find_spec(m) for m in ("googleapiclient", "google_auth_oauthlib", "google.oauth2"))
except (ImportError, ValueError):
    DISPONIVEL = False
_lock_google = threading.Lock()
_google_carregado = False


def _google():
    global Request, Credentials, InstalledAppFlow, build, MediaFileUpload, MediaInMemoryUpload, _google_carregado
    if _google_carregado:
        return
    with _lock_google:
        if _google_carregado:
            return
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload, MediaInMemoryUpload
        _google_carregado = True

SCOPES = ['https://www.googleapis.com/auth/drive']


# ---------- credenciais ----------

def _escrever_credenciais(client_id, client_secret):
    atuais = core.ler_json(core.PATH_CRED, {}).get("installed", {})
    if atuais.get("client_id") == client_id and atuais.get("client_secret") == client_secret:
        return False
    core.gravar_json(core.PATH_CRED, {"installed": {
        "client_id": client_id,
        "project_id": atuais.get("project_id", "descarregar-foto"),
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
        "client_secret": client_secret,
        "redirect_uris": ["http://localhost"]}})
    if os.path.exists(core.PATH_TOKEN):  # credencial mudou: forca novo login
        os.remove(core.PATH_TOKEN)
    return True


def sincronizar_env():
    """Gera credentials.json a partir do .env (variaveis ou formato de linhas do app desktop)."""
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if (not cid or not secret) and os.path.exists(core.PATH_ENV):
        with open(core.PATH_ENV, encoding='utf-8') as f:
            linhas = [l.strip() for l in f.read().splitlines() if l.strip() and not l.strip().startswith('#')]
        for l in linhas:
            val = l.split("=", 1)[1].strip().strip('"\'') if "=" in l else l
            if l.startswith("GOOGLE_CLIENT_ID="):
                cid = val
            elif l.startswith("GOOGLE_CLIENT_SECRET="):
                secret = val
            elif ".apps.googleusercontent.com" in l and not cid:
                cid = val
            elif "GOCSPX-" in l and not secret:
                secret = val
    if cid and secret:
        _escrever_credenciais(cid, secret)


def salvar_credenciais_manuais(client_id, client_secret):
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not client_id or not client_secret:
        raise ValueError("Informe o Client ID e o Client Secret.")
    _escrever_credenciais(client_id, client_secret)


def importar_json(conteudo: bytes):
    dados = json.loads(conteudo.decode('utf-8'))
    inst = dados.get("installed") or dados.get("web")
    if not inst or not inst.get("client_id") or not inst.get("client_secret"):
        raise ValueError("JSON inválido: não contém client_id e client_secret.")
    _escrever_credenciais(inst["client_id"], inst["client_secret"])


def status():
    return {"disponivel": DISPONIVEL,
            "tem_credenciais": os.path.exists(core.PATH_CRED),
            "tem_token": os.path.exists(core.PATH_TOKEN),
            "login": E.login}


def _credenciais():
    if not DISPONIVEL or not os.path.exists(core.PATH_TOKEN):
        return None
    try:
        _google()
        creds = Credentials.from_authorized_user_file(core.PATH_TOKEN, SCOPES)
        if creds and not creds.valid and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(core.PATH_TOKEN, 'w', encoding='utf-8') as f:
                f.write(creds.to_json())
        return creds if creds and creds.valid else None
    except Exception as e:
        print(f"Erro ao carregar token: {e}")
        return None


# ---------- login ----------

def iniciar_login():
    if not DISPONIVEL:
        raise RuntimeError("Bibliotecas da API do Google não estão instaladas.")
    if not os.path.exists(core.PATH_CRED):
        raise RuntimeError("Configure o Client ID e o Client Secret antes de fazer login.")
    if E.login["estado"] == "aguardando":
        raise RuntimeError("Já existe um login em andamento (verifique a janela do navegador).")
    E.login = {"estado": "aguardando", "msg": "Aguardando autorização no navegador..."}

    def fluxo():
        try:
            _google()
            flow = InstalledAppFlow.from_client_secrets_file(core.PATH_CRED, SCOPES)
            creds = flow.run_local_server(port=0)
            with open(core.PATH_TOKEN, 'w', encoding='utf-8') as f:
                f.write(creds.to_json())
            E.login = {"estado": "ok", "msg": "Login realizado com sucesso!"}
        except Exception as e:
            E.login = {"estado": "erro", "msg": f"Não foi possível concluir o login: {e}"}

    threading.Thread(target=fluxo, daemon=True).start()


def testar_conexao():
    creds = _credenciais()
    if not creds:
        raise RuntimeError("Faça o login no Google primeiro.")
    about = build('drive', 'v3', credentials=creds).about().get(fields="user").execute()
    u = about.get("user", {})
    return {"nome": u.get("displayName", "Usuário"), "email": u.get("emailAddress", "Sem e-mail")}


def remover_token():
    if os.path.exists(core.PATH_TOKEN):
        os.remove(core.PATH_TOKEN)
    E.login = {"estado": "idle", "msg": ""}


# ---------- pastas ----------

def extrair_id_pasta(link_ou_id):
    link_ou_id = (link_ou_id or "").strip()
    if not link_ou_id:
        return 'root'
    if "drive.google.com" in link_ou_id:
        partes = link_ou_id.split("/folders/")
        if len(partes) > 1:
            return partes[1].split("?")[0].split("/")[0]
    return link_ou_id


def nome_pasta(link_ou_id):
    fid = extrair_id_pasta(link_ou_id)
    if fid == 'root':
        return "Raiz do Google Drive"
    creds = _credenciais()
    if not creds:
        return None
    try:
        return build('drive', 'v3', credentials=creds).files().get(fileId=fid, fields='name').execute().get('name')
    except Exception as e:
        print(f"Erro ao obter nome da pasta no Drive: {e}")
        return None


# ---------- upload (fila em segundo plano) ----------

_MIME = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.mp4': 'video/mp4'}
_fila = queue.Queue()
_worker_ativo = False
_lock_fila = threading.Lock()
_contador = 0
_em_envio = set()   # caminhos que estao na fila ou sendo enviados agora (evita enviar duas vezes com duplo clique)


def _pasta_filha(svc, nome, pai_id):
    """Retorna o id da subpasta `nome` dentro de `pai_id`, criando-a se nao existir."""
    nome_q = nome.replace("\\", "\\\\").replace("'", "\\'")
    q = (f"name = '{nome_q}' and '{pai_id}' in parents and "
         "mimeType = 'application/vnd.google-apps.folder' and trashed = false")
    achadas = svc.files().list(q=q, fields='files(id)', pageSize=1).execute().get('files', [])
    if achadas:
        return achadas[0]['id']
    meta = {'name': nome, 'mimeType': 'application/vnd.google-apps.folder', 'parents': [pai_id]}
    return svc.files().create(body=meta, fields='id').execute()['id']


def categorias_da_pasta(servir, pasta):
    """Categorias do Servir que vao dentro desta pasta base do Drive. Sem a lista "categorias" (Servir antigo ou so
    um Drive) vao todas; com ela, so as escolhidas (ex.: Voltz/Bold/Burn no Drive do Eleve, GHS so no do GHS)."""
    todas = servir.get("pastas_predefinidas", [])
    escolhidas = pasta.get("categorias")
    if escolhidas is None:
        return list(todas)
    return [c for c in todas if c in escolhidas]


def criar_pastas_categorias(servir):
    """Cria, dentro de cada pasta do Drive do Servir, uma pasta por categoria dela ('Voltz 2026-10-08').
    Retorna uma lista com o resultado de cada pasta (ja existentes sao reaproveitadas)."""
    if not DISPONIVEL:
        raise RuntimeError("Bibliotecas da API do Google não estão instaladas.")
    creds = _credenciais()
    if not creds:
        raise RuntimeError("Você não está logado no Google. Faça o login na tela 'Conta Google'.")
    svc = build('drive', 'v3', credentials=creds)
    resultado = []
    for pasta in servir.get("drive_folders", []):
        if pasta.get("auto"):
            continue  # pastas de categoria criadas antes: nao sao "base"
        base = extrair_id_pasta(pasta.get("link"))
        if base == 'root':
            continue  # nunca cria categorias soltas na raiz do Drive
        for cat in categorias_da_pasta(servir, pasta):
            nome = core.nome_pasta_categoria(cat)
            try:
                fid = _pasta_filha(svc, nome, base)
                resultado.append({"base": pasta.get("nome"), "pasta": nome, "categoria": cat, "id": fid, "ok": True})
            except Exception as e:
                resultado.append({"base": pasta.get("nome"), "pasta": nome, "categoria": cat, "ok": False, "erro": str(e)})
    return resultado


def _bases_drive(servir):
    ids = []
    for pasta in servir.get("drive_folders", []):
        if pasta.get("auto"):
            continue
        base = extrair_id_pasta(pasta.get("link"))
        if base != 'root':
            ids.append(base)
    return ids


def gravar_voluntarios(servir, info=None):
    """Cria/atualiza voluntarios.txt em cada pasta base do Drive do Servir (ao lado das pastas de categoria).
    Sem 'info' so lista os nomes e nao mexe num arquivo que ja tem os mesmos nomes (preserva as contagens).
    Retorna a lista de erros (vazia se tudo certo); nunca levanta excecao."""
    erros = []
    creds = _credenciais() if DISPONIVEL else None
    if not creds:
        return ["sem login no Google"]
    vols = servir.get("voluntarios", [])
    texto = core.texto_voluntarios(vols, info)
    svc = build('drive', 'v3', credentials=creds)
    for base in _bases_drive(servir):
        try:
            q = f"name = '{core.ARQ_VOLUNTARIOS}' and '{base}' in parents and trashed = false"
            achados = svc.files().list(q=q, fields='files(id)', pageSize=1).execute().get('files', [])
            media = MediaInMemoryUpload(texto.encode('utf-8'), mimetype='text/plain')
            if achados:
                if info is None:
                    atual = svc.files().get_media(fileId=achados[0]['id']).execute().decode('utf-8', 'replace')
                    if core.nomes_do_texto(atual) == list(vols):
                        continue
                svc.files().update(fileId=achados[0]['id'], media_body=media).execute()
            else:
                svc.files().create(body={'name': core.ARQ_VOLUNTARIOS, 'parents': [base]},
                                   media_body=media, fields='id').execute()
        except Exception as e:
            print(f"Erro ao gravar voluntarios.txt no Drive: {e}")
            erros.append(str(e))
    return erros


def _preparar_envio():
    """Confere o que todo envio precisa (bibliotecas, credenciais e login) e devolve as credenciais."""
    if not DISPONIVEL:
        raise RuntimeError("Bibliotecas da API do Google não estão instaladas.")
    if not E.arquivos_transferidos:
        raise RuntimeError("Não há fotos disponíveis para upload!")
    if not os.path.exists(core.PATH_CRED):
        raise RuntimeError("credentials.json não encontrado. Configure a Conta Google.")
    creds = _credenciais()
    if not creds:
        raise RuntimeError("Você não está logado no Google. Faça o login na tela 'Conta Google'.")
    return creds


def _destino(creds, link_pasta):
    """(id da pasta, nome para a tela). Link vazio ou que nao e pasta: raiz do Drive."""
    folder_id = extrair_id_pasta(link_pasta)
    destino_nome = "a raiz do Google Drive"
    if folder_id != 'root':
        try:
            meta = build('drive', 'v3', credentials=creds).files().get(
                fileId=folder_id, fields='name, mimeType').execute()
        except Exception:
            raise RuntimeError("Não foi possível acessar a pasta no Google Drive. "
                               "Verifique o link, se a pasta existe e as permissões.")
        if meta.get('mimeType') != 'application/vnd.google-apps.folder':
            folder_id = 'root'
        else:
            destino_nome = f"a pasta '{meta.get('name')}'"
    return folder_id, destino_nome


def _enfileirar(creds, folder_id, destino_nome, todos, fotografo):
    """Cria o job de envio das fotos `todos` para a pasta (pulando as que ja estao subindo ou ja foram para ela).
    Devolve (job, ignoradas); levanta RuntimeError se nao sobrar nada para enviar."""
    global _contador, _worker_ativo
    raiz = core.raiz_servir(E.active_servir) if E.active_servir else None
    ja_enviados = core.carregar_enviados_destino(raiz) if raiz else {}
    with _lock_fila:
        arquivos, subindo, ja_foram = [], 0, 0
        for a in todos:
            if a in _em_envio:
                subindo += 1
            elif raiz and folder_id != 'root' and ja_enviados.get(core._chave_arquivo(raiz, a)) == folder_id:
                ja_foram += 1
            else:
                arquivos.append(a)
        if not arquivos:
            if subindo:
                raise RuntimeError("Estas fotos já estão sendo enviadas para o Drive. Acompanhe no painel de envios.")
            raise RuntimeError("Estas fotos já foram enviadas para esta pasta do Drive.")
        _em_envio.update(arquivos)
        _contador += 1
        job = {"id": _contador, "fotografo": fotografo or "Fotógrafo", "total": len(arquivos), "feitos": 0,
               "progresso": 0, "erros": 0, "estado": "fila", "destino": destino_nome, "pasta_id": folder_id,
               "atuais": [], "msg": "Na fila de envio...", "servir_id": (E.active_servir or {}).get("id")}
        E.uploads.append(job)
        del E.uploads[:-20]  # mantem so os 20 mais recentes
        _contextos[job["id"]] = {"creds": creds, "raiz": raiz, "folder_id": folder_id, "ids": {},
                                 "lock": threading.Lock()}
        for velho in [k for k in _contextos if k not in {j["id"] for j in E.uploads}]:
            del _contextos[velho]
        _fila.put((job, creds, folder_id, arquivos, raiz))
        if not _worker_ativo:
            _worker_ativo = True
            threading.Thread(target=_worker, daemon=True).start()
    return job, subindo + ja_foram


def _marcar_tempo_ate_envio():
    atual, E.descarregamento_atual = E.descarregamento_atual, None
    if atual:
        try:
            core.marcar_envio_drive(atual)   # tempo desde o fim da copia ate o clique em enviar
        except Exception as e:
            print(f"Erro ao registrar tempo ate o envio ao Drive: {e}")


def iniciar_upload(link_pasta, fotografo=""):
    """Enfileira o envio das fotos atuais. Retorna na hora; o envio roda em segundo plano,
    um job por vez (cada job usa 2 conexoes paralelas, como no app original)."""
    creds = _preparar_envio()
    folder_id, destino_nome = _destino(creds, link_pasta)
    todos = list(E.arquivos_transferidos)  # copia: o proximo fotografo pode trocar a lista global
    job, ignoradas = _enfileirar(creds, folder_id, destino_nome, todos, fotografo)
    _marcar_tempo_ate_envio()
    return {"id": job["id"], "total": job["total"], "ignoradas": ignoradas, "destino": destino_nome}


def iniciar_upload_separado(grupos, fotografo="", antes_de_enviar=None):
    """"Enviar separado": cada grupo [(link da pasta, [fotos])] vira um envio para a sua pasta (categoria).
    Todas as pastas sao conferidas antes de enfileirar qualquer grupo: uma pasta errada nao deixa envio pela metade.
    Grupo cujas fotos ja foram (ou estao indo) para aquela pasta e pulado e contado em "ignoradas".
    antes_de_enviar(grupos) -> grupos roda depois do login e das pastas conferidos (ex.: separar as fotos no PC)."""
    creds = _preparar_envio()
    destinos = {}
    for link, _ in grupos:
        if link not in destinos:
            destinos[link] = _destino(creds, link)
    if antes_de_enviar:
        grupos = antes_de_enviar(grupos)
    envios, ignoradas = [], 0
    for link, fotos in grupos:
        folder_id, destino_nome = destinos[link]
        try:
            job, ign = _enfileirar(creds, folder_id, destino_nome, list(fotos), fotografo)
        except RuntimeError:
            ignoradas += len(fotos)              # este grupo inteiro ja foi (ou esta indo) para esta pasta
            continue
        envios.append({"id": job["id"], "total": job["total"], "destino": destino_nome})
        ignoradas += ign
    if not envios:
        raise RuntimeError("Estas fotos já foram enviadas (ou estão sendo enviadas) para as pastas escolhidas.")
    _marcar_tempo_ate_envio()
    return {"envios": envios, "total": sum(e["total"] for e in envios), "ignoradas": ignoradas}


# por envio: pasta atual e o id no Drive de cada foto ja enviada (para "Trocar pasta" mover o que ja subiu)
_contextos = {}


def _mover(svc, arquivo_id, pasta_id):
    """Move um arquivo do Drive para outra pasta (tira de todas as pastas em que esta)."""
    pais = svc.files().get(fileId=arquivo_id, fields='parents').execute().get('parents') or []
    if pais == [pasta_id]:
        return
    svc.files().update(fileId=arquivo_id, addParents=pasta_id, removeParents=','.join(pais), fields='id').execute()


def trocar_pasta(job_id, link_pasta):
    """"Mandou para a pasta errada": o envio passa a ir para a nova pasta. As fotos que ainda nao subiram ja vao
    para ela e as que ja subiram sao movidas no Drive (em segundo plano). Vale tambem depois do envio terminar."""
    job = next((j for j in E.uploads if j["id"] == job_id), None)
    ctx = _contextos.get(job_id)
    if not job or not ctx:
        raise RuntimeError("Este envio não existe mais. Envie as fotos de novo pela tela do descarregamento.")
    if job.get("movendo"):
        raise RuntimeError("As fotos deste envio ainda estão sendo movidas. Aguarde um instante.")
    folder_id, destino_nome = _destino(_credenciais() or ctx["creds"], link_pasta)
    with ctx["lock"]:
        if folder_id == ctx["folder_id"]:
            raise RuntimeError(f"Este envio já vai para {destino_nome}.")
        ctx["folder_id"] = folder_id
        ja = dict(ctx["ids"])
        job.update(destino=destino_nome, pasta_id=folder_id, movendo=bool(ja))
        if job["estado"] in ("fila", "rodando") and not job.get("parar"):
            job["msg"] = f"Pasta trocada: enviando para {destino_nome}."

    def mover_ja_enviadas():
        svc, movidas, falhas = build('drive', 'v3', credentials=ctx["creds"]), [], 0
        for caminho, arquivo_id in ja.items():
            try:
                _mover(svc, arquivo_id, folder_id)
                movidas.append(caminho)
            except Exception as e:
                falhas += 1
                print(f"Erro ao mover {os.path.basename(caminho)} no Drive: {e}")
        if ctx["raiz"] and movidas:
            try:
                core.marcar_enviados(ctx["raiz"], movidas, folder_id)
            except Exception as e:
                print(f"Erro ao registrar envios ao Drive: {e}")
        with ctx["lock"]:
            job["movendo"] = False
            if job["estado"] not in ("fila", "rodando"):
                ok = job["feitos"] - job["erros"]
                job["msg"] = f"{ok} de {job['total']} fotos em {destino_nome} (pasta trocada)."
            if falhas:
                job["msg"] += f" {falhas} foto(s) não puderam ser movidas: veja no Drive."
    if ja:
        threading.Thread(target=mover_ja_enviadas, daemon=True).start()
    elif job["estado"] not in ("fila", "rodando"):
        job["msg"] = f"Nenhuma foto tinha subido. Envie de novo para {destino_nome}."
    return {"destino": destino_nome, "movendo": len(ja)}


def parar_envio(job_id=None):
    """Para um envio (ou todos, sem id): o que esta na fila nem comeca; no que esta subindo, as fotos que ainda nao
    comecaram sao puladas e as que ja estao subindo terminam. O que foi enviado continua marcado como enviado,
    entao mandar de novo depois sobe so o que faltou."""
    parados = 0
    for j in list(E.uploads):              # copia: outra thread pode estar cortando a lista (so os 20 mais recentes)
        if j["estado"] in ("fila", "rodando") and (job_id is None or j["id"] == job_id):
            j["parar"] = True
            j["msg"] = "Parando..."
            parados += 1
    return parados


def limpar_concluidos():
    E.uploads[:] = [j for j in E.uploads if j["estado"] in ("fila", "rodando")]


def _worker():
    global _worker_ativo
    while True:
        with _lock_fila:
            if _fila.empty():
                _worker_ativo = False
                return
            job, creds, folder_id, arquivos, raiz = _fila.get()
        _enviar(job, creds, folder_id, arquivos, raiz)


def _enviar(job, creds, folder_id, arquivos, raiz=None):
    ctx = _contextos.get(job["id"]) or {"folder_id": folder_id, "ids": {}, "lock": threading.Lock()}
    lock = ctx["lock"]
    pendentes = []   # enviados com sucesso e ainda nao gravados em .enviados_drive.json

    def registrar(caminho=None, forcar=False):
        if not raiz:
            return
        with lock:
            if caminho:
                pendentes.append(caminho)
            if not pendentes or (not forcar and len(pendentes) < 25):
                return
            lote = pendentes[:]
            del pendentes[:]
        try:
            core.marcar_enviados(raiz, lote, ctx["folder_id"])   # a pasta pode ter sido trocada no meio
        except Exception as e:
            print(f"Erro ao registrar envios ao Drive: {e}")
    total = job["total"]
    if job.get("parar"):                       # parado ainda na fila: nem comeca
        job.update(estado="parado", atuais=[], msg="Envio parado antes de começar.")
        with _lock_fila:
            _em_envio.difference_update(arquivos)
        return
    job.update(estado="rodando", msg=f"Enviando 0/{total}...")
    local = threading.local()      # um cliente por thread (httplib2 nao e thread-safe), reaproveitado entre as fotos:
                                   # mantem a conexao HTTPS aberta em vez de um handshake TLS novo a cada arquivo

    def um(caminho):
        if job.get("parar"):
            return
        nome = os.path.basename(caminho)
        with lock:
            job["atuais"].append(nome)   # so para exibir na tela: arquivos sendo enviados agora
        enviado = False
        if os.path.exists(caminho):
            try:
                if not hasattr(local, "svc"):
                    local.svc = build('drive', 'v3', credentials=creds)
                svc = local.svc
                with lock:
                    alvo = ctx["folder_id"]          # "Trocar pasta" vale ja para a proxima foto
                meta = {'name': nome}
                if alvo != 'root':
                    meta['parents'] = [alvo]
                ext = os.path.splitext(nome)[1].lower()
                mime = 'image/x-raw' if ext in core.EXT_RAW else _MIME.get(ext, 'application/octet-stream')
                req = svc.files().create(body=meta, media_body=MediaFileUpload(caminho, mimetype=mime, resumable=True),
                                         fields='id')
                resp = None
                while resp is None:
                    _, resp = req.next_chunk()
                enviado = True
                with lock:
                    ctx["ids"][caminho] = resp.get('id')
                    atual = ctx["folder_id"]
                if atual != alvo and resp.get('id'):   # trocaram a pasta enquanto esta foto subia
                    _mover(svc, resp['id'], atual)
            except Exception as e:
                print(f"Erro ao enviar {nome}: {e}")
                local.__dict__.pop("svc", None)    # conexao pode ter caido: a proxima foto abre uma nova
        if enviado:
            registrar(caminho)
        else:
            with lock:
                job["erros"] += 1
        with lock:
            if nome in job["atuais"]:
                job["atuais"].remove(nome)
            job["feitos"] += 1
            job["progresso"] = job["feitos"] / total
            if not job.get("parar"):
                job["msg"] = f"Enviando {job['feitos']}/{total}..."

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            list(ex.map(um, arquivos))
        registrar(forcar=True)
        if raiz:
            from . import stats   # import tardio: stats importa drive
            stats.atualizar_voluntarios_em_segundo_plano()
        ok = job["feitos"] - job["erros"]
        if job.get("parar"):
            job.update(estado="parado", atuais=[], msg=f"Envio parado: {ok} de {total} fotos enviadas para {job['destino']}.")
        else:
            job.update(estado="concluido" if not job["erros"] else "erro", progresso=1, atuais=[],
                       msg=f"{ok} de {total} fotos enviadas para {job['destino']}.")
    except Exception as e:
        registrar(forcar=True)
        job.update(estado="erro", atuais=[], msg=f"Erro durante o envio: {e}")
    finally:
        with _lock_fila:
            _em_envio.difference_update(arquivos)
