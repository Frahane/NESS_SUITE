import pytest

from nch_xpub_vectors import (
    DEFAULT_WALLET_RECEIVING_ADDRESSES,
    XPubVectorConfigurationError,
    get_wallet_receiving_addresses,
)


def test_empty_dotenv_vector_overrides_use_pinned_project_wallet_references():
    vectors, source = get_wallet_receiving_addresses({
        "NCH_XPUB_VECTOR_0": "",
        "NCH_XPUB_VECTOR_1": "",
        "NCH_XPUB_VECTOR_2": "",
    })
    assert vectors == DEFAULT_WALLET_RECEIVING_ADDRESSES
    assert source == "built-in-project-references"


def test_dotenv_vectors_override_all_three_wallet_receive_references():
    custom = ("address-reference-test-0", "address-reference-test-1", "address-reference-test-2")
    vectors, source = get_wallet_receiving_addresses({
        f"NCH_XPUB_VECTOR_{index}": value for index, value in enumerate(custom)
    })
    assert vectors == custom
    assert source == "dotenv-overrides"


def test_partial_dotenv_vectors_fail_closed_instead_of_mixing_wallets():
    with pytest.raises(XPubVectorConfigurationError, match="Set all three"):
        get_wallet_receiving_addresses({
            "NCH_XPUB_VECTOR_0": "address-reference-test-0",
            "NCH_XPUB_VECTOR_1": "",
            "NCH_XPUB_VECTOR_2": "address-reference-test-2",
        })


def test_duplicate_dotenv_vectors_are_rejected():
    with pytest.raises(XPubVectorConfigurationError, match="must be distinct"):
        get_wallet_receiving_addresses({
            "NCH_XPUB_VECTOR_0": "same-address-reference",
            "NCH_XPUB_VECTOR_1": "same-address-reference",
            "NCH_XPUB_VECTOR_2": "address-reference-test-2",
        })
