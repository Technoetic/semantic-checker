"""Versions and checksums of Apache Jena and the W3C test suite, in one place.

The test workflow downloads exactly these files, `shacl-corpus` and `doctor --coverage` name them, and
tests/test_tool_versions.py compares the documents with them. This module imports nothing.
"""

# https://archive.apache.org/dist/jena/binaries/ keeps every version; the checksum is the published SHA-512.
JENA_VERSION = "6.3.0"
JENA_ARCHIVE_SHA512 = ("05b2bef8bbb89db277ab3132973314fdfe473e1c454637b6e712f7412f4f1e4a6e2a"
                       "261769affb030d521326d4e8459b416df680beb229f0358fc1d9b78a2cbc")

# w3c/data-shapes, committed 2026-12-18. The archive is GitHub's source tarball of this commit
# (https://codeload.github.com/w3c/data-shapes/legacy.tar.gz/<commit>). Should GitHub regenerate its bytes, the
# download fails closed. To pin again: download the archive, check that load_w3c_suite and load_shacl12_suite still
# give W3C_SUITE_SHA256 (shacl_corpus) and SHACL12_SUITE_SHA256 (shacl12_corpus), and only then change these lines.
W3C_COMMIT = "41980211ea54266a7d882ecd82844e99ba3d8bc4"
W3C_ARCHIVE_SHA256 = "55ba256c252e411606dad98da38717a2d8e64fe6e9d0e7302fe76c8b821670b8"

# The Java release of the integration job. The vendor may change, so it is not named here.
CI_JAVA = "21"
