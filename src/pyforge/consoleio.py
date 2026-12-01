"""stdin for scripts run in console mode: lines typed in the Terminal screen arrive here."""
import io
import queue


class ConsoleInput:
    def __init__(self, log, state):
        self.q = queue.Queue()
        self.log, self.state = log, state
        self.closed = False

    def feed(self, line):
        self.q.put(line)

    def readline(self, size=-1):
        self.state["waiting"] = True
        try:
            while True:
                try:
                    line = self.q.get(timeout=0.2)  # short timeout so Stop's SystemExit can land
                    break
                except queue.Empty:
                    if self.closed:
                        return ""
        finally:
            self.state["waiting"] = False
        self.log.write(line + "\n")  # echo, completing the prompt line like a real terminal
        return line + "\n"

    def read(self, size=-1):
        return self.readline()

    def readlines(self, hint=-1):
        out = []
        while True:
            line = self.readline()
            if not line:
                return out
            out.append(line)

    def __iter__(self):
        return self

    def __next__(self):
        line = self.readline()
        if not line:
            raise StopIteration
        return line

    def isatty(self):
        return False

    def fileno(self):
        raise io.UnsupportedOperation("fileno")

    def flush(self):
        pass
