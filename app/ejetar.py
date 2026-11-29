"""Ejeta o cartao de memoria depois de descarregar: o voluntario ja pode tirar o cartao do leitor com seguranca."""
import os
import shutil
import subprocess
import sys
import time

from . import core

TEMPO = 30


def _rodar(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=TEMPO,
                           stdin=subprocess.DEVNULL, **core.SEM_JANELA)
        if r.returncode != 0:
            print(f"Ejetar: {' '.join(cmd)} -> {r.returncode}: {(r.stderr or r.stdout).strip()}")
        return r.returncode == 0
    except Exception as e:
        print(f"Ejetar: {' '.join(cmd)} falhou: {e}")
        return False


def _comandos(device, mountpoint):
    if sys.platform == "darwin":
        return [["diskutil", "eject", mountpoint]]
    if os.name == "nt":
        letra = mountpoint.rstrip("\\/")                     # "E:"
        ps = ("$d=(New-Object -ComObject Shell.Application).Namespace(17).ParseName('%s');"
              "if($d){$d.InvokeVerb('Eject')}" % letra.replace("'", ""))
        return [["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]]
    cmds = []
    if shutil.which("udisksctl") and device.startswith("/dev/"):
        cmds.append(["udisksctl", "unmount", "-b", device])
    if shutil.which("gio"):
        cmds.append(["gio", "mount", "-e", mountpoint])
    cmds.append(["umount", mountpoint])
    return cmds


def _sumiu(mountpoint, segundos=8):
    """No Windows o 'Ejetar' do Explorer volta antes de terminar: espera a unidade sumir."""
    fim = time.monotonic() + segundos
    while time.monotonic() < fim:
        if not os.path.isdir(mountpoint):
            return True
        time.sleep(0.4)
    return not os.path.isdir(mountpoint)


def ejetar(device, mountpoint):
    """Tenta ejetar; devolve True se o cartao saiu (o ponto de montagem sumiu)."""
    for cmd in _comandos(device or "", mountpoint):
        _rodar(cmd)
        if _sumiu(mountpoint, 8 if os.name == "nt" else 2):
            return True
    return False
