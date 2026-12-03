#!/usr/bin/env python3
"""Compare the native libraries (lib/<abi>/*.so) of two APKs.

Use: can a second Python runtime (the Kivy side) share one APK with Chaquopy's? Android's native-lib
merge fails when two inputs ship the same file name with different bytes, so this lists exactly those.

    python3 tools/compare_native_libs.py pyforge.apk kivy-runtime.apk

Exit code: 0 = no conflicts, 1 = conflicting names (the merge would fail), 2 = no ABI in common.
"""
import hashlib
import re
import sys
import zipfile
from pathlib import PurePosixPath


def native_libs(apk):
    """{abi: {file name: (sha256, size)}} for every lib/<abi>/*.so in the APK."""
    out = {}
    with zipfile.ZipFile(apk) as z:
        for info in z.infolist():
            p = PurePosixPath(info.filename)
            if len(p.parts) == 3 and p.parts[0] == "lib" and p.suffix == ".so":
                out.setdefault(p.parts[1], {})[p.name] = (hashlib.sha256(z.read(info)).hexdigest(), info.file_size)
    return out


def python_versions(libs):
    """The CPython versions whose libpythonX.Y.so is in the APK, e.g. ['3.12']."""
    found = {m.group(1) for names in libs.values() for n in names if (m := re.fullmatch(r"libpython(\d+\.\d+)\.so", n))}
    return sorted(found, key=lambda v: tuple(map(int, v.split("."))))


def compare(a, b):
    """Same-named libraries in the ABIs both APKs have: identical vs conflicting."""
    common = sorted(set(a) & set(b))
    conflicts, identical = [], []
    for abi in common:
        for name in sorted(set(a[abi]) & set(b[abi])):
            (ha, sa), (hb, sb) = a[abi][name], b[abi][name]
            (identical if ha == hb else conflicts).append((abi, name, sa, sb))
    return {"abis": common, "conflicts": conflicts, "identical": identical}


def _mb(n):
    return f"{n / 1_000_000:.1f} MB"


def report(name_a, libs_a, name_b, libs_b):
    result = compare(libs_a, libs_b)
    lines = []
    for name, libs in ((name_a, libs_a), (name_b, libs_b)):
        total = sum(size for names in libs.values() for _, size in names.values())
        py = ", ".join(python_versions(libs)) or "none"
        lines.append(f"{name}: ABIs {', '.join(sorted(libs)) or 'none'}; CPython {py}; native libs {_mb(total)}")
    if not result["abis"]:
        lines.append("No ABI in common, so nothing to compare. Build both for arm64-v8a.")
        return 2, "\n".join(lines)
    lines.append(f"Compared ABIs: {', '.join(result['abis'])}")
    for abi, name, sa, sb in result["identical"]:
        lines.append(f"  same file in both (merge keeps one): {abi}/{name}")
    for abi, name, sa, sb in result["conflicts"]:
        lines.append(f"  CONFLICT {abi}/{name}: {sa} vs {sb} bytes, different contents")
    if result["conflicts"]:
        lines.append(f"RESULT: {len(result['conflicts'])} conflicting library name(s). The native-lib merge would fail.")
        return 1, "\n".join(lines)
    lines.append("RESULT: no conflicting library names. The two runtimes can share one APK's lib/ folder.")
    return 0, "\n".join(lines)


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 2
    code, text = report(argv[1], native_libs(argv[1]), argv[2], native_libs(argv[2]))
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
