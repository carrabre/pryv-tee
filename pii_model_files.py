#!/usr/bin/env python3
"""The files of the local text models: where each comes from, its digest, and a command that gets them.

    python3 pii_model_files.py                   # into pii-models/ next to this file, where the server looks
    python3 pii_model_files.py /opt/pii-models   # into another directory (then set PII_LOCAL_MODEL)

It needs only Python and NumPy, and about 2 GB of memory. A file is used only if its SHA-256 is the one below,
and the server checks all of them again before it reads a text. To move to a newer release of a model, change its
revision and digests here, and measure the detector again (docs/TEXT_PII_REDACTION_README.md)."""

from __future__ import annotations

import hashlib
import os
import sys
import urllib.request
from pathlib import Path

DEFAULT_DIRECTORY = Path(__file__).resolve().parent / "pii-models"

_HORIZON = "Horizon-Labs/pii-redactor-base/resolve/7f191a76e1365a9a54df1b617339835ff7e382d2"  # Apache-2.0
_BARDS = "bardsai/eu-pii-anonimization-multilang-v3/resolve/091984b5fbce4c161abc4776ed0f4e3206e1b374"  # Apache-2.0
# File -> where it is published and the SHA-256 of the published file
SOURCES = {
    "horizon.onnx": (f"{_HORIZON}/onnx/model_quantized.onnx", "ceaeb170adb26d595d9061fe6be8a63239dd5bbffd23bb135ebd308ea8ceac35"),
    "bards.onnx": (f"{_BARDS}/onnx/model_quantized.onnx", "762c851fd948915cc40c5b226f0c8d19dd3a48064a171368fbc56ba97a8d1ce5"),
    # Both models were made from mmBERT and share its vocabulary.
    "tokenizer.json": (f"{_BARDS}/tokenizer.json", "609d8f4c067cd3950f88594c5a802616cea245823836ef5848ee4fc40aab5b6f"),
}
# File -> the SHA-256 of what the server reads: horizon.onnx is published with 32-bit layers and goes through to_8_bits().
FILES = {name: digest for name, (_, digest) in SOURCES.items()} | {
    "horizon.onnx": "3ea3836d86b412a6502cd2f617a66a0e968623bea211bae6ebe15976be2e6657",
}


def _varint(value: int) -> bytes:
    out = bytearray()
    while value > 127:
        out.append(value & 127 | 128)
        value >>= 7
    return bytes([*out, value])


def _fields(message):
    """(field number, content, all bytes) of each field of a protobuf message. Fixed-size fields do not occur here."""
    def varint(i):
        value = shift = 0
        while True:
            byte = message[i]
            value |= (byte & 127) << shift
            i, shift = i + 1, shift + 7
            if byte < 128:
                return value, i

    i = 0
    while i < len(message):
        start = i
        key, i = varint(i)
        if key & 7 not in (0, 2):
            raise ValueError("Unexpected field in the model file")
        value, body = varint(i)
        i = body + value if key & 7 == 2 else body
        yield key >> 3, message[body:i] if key & 7 == 2 else value, message[start:i]


def _field(number: int, content: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(content)) + content


BLOCK = 128


