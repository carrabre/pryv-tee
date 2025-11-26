import hashlib
from web3.auto import w3
from eth_account.messages import encode_defunct
from utils import DEBUG_LOGS_ENABLED


def verify_signature(message: str, signature: str, claimed_address: str) -> bool:
    # Step 1: Encode message the same way it was signed (EIP-191 personal sign)
    encoded_msg = encode_defunct(text=message)

    # Step 2: Recover the address from the signature
    try:
        recovered_address = w3.eth.account.recover_message(
            encoded_msg,
            signature=signature,
        )
    except Exception as e:
        if DEBUG_LOGS_ENABLED:
            print(f"[CRYPTO] Signature recovery failed: {type(e).__name__}: {e}")
            print(f"[CRYPTO] Signature length: {len(signature)}")
            print(f"[CRYPTO] Message: {message}")
        return False

    # Step 3: Compare (normalize both addresses to lowercase)
    match = recovered_address.lower() == claimed_address.lower()
    if not match and DEBUG_LOGS_ENABLED:
        print(f"[CRYPTO] Address mismatch: recovered={recovered_address}, claimed={claimed_address}")
    return match


def salt_wallet_address(
    wallet_address: str,
    salt="pryv-user-hash-salt-08ma2480mac28",
) -> str:
    return hashlib.sha256((salt + wallet_address.lower()).encode()).hexdigest()
