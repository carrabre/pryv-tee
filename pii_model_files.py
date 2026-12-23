#!/usr/bin/env python3
"""The files of the local models: where each comes from, its digest, and a command that gets them.

    python3 pii_model_files.py                   # into pii-models/ next to this file, where the server looks
    python3 pii_model_files.py /opt/pii-models   # into another directory (then set PII_LOCAL_MODEL and PICTURE_MODELS)
    python3 pii_model_files.py --pictures        # only those that read pictures, 105 MB instead of 1 GB

It needs only Python and NumPy, and about 2 GB of memory. A file is used only if its SHA-256 is the one below,
and the server checks all of them again before it reads a text or a picture. To move to a newer release of a model,
change its revision and digests here, and measure again (docs/TEXT_PII_REDACTION_README.md and
docs/IMAGE_PII_REDACTION_README.md)."""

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

# The same for the models that find and read writing in pictures: PP-OCR by PaddlePaddle, Apache-2.0
# Name -> repository, revision, digest of the model, and of the file with the letters it knows
_PICTURES = {
    "finder": ("PP-OCRv6_small_det_onnx", "28fe5895c24fd108c19eb3e8479f4ab385fbfc62",
               "d73e0058b7a8086bbd57f3d10b8bcd4ff95363f67e06e2762b5e814fe9c9410e"),
    "latin-cjk-quick": ("PP-OCRv6_tiny_rec_onnx", "2612ab37152ae0a677521bae4e1e3d4fb4cf7c30",
                        "9ef676d6ed3c88256a2d92c640c44f25b0c40947e111b14b8be8f594091563e6", "66170210bad538e83fff3c4a3867e547d6bf20b50d64b20347c4b913f3034ea1"),
    "latin-cjk": ("PP-OCRv6_small_rec_onnx", "b8f84f0b80c529de40b4fbb3544b84fa7233a513",
                  "5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634", "ab078671bb49f06228eadccd34f1bb501e157f7a047095ffb943ba81512c77d1"),
    "cyrillic": ("cyrillic_PP-OCRv5_mobile_rec_onnx", "2cef88145434beb8afa9dd82d77d799eb1ad7b29",
                 "5371ee1ddaa7983cc62d0818d99e982b6804638c85e4f960d59a574094e172e5", "5c76cc91fa98410178a09f498db10050d0ec1634a660053d3005ab7be581f501"),
    "greek": ("el_PP-OCRv5_mobile_rec_onnx", "8152b89d2ee0e1d4c92decab75fe75e5e3d836b6",
              "2acf17fcaea2bc81b878e311e6263b8885f48bb03796f75f9f30ed3242bbaa6d", "17d85b2fe2d2f24cd4ab07bcbc33e0c126859b956ced36e281dc65e2d0c1f0bf"),
    "arabic": ("arabic_PP-OCRv5_mobile_rec_onnx", "14aaedcd75825982689ecf5cd64ab33ee083215a",
               "799113ebf267fbe742deb99eb36e8d42c9ddc5291ceacf92add41b4d52a59110", "21368419e6c016c31db55d316d59e11c128e1913e6e6fe10287084710043d3a6"),
    "devanagari": ("devanagari_PP-OCRv5_mobile_rec_onnx", "251aec19e36739540d35e2cc943f6aa7503b98e5",
                   "cb789212ce96c69d3e74728ae4309d179281d68cb3945d0616b67cafab41c986", "9bd172dd26440c8ce94d1cde5d5baea6aefdc7cf3c5c8492e0beedef656d4e54"),
    "thai": ("th_PP-OCRv5_mobile_rec_onnx", "1d4adbbafb1034a2fd6618498575b81ea7b69f69",
             "27618be66018f8598ac0a526a593f9f1cebf794e7eded93428e8fb016e537f5f", "f6ba7fefc38ca1ff398ddafa75d67d16e0b3757c4e6c833adffee98a981766c9"),
    "korean": ("korean_PP-OCRv5_mobile_rec_onnx", "5c6f574b8e2230adf4287b33e736d71b9fabd28e",
               "92f0b7785e64fc9090106a241cf4c1eb97472824558272751b88a2a4476d3a08", "f757fa1c40e99edcf27e9cce879b93eb2a51fa46f5ef39095689b8c37dd75998"),
    "tamil": ("ta_PP-OCRv5_mobile_rec_onnx", "0db89798af0d5218fad9ea7ace0557526e9077f1",
              "c6d2b682d2a0ea4cb1fccdba295976f93fd439964d16cdc666cadef531accbee", "88a28f5a1bb30cabe38a0985cb5e6619fa4f0c7c78e57a08274674228c5219a6"),
    "telugu": ("te_PP-OCRv5_mobile_rec_onnx", "f1197c83430241c58c64b0952b3a80366d04eeba",
               "8238bfc46d4cffe720ed6706e3842802467343497428693ff2bfb4e6b3caa36b", "acebbe53f1831bf28ddfed75aedf58225d7aa5d09100c1d5a9140a2a53b137ce"),
}
PICTURE_SOURCES = {
    f"{name}.{kind}": (f"PaddlePaddle/{repository}/resolve/{revision}/inference.{kind}", digest)
    for name, (repository, revision, *digests) in _PICTURES.items() for kind, digest in zip(("onnx", "yml"), digests)
}
PICTURE_FILES = {name: digest for name, (_, digest) in PICTURE_SOURCES.items()}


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


def verify(directory: Path, files: dict[str, str] | None = None) -> None:
    """Raise ValueError unless the directory holds exactly the reviewed files: those of the text models, or others."""
    if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
        raise ValueError("Expected the absolute path of a directory with the local models")
    for name, digest in (FILES if files is None else files).items():
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or unsafe file of the local models: {name}")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError(f"A file of the local models is not the reviewed one: {name}")


def fetch(directory: Path, only_pictures: bool = False) -> None:
    sources, files = (PICTURE_SOURCES, PICTURE_FILES) if only_pictures else (SOURCES | PICTURE_SOURCES, FILES | PICTURE_FILES)

    def check(content: bytes, digest: str) -> None:
        if (found := hashlib.sha256(content).hexdigest()) != digest:
            raise SystemExit(f"{name}: SHA-256 {found} is not the reviewed {digest}")

    directory.mkdir(parents=True, exist_ok=True)
    for name, (address, published) in sources.items():
        path, part = directory / name, directory / f"{name}.part"
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == files[name]:
            continue
        print(f"{name}: downloading", flush=True)
        with urllib.request.urlopen(f"https://huggingface.co/{address}", timeout=60) as answer:
            content = answer.read()
        check(content, published)
        if files[name] != published:
            content = to_8_bits(content)
            check(content, files[name])
        part.write_bytes(content)
        os.replace(part, path)
    verify(directory.resolve(), files)
    print(f"The local models are in {directory.resolve()}")


if __name__ == "__main__":
    directories = [Path(argument) for argument in sys.argv[1:] if argument != "--pictures"]
    fetch(*(directories or [DEFAULT_DIRECTORY]), only_pictures="--pictures" in sys.argv[1:])
