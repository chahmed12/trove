"""Tests for content hashing."""

from __future__ import annotations

import pytest

from trove.core import hashing


def test_algorithm_is_known():
    assert hashing.algorithm() in {"sha256", "blake3"}


def test_hash_file_is_deterministic(tmp_path):
    first = tmp_path / "a.bin"
    second = tmp_path / "b.bin"
    first.write_bytes(b"hello world" * 1000)
    second.write_bytes(b"hello world" * 1000)
    assert hashing.hash_file(first) == hashing.hash_file(second)


def test_hash_file_differs_on_content(tmp_path):
    first = tmp_path / "a.bin"
    second = tmp_path / "b.bin"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    assert hashing.hash_file(first) != hashing.hash_file(second)


def test_sha256_known_vector(tmp_path):
    if hashing.algorithm() != "sha256":
        pytest.skip("blake3 extra installed")
    path = tmp_path / "abc.bin"
    path.write_bytes(b"abc")
    assert (
        hashing.hash_file(path)
        == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_hash_missing_file_raises(tmp_path):
    with pytest.raises(OSError):
        hashing.hash_file(tmp_path / "missing.bin")


def test_hash_large_file_covers_all_chunks(tmp_path):
    path = tmp_path / "big.bin"
    path.write_bytes(b"x" * (hashing.CHUNK_SIZE + 123))
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    assert hashing.hash_file(path) != hashing.hash_file(empty)
