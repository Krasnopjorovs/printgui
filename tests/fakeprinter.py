"""Fake network printers for the tests: raw TCP on 127.0.0.1, port chosen by the OS."""
import socket
import threading
import time


class FakePrinter:
    """Records the bytes of every connection that sent data.

    status:     bytes sent to the client on connect (some printers report status unasked)
    read_delay: pause after every 1 KB read, to behave like a printer that is busy printing
    """

    def __init__(self, status=b"", read_delay=0.0, rcvbuf=None):
        self.status, self.read_delay, self.rcvbuf = status, read_delay, rcvbuf
        self.jobs = []  # [(bytes, was_reset)]
        self._cv = threading.Condition()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if rcvbuf:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            if self.rcvbuf:
                c.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self.rcvbuf)
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _handle(self, c):
        data, reset = bytearray(), False
        try:
            if self.status:
                c.sendall(self.status)
            while True:
                b = c.recv(1024)
                if not b:
                    break
                data += b
                self.on_data(b)
                if self.read_delay:
                    time.sleep(self.read_delay)
        except ConnectionResetError:
            reset = True
        finally:
            c.close()
        self.on_close(bytes(data))
        with self._cv:
            if data or reset:
                self.jobs.append((bytes(data), reset))
            self._cv.notify_all()

    def on_data(self, b):
        pass

    def on_close(self, data):
        pass

    def wait(self, n, timeout=30):
        with self._cv:
            assert self._cv.wait_for(lambda: len(self.jobs) >= n, timeout), f"printer got {len(self.jobs)} jobs, wanted {n}"
            return self.jobs[:n]

    def close(self):
        self.sock.close()


class LazyBoardPrinter(FakePrinter):
    """Model of a network board that passes bytes to the print engine only when new data
    arrives. A job whose tail is still on the board when the connection closes gets its
    cut executed at the start of the next job. `events` records "cut" and "close"."""

    CUT = b"\x1dVB\x00"

    def __init__(self, engine_bytes_per_s=30000, engine_buffer=8192):
        self.events, self.board, self.engine = [], bytearray(), bytearray()
        self.rate, self.cap, self.lock = engine_bytes_per_s, engine_buffer, threading.Lock()
        super().__init__()
        threading.Thread(target=self._engine, daemon=True).start()

    def on_data(self, b):
        with self.lock:
            self.board += b
            n = min(len(self.board), self.cap - len(self.engine))
            self.engine += self.board[:n]
            del self.board[:n]

    def on_close(self, data):
        if data:  # status probes connect without sending anything
            self.events.append("close")

    def _engine(self):
        tail = b""
        while True:
            with self.lock:
                n = min(len(self.engine), int(self.rate * 0.01))
                chunk = bytes(self.engine[:n])
                del self.engine[:n]
            if self.CUT in tail + chunk:
                self.events.append("cut")
            tail = (tail + chunk)[-3:]
            time.sleep(0.01)
