"""
Minting award store using Pinata/IPFS for persistent tracking.

Ensures idempotency by tracking award attempts and preventing duplicate mints
for the same wallet address and billing period. Mirrors the TypeScript
lib/minting/award-store.ts implementation but uses Pinata instead of Postgres.
"""

import json
import os
from typing import Optional, TypedDict, List
from pinata import PNT_JWT, PNT_BASE_URL, PNT_UPLOADS_BASE_URL
from secure_openai_client import SecureHTTPXClient
from utils import now, dbg


class TokenAwardRecord(TypedDict):
    """Structure of a token award record."""
    wallet_address: str
    period_end: int  # milliseconds
    tier: str  # 'basic' or 'pro'
    request_id: str
    status: str  # 'pending', 'awarded', or 'failed'
    nft_tx_hash: Optional[str]
    token_tx_hash: Optional[str]
    error_message: Optional[str]
    created_at: int
    updated_at: int


def _get_award_file_name(wallet_address: str, period_end: int) -> str:
    """
    Generate standardized file name for award records.
    
    Args:
        wallet_address: Ethereum wallet address
        period_end: Subscription period end timestamp in milliseconds
        
    Returns:
        File name in format: token-award-{address_lower}-{period_end}.json
    """
    return f"token-award-{wallet_address.lower()}-{period_end}.json"


def _upload_to_pinata(file_name: str, content: dict) -> Optional[str]:
    """
    Upload JSON content to Pinata.
    
    Args:
        file_name: Name for the file
        content: Dictionary to store as JSON
        
    Returns:
        CID of uploaded file, or None on error
    """
    if not PNT_JWT:
        dbg("⚠️ PNT_JWT not configured, award store disabled")
        return None
    
    try:
        client = SecureHTTPXClient()
        
        # Prepare JSON data
        json_bytes = json.dumps(content).encode('utf-8')
        
        # Upload to Pinata
        response = client.post(
            f"{PNT_UPLOADS_BASE_URL}/files",
            headers={
                "Authorization": f"Bearer {PNT_JWT}",
            },
            files={
                "file": (file_name, json_bytes, "application/json")
            },
            data={
                "name": file_name,
                "group": "token-awards"
            }
        )
        
        if response.status_code in (200, 201):
            result = response.json()
            return result.get('data', {}).get('cid')
        else:
            dbg(f"⚠️ Pinata upload failed: {response.status_code}", response.text)
            return None
            
    except Exception as e:
        dbg(f"⚠️ Error uploading to Pinata: {e}")
        return None


def _get_award_file_from_pinata(wallet_address: str, period_end: int) -> Optional[dict]:
    """
    Get existing award file from Pinata by searching for the file name.
    
    Args:
        wallet_address: Ethereum wallet address
        period_end: Subscription period end timestamp in milliseconds
        
    Returns:
        Pinata file metadata dict or None if not found
    """
    if not PNT_JWT:
        return None
    
    file_name = _get_award_file_name(wallet_address, period_end)
    
    try:
        client = SecureHTTPXClient()
        
        # Search for file by name
        response = client.get(
            f"{PNT_BASE_URL}/files",
            headers={
                "Authorization": f"Bearer {PNT_JWT}",
            },
            params={
                "name": file_name,
                "limit": 1
            }
        )
        
        if response.status_code == 200:
            result = response.json()
            files = result.get('data', {}).get('files', [])
            if files and len(files) > 0:
                return files[0]
        
        return None
        
    except Exception as e:
        dbg(f"⚠️ Error fetching from Pinata: {e}")
        return None


def _get_json_from_pinata_cid(cid: str) -> Optional[dict]:
    """
    Fetch and parse JSON content from Pinata CID.
    
    Args:
        cid: Content identifier from Pinata
        
    Returns:
        Parsed JSON dictionary or None on error
    """
    if not cid:
        return None
    
    gateway_host = os.environ.get("PNT_GATEWAY_HOST")
    if not gateway_host:
        dbg("⚠️ PNT_GATEWAY_HOST not configured")
        return None
    
    try:
        client = SecureHTTPXClient()
        url = f"https://{gateway_host}/files/{cid}"
        
        response = client.get(url, headers={"Accept": "application/json"})
        
        if response.status_code == 200:
            return response.json()
        else:
            dbg(f"⚠️ Failed to fetch CID {cid}: {response.status_code}")
            return None
            
    except Exception as e:
        dbg(f"⚠️ Error fetching CID {cid}: {e}")
        return None


