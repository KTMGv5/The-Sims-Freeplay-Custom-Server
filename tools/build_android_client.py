#!/usr/bin/env python3
"""Build the Android SFP client dex (served for in-app updates) and the boot loader smali.

The client is android-tweak/smali (hand-written smali) + android-tweak/java (Java helpers),
assembled into one dex. The APK bundles a copy at assets/sfp/client.dex; the server serves the
latest build from data/android/sfp-client.dex so installed APKs update without a reinstall.

The boot loader (android-tweak/boot/java, com.sfp.boot) goes into the APK's own code: it is the
app's AppComponentFactory and picks which client dex to load.

    .venv/bin/python tools/build_android_client.py            # -> data/android/sfp-client.dex + .json
    .venv/bin/python tools/build_android_client.py --server-url http://192.168.1.5:8080

Needs javac, smali and baksmali on PATH, and an Android SDK with platforms;android-34 and
build-tools (d8): set ANDROID_HOME, or it is looked for in ~/Android/Sdk.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TWEAK = REPO_ROOT / "android-tweak"
CLIENT_SMALI = TWEAK / "smali"
CLIENT_JAVA = TWEAK / "java"
BOOT_JAVA = TWEAK / "boot" / "java"
BOOT_STUBS = TWEAK / "boot" / "stubs"
DEFAULT_SERVER_URL = "http://fp.idobyte.com"
PLACEHOLDER_URL = "http://127.0.0.1:80"
MIN_API = 28


def _sdk() -> Path:
    for cand in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"), str(Path.home() / "Android" / "Sdk")):
        if cand and Path(cand).is_dir():
            return Path(cand)
    raise FileNotFoundError("Android SDK not found: set ANDROID_HOME")


def _android_jar() -> Path:
    plats = sorted((_sdk() / "platforms").glob("android-*/android.jar"), key=lambda p: int(p.parent.name.split("-")[1]))
    if not plats:
        raise FileNotFoundError("No platforms;android-* in the Android SDK")
    return plats[-1]


def _d8() -> Path:
    tools = sorted((_sdk() / "build-tools").glob("*/d8"))
    if not tools:
        raise FileNotFoundError("No build-tools (d8) in the Android SDK: sdkmanager 'build-tools;35.0.0'")
    return tools[-1]


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}")


def _javac(sources: list[Path], out: Path, classpath: list[Path]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    _run(
        ["javac", "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8",
         "-bootclasspath", str(_android_jar()),
         "-cp", os.pathsep.join(str(p) for p in classpath) or ".",
         "-d", str(out)]
        + [str(s) for s in sources]
    )


def _d8_classes(class_dir: Path, out_dir: Path, *, exclude_prefix: str = "") -> None:
    files = [p for p in class_dir.rglob("*.class") if not (exclude_prefix and p.relative_to(class_dir).as_posix().startswith(exclude_prefix))]
    out_dir.mkdir(parents=True, exist_ok=True)
    _run([str(_d8()), "--release", "--min-api", str(MIN_API), "--lib", str(_android_jar()),
          "--output", str(out_dir)] + [str(f) for f in files])


def _compile_boot(work: Path) -> Path:
    """com.sfp.boot classes (+ the CoreComponentFactory stub, compile-only)."""
    classes = work / "boot-classes"
    _javac(sorted(BOOT_JAVA.rglob("*.java")) + sorted(BOOT_STUBS.rglob("*.java")), classes, [])
    return classes


def build_boot_smali(out_dir: Path) -> Path:
    """baksmali'd com.sfp.boot classes, ready to drop into an apktool smali_classesN folder."""
    with tempfile.TemporaryDirectory(prefix="sfp_boot_") as tmp:
        work = Path(tmp)
        classes = _compile_boot(work)
        dex_dir = work / "boot-dex"
        _d8_classes(classes, dex_dir, exclude_prefix="androidx/")
        out_dir.mkdir(parents=True, exist_ok=True)
        _run(["baksmali", "disassemble", str(dex_dir / "classes.dex"), "-o", str(out_dir)])
    return out_dir


def build_client_dex(out_dex: Path, *, server_url: str = DEFAULT_SERVER_URL, build: int | None = None) -> dict:
    """Assemble the client dex; returns {build, build_label, sha256, size}."""
    build = int(build if build is not None else time.time())
    label = time.strftime("%Y%m%d-%H%M", time.gmtime(build))
    clean_url = server_url.strip().rstrip("/")
    if clean_url and not clean_url.startswith(("http://", "https://")):
        clean_url = "http://" + clean_url
    with tempfile.TemporaryDirectory(prefix="sfp_client_") as tmp:
        work = Path(tmp)
        # Smali: the default server URL is baked in where the placeholder is
        smali_src = work / "smali"
        for f in sorted(CLIENT_SMALI.rglob("*.smali")):
            dst = smali_src / f.relative_to(CLIENT_SMALI)
            dst.parent.mkdir(parents=True, exist_ok=True)
            txt = f.read_text(encoding="utf-8")
            dst.write_text(txt.replace(PLACEHOLDER_URL, clean_url) if clean_url else txt, encoding="utf-8")
        smali_dex = work / "smali.dex"
        _run(["smali", "assemble", "-a", str(MIN_API), str(smali_src), "-o", str(smali_dex)])

        # Java helpers, compiled against the boot classes they call (those ship in base.apk)
        gen = work / "gen" / "com" / "sfp" / "privateclient"
        gen.mkdir(parents=True)
        (gen / "SFPBuildInfo.java").write_text(
            "package com.sfp.privateclient;\n\n"
            "/** Generated by tools/build_android_client.py. */\n"
            "public final class SFPBuildInfo {\n"
            f"    public static final long BUILD = {build}L;\n"
            f'    public static final String BUILD_LABEL = "{label}";\n'
            "    private SFPBuildInfo() {}\n}\n",
            encoding="utf-8",
        )
        boot_classes = _compile_boot(work)
        java_classes = work / "java-classes"
        _javac(sorted(CLIENT_JAVA.rglob("*.java")) + [gen / "SFPBuildInfo.java"], java_classes, [boot_classes])
        java_dex_dir = work / "java-dex"
        _d8_classes(java_classes, java_dex_dir)

        merged = work / "merged"
        merged.mkdir()
        _run([str(_d8()), "--release", "--min-api", str(MIN_API), "--output", str(merged),
              str(java_dex_dir / "classes.dex"), str(smali_dex)])
        outputs = sorted(merged.glob("classes*.dex"))
        if len(outputs) != 1:
            raise RuntimeError(f"client dex split into {len(outputs)} files; expected one")
        out_dex.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(outputs[0], out_dex)
    data = out_dex.read_bytes()
    return {"build": build, "build_label": label, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def write_served_client(out_dex: Path, *, server_url: str = DEFAULT_SERVER_URL) -> dict:
    """Build the client the server hands out, with its sidecar .json (read by /private/android/client)."""
    info = build_client_dex(out_dex, server_url=server_url)
    out_dex.with_suffix(".json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return info


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "data" / "android" / "sfp-client.dex")
    ap.add_argument("--server-url", default=DEFAULT_SERVER_URL, help="Default server URL baked into the client")
    args = ap.parse_args()
    info = write_served_client(args.out, server_url=args.server_url)
    print(f"{args.out}: build {info['build_label']} ({info['build']}), {info['size']} bytes, sha256 {info['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
