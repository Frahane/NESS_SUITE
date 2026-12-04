"""Regression tests for NESS's dependency-free watch-only BIP32 backend."""

import nch_xpub


def test_xpub_backend_is_standard_library_only():
    status = nch_xpub.xpub_backend_status()
    assert status["ready"] is True
    assert status["backend"] == "python-stdlib-secp256k1"


def test_official_bip32_vector_public_child_derivation():
    # BIP32 test vector 1: public child m/0'/1. This confirms the public
    # CKD operation against the published extended-key result, independently
    # of any package installed in the runtime.
    parent = (
        "xpub68Gmy5EdvgibQVfPdqkBBCHxA5htiqg55crXYuXoQRKfDBFA1WEjWgP6LHhwBZeNK1VTsfTFUHCdrfp1bgwQ9xv5ski8PX9rL2dZXvgGDnw"
    )
    expected = (
        "xpub6ASuArnXKPbfEwhqN6e3mwBcDTgzisQN1wXN9BJcM47sSikHjJf3UFHKkNAWbWMiGj7Wf5uMash7SyYq527Hqck2AxYysAA7xmALppuCkwQ"
    )
    child = nch_xpub._derive_public_node(nch_xpub._parse_extended_key(parent), 1)
    assert nch_xpub._serialize_node(child) == expected


def test_public_child_derivation_rejects_hardened_and_invalid_indexes():
    parent = nch_xpub._parse_extended_key(
        "xpub68Gmy5EdvgibQVfPdqkBBCHxA5htiqg55crXYuXoQRKfDBFA1WEjWgP6LHhwBZeNK1VTsfTFUHCdrfp1bgwQ9xv5ski8PX9rL2dZXvgGDnw"
    )
    for index in (-1, 0x80000000, True, 2**32):
        try:
            nch_xpub._derive_public_node(parent, index)
        except nch_xpub.XPubError:
            pass
        else:
            raise AssertionError(f"index unexpectedly accepted: {index!r}")
