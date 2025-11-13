"""
Minting configuration module.

Loads NFT contract addresses, token IDs, and PRYV token reward amounts from 
environment variables. Mirrors the TypeScript lib/minting/constants.ts implementation.
"""

import os
from typing import TypedDict, Optional


class NftConfig(TypedDict):
    """Configuration for a single NFT tier."""
    address: str
    tokenId: str


class TierNftConfig(TypedDict, total=False):
    """NFT configurations for each subscription tier."""
    basic: Optional[NftConfig]
    pro: Optional[NftConfig]


class PryvAmounts(TypedDict):
    """PRYV token reward amounts per tier."""
    basic: int
    pro: int


class PryvConfig(TypedDict):
    """PRYV token configuration."""
    token_address: Optional[str]
    amounts: PryvAmounts


def _parse_positive_int(value: Optional[str], default: int) -> int:
    """Parse environment variable as positive integer with fallback."""
    if value is None:
        return default
    try:
        parsed = int(value)
        return parsed if parsed > 0 else default
    except (ValueError, TypeError):
        return default


def get_tier_nft_config() -> TierNftConfig:
    """
    Get NFT contract configurations for each tier.
    
    Reads from environment variables:
    - BASIC_NFT_ADDRESS, PRO_NFT_ADDRESS: Per-tier contract addresses
    - BASIC_TOKEN_ID (default "0"), PRO_TOKEN_ID (default "1"): Token IDs
    
    Returns:
        Dictionary with 'basic' and 'pro' keys containing NFT configs
    """
    basic_address = os.environ.get('BASIC_NFT_ADDRESS', '')
    pro_address = os.environ.get('PRO_NFT_ADDRESS', '')
    basic_token_id = os.environ.get('BASIC_TOKEN_ID', '0')
    pro_token_id = os.environ.get('PRO_TOKEN_ID', '1')
    
    config: TierNftConfig = {}
    
    if basic_address:
        config['basic'] = {
            'address': basic_address,
            'tokenId': basic_token_id
        }
    
    if pro_address:
        config['pro'] = {
            'address': pro_address,
            'tokenId': pro_token_id
        }
    
    return config


def get_pryv_config() -> PryvConfig:
    """
    Get PRYV token configuration.
    
    Reads from environment variables:
    - PRYV_TOKEN_ADDRESS: ERC-20 token contract address
    - PRYV_BASIC_AMOUNT (default 1000): Tokens awarded for basic tier
    - PRYV_PRO_AMOUNT (default 5000): Tokens awarded for pro tier
    
    Returns:
        Dictionary with token address and reward amounts per tier
    """
    token_address = os.environ.get('PRYV_TOKEN_ADDRESS') or None
    basic_raw = os.environ.get('PRYV_BASIC_AMOUNT')
    pro_raw = os.environ.get('PRYV_PRO_AMOUNT')
    
    basic_amount = _parse_positive_int(basic_raw, 1000)
    pro_amount = _parse_positive_int(pro_raw, 5000)
    
    return {
        'token_address': token_address,
        'amounts': {
            'basic': basic_amount,
            'pro': pro_amount
        }
    }


def is_minting_configured() -> bool:
    """
    Check if minting is properly configured.
    
    Minting is considered configured if:
    1. At least one tier has an NFT contract configured OR PRYV token is configured
    2. PRYV token address is set
    3. MINTING_ENABLED is not explicitly set to 'false'
    
    Returns:
        True if minting is configured and enabled, False otherwise
    """
    # Check kill switch
    minting_enabled = os.environ.get('MINTING_ENABLED', 'true').lower()
    if minting_enabled == 'false':
        return False
    
    nft_config = get_tier_nft_config()
    pryv_config = get_pryv_config()
    
    # Check if at least one tier has NFT config
    has_tier_config = bool(
        (nft_config.get('basic') and nft_config['basic'].get('address')) or
        (nft_config.get('pro') and nft_config['pro'].get('address'))
    )
    
    # Check if PRYV token is configured
    has_pryv = bool(pryv_config.get('token_address'))
    
    # Both NFT and PRYV token should be configured
    return has_tier_config and has_pryv

