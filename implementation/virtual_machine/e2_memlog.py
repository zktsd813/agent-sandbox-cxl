"""Per-host listener for the guest's periodic memory samples."""
import json
from pathlib import Path
from queue import Empty, SimpleQueue
import selectors
import socket
from threading import Thread
import time

PORT = 6000
MAX_RECORD = 4096


class GuestMemlog:
    def __init__(self, publish):
        self.publish = publish
        self.changes = SimpleQueue()
        self.wake, self.notify = socket.socketpair()
        self.notify.setblocking(False)
        self.thread = Thread(target=self.receive, name='guest_memlog', daemon=True)
        self.thread.start()

    def change(self, sock, identity):
        self.changes.put((sock, identity))
        try:
            self.notify.send(b'\0')
        except BlockingIOError:
            pass

    def listen(self, vsock, vm, generation, pid):
        path = Path(f'{vsock}_{PORT}')
        listener = socket.socket(socket.AF_UNIX)
        try:
            listener.bind(str(path))
            listener.listen(4)
            listener.setblocking(False)
        except BaseException:
            listener.close()
            raise
        self.change(listener, dict(vm=int(vm.removeprefix('vm-')), generation=generation, pid=pid))
        return listener

    def remove(self, listener):
        Path(listener.getsockname()).unlink(missing_ok=True)
        self.change(listener, None)

    def close(self):
        if self.notify.fileno() < 0:  # already closed by an earlier exit path
            return
        self.change(None, None)
        self.thread.join()
        self.wake.close()
        self.notify.close()

    def receive(self):
        with selectors.DefaultSelector() as selector:
            selector.register(self.wake, selectors.EVENT_READ)
            clients = {}

            def close(sock):
                selector.unregister(sock)
                sock.close()
                clients.pop(sock, None)

            try:
                while True:
                    for key, _ in selector.select(timeout=1):
                        sock = key.fileobj
                        if sock == self.wake:
                            self.wake.recv(4096)
                            while True:
                                try:
                                    listener, identity = self.changes.get_nowait()
                                except Empty:
                                    break
                                if listener is None:
                                    return
                                if identity is None:
                                    close(listener)
                                else:
                                    selector.register(listener, selectors.EVENT_READ, identity)
                        elif sock.fileno() < 0:
                            continue
                        elif sock in clients:
                            data, deadline, identity = clients[sock]
                            try:
                                chunk = sock.recv(MAX_RECORD - len(data))
                            except BlockingIOError:
                                continue
                            except OSError:
                                close(sock)
                                continue
                            data.extend(chunk)
                            if b'\n' in data or not chunk or len(data) == MAX_RECORD:
                                close(sock)
                                if b'\n' not in data:
                                    continue
                                try:
                                    sample = json.loads(data.partition(b'\n')[0])
                                except (ValueError, RecursionError):
                                    continue
                                if isinstance(sample, dict):
                                    self.publish(dict(**identity, host_monotonic_ns=time.monotonic_ns(), data=sample))
                        else:
                            try:
                                conn, _ = sock.accept()
                            except OSError:
                                continue
                            conn.setblocking(False)
                            selector.register(conn, selectors.EVENT_READ)
                            clients[conn] = bytearray(), time.monotonic() + 1, key.data
                    now = time.monotonic()
                    for sock, (_, deadline, _) in tuple(clients.items()):
                        if now >= deadline:
                            close(sock)
            finally:
                for key in list(selector.get_map().values()):
                    if key.fileobj != self.wake:
                        close(key.fileobj)
