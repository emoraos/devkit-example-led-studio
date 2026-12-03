# File version: 0.3.69
# SPDX-License-Identifier: MIT
"""Build the signed Manager Demo release from a wheel matching this Git checkout."""

from argparse import ArgumentParser
from email import message_from_bytes
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = ("linux-x86_64", "windows-x86_64")
ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")


def git(*args):
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def wheel_contents(wheel, commit):
    files = {}
    with ZipFile(wheel) as archive:
        metadata, = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        fields = message_from_bytes(archive.read(metadata))
        version = fields["Version"]
        if fields["Name"] != "aibox-led-studio" or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError("Expected a stable aibox-led-studio wheel.")
        if wheel.name != f"aibox_led_studio-{version}-py3-none-any.whl":
            raise ValueError("Expected the universal wheel for this release.")
        requirements = fields.get_all("Requires-Dist") or []
        sdk, = [match[1] for requirement in requirements
                if (match := re.fullmatch(r"emoraos-manager===(\d+\.\d+\.\d+)", requirement))]
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            path = PurePosixPath(entry.filename)
            parts = path.parts
            if path.is_absolute() or ".." in parts:
                raise ValueError(f"Invalid wheel path {entry.filename!r}")
            if parts[0] == "aibox_led":
                name = (PurePosixPath("src") / path).as_posix()
            elif parts[0].endswith(".data") and parts[1:4] == ("data", "share", "aibox-led-studio"):
                name = PurePosixPath(*parts[4:]).as_posix()
            else:
                continue
            payload = archive.read(entry)
            if name in files or payload != git("show", f"{commit}:{name}"):
                raise ValueError(f"Wheel resource {name!r} differs from source or is duplicated.")
            files[name] = payload
    for required in ("launch.py", "LICENSE", "web_server.py", "web/dist/index.html", "src/aibox_led/__init__.py"):
        if required not in files:
            raise ValueError(f"Wheel lacks required Demo resource {required!r}")
    return version, sdk, files


def write_zip(path, files):
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for name, body in sorted(files.items()):
            entry = ZipInfo(name)
            entry.compress_type = ZIP_DEFLATED
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, body)


def sign_manifest(root, manifest, key):
    public_der = subprocess.check_output(["openssl", "pkey", "-in", str(key), "-pubout", "-outform", "DER"])
    if not public_der.startswith(ED25519_SPKI) or len(public_der) != len(ED25519_SPKI) + 32:
        raise ValueError("The publisher key must be Ed25519.")
    (root / "publisher-public-key.hex").write_text(public_der[len(ED25519_SPKI):].hex() + "\n")
    public_pem = root / "publisher-public-key.pem"
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(public_pem)], check=True)
    signature = subprocess.check_output(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(key),
                                         "-in", str(manifest)])
    if len(signature) != 64:
        raise ValueError("Expected a 64-byte Ed25519 signature.")
    (root / "demo-release.ed25519").write_text(signature.hex() + "\n")


def build(wheel, output, signing_key):
    commit = git("rev-parse", "HEAD").decode().strip()
    version, sdk, files = wheel_contents(wheel, commit)
    major, minor, patch = map(int, sdk.split("."))
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(prefix=".led-studio-release-", dir=output.parent) as temporary:
        root = Path(temporary) / "release"
        root.mkdir()
        artifacts = {}
        first = None
        for platform in PLATFORMS:
            path = root / f"led_studio-{version}-{platform}.emoraos-demo.zip"
            if first is None:
                write_zip(path, files)
                first = path
            else:
                copyfile(first, path)
            payload = path.read_bytes()
            artifacts[platform] = {"file": path.name, "bytes": len(payload), "sha256": sha256(payload).hexdigest()}
        data = {
            "schema": "emoraos.studio.release/1", "id": "led_studio", "name": "LED Studio",
            "repository": "emoraos/devkit-example-led-studio", "commit": commit, "version": version,
            "launcher": 1, "scope": "led-operator", "sdk_min": sdk,
            "sdk_before": f"{major}.{minor}.{patch + 1}", "platforms": artifacts,
        }
        manifest = root / "demo-release.json"
        manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        sign_manifest(root, manifest, signing_key)
        signature = root / "demo-release.ed25519"
        for platform, asset in artifacts.items():
            entry = root / asset["file"]
            write_zip(root / f"LED-Studio-{version}-{platform}-offline.zip",
                      {path.name: path.read_bytes() for path in (manifest, signature, entry)})
        root.rename(output)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--signing-key", required=True, type=Path, help="Issuer's protected Ed25519 PEM key")
    cli = parser.parse_args()
    build(cli.wheel, cli.output, cli.signing_key)
