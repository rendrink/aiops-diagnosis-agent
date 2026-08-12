from importlib import import_module
from pathlib import Path
from typing import Any, cast

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _read_text(name: str) -> str:
    return (BACKEND_ROOT / name).read_text(encoding="utf-8")


def _locked_version(lock_text: str, package_name: str) -> str:
    marker = f'[[package]]\nname = "{package_name}"\nversion = "'
    parts = lock_text.split(marker, maxsplit=1)
    assert len(parts) == 2
    return parts[1].split('"', maxsplit=1)[0]


def test_cls_sdk_uses_python_313_windows_compatible_compression_packages() -> None:
    pyproject_text = _read_text("pyproject.toml")

    assert '"lz4==4.4.4"' in pyproject_text
    assert '"python-snappy==0.7.0"' in pyproject_text

    lock_text = _read_text("uv.lock")
    assert _locked_version(lock_text, "lz4") == "4.4.4"
    assert _locked_version(lock_text, "python-snappy") == "0.7.0"


def test_cls_sdk_compression_dependencies_import_and_round_trip() -> None:
    lz4_frame = cast(Any, import_module("lz4.frame"))
    snappy = cast(Any, import_module("snappy"))
    cls_pb2 = cast(Any, import_module("tencentcloud.log.cls_pb2"))
    logclient = cast(Any, import_module("tencentcloud.log.logclient"))

    payload = b"aiops-diagnosis-agent-cls-compression-contract"

    assert lz4_frame.decompress(lz4_frame.compress(payload)) == payload
    assert snappy.decompress(snappy.compress(payload)) == payload
    assert cls_pb2.LogGroupList().SerializeToString() == b""
    assert logclient.LogClient is not None
