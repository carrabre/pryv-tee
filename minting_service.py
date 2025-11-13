"""
Minting service for NFT claims and PRYV token transfers.

Orchestrates the full minting flow when users subscribe, including:
- Minting tier-specific ERC-1155 NFTs
- Transferring PRYV ERC-20 reward tokens
- Award tracking for idempotency

Mirrors the TypeScript app/(chat)/api/mint/award/route.ts implementation.
"""

from decimal import Decimal
from typing import Optional, TypedDict
from web3 import Web3

from blockchain_client import get_web3_client, get_signer_account, get_chain_id
from contract_abis import DROP1155_CLAIM_ABI, ERC20_ABI, NATIVE_CURRENCY_ADDRESS, ZERO_ADDRESS
from minting_config import get_tier_nft_config, get_pryv_config
from minting_award_store import (
    try_acquire_token_award,
    mark_token_award_success,
    mark_token_award_failed
)
from plans import get_plan_by_id
from utils import dbg


def _get_raw_transaction_bytes(signed_tx) -> bytes:
    """
    Web3 v7 renamed SignedTransaction.rawTransaction -> raw_transaction.

    Support both attribute names so we stay compatible with older clients.
    """
    raw_tx = getattr(signed_tx, 'rawTransaction', None)
    if raw_tx is None:
        raw_tx = getattr(signed_tx, 'raw_transaction', None)
    if raw_tx is None:
        raise AttributeError("SignedTransaction missing raw transaction bytes")
    return raw_tx


class MintResult(TypedDict):
    """Result of minting operation."""
    success: bool
    nft_tx_hash: Optional[str]
    token_tx_hash: Optional[str]
    tx_hashes: list[str]
    error: Optional[str]


def get_tier_from_subscription(subscription_details: dict) -> str:
    """
    Extract subscription tier from Stripe subscription details.
    
    Args:
        subscription_details: Stripe subscription object
        
    Returns:
        Tier string ('basic' or 'pro'), defaults to 'basic'
    """
    # Try to get plan ID from various locations in the subscription object
    plan_id = None
    
    # Direct plan.id
    if 'plan' in subscription_details and isinstance(subscription_details['plan'], dict):
        plan_id = subscription_details['plan'].get('id')
    
    # From items.data[0].price.id
    if not plan_id and 'items' in subscription_details:
        items = subscription_details.get('items', {})
        if isinstance(items, dict):
            data = items.get('data', [])
            if data and len(data) > 0 and isinstance(data[0], dict):
                price = data[0].get('price', {})
                if isinstance(price, dict):
                    plan_id = price.get('id')
    
    # Look up tier from plan configuration
    if plan_id:
        plan = get_plan_by_id(plan_id)
        if plan:
            tier = plan.get('tier')
            if tier in ['basic', 'pro']:
                return tier
    
    # Default to basic
    return 'basic'


def mint_tier_nft(wallet_address: str, tier: str) -> Optional[str]:
    """
    Mint tier-specific ERC-1155 NFT.
    
    Args:
        wallet_address: Recipient Ethereum address
        tier: Subscription tier ('basic' or 'pro')
        
    Returns:
        Transaction hash if successful, None if NFT not configured for tier
        
    Raises:
        Exception: If minting transaction fails
    """
    nft_config = get_tier_nft_config()
    tier_nft = nft_config.get(tier)
    
    if not tier_nft or not tier_nft.get('address'):
        dbg(f"ℹ️ No NFT configured for {tier} tier")
        return None
    
    w3 = get_web3_client()
    signer = get_signer_account()
    chain_id = get_chain_id()
    
    nft_address = Web3.to_checksum_address(tier_nft['address'])
    token_id = int(tier_nft.get('tokenId', '0'))
    
    # Create contract instance
    contract = w3.eth.contract(address=nft_address, abi=DROP1155_CLAIM_ABI)
    
    # Prepare claim parameters
    # claim(receiver, tokenId, quantity, currency, pricePerToken, allowlistProof, data)
    receiver = Web3.to_checksum_address(wallet_address)
    quantity = 1
    currency = Web3.to_checksum_address(NATIVE_CURRENCY_ADDRESS)
    price_per_token = 0
    
    # Empty allowlist proof for open claims: (proof[], quantityLimit, pricePerToken, currency)
    allowlist_proof = (
        [],  # proof (empty bytes32[] for no allowlist)
        0,   # quantityLimitPerWallet
        0,   # pricePerToken
        currency  # must match main currency arg even for free claims
    )
    
    data = b''  # empty bytes
    
    dbg(f"🎨 Minting NFT for {tier} tier to {receiver}")
    dbg(f"   Contract: {nft_address}, Token ID: {token_id}")
    
    # Build transaction
    tx = contract.functions.claim(
        receiver,
        token_id,
        quantity,
        currency,
        price_per_token,
        allowlist_proof,
        data
    ).build_transaction({
        'from': signer.address,
        'nonce': w3.eth.get_transaction_count(signer.address),
        'chainId': chain_id,
        'gas': 500000,  # Conservative gas limit
        'gasPrice': w3.eth.gas_price
    })
    
    # Sign and send transaction
    signed_tx = signer.sign_transaction(tx)
    raw_tx = _get_raw_transaction_bytes(signed_tx)
    tx_hash = w3.eth.send_raw_transaction(raw_tx)
    
    dbg(f"📤 NFT mint transaction sent: {tx_hash.hex()}")
    
    # Wait for transaction receipt
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
    
    if receipt['status'] == 1:
        dbg(f"✅ NFT minted successfully: {tx_hash.hex()}")
        return tx_hash.hex()
    else:
        raise Exception(f"NFT mint transaction failed: {tx_hash.hex()}")


