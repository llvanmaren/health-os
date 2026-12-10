"""Disposable real-app bootstrap: configure ONLY via the caller's replacement env.

No production imports occur until the outbound Python connection guard is installed.
This is defense in depth, not a native/network-denied sandbox claim.
"""
import runpy
import socket
import sys
from pathlib import Path

_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex


def _local(address):
    return isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1')


def guarded_connect(sock, address):
    if not _local(address):
        raise PermissionError('Synthetic fixture forbids external connections')
    return _original_connect(sock, address)


def guarded_connect_ex(sock, address):
    if not _local(address):
        raise PermissionError('Synthetic fixture forbids external connections')
    return _original_connect_ex(sock, address)


if __name__ == '__main__':
    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.argv = ['uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', sys.argv[1],
                '--log-level', 'critical', '--no-access-log', '--workers', '1',
                '--timeout-graceful-shutdown', '1']
    runpy.run_module('uvicorn', run_name='__main__')
