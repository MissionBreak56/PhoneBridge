"""Baixa e extrai somente a DLL e a licença do pacote Opus x64 verificado."""

from __future__ import annotations

import hashlib
import os
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path

import zstandard


PACKAGE_URL = (
    "https://mirror.msys2.org/mingw/mingw64/"
    "mingw-w64-x86_64-opus-1.6.1-2-any.pkg.tar.zst"
)
PACKAGE_SHA256 = "fae981c518ed1ff2c5264eb5a0d590ec1d2ebb222defb2253ca85b2154fd8c04"
MAX_PACKAGE_BYTES = 8 * 1024 * 1024
MAX_MEMBER_BYTES = 4 * 1024 * 1024

ROOT = Path(__file__).resolve().parent
DLL_MEMBER = "mingw64/bin/libopus-0.dll"
LICENSE_MEMBER = "mingw64/share/licenses/opus/COPYING"
OUTPUTS = {
    DLL_MEMBER: ROOT / "libopus-0.dll",
    LICENSE_MEMBER: ROOT / "licenses" / "opus" / "COPYING",
}


def download_verified_package(destination: Path) -> None:
    request = urllib.request.Request(
        PACKAGE_URL,
        headers={"User-Agent": "PhoneBridge-build/1.0"},
    )
    digest = hashlib.sha256()
    total = 0

    with urllib.request.urlopen(request, timeout=60) as response, destination.open("wb") as out:
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_PACKAGE_BYTES:
                raise RuntimeError("Pacote Opus excedeu o limite de tamanho esperado.")
            digest.update(chunk)
            out.write(chunk)

    actual = digest.hexdigest()
    if actual != PACKAGE_SHA256:
        destination.unlink(missing_ok=True)
        raise RuntimeError(
            "SHA-256 do pacote Opus não confere: "
            f"esperado {PACKAGE_SHA256}, recebido {actual}. "
            "A extração foi cancelada."
        )


def extract_verified_files(package: Path) -> None:
    extracted: set[str] = set()
    staged: dict[str, Path] = {}

    with tempfile.TemporaryDirectory(prefix="phonebridge-opus-") as temp_dir:
        temp_root = Path(temp_dir)
        with package.open("rb") as compressed:
            reader = zstandard.ZstdDecompressor().stream_reader(compressed)
            try:
                with tarfile.open(fileobj=reader, mode="r|") as archive:
                    for member in archive:
                        name = member.name.removeprefix("./")
                        target = OUTPUTS.get(name)
                        if target is None:
                            continue
                        if not member.isfile() or member.size <= 0 or member.size > MAX_MEMBER_BYTES:
                            raise RuntimeError(f"Entrada inesperada no pacote Opus: {name}")

                        source = archive.extractfile(member)
                        if source is None:
                            raise RuntimeError(f"Não foi possível ler a entrada: {name}")

                        target_tmp = temp_root / (Path(name).name + ".tmp")
                        with source, target_tmp.open("wb") as out:
                            shutil.copyfileobj(source, out)

                        if target_tmp.stat().st_size != member.size:
                            raise RuntimeError(f"Tamanho inválido para a entrada: {name}")

                        staged[name] = target_tmp
                        extracted.add(name)
            finally:
                reader.close()

        missing = set(OUTPUTS) - extracted
        if missing:
            raise RuntimeError("O pacote Opus não contém os arquivos esperados: " + ", ".join(sorted(missing)))

        for name, target in OUTPUTS.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            # Keep the final temporary file on the destination drive. The system
            # temp directory may be on another drive on Windows CI runners.
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
            )
            os.close(fd)
            destination_tmp = Path(temporary_name)
            try:
                shutil.copyfile(staged[name], destination_tmp)
                os.replace(destination_tmp, target)
            finally:
                destination_tmp.unlink(missing_ok=True)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="phonebridge-opus-package-") as temp_dir:
        package = Path(temp_dir) / "opus.pkg.tar.zst"
        print("Baixando Opus 1.6.1-2 do repositório MSYS2...")
        download_verified_package(package)
        print(f"SHA-256 validado: {PACKAGE_SHA256}")
        extract_verified_files(package)

    dll = OUTPUTS[DLL_MEMBER]
    license_file = OUTPUTS[LICENSE_MEMBER]
    print(f"DLL pronta: {dll} ({dll.stat().st_size:,} bytes)")
    print(f"Licença incluída: {license_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
