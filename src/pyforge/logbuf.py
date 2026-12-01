"""Thread-safe line buffer that captures stdout/stderr for the console tab."""
import sys
import threading


class LogBuffer:
    def __init__(self, cap=5000):
        self.cap = cap
        self.lines = []
        self.base = 0  # absolute index of lines[0]
        self.partial = ""
        self.lock = threading.Lock()

    def write(self, s):
        if not s:
            return 0
        with self.lock:
            self.partial += s
            *done, self.partial = self.partial.split("\n")
            self.lines.extend(done)
            extra = len(self.lines) - self.cap
            if extra > 0:
                del self.lines[:extra]
                self.base += extra
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False

    def info(self, msg):
        self.write(msg + "\n")

    def read(self, since=0):
        with self.lock:
            start = max(since - self.base, 0)
            return self.base + len(self.lines), list(self.lines[start:])

    def partial_text(self):
        with self.lock:
            return self.partial

    def clear(self):
        with self.lock:
            self.base += len(self.lines)
            self.lines.clear()
            self.partial = ""

    def install(self):
        """Mirror sys.stdout/stderr into this buffer (keeps the originals)."""
        sys.stdout = _Tee(self, sys.__stdout__)
        sys.stderr = _Tee(self, sys.__stderr__)


class _Tee:
    def __init__(self, buf, orig):
        self.buf, self.orig = buf, orig

    def write(self, s):
        self.buf.write(s)
        if self.orig is not None:
            try:
                self.orig.write(s)
            except Exception:
                pass
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False
