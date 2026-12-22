from __future__ import annotations

import hashlib
import os
import threading
import time
from typing import Optional

from eth_account.messages import defunct_hash_message, encode_defunct
from eth_abi import encode as abi_encode
from web3 import Web3
from web3.auto import w3

import clerk_auth

_UNIVERSAL_VALIDATOR_BYTECODE = (
    "0x608060405234801561000f575f5ffd5b506040516106fb3803806106fb8339810160"
    "4081905261002e91610559565b5f61003a848484610045565b9050805f526001601ff3"
    "5b5f5f846001600160a01b0316803b806020016040519081016040528181525f908060"
    "200190933c90507f649264926492649264926492649264926492649264926492649264"
    "926492649261009884610470565b036101f9575f606080858060200190518101906100"
    "b591906105ae565b865192955090935091505f03610174575f836001600160a01b0316"
    "836040516100de919061060f565b5f604051808303815f865af19150503d805f811461"
    "0117576040519150601f19603f3d011682016040523d82523d5f602084013e61011c56"
    "5b606091505b50509050806101725760405162461bcd60e51b81526020600482015260"
    "1e60248201527f5369676e617475726556616c696461746f723a206465706c6f796d65"
    "6e74000060448201526064015b60405180910390fd5b505b604051630b135d3f60e11b"
    "808252906001600160a01b038a1690631626ba7e906101a4908b908690600401610625"
    "565b602060405180830381865afa1580156101bf573d5f5f3e3d5ffd5b505050506040"
    "513d601f19601f820116820180604052508101906101e39190610661565b6001600160"
    "e01b03191614945050505050610469565b8051156102e3575f5f866001600160a01b03"
    "16631626ba7e60e01b8787604051602401610227929190610625565b60408051601f19"
    "8184030181529181526020820180516001600160e01b03166001600160e01b03199094"
    "16939093179092529051610265919061060f565b5f60405180830381855afa9150503d"
    "805f811461029d576040519150601f19603f3d011682016040523d82523d5f60208401"
    "3e6102a2565b606091505b50915091508180156102b5575080516020145b156102e057"
    "630b135d3f60e11b6102cb82610688565b6001600160e01b0319161493505050506104"
    "69565b50505b82516041146103475760405162461bcd60e51b81526020600482015260"
    "3a60248201525f5160206106db5f395f51905f5260448201527f3a20696e76616c6964"
    "207369676e6174757265206c656e677468000000000000606482015260840161016956"
    "5b61034f610487565b50602083015160408085015185518693925f9185919081106103"
    "73576103736106c6565b016020015160f81c9050601b811480159061039257508060ff"
    "16601c14155b156103f25760405162461bcd60e51b815260206004820152603b602482"
    "01525f5160206106db5f395f51905f5260448201527f3a20696e76616c696420736967"
    "6e617475726520762076616c756500000000006064820152608401610169565b604080"
    "515f8152602081018083528a905260ff83169181019190915260608101849052608081"
    "018390526001600160a01b038a169060019060a0016020604051602081039080840390"
    "855afa15801561044d573d5f5f3e3d5ffd5b505050602060405103516001600160a01b"
    "031614955050505050505b9392505050565b5f60208251101561047f575f5ffd5b5080"
    "51015190565b6040518060600160405280600390602082028036833750919291505056"
    "5b6001600160a01b03811681146104b9575f5ffd5b50565b634e487b7160e01b5f5260"
    "4160045260245ffd5b5f82601f8301126104df575f5ffd5b81516001600160401b0381"
    "11156104f8576104f86104bc565b604051601f8201601f19908116603f011681016001"
    "600160401b0381118282101715610526576105266104bc565b60405281815283820160"
    "200185101561053d575f5ffd5b8160208501602083015e5f9181016020019190915293"
    "92505050565b5f5f5f6060848603121561056b575f5ffd5b8351610576816104a5565b"
    "6020850151604086015191945092506001600160401b03811115610598575f5ffd5b61"
    "05a4868287016104d0565b9150509250925092565b5f5f5f606084860312156105c057"
    "5f5ffd5b83516105cb816104a5565b60208501519093506001600160401b0381111561"
    "05e6575f5ffd5b6105f2868287016104d0565b60408601519093509050600160016040"
    "1b03811115610598575f5ffd5b5f82518060208501845e5f920191825250919050565b"
    "828152604060208201525f82518060408401528060208501606085015e5f6060828501"
    "01526060601f19601f8301168401019150509392505050565b5f602082840312156106"
    "71575f5ffd5b81516001600160e01b031981168114610469575f5ffd5b805160208201"
    "516001600160e01b03198116919060048210156106bf576001600160e01b0319600483"
    "900360031b81901b82161692505b5050919050565b634e487b7160e01b5f5260326004"
    "5260245ffdfe5369676e617475726556616c696461746f72237265636f766572536967"
    "6e6572"
)
_RPC_WEB3: Optional[Web3] = None
# Anyone can send a signature that does not recover locally, and each one costs calls to the RPC node.
# So a worker runs only a few of these checks at a time, without retries, and remembers addresses that
# have no code. The other threads stay free for everybody else.
_RPC_TIMEOUT_S = 3
_RPC_CHECKS = threading.BoundedSemaphore(3)
_NO_CODE_TTL_S = 300
_NO_CODE_UNTIL: dict[str, float] = {}


