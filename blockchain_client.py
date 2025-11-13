"""
Blockchain client utilities for Web3 interactions.

Provides cached Web3 client and signer account instances for AppChain.
Mirrors the TypeScript lib/viem/client.ts implementation.
"""

import os
from typing import Optional
from web3 import Web3
from eth_account import Account
from eth_account.signers.local import LocalAccount


# Global caches for client instances
_cached_web3_client: Optional[Web3] = None
_cached_signer_account: Optional[LocalAccount] = None


def get_web3_client() -> Web3:
    """
    Get cached Web3 client instance configured for AppChain.
    
    Reads from environment variables:
    - RPC_URL: HTTP RPC endpoint URL
    - CHAIN_ID: Blockchain network ID (default 466 for AppChain)
    
    Returns:
        Configured Web3 instance
        
    Raises:
        ValueError: If RPC_URL is not set
    """
    global _cached_web3_client
    
    if _cached_web3_client is not None:
        return _cached_web3_client
    
    rpc_url = os.environ.get('RPC_URL')
    if not rpc_url:
        raise ValueError('RPC_URL environment variable is required')
    
    # Create Web3 instance with HTTP provider
    _cached_web3_client = Web3(Web3.HTTPProvider(rpc_url))
    
    # Verify connection
    if not _cached_web3_client.is_connected():
        raise ConnectionError(f'Failed to connect to RPC at {rpc_url}')
    
    return _cached_web3_client


def get_chain_id() -> int:
    """
    Get blockchain chain ID from environment.
    
    Returns:
        Chain ID as integer (default 466 for AppChain)
    """
    chain_id_raw = os.environ.get('CHAIN_ID', '466')
    
    # Handle hex format (0x...)
    if chain_id_raw.startswith('0x'):
        return int(chain_id_raw, 16)
    
    # Handle decimal format
    try:
        return int(chain_id_raw)
    except (ValueError, TypeError):
        return 466  # AppChain default


def get_signer_account() -> LocalAccount:
    """
    Get cached signer account from private key.
    
    The signer account is used to sign and send blockchain transactions
    for minting NFTs and transferring PRYV tokens.
    
    Reads from environment variables:
    - SIGNER_PRIVATE_KEY: Private key in hex format (with or without 0x prefix)
    
    Returns:
        LocalAccount instance for signing transactions
        
    Raises:
        ValueError: If SIGNER_PRIVATE_KEY is not set or invalid
    """
    global _cached_signer_account
    
    if _cached_signer_account is not None:
        return _cached_signer_account
    
    private_key = os.environ.get('SIGNER_PRIVATE_KEY')
    if not private_key:
        raise ValueError('SIGNER_PRIVATE_KEY environment variable is required')
    
    # Ensure private key has 0x prefix
    if not private_key.startswith('0x'):
        private_key = '0x' + private_key
    
    try:
        _cached_signer_account = Account.from_key(private_key)
    except Exception as e:
        raise ValueError(f'Invalid SIGNER_PRIVATE_KEY: {e}')
    
    return _cached_signer_account


def reset_cached_clients():
    """
    Reset cached clients (useful for testing).
    
    This function clears the global caches, forcing new instances
    to be created on the next call to get_web3_client() or get_signer_account().
    """
    global _cached_web3_client, _cached_signer_account
    _cached_web3_client = None
    _cached_signer_account = None