def to_8_bits(model: bytes) -> bytes:
    """An ONNX model with the constant matrix of every MatMul in 8 bits, multiplied in integers (MatMulNBits of ONNX
    Runtime). Each 128 weights have a scale of their own, so the answers stay practically the same. It needs half
    the memory and half the processor time of 32-bit numbers."""
    import numpy as np

    def tensor(name: bytes, kind: int, array) -> bytes:  # TensorProto: 1 is float, 2 is uint8
        shape = b"".join(b"\x08" + _varint(size) for size in array.shape)
        return _field(5, shape + b"\x10" + _varint(kind) + _field(8, name) + _field(9, array.tobytes()))

    def integer(name: bytes, value: int) -> bytes:  # AttributeProto
        return _field(5, _field(1, name) + b"\x18" + _varint(value) + b"\xa0\x01\x02")

    view = memoryview(model)
    graph = next(content for number, content, _ in _fields(view) if number == 7)
    parts = list(_fields(graph))
    matrices = {}  # name -> shape and numbers of each two-dimensional float tensor
    for number, content, _ in parts:
        if number == 5:
            fields = [(key, value) for key, value, _ in _fields(content)]
            shape, kind = [value for key, value in fields if key == 1], next(value for key, value in fields if key == 2)
            if kind == 1 and len(shape) == 2:
                matrices[bytes(next(value for key, value in fields if key == 8))] = shape, next(value for key, value in fields if key == 9)

    nodes, tensors, replaced = [], [], set()
    for number, content, whole in parts:
        if number != 1:
            continue
        fields = [(key, value) for key, value, _ in _fields(content)]
        inputs = [bytes(value) for key, value in fields if key == 1]
        if next(value for key, value in fields if key == 4) != b"MatMul" or inputs[1] not in matrices:
            nodes.append(whole)
            continue
        name, ((rows, columns), data) = inputs[1], matrices[inputs[1]]
        if name not in replaced:
            replaced.add(name)
            weights = np.frombuffer(data, dtype="<f4").reshape(rows, columns).T
            blocks = -(-rows // BLOCK)
            weights = np.pad(weights, ((0, 0), (0, blocks * BLOCK - rows))).reshape(columns, blocks, BLOCK)
            low, high = np.minimum(weights.min(axis=2), 0), np.maximum(weights.max(axis=2), 0)
            scale = (high - low) / np.float32(255)
            scale[scale == 0] = 1
            zero = np.rint(-low / scale)
            numbers = np.clip(np.rint(weights / scale[..., None]) + zero[..., None], 0, 255).astype(np.uint8)
            tensors += [tensor(name + b"_8", 2, numbers), tensor(name + b"_scale", 1, scale.reshape(-1)),
                        tensor(name + b"_zero", 2, zero.astype(np.uint8).reshape(-1))]
        nodes.append(_field(1, b"".join([
            *(_field(1, value) for value in (inputs[0], name + b"_8", name + b"_scale", name + b"_zero")),
            *(_field(key, value) for key, value in fields if key in (2, 3)),  # its outputs and its name
            _field(4, b"MatMulNBits"), *(integer(*pair) for pair in ((b"K", rows), (b"N", columns), (b"bits", 8), (b"block_size", BLOCK), (b"accuracy_level", 4))),
            _field(7, b"com.microsoft"),
        ])))
    kept = [whole for number, content, whole in parts if number != 1
            and not (number == 5 and next(bytes(value) for key, value, _ in _fields(content) if key == 8) in replaced)]
    graph = b"".join([*nodes, *kept, *tensors])
    header = [whole for number, content, whole in _fields(view) if number != 7
              and not (number == 8 and any(key == 1 and value == b"com.microsoft" for key, value, _ in _fields(content)))]
    return b"".join([*header, _field(8, _field(1, b"com.microsoft") + b"\x10\x01"), _field(7, graph)])


def verify(directory: Path) -> None:
    """Raise ValueError unless the directory holds exactly the reviewed files."""
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
        raise ValueError("Expected the absolute path of a directory with the local text models")
    for name, digest in FILES.items():
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing or unsafe file of the local text models")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError("A file of the local text models is not the reviewed one")


def fetch(directory: Path) -> None:
    def check(content: bytes, digest: str) -> None:
        if (found := hashlib.sha256(content).hexdigest()) != digest:
            raise SystemExit(f"{name}: SHA-256 {found} is not the reviewed {digest}")

    directory.mkdir(parents=True, exist_ok=True)
    for name, (address, published) in SOURCES.items():
        path, part = directory / name, directory / f"{name}.part"
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == FILES[name]:
            continue
        print(f"{name}: downloading", flush=True)
        with urllib.request.urlopen(f"https://huggingface.co/{address}", timeout=60) as answer:
            content = answer.read()
        check(content, published)
        if FILES[name] != published:
            content = to_8_bits(content)
            check(content, FILES[name])
        part.write_bytes(content)
        os.replace(part, path)
    verify(directory.resolve())
    print(f"The local text models are in {directory.resolve()}")


if __name__ == "__main__":
    fetch(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DIRECTORY)
