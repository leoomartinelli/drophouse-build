"""Rede local Lider/Auxiliar: broadcast UDP e sincronizacao (mesmos protocolos do app desktop).

O servidor HTTP e o proprio servidor web (porta 50007): /preset, /stats, /register e /finalize."""
import json
import platform
import socket
import threading
import time

import requests

from . import core, painel, stats
from .core import E
from .versao import VERSAO

UDP_PORT = 50008
_geracao = 0


def _transmitir(gen):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(1.0)
    while gen == _geracao and E.network_mode == "lider":
        sv = E.active_servir
        if not sv:
            time.sleep(2.0)
            continue
        msg = f"SERVIR_LEADER:{core.obter_ip_local()}:{E.local_port}:{sv.get('nome', 'Servir')}:{sv.get('id', '0')}"
        for destino in ['<broadcast>'] + painel.enderecos_broadcast():
            try:
                sock.sendto(msg.encode(), (destino, UDP_PORT))
            except Exception as e:
                print(f"Erro no broadcast UDP ({destino}): {e}")
        time.sleep(3.0)
    sock.close()


def _escutar(gen):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except (AttributeError, OSError):
        pass
    try:
        sock.bind(('', UDP_PORT))
    except Exception as e:
        print(f"Erro ao bindar porta UDP: {e}")
        sock.close()
        return
    sock.settimeout(1.0)
    ultimo_registro = time.time()
    while gen == _geracao and E.network_mode == "auxiliar":
        if E.active_servir:
            # registra de novo de tempos em tempos: se o lider reiniciar (ex.: atualizacao), ele volta a ver este PC
            if E.lider_detectado and time.time() - ultimo_registro > 20:
                ultimo_registro = time.time()
                try:
                    registrar_no_lider()
                    atualizar_do_lider()     # o lider avisa quando muda; isto cobre um aviso que se perdeu
                except Exception as e:
                    print(f"Lider sem resposta ao registrar: {type(e).__name__}")
            time.sleep(2.0)
            continue
        try:
            data, origem = sock.recvfrom(1024)
            msg = data.decode()
            if msg.startswith("SERVIR_LEADER:"):
                p = msg.split(":")
                if len(p) >= 5:
                    # usa o endereco de origem do pacote: e o IP realmente alcancavel nesta rede
                    # (o IP escrito na mensagem pode ser de VPN/outra interface do lider)
                    E.lider_detectado = {"ip": origem[0] or p[1], "port": int(p[2]), "nome_evento": p[3], "evento_id": p[4]}
        except socket.timeout:
            continue
        except Exception as e:
            print(f"Erro ao receber broadcast: {e}")
    sock.close()


def iniciar_servicos():
    global _geracao
    _geracao += 1
    E.auxiliar_stations.clear()
    E.lider_detectado = None
    alvo = _transmitir if E.network_mode == "lider" else _escutar
    threading.Thread(target=alvo, args=(_geracao,), daemon=True).start()


def mudar_modo(modo):
    E.network_mode = "lider" if modo == "lider" else "auxiliar"
    iniciar_servicos()


def registrar_no_lider():
    ip, port = E.lider_detectado["ip"], E.lider_detectado["port"]
    return requests.post(f"http://{ip}:{port}/register", timeout=3.0, json={
        "ip": core.obter_ip_local(), "nome": platform.node() or "Estação Auxiliar", "port": E.local_port,
        "versao": VERSAO})


