"""Copy license texts for everything the Windows package redistributes."""

from __future__ import annotations

import hashlib
import importlib.metadata as importlib_metadata
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

PACKAGING_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGING_DIR.parents[1]
VENDORED_DIR = PACKAGING_DIR / "third_party_licenses"

# SHA-256 of the upstream files committed under third_party_licenses/.
VENDORED_SHA256 = {
    "portaudio/LICENSE.txt": "ec52a1952d701f94e5135719a47376da4ee0b4a0201f1cafb49f61db6480ac3d",
    "openssl/LICENSE.txt": "7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a",
    "libffi/LICENSE": "67894089811f93fca47a76f85e017da6f8582d4ba0905963c6e0f1ad6df7a195",
    "gcc-runtime/COPYING.RUNTIME": "9d6b43ce4d8de0c878bf16b54d8e7a10d9bd42b75178153e3af6a815bdc90f74",
    "winpthreads/COPYING": "63263614cdd29f2f93cba85e992f041b31f9fc7b4033692f31269489a8a1b177",
    "libusb/COPYING": "5df07007198989c622f5d41de8d703e7bef3d0e79d62e24332ee739a452af62a",
    "pyserial/LICENSE.txt": "f91cb9813de6a5b142b8f7f2dede630b5134160aedaeaf55f4d6a7e2593ca3f3",
}

COPYLEFT_TOKENS = ("GPL", "LGPL", "AGPL", "SSPL")
LICENSE_NAME = re.compile(r"(license|copying|notice|authors|ofl|ufl)", re.IGNORECASE)
FONT_LICENSE_NAMES = (
    "OFL.txt",
    "UFL.txt",
    "Hack-Regular.txt",
    "emoji-icon-font-mit-license.txt",
)


def normalize_newlines(data: bytes) -> bytes:
    """LF form of a text file. Windows checkouts rewrite committed LF as CRLF."""
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def sha256_text_file(path: Path) -> str:
    return hashlib.sha256(normalize_newlines(path.read_bytes())).hexdigest()


def _is_copyleft(token: str) -> bool:
    upper = token.upper()
    return any(tok in upper for tok in COPYLEFT_TOKENS)


def license_requires_copyleft(spdx: str) -> bool:
    """True when every way of satisfying the expression includes a copyleft license.

    `MIT OR GPL-3.0` is acceptable (the package is dual-licensed).
    `MIT AND GPL-3.0` is not. Empty and missing expressions are rejected by the caller.
    """
    text = (spdx or "").strip()
    if not text or text.upper() in {"NONE", "NOASSERTION"}:
        return True

    def repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        options = re.split(r"\s+OR\s+", inner, flags=re.IGNORECASE)
        if any(not _is_copyleft(opt) for opt in options):
            return "PERMISSIVE"
        return "COPYLEFT"

    while "(" in text:
        updated = re.sub(r"\(([^()]+)\)", repl, text)
        if updated == text:
            break
        text = updated
    for part in re.split(r"\s+AND\s+", text, flags=re.IGNORECASE):
        options = re.split(r"\s+(?:OR|/)\s+", part, flags=re.IGNORECASE)
        if not any(not _is_copyleft(opt) for opt in options):
            return True
    return False


def license_is_mpl_only(spdx: str) -> bool:
    text = (spdx or "").strip()
    if "MPL" not in text.upper():
        return False
    options = re.split(r"\s+(?:OR|/)\s+", text, flags=re.IGNORECASE)
    return all("MPL" in opt.upper() for opt in options)


def _copy_verified(rel: str, dest: Path) -> None:
    src = VENDORED_DIR / rel
    expected = VENDORED_SHA256[rel]
    data = normalize_newlines(src.read_bytes())
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise RuntimeError(f"Vendored license hash mismatch for {rel}: expected {expected}, got {actual}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def stage_vendored_licenses(licenses_dir: Path) -> None:
    mapping = {
        "portaudio/LICENSE.txt": licenses_dir / "portaudio" / "LICENSE.txt",
        "openssl/LICENSE.txt": licenses_dir / "openssl" / "LICENSE.txt",
        "libffi/LICENSE": licenses_dir / "libffi" / "LICENSE",
        "gcc-runtime/COPYING.RUNTIME": licenses_dir / "gcc-runtime" / "COPYING.RUNTIME",
        "winpthreads/COPYING": licenses_dir / "winpthreads" / "COPYING",
        "libusb/COPYING": licenses_dir / "libusb" / "COPYING",
        "pyserial/LICENSE.txt": licenses_dir / "pyserial" / "LICENSE.txt",
    }
    for rel, dest in mapping.items():
        _copy_verified(rel, dest)
    notice_src = VENDORED_DIR / "openssl" / "NOTICE.txt"
    if not notice_src.is_file():
        raise FileNotFoundError(notice_src)
    shutil.copy2(notice_src, licenses_dir / "openssl" / "NOTICE.txt")


def stage_cpython_license(licenses_dir: Path) -> None:
    candidates = [Path(prefix) / name for prefix in (sys.base_prefix, sys.prefix) for name in ("LICENSE.txt", "LICENSE")]
    for src in candidates:
        if src.is_file():
            text = src.read_text(encoding="utf-8", errors="replace")
            if "Python Software Foundation" not in text:
                continue
            dest = licenses_dir / "python" / "LICENSE.txt"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            return
    raise FileNotFoundError("CPython LICENSE.txt was not found next to this interpreter")


def _license_files_in_dist(dist: importlib_metadata.Distribution) -> list[Path]:
    found: list[Path] = []
    for file in dist.files or []:
        rel = Path(*file.parts)
        lower_parts = [part.lower() for part in rel.parts]
        if any(part.startswith(".") for part in rel.parts):
            continue
        if "licenses" in lower_parts or LICENSE_NAME.search(rel.name):
            located = dist.locate_file(file)
            if located.is_file():
                found.append(located)
    return found


def stage_distribution_licenses(dist_name: str, dest: Path) -> None:
    dist = importlib_metadata.distribution(dist_name)
    files = _license_files_in_dist(dist)
    if not files:
        raise FileNotFoundError(f"{dist_name} is installed but shipped no license file")
    dest.mkdir(parents=True, exist_ok=True)
    for src in files:
        # Keep the file name. Nested dist-info license trees keep their last two parts
        # when that is needed to avoid collisions.
        target = dest / src.name
        if target.exists() and target.read_bytes() != src.read_bytes():
            target = dest / src.parent.name / src.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)


