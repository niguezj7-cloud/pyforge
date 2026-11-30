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
            text = self.partial + s
            *done, self.partial = text.split("\n")
            for seg in done:
                self._add(self._visible(seg, True))
            if len(self.partial) > 4096:  # endless progress bar: keep only what is still visible
                self.partial = self._visible(self.partial)
        return len(s)

    @staticmethod
    def _visible(seg, line_end=False):
        """What a terminal would show: text after the last carriage return (progress bars)."""
        if seg.endswith("\r"):
            seg = seg[:-1]
        return seg.rsplit("\r", 1)[-1]

    def _add(self, line):
        self.lines.append(line)
        extra = len(self.lines) - self.cap
        if extra > 0:
            del self.lines[:extra]
            self.base += extra

    def tail(self):
        """The unfinished last line (prompts, progress bars), or ''."""
        with self.lock:
            return self._visible(self.partial)

    def flush_partial(self):
        """Turn an unfinished line (an input() prompt) into a real line."""
        with self.lock:
            if self.partial:
                self._add(self._visible(self.partial))
                self.partial = ""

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

    def clear(self):
        with self.lock:
            self.base += len(self.lines)
            self.lines.clear()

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
