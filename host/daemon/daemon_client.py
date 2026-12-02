"""SCM_RIGHTS client for the daemon fixtures."""
import array
import json
from pathlib import Path
import socket

HERE = Path(__file__).resolve().parent


def control(path, request, fds=()):
    line = json.dumps(request).encode() + b"\n"
    rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(90)
        sock.connect(str(path))
        sent = sock.sendmsg([line], rights)
        if sent < len(line):
            # Never send a zero-length tail: the daemon may already have replied and closed,
            # and send(2) of 0 bytes on a closed peer raises EPIPE.
            sock.sendall(line[sent:])
        with sock.makefile("rb") as stream:
            row = json.loads(stream.readline())
    if not row["ok"]:
        raise ValueError(f"{request['op']}: {row['error']} {row['message']}")
    return row