def _copy_crate_license_files(root: Path, dest: Path) -> list[str]:
    copied: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part.startswith(".") or part in {"target", "tests", "examples", "benches"} for part in rel.parts):
            continue
        if path.suffix.lower() in {".ttf", ".otf", ".png", ".rs", ".toml"}:
            continue
        if path.stat().st_size > 300_000:
            continue
        keep = LICENSE_NAME.search(path.name) or (rel.parts[:1] == ("fonts",) and path.suffix.lower() == ".txt")
        if not keep:
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(rel.as_posix())
    return copied


def _copy_mpl_sources(root: Path, dest: Path) -> None:
    src_dir = root / "src"
    if not src_dir.is_dir():
        raise FileNotFoundError(f"MPL crate {root.name} has no src directory to redistribute")
    for path in src_dir.rglob("*.rs"):
        rel = path.relative_to(root)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def stage_rust_licenses(licenses_dir: Path) -> None:
    proc = subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--locked"],
        cwd=REPO_ROOT / "native",
        check=True,
        capture_output=True,
        text=True,
    )
    meta = json.loads(proc.stdout)
    workspace_ids = set(meta["workspace_members"])
    by_id = {pkg["id"]: pkg for pkg in meta["packages"]}
    resolved_ids = {node["id"] for node in meta["resolve"]["nodes"]}
    rust_root = licenses_dir / "rust"
    rust_root.mkdir(parents=True, exist_ok=True)

    lines = [
        "Rust crates statically linked into ohf-gui.exe",
        "==============================================",
        "ohf-gui is built from the upstream native/ workspace (MIT, Copyright (c) 2026 Jason Milldrum, NT7S).",
        "When a crate offers `MIT OR Apache-2.0`, this binary is distributed under those alternative terms",
        "and both license texts are copied when the crate includes them.",
        "Crates that did not ship a license file are still listed with the SPDX expression from their package metadata.",
        "MPL-2.0 crates have their source files copied next to this inventory.",
        "",
    ]
    rejected: list[str] = []
    for pkg_id in sorted(resolved_ids, key=lambda i: (by_id[i]["name"], by_id[i]["version"])):
        pkg = by_id[pkg_id]
        if pkg_id in workspace_ids:
            continue
        name = pkg["name"]
        version = pkg["version"]
        spdx = pkg.get("license") or ""
        if license_requires_copyleft(spdx):
            rejected.append(f"{name} {version} ({spdx or 'NO LICENSE'})")
            continue
        dest = rust_root / f"{name}-{version}"
        root = Path(pkg["manifest_path"]).parent
        copied = _copy_crate_license_files(root, dest)
        if license_is_mpl_only(spdx):
            _copy_mpl_sources(root, dest)
            copied.append("src/*.rs")
        authors = ", ".join(pkg.get("authors") or []) or "(none declared)"
        repository = pkg.get("repository") or pkg.get("homepage") or "(none declared)"
        files = ", ".join(copied) if copied else "(no license file shipped by the crate; SPDX expression is from Cargo.toml)"
        lines.extend(
            [
                f"{name} {version}",
                f"  license: {spdx}",
                f"  authors: {authors}",
                f"  source: {repository}",
                f"  files: {files}",
                "",
            ]
        )
    if rejected:
        raise RuntimeError(
            "Refusing to statically link copyleft Rust crates into ohf-gui:\n" + "\n".join(rejected)
        )
    (rust_root / "CRATES.txt").write_text("\n".join(lines), encoding="utf-8")

    font_dirs = list(rust_root.glob("epaint_default_fonts-*"))
    if len(font_dirs) != 1:
        raise RuntimeError(f"Expected one epaint_default_fonts license directory, found {font_dirs}")
    for name in FONT_LICENSE_NAMES:
        if not (font_dirs[0] / "fonts" / name).is_file():
            raise FileNotFoundError(f"Missing egui font license {name}")


def stage_all_licenses(stage_dir: Path) -> None:
    licenses_dir = stage_dir / "licenses"
    stage_vendored_licenses(licenses_dir)
    stage_cpython_license(licenses_dir)
    for dist_name, folder in (
        ("numpy", "numpy"),
        ("sounddevice", "sounddevice"),
        ("cffi", "cffi"),
    ):
        stage_distribution_licenses(dist_name, licenses_dir / folder)
    stage_rust_licenses(licenses_dir)