def transfer_pryv_tokens(wallet_address: str, tier: str) -> str:
    """
    Transfer PRYV ERC-20 tokens as subscription reward.
    
    Args:
        wallet_address: Recipient Ethereum address
        tier: Subscription tier ('basic' or 'pro')
        
    Returns:
        Transaction hash
        
    Raises:
        Exception: If transfer fails or PRYV token not configured
    """
    pryv_config = get_pryv_config()
    token_address = pryv_config.get('token_address')
    
    if not token_address:
        raise Exception("PRYV token address not configured")
    
    amounts = pryv_config.get('amounts', {})
    human_amount = amounts.get(tier, amounts.get('basic', 1000))
    
    w3 = get_web3_client()
    signer = get_signer_account()
    chain_id = get_chain_id()
    
    token_address_checksum = Web3.to_checksum_address(token_address)
    recipient = Web3.to_checksum_address(wallet_address)
    
    # Create token contract instance
    token_contract = w3.eth.contract(address=token_address_checksum, abi=ERC20_ABI)
    
    # Read token decimals
    decimals = token_contract.functions.decimals().call()
    
    # Calculate amount with decimals
    amount = int(Decimal(human_amount) * (10 ** decimals))
    
    dbg(f"💰 Transferring {human_amount} PRYV tokens ({amount} with {decimals} decimals)")
    dbg(f"   To: {recipient}, Token: {token_address_checksum}")
    
    # Build transfer transaction
    tx = token_contract.functions.transfer(
        recipient,
        amount
    ).build_transaction({
        'from': signer.address,
        'nonce': w3.eth.get_transaction_count(signer.address),
        'chainId': chain_id,
        'gas': 100000,  # Conservative gas limit for ERC-20 transfer
        'gasPrice': w3.eth.gas_price
    })
    
    # Sign and send transaction
    signed_tx = signer.sign_transaction(tx)
    raw_tx = _get_raw_transaction_bytes(signed_tx)
    tx_hash = w3.eth.send_raw_transaction(raw_tx)
    
    dbg(f"📤 Token transfer transaction sent: {tx_hash.hex()}")
    
    # Wait for transaction receipt
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
    
    if receipt['status'] == 1:
        dbg(f"✅ Tokens transferred successfully: {tx_hash.hex()}")
        return tx_hash.hex()
    else:
        raise Exception(f"Token transfer failed: {tx_hash.hex()}")


def process_subscription_award(
    wallet_address: str,
    tier: str,
    period_end: int,
    subscription_id: str
) -> MintResult:
    """
    Process full subscription award: NFT mint + token transfer.
    
    This is the main entry point called from the Stripe webhook handler.
    Ensures idempotency via award store and handles both NFT and token distribution.
    
    Args:
        wallet_address: Subscriber's Ethereum address (user_id)
        tier: Subscription tier ('basic' or 'pro')
        period_end: Subscription period end timestamp in milliseconds
        subscription_id: Stripe subscription ID
        
    Returns:
        MintResult with success status and transaction hashes
        
    Raises:
        Exception: If critical errors occur (logged to award store)
    """
    # Generate unique request ID for this award
    request_id = f"award-{subscription_id}-{period_end}"
    
    dbg(f"🎁 Processing subscription award for {wallet_address}")
    dbg(f"   Tier: {tier}, Period End: {period_end}, Request ID: {request_id}")
    
    # Try to acquire award lock (idempotency check)
    acquired = try_acquire_token_award(
        wallet_address=wallet_address,
        period_end=period_end,
        tier=tier,
        request_id=request_id
    )
    
    if not acquired:
        dbg(f"⏭️ Award already processed or conflict detected")
        return {
            'success': False,
            'nft_tx_hash': None,
            'token_tx_hash': None,
            'tx_hashes': [],
            'error': 'Award already processed'
        }
    
    nft_tx_hash: Optional[str] = None
    token_tx_hash: Optional[str] = None
    tx_hashes: list[str] = []
    
    try:
        # Step 1: Try to mint NFT (optional, may not be configured)
        try:
            nft_tx_hash = mint_tier_nft(wallet_address, tier)
            if nft_tx_hash:
                tx_hashes.append(nft_tx_hash)
        except Exception as nft_error:
            # NFT minting is optional, log but continue
            dbg(f"⚠️ NFT minting failed (continuing): {nft_error}")
        
        # Step 2: Transfer PRYV tokens (required)
        token_tx_hash = transfer_pryv_tokens(wallet_address, tier)
        tx_hashes.append(token_tx_hash)
        
        # Step 3: Mark award as successful
        mark_token_award_success(
            wallet_address=wallet_address,
            period_end=period_end,
            nft_tx_hash=nft_tx_hash,
            token_tx_hash=token_tx_hash
        )
        
        dbg(f"✅ Award completed successfully")
        dbg(f"   NFT TX: {nft_tx_hash or 'N/A'}")
        dbg(f"   Token TX: {token_tx_hash}")
        
        return {
            'success': True,
            'nft_tx_hash': nft_tx_hash,
            'token_tx_hash': token_tx_hash,
            'tx_hashes': tx_hashes,
            'error': None
        }
        
    except Exception as e:
        # Mark award as failed for debugging
        error_msg = str(e)
        dbg(f"❌ Award processing failed: {error_msg}")
        
        mark_token_award_failed(
            wallet_address=wallet_address,
            period_end=period_end,
            error_message=error_msg
        )
        
        # Re-raise to let webhook handler log to Pinata
        raise
