"""Hash the native package and frontend build inputs."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {"node_modules", "dist", "dist-ssr", "__pycache__", ".pytest_cache", ".vite"}
SOURCE_DIRS = ("integrated", "packaging/integrated", "packaging/native", "packaging/templates", "packaging/rules-seed", "packaging/components", "scripts")
SOURCE_ROOT_FILES = (".gitignore", ".gitattributes", "install.py", ".env.native.example",
                     ".github/workflows/release.yml", ".github/workflows/integrated-check.yml", "packaging/rules-seed.lock.json",
                     "packaging/native/requirements.lock.txt",
                     "docs/lovestdns-native-deployment.md",
                     ".github/workflows/native-package.yml", "packaging/components.lock.json", "packaging/dnscrypt-source.lock.json",
                     "packaging/mosdns-filter.lock.json")
TEXT_SUFFIXES = {".ini", ".conf", ".toml", ".py", ".go", ".mod", ".sum", ".ts", ".tsx", ".js", ".mjs", ".css", ".json", ".html", ".md", ".yaml", ".yml", ".svg", ".txt", ".patch"}
BINARY_SUFFIXES = {".png", ".dat", ".xz", ".cache", ".minisig"}


def encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def source_summary():
    paths = [ROOT / name for name in SOURCE_ROOT_FILES]
    for directory in SOURCE_DIRS:
        paths.extend(p for p in (ROOT / directory).rglob("*") if p.is_file()
                     and not EXCLUDED.intersection(p.relative_to(ROOT).parts)
                     and (p.suffix in TEXT_SUFFIXES | BINARY_SUFFIXES or p.name in {"Dockerfile", ".gitignore"}))
    files = {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes() if p.suffix in BINARY_SUFFIXES or "rules-seed" in p.parts else p.read_bytes().replace(b"\r\n", b"\n"))
             for p in sorted(set(paths))}
    return {"sha256": sha256(encode(files)), "files": files,
            "hash_mode": "SHA-256 of UTF-8 sorted/indented files map with final LF; text files use LF-normalized bytes and binary files use original bytes",
            "scope": [*SOURCE_DIRS, *SOURCE_ROOT_FILES]}