def sincronizar_com_lider():
    if not E.lider_detectado:
        raise RuntimeError("Nenhum lider detectado na rede.")
    ip, port = E.lider_detectado["ip"], E.lider_detectado["port"]
    try:
        r = registrar_no_lider()
    except requests.exceptions.ConnectTimeout:
        # o anuncio (UDP) chegou, mas a conexao (TCP) nao: e o firewall do PC lider descartando
        raise RuntimeError(
            f"O líder ({ip}) foi encontrado, mas não aceitou a conexão na porta {port}: o firewall do "
            "computador líder está bloqueando. No PC líder — Windows: instale o programa pelo instalador (ele "
            "libera o firewall). Linux: rode no terminal  sudo ufw allow 50007/tcp  e  sudo ufw allow 50008/udp . "
            "Mac: permita as conexões de entrada quando o macOS perguntar.") from None
    except requests.exceptions.ConnectionError:
        raise RuntimeError(f"O líder ({ip}) não respondeu: confira se o programa está aberto no PC líder.") from None
    if r.status_code != 200:
        raise RuntimeError(f"Não foi possível se registrar no líder: código {r.status_code}")
    r = requests.get(f"http://{ip}:{port}/preset", timeout=3.0)
    if r.status_code != 200:
        raise RuntimeError(f"Não foi possível obter os dados do evento: código {r.status_code}")
    preset = r.json()
    core.ativar_servir(preset)
    return preset


# campos do Servir que vem do lider; o resto (ex.: pasta local deste PC) e de cada computador
CAMPOS_DO_LIDER = ("nome", "voluntarios", "pastas_predefinidas", "drive_folders", "drive_link", "drive_nome",
                   "drive_criar_categorias")


def atualizar_do_lider():
    """Auxiliar: busca o Servir no lider e aplica o que mudou (pastas do Drive com nome e link, categorias,
    voluntarios). So vale para o mesmo Servir; trocar de Servir continua sendo pelo "Sincronizar".
    Nao reinicia nada: uma copia ou um envio em andamento seguem como estao. Devolve True se mudou algo."""
    atual = E.active_servir
    if E.network_mode != "auxiliar" or not E.lider_detectado or not atual:
        return False
    r = requests.get(f"http://{E.lider_detectado['ip']}:{E.lider_detectado['port']}/preset", timeout=3.0)
    if r.status_code != 200:
        return False
    novo = r.json()
    if not isinstance(novo, dict) or str(novo.get("id")) != str(atual.get("id")):
        return False
    mudou = {k: novo.get(k) for k in CAMPOS_DO_LIDER if k in novo and novo.get(k) != atual.get(k)}
    if not mudou or E.active_servir is not atual:
        return False
    E.active_servir = {**atual, **mudou}
    if "pastas_predefinidas" in mudou or "nome" in mudou:
        core.criar_estrutura_servir(E.active_servir)     # pastas das categorias novas ou renomeadas
    return True


def avisar_auxiliares():
    """Lider: o Servir ativo mudou; cada auxiliar busca a versao nova (em segundo plano, sem travar a tela)."""
    if E.network_mode != "lider" or not E.auxiliar_stations:
        return

    def avisar():
        for ip, info in list(E.auxiliar_stations.items()):
            try:
                requests.post(f"http://{ip}:{info['port']}/servir-atualizado", timeout=2.0)
            except Exception as e:
                print(f"Auxiliar {info.get('nome')} nao recebeu o aviso de Servir alterado: {type(e).__name__}")
    threading.Thread(target=avisar, daemon=True).start()


def numero_inicial(raiz, base_fotografo, fotografo, quantidade):
    """Primeiro numero das fotos do fotografo nesta descarga. Retorna (inicio, aviso).
    Lider (ou PC unico) reserva localmente; auxiliar pede ao lider para continuar a mesma sequencia."""
    chave = core._chave_arquivo(raiz, base_fotografo)
    if E.network_mode != "auxiliar" or not E.lider_detectado:
        return core.reservar_numeracao(raiz, chave, fotografo, quantidade), None
    local = core.maior_numero(base_fotografo, fotografo)
    try:
        r = requests.post(f"http://{E.lider_detectado['ip']}:{E.lider_detectado['port']}/numeracao", timeout=3.0,
                          json={"chave": chave, "fotografo": fotografo, "quantidade": quantidade,
                                "maximo_local": local})
        if r.status_code == 200:
            return max(int(r.json()["inicio"]), local + 1), None
        aviso = f"o líder respondeu {r.status_code}"
    except Exception as e:
        aviso = f"sem contato com o líder ({type(e).__name__})"
    return local + 1, ("Numeração feita só com as fotos deste computador: " + aviso +
                       ". Se o voluntário já descarregou em outro PC, os números podem repetir.")


