import hashlib
from web3.auto import w3
from eth_account.messages import encode_defunct


def verify_signature(message: str, signature: str, claimed_address: str) -> bool:
    # Step 1: Encode message the same way it was signed (EIP-191 personal sign)
    encoded_msg = encode_defunct(text=message)

    # Step 2: Recover the address from the signature
    try:
        recovered_address = w3.eth.account.recover_message(
            encoded_msg,
            signature=signature,
        )
    except Exception:
        return False

    # Step 3: Compare (normalize both addresses to lowercase)
    return recovered_address.lower() == claimed_address.lower()


def salt_wallet_address(
    wallet_address: str,
    salt="pryv-user-hash-salt-08ma2480mac28",
) -> str:
    return hashlib.sha256((salt + wallet_address.lower()).encode()).hexdigest()
