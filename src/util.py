import threading

from gi.repository import GLib

import struct
import socket

from evdev import ecodes as e

def asynchronous(func):
    def wrapper(*args, **kwargs):
        thread = threading.Thread(target=func, args=args, kwargs=kwargs)
        thread.daemon = True
        thread.start()
        return thread
    return wrapper

def idle(func):
    def wrapper(*args, **kwargs):
        GLib.idle_add(func, *args, **kwargs)
    return wrapper



_sock = None
_sock_lock = threading.Lock()
CLICK_SOCKET_PATH = "/run/etap/eta-right-click/click.sock"


def _connect_sock():
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(CLICK_SOCKET_PATH)
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise
    return sock


def _close_sock_locked():
    global _sock
    sock = _sock
    _sock = None
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass


def send_ev(etype, ecode, evalue):
    global _sock
    if etype in e.ecodes:
        etype = e.ecodes[etype]
    if ecode in e.ecodes:
        ecode = e.ecodes[ecode]
    payload = struct.pack('iii', int(etype), int(ecode), int(evalue))
    with _sock_lock:
        if _sock is None:
            try:
                _sock = _connect_sock()
            except Exception as exc:
                print(f"eta-click socket error: {exc}")
                return
        try:
            _sock.sendall(payload)
        except Exception as exc:
            print(f"eta-click socket error: {exc}")
            _close_sock_locked()

def set_service_status(status=False):
    service = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    service.connect("/run/etap/eta-right-click/service.sock")
    if status:
        service.sendall(b'enable')
    else:
        service.sendall(b'disable')
    service.close()