# ---------- finalizar servir (lider) ----------

def coletar_stats_auxiliares():
    """Retorna (lista_de_stats, nomes_com_erro)."""
    ok, erros = [], []
    if E.network_mode != "lider":
        return ok, erros
    for ip, info in list(E.auxiliar_stations.items()):
        try:
            r = requests.get(f"http://{ip}:{info['port']}/stats", timeout=3.0)
            if r.status_code == 200:
                ok.append(r.json().get("categorias", []))
            else:
                erros.append(info['nome'])
        except Exception:
            erros.append(info['nome'])
    return ok, erros


def estacoes_descarregando():
    """(ocupadas, sem_status): PCs que impedem o Finalizar e nomes dos auxiliares que nao disseram se estao livres.
    Do proprio lider so conta a copia em andamento: quem clica em Finalizar pode estar na tela de descarregar."""
    ocupadas, sem_status = [], []

    def juntar(est, papel):
        a = est["atividade"]
        ocupadas.append({"ip": est.get("ip"), "nome": est["nome"], "papel": papel, "voluntario": a.get("voluntario"),
                         "fase": a.get("fase"), "feitos": a.get("feitos"), "total": a.get("total"),
                         "segundos": a.get("segundos", 0)})
    if E.transfer.get("estado") == "rodando":
        juntar(painel.atividade_local(), "lider")
    for est in painel.consultar_auxiliares():
        if not est["atividade"]:
            sem_status.append(est["nome"])
        elif est["atividade"].get("estado") == "ocupado":
            juntar(est, "auxiliar")
    return ocupadas, sem_status


def finalizar_servir(ignorar_erros=False, desbloqueados=()):
    """So o lider finaliza, e so com os outros PCs livres. 'desbloqueados': IPs dos auxiliares que o lider liberou na
    mao (ex.: o voluntario foi embora e deixou a tela aberta). Copia em andamento nunca e desbloqueada."""
    if E.network_mode != "lider":
        raise PermissionError("Só o PC Líder pode finalizar o Servir.")
    servir = E.active_servir
    if not servir:
        raise RuntimeError("Nenhum dia de Servir ativo para finalizar.")
    ocupadas, sem_status = estacoes_descarregando()
    ocupadas = [o for o in ocupadas if o["fase"] == "copiando" or o["ip"] not in desbloqueados]
    if ocupadas:
        return {"status": "bloqueado", "estacoes": ocupadas,
                "pode_desbloquear": all(o["fase"] != "copiando" for o in ocupadas)}
    aux, erros = coletar_stats_auxiliares()
    erros += [n for n in sem_status if n not in erros]
    if erros and not ignorar_erros:
        return {"status": "confirmar", "estacoes_com_erro": erros}
    categorias = stats.mesclar_estatisticas(stats.obter_estatisticas_locais(), aux)
    info = stats.resumo_por_voluntario(categorias)
    stats.gravar_voluntarios_servir(servir, info)
    payload = {
        "servir": {k: servir.get(k) for k in ("id", "nome", "data_criacao", "drive_link", "drive_nome")}
        | {"voluntarios": servir.get("voluntarios", []), "pastas_predefinidas": servir.get("pastas_predefinidas", [])},
        "categorias": categorias,
    }
    r = requests.post(core.WEBHOOK_URL, json=payload, headers={"Content-Type": "application/json"}, timeout=30)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Código de status do webhook: {r.status_code}")
    for ip, info in list(E.auxiliar_stations.items()):
        try:
            requests.post(f"http://{ip}:{info['port']}/finalize", timeout=2.0)
        except Exception:
            pass
    core.ativar_servir(None)
    return {"status": "ok"}
