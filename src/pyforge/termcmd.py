"""The Terminal screen's command line: a few built-ins, pip, python, and a shell fallback."""
import os
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

from . import paths, pkgmgr

HELP = """Built-in commands:
  python FILE [args]    run a script (python -c "code" runs a snippet)
  pip install|uninstall|list|freeze|show ...
  ls [-l] [-a] [dir]  cd [dir]  pwd  cat FILE  echo ...  touch FILE
  mkdir [-p] DIR  rm [-r] PATH  mv SRC DST  cp [-r] SRC DST  clear
Anything else is passed to the Android shell (sh).
While a script waits for input(), what you type goes to the script."""


class Terminal:
    def __init__(self, runner, log):
        self.runner, self.log = runner, log
        self._cwd = None
        self._cwd_root = None
        self._proc = None
        self.busy = False

    # ---- working directory follows the active project until the user cd's elsewhere
    @property
    def cwd(self):
        if self._cwd is None or self._cwd_root != paths.root() or not self._cwd.is_dir():
            self._cwd, self._cwd_root = None, None
            return paths.root()
        return self._cwd

    def prompt(self):
        c, r = self.cwd, paths.root()
        try:
            rel = c.relative_to(r)
            return "~" if not rel.parts else "~/" + rel.as_posix()
        except ValueError:
            return str(c)

    def _path(self, arg):
        p = Path(os.path.expanduser(arg))
        return p if p.is_absolute() else self.cwd / p

    # ---- entry point (called from the HTTP thread; returns quickly)
    def submit(self, line):
        line = line.strip("\r\n")
        runner_in = getattr(self.runner, "feed_input", None)
        if runner_in and runner_in(line):  # a script is waiting for input()
            return
        if not line.strip():
            self.log.info(self.prompt() + " $")
            return
        if self.busy:
            self.log.info("(a command is still running; press Stop to cancel it)")
            return
        self.log.info(f"{self.prompt()} $ {line}")
        self.busy = True
        threading.Thread(target=self._job, args=(line,), daemon=True, name="pyforge-term").start()

    def interrupt(self):
        p = self._proc
        if p is not None and p.poll() is None:
            p.kill()

    def _job(self, line):
        try:
            self.execute(line)
        except SystemExit:
            pass
        except Exception as e:  # noqa
            self.log.info(f"{type(e).__name__}: {e}")
        finally:
            self._proc = None
            self.busy = False

    # ---- the commands
    def execute(self, line):
        try:
            argv = shlex.split(line)
        except ValueError as e:
            return self.log.info(f"parse error: {e}")
        cmd, args = argv[0], argv[1:]
        fn = getattr(self, "cmd_" + cmd.replace("-", "_"), None) if cmd.isidentifier() else None
        if cmd in ("python", "python3"):
            return self.cmd_python(args)
        if fn is not None:
            return fn(args)
        return self.shell(line)

    def cmd_help(self, a):
        self.log.info(HELP)

    def cmd_clear(self, a):
        self.log.clear()

    def cmd_pwd(self, a):
        self.log.info(str(self.cwd))

    def cmd_echo(self, a):
        self.log.info(" ".join(a))

    def cmd_cd(self, a):
        target = self._path(a[0]) if a else paths.root()
        if not target.is_dir():
            return self.log.info(f"cd: {a[0] if a else target}: no such directory")
        self._cwd, self._cwd_root = target.resolve(), paths.root()

    def cmd_ls(self, a):
        flags = {c for x in a if x.startswith("-") for c in x[1:]}
        names = [x for x in a if not x.startswith("-")]
        d = self._path(names[0]) if names else self.cwd
        if d.is_file():
            return self.log.info(d.name)
        if not d.is_dir():
            return self.log.info(f"ls: {names[0]}: no such file or directory")
        entries = sorted(d.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        if "a" not in flags:
            entries = [p for p in entries if not p.name.startswith(".") and p.name != "__pycache__"]
        for p in entries:
            tag = p.name + ("/" if p.is_dir() else "")
            self.log.info(f"{p.stat().st_size:>9}  {tag}" if "l" in flags and not p.is_dir() else
                          (f"{'':>9}  {tag}" if "l" in flags else tag))

    def cmd_cat(self, a):
        for x in a:
            p = self._path(x)
            try:
                self.log.write(p.read_text(encoding="utf-8", errors="replace"))
                if not p.read_text(encoding="utf-8", errors="replace").endswith("\n"):
                    self.log.write("\n")
            except OSError as e:
                self.log.info(f"cat: {x}: {e.strerror}")

    def cmd_touch(self, a):
        for x in a:
            self._path(x).touch()

    def cmd_mkdir(self, a):
        for x in [y for y in a if not y.startswith("-")]:
            try:
                self._path(x).mkdir(parents="-p" in a)
            except OSError as e:
                self.log.info(f"mkdir: {x}: {e.strerror}")

    def cmd_rm(self, a):
        rec = any(x in ("-r", "-rf", "-R", "-fr") for x in a)
        for x in [y for y in a if not y.startswith("-")]:
            p = self._path(x)
            try:
                if p.is_dir() and not p.is_symlink():
                    if not rec:
                        self.log.info(f"rm: {x}: is a directory (use rm -r)")
                        continue
                    shutil.rmtree(p)
                else:
                    p.unlink()
            except OSError as e:
                self.log.info(f"rm: {x}: {e.strerror}")

    def cmd_mv(self, a):
        if len(a) != 2:
            return self.log.info("usage: mv SRC DST")
        src, dst = self._path(a[0]), self._path(a[1])
        if dst.is_dir():
            dst = dst / src.name
        shutil.move(str(src), str(dst))

    def cmd_cp(self, a):
        args = [x for x in a if not x.startswith("-")]
        if len(args) != 2:
            return self.log.info("usage: cp [-r] SRC DST")
        src, dst = self._path(args[0]), self._path(args[1])
        if dst.is_dir():
            dst = dst / src.name
        if src.is_dir():
            if "-r" not in a:
                return self.log.info("cp: use -r to copy a directory")
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)

    def cmd_python(self, a):
        if not a:
            return self.log.info("Interactive Python isn't available here. Use: python FILE  or  python -c \"code\"")
        if a[0] == "-c":
            if len(a) < 2:
                return self.log.info("python -c needs some code")
            tmp = paths.cache_dir() / "_snippet.py"
            tmp.write_text(a[1] + "\n", encoding="utf-8")
            return self.runner.run_path(tmp, "console", ["-c"] + a[2:])
        p = self._path(a[0])
        if not p.is_file():
            return self.log.info(f"python: can't open file '{a[0]}'")
        self.runner.run_path(p, "console", [str(p)] + a[1:])

    def cmd_run(self, a):
        self.cmd_python(a)

    def cmd_exit(self, a):
        self.log.info("Nothing to exit: this terminal lives as long as the app.")

    # ---- pip
    def cmd_pip(self, a):
        if not a or a[0] in ("-h", "--help", "help"):
            return self.log.info("usage: pip install [-r FILE] PKG...  |  pip uninstall PKG...  |  pip list  |  pip freeze  |  pip show PKG")
        sub, rest = a[0], a[1:]
        if sub == "install":
            specs, it = [], iter(rest)
            for x in it:
                if x == "-r":
                    f = self._path(next(it, ""))
                    specs += [ln.split("#")[0].strip() for ln in f.read_text(encoding="utf-8").splitlines()
                              if ln.split("#")[0].strip() and not ln.startswith("-")]
                elif not x.startswith("-"):
                    specs.append(x)
            if not specs:
                return self.log.info("pip install: nothing to install")
            return pkgmgr.install(specs, self.log)
        if sub == "uninstall":
            for name in [x for x in rest if not x.startswith("-")]:
                pkgmgr.uninstall(name, self.log)
            return
        if sub in ("list", "freeze"):
            items = pkgmgr.list_installed()
            if not items:
                return self.log.info("(nothing installed with pip yet)")
            for p in items:
                self.log.info(f"{p['name']}=={p.get('version', '')}" if sub == "freeze"
                              else f"{p['name']:<28}{p.get('version', '')}")
            return
        if sub == "show" and rest:
            hit = [p for p in pkgmgr.list_installed() if pkgmgr.norm(p["name"]) == pkgmgr.norm(rest[0])]
            if not hit:
                return self.log.info(f"pip show: {rest[0]} is not installed")
            self.log.info(f"Name: {hit[0]['name']}\nVersion: {hit[0].get('version', '')}")
            return
        self.log.info(f"pip: unknown command '{sub}'")

    # ---- shell fallback
    def shell(self, line):
        sh = "/system/bin/sh" if os.path.exists("/system/bin/sh") else (shutil.which("sh") or "sh")
        try:
            self._proc = subprocess.Popen([sh, "-c", line], cwd=str(self.cwd), stdin=subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          text=True, errors="replace", bufsize=1)
        except OSError as e:
            return self.log.info(f"{e.strerror or e}")
        for out in self._proc.stdout:
            self.log.write(out)
        self._proc.wait()