def try_acquire_token_award(
    wallet_address: str,
    period_end: int,
    tier: str,
    request_id: str
) -> bool:
    """
    Try to acquire exclusive lock for token award.
    
    This ensures idempotency - only one award per (wallet_address, period_end) tuple.
    If an award record already exists, returns True only if the request_id matches
    (allowing retries of the same request).
    
    Args:
        wallet_address: Ethereum wallet address
        period_end: Subscription period end timestamp in milliseconds
        tier: Subscription tier ('basic' or 'pro')
        request_id: Unique identifier for this award attempt
        
    Returns:
        True if award can proceed (either newly created or matching request_id),
        False if already awarded or different request_id
    """
    # Check if award already exists
    existing_file = _get_award_file_from_pinata(wallet_address, period_end)
    
    if existing_file:
        # Award record exists, check if it matches our request_id
        cid = existing_file.get('cid')
        if cid:
            existing_record = _get_json_from_pinata_cid(cid)
            if existing_record:
                # If request_id matches, allow (idempotent retry)
                if existing_record.get('request_id') == request_id:
                    dbg(f"✅ Award request matches existing record: {request_id}")
                    return True
                else:
                    dbg(f"❌ Award already exists with different request_id")
                    return False
    
    # Create new award record
    now_ms = now()
    award_record: TokenAwardRecord = {
        'wallet_address': wallet_address.lower(),
        'period_end': period_end,
        'tier': tier,
        'request_id': request_id,
        'status': 'pending',
        'nft_tx_hash': None,
        'token_tx_hash': None,
        'error_message': None,
        'created_at': now_ms,
        'updated_at': now_ms
    }
    
    file_name = _get_award_file_name(wallet_address, period_end)
    cid = _upload_to_pinata(file_name, award_record)
    
    if cid:
        dbg(f"✅ Created new award record: {file_name} (CID: {cid})")
        return True
    else:
        dbg(f"⚠️ Failed to create award record")
        return False


def mark_token_award_success(
    wallet_address: str,
    period_end: int,
    nft_tx_hash: Optional[str],
    token_tx_hash: str
) -> None:
    """
    Mark token award as successfully completed.
    
    Updates the award record status to 'awarded' and stores transaction hashes.
    
    Args:
        wallet_address: Ethereum wallet address
        period_end: Subscription period end timestamp in milliseconds
        nft_tx_hash: Transaction hash for NFT mint (None if no NFT)
        token_tx_hash: Transaction hash for token transfer
    """
    # Get existing record
    existing_file = _get_award_file_from_pinata(wallet_address, period_end)
    if not existing_file:
        dbg(f"⚠️ Cannot mark success - award record not found")
        return
    
    cid = existing_file.get('cid')
    if not cid:
        return
    
    existing_record = _get_json_from_pinata_cid(cid)
    if not existing_record:
        return
    
    # Update record
    existing_record['status'] = 'awarded'
    existing_record['nft_tx_hash'] = nft_tx_hash
    existing_record['token_tx_hash'] = token_tx_hash
    existing_record['updated_at'] = now()
    
    # Upload updated record
    file_name = _get_award_file_name(wallet_address, period_end)
    new_cid = _upload_to_pinata(file_name, existing_record)
    
    if new_cid:
        dbg(f"✅ Marked award as successful: {file_name}")
    else:
        dbg(f"⚠️ Failed to update award record")


def mark_token_award_failed(
    wallet_address: str,
    period_end: int,
    error_message: str
) -> None:
    """
    Mark token award as failed.
    
    Updates the award record status to 'failed' and stores error message.
    
    Args:
        wallet_address: Ethereum wallet address
        period_end: Subscription period end timestamp in milliseconds
        error_message: Error description for debugging
    """
    # Get existing record
    existing_file = _get_award_file_from_pinata(wallet_address, period_end)
    if not existing_file:
        dbg(f"⚠️ Cannot mark failed - award record not found")
        return
    
    cid = existing_file.get('cid')
    if not cid:
        return
    
    existing_record = _get_json_from_pinata_cid(cid)
    if not existing_record:
        return
    
    # Update record
    existing_record['status'] = 'failed'
    existing_record['error_message'] = error_message
    existing_record['updated_at'] = now()
    
    # Upload updated record
    file_name = _get_award_file_name(wallet_address, period_end)
    new_cid = _upload_to_pinata(file_name, existing_record)
    
    if new_cid:
        dbg(f"⚠️ Marked award as failed: {file_name}")
    else:
        dbg(f"⚠️ Failed to update award record")


def get_award_status(wallet_address: str, period_end: int) -> Optional[TokenAwardRecord]:
    """
    Get award status for a specific wallet and period.
    
    Args:
        wallet_address: Ethereum wallet address
        period_end: Subscription period end timestamp in milliseconds
        
    Returns:
        Award record dictionary or None if not found
    """
    existing_file = _get_award_file_from_pinata(wallet_address, period_end)
    if not existing_file:
        return None
    
    cid = existing_file.get('cid')
    if not cid:
        return None
    
    return _get_json_from_pinata_cid(cid)


def get_all_awards_for_wallet(wallet_address: str) -> List[TokenAwardRecord]:
    """
    Get all award records for a wallet address.
    
    Args:
        wallet_address: Ethereum wallet address
        
    Returns:
        List of award records
    """
    if not PNT_JWT:
        return []
    
    try:
        client = SecureHTTPXClient()
        
        # Search for all files matching the wallet prefix
        prefix = f"token-award-{wallet_address.lower()}-"
        
        response = client.get(
            f"{PNT_BASE_URL}/files",
            headers={
                "Authorization": f"Bearer {PNT_JWT}",
            },
            params={
                "name": prefix,
                "limit": 100  # Reasonable limit for one wallet's history
            }
        )
        
        if response.status_code != 200:
            return []
        
        result = response.json()
        files = result.get('data', {}).get('files', [])
        
        awards = []
        for file in files:
            cid = file.get('cid')
            if cid:
                record = _get_json_from_pinata_cid(cid)
                if record:
                    awards.append(record)
        
        return awards
        
    except Exception as e:
        dbg(f"⚠️ Error fetching awards for wallet: {e}")
        return []

