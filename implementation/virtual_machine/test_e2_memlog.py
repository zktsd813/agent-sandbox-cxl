"""Device-free test of the socket path used for guest memory samples."""
from pathlib import Path
from queue import Queue
import socket
from tempfile import TemporaryDirectory
import unittest

from e2_memlog import GuestMemlog, PORT


class GuestMemlogTests(unittest.TestCase):
    def test_fragmented_sample_and_reused_vm_path(self):
        received = Queue()
        with TemporaryDirectory() as short:
            base = Path(short)/'vsock'
            path = f'{base}_{PORT}'
            reader = GuestMemlog(received.put)
            try:
                for generation in (0, 1):
                    listener = reader.listen(base, 'vm-2', generation, 100+generation)
                    with socket.socket(socket.AF_UNIX) as client:
                        client.connect(path)
                        client.sendall(b'{"nodes_kib":')
                        client.sendall(b'{"0":{"MemUsed":123}}}\n')
                    row = received.get(timeout=2)
                    self.assertEqual((row['vm'], row['generation'], row['pid']),
                                     (2, generation, 100+generation))
                    self.assertEqual(row['data']['nodes_kib'], {'0': {'MemUsed': 123}})
                    reader.remove(listener)
            finally:
                reader.close()
