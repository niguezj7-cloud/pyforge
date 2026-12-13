"""Dependency detection shared by both exporters (exporter.py and projectgen.py)."""
import ast
import re
import sys
from pathlib import Path

# import name -> PyPI name where they differ
ALIASES = {
    "PIL": "pillow", "cv2": "opencv-python", "yaml": "pyyaml", "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn", "skimage": "scikit-image", "dateutil": "python-dateutil",
    "serial": "pyserial", "dotenv": "python-dotenv", "jwt": "pyjwt", "OpenSSL": "pyopenssl",
    "Crypto": "pycryptodome", "nacl": "pynacl", "usb": "pyusb", "magic": "python-magic",
    "attr": "attrs", "docx": "python-docx", "pptx": "python-pptx", "fitz": "pymupdf",
    "telegram": "python-telegram-bot", "dns": "dnspython", "zmq": "pyzmq", "socks": "pysocks",
    "websocket": "websocket-client", "barcode": "python-barcode", "slugify": "python-slugify",
    "googleapiclient": "google-api-python-client",
}
# "google" is a namespace shared by many packages
GOOGLE = {"google.protobuf": "protobuf", "google.genai": "google-genai",
          "google.generativeai": "google-generativeai", "google.cloud.storage": "google-cloud-storage",
          "google.oauth2": "google-auth", "google.auth": "google-auth"}
# provided by the framework or by PyForge itself, never a pip dependency
PROVIDED = {"jnius", "android", "java", "toga", "toga_android", "flet", "kivy", "_pyforge_bridge",
            "pkg_resources", "setuptools"}
TOGA_GRADLE = ["androidx.appcompat:appcompat:1.6.1", "com.google.android.material:material:1.12.0",
               "androidx.swiperefreshlayout:swiperefreshlayout:1.1.0"]


def norm(spec):
    name = re.split(r"[<>=!~;\[ @]", spec.strip(), maxsplit=1)[0]
    return re.sub(r"[-_.]+", "-", name).lower()


def modules(files):
    """[(importing file's folder, dotted module)] for [(relative path, Path)] files."""
    found = []
    for rel, path in files:
        if not rel.endswith(".py"):
            continue
        try:
            tree = ast.parse(Path(path).read_bytes())
        except (SyntaxError, ValueError, OSError):
            continue
        folder = rel.rpartition("/")[0]
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
                if node.module.split(".")[0] == "google":
                    names = [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Call) and node.args:
                func = getattr(node.func, "attr", getattr(node.func, "id", ""))
                first = node.args[0]
                if (func in ("import_module", "__import__") and isinstance(first, ast.Constant)
                        and isinstance(first.value, str) and not first.value.startswith(".")):
                    names = [first.value]
            found += [(folder, n) for n in names]
    return found


def third_party(files):
    """PyPI names for everything imported that is neither stdlib, local nor provided."""
    paths = {rel for rel, _ in files}

    def is_local(folder, top):
        # only the project root and the importing file's own folder are importable
        for base in {"", folder + "/" if folder else ""}:
            stem = base + top
            if stem + ".py" in paths or any(p.startswith(stem + "/") and p.endswith(".py") for p in paths):
                return True
        return False

    out = {}
    for folder, name in modules(files):
        top = name.split(".")[0]
        if not top or top in sys.stdlib_module_names or top in PROVIDED or is_local(folder, top):
            continue
        if top == "google":
            dist = next((d for m, d in GOOGLE.items() if name == m or name.startswith(m + ".")), None)
            if not dist:
                continue
        else:
            dist = ALIASES.get(top) or top.replace("_", "-")
        out[norm(dist)] = dist
    return [out[k] for k in sorted(out)]


def requirements_lines(text, root=None, seen=None):
    """Requirement lines, following `-r other.txt` inside the project."""
    seen = set() if seen is None else seen
    out = []
    for line in text.splitlines():
        line = re.split(r"(^|\s)#", line)[0].strip()
        include = re.match(r"(-r|--requirement)[ =]*(\S+)", line)
        if include and root:
            path = (Path(root) / include.group(2)).resolve()
            if path not in seen and path.is_relative_to(Path(root).resolve()) and path.is_file():
                seen.add(path)
                out += requirements_lines(path.read_text(encoding="utf-8"), root, seen)
        elif line and not line.startswith("-"):
            out.append(line)
    return out


def merge(*groups):
    """One entry per package; later groups (explicit versions) win."""
    out = {}
    for group in groups:
        for spec in group:
            out[norm(spec)] = spec
    return [out[k] for k in sorted(out)]


def toga_android_lines(files):
    """Java libraries and theme that Toga widgets need at runtime."""
    deps = list(TOGA_GRADLE)
    for rel, path in files:
        if rel.endswith(".py") and "MapView" in Path(path).read_text(encoding="utf-8", errors="ignore"):
            deps.append("org.osmdroid:osmdroid-android:6.1.20")
            break
    return ['base_theme = "Theme.MaterialComponents.Light.DarkActionBar"',
            "build_gradle_dependencies = [" + ", ".join(f'"{d}"' for d in deps) + "]"]


def platform_warnings(files, framework):
    used = {name.split(".")[0] for _, name in modules(files)} & {"jnius", "android", "java"}
    if framework == "kivy" or not used:
        return []
    return [f"This project imports {', '.join(sorted(used))}. PyForge's Android helpers, custom Java "
            "services and manifest entries are not copied into exported builds."]