def _get_rpc_web3() -> Optional[Web3]:
    global _RPC_WEB3
    if _RPC_WEB3 is not None:
        return _RPC_WEB3
    rpc_url = os.environ.get("RPC_URL")
    if not rpc_url:
        return None
    _RPC_WEB3 = Web3(Web3.HTTPProvider(
        rpc_url, request_kwargs={"timeout": _RPC_TIMEOUT_S}, exception_retry_configuration=None
    ))
    return _RPC_WEB3


def _normalize_signature(signature: str) -> str | None:
    if not isinstance(signature, str) or not signature:
        return None
    if signature.startswith("0x"):
        return signature
    return f"0x{signature}"


def verify_signature(message: str, signature: str, claimed_address: str) -> bool:
    """Raises when a contract wallet's signature cannot be checked now, because too many others are."""
    if isinstance(claimed_address, str) and clerk_auth.is_clerk_credential(signature):
        credential = clerk_auth.split_credential(signature, claimed_address)
        if credential is None:
            return False
        device_signature, devices = credential
        try:
            recovered = w3.eth.account.recover_message(encode_defunct(text=message), signature=device_signature)
        except Exception:
            return False
        return recovered.lower() in devices

    normalized_sig = _normalize_signature(signature)
    if normalized_sig is None or not isinstance(claimed_address, str) or not claimed_address:
        return False

    # Fast local EOA recovery first to avoid blocking RPC calls for standard wallets.
    encoded_msg = encode_defunct(text=message)
    try:
        recovered_address = w3.eth.account.recover_message(
            encoded_msg,
            signature=normalized_sig,
        )
        if recovered_address.lower() == claimed_address.lower():
            return True
    except Exception:
        pass

    # Contract wallets only (EIP-1271, through the universal validator): an address without
    # code is an externally owned account, whose signature must recover locally. This path
    # trusts the RPC endpoint, which the measured runtime configuration pins (RPC_URL).
    rpc_web3 = _get_rpc_web3()
    if rpc_web3 is not None and _NO_CODE_UNTIL.get(claimed_address.lower(), 0.0) <= time.monotonic():
        if not _RPC_CHECKS.acquire(blocking=False):
            raise RuntimeError("too many contract wallet checks at once")
        try:
            checksum_address = rpc_web3.to_checksum_address(claimed_address)
            if not rpc_web3.eth.get_code(checksum_address):
                if len(_NO_CODE_UNTIL) >= 4096:
                    _NO_CODE_UNTIL.clear()
                _NO_CODE_UNTIL[claimed_address.lower()] = time.monotonic() + _NO_CODE_TTL_S
                return False
            message_hash = defunct_hash_message(text=message)
            payload = abi_encode(
                ["address", "bytes32", "bytes"],
                [checksum_address, message_hash, rpc_web3.to_bytes(hexstr=normalized_sig)],
            )
            data = Web3.to_bytes(hexstr=_UNIVERSAL_VALIDATOR_BYTECODE) + payload
            call_result = rpc_web3.eth.call({"data": data})
            return call_result in (b"\x01", (b"\x00" * 31) + b"\x01")
        except Exception:
            return False
        finally:
            _RPC_CHECKS.release()

    return False


def salt_wallet_address(
    wallet_address: str,
    salt: str | None = None,
) -> str:
    if salt is None:
        salt = os.environ.get("WALLET_HASH_SALT")
    if not isinstance(salt, str) or not salt:
        raise RuntimeError("WALLET_HASH_SALT is not configured")
    return hashlib.sha256((salt + wallet_address.lower()).encode()).hexdigest()
