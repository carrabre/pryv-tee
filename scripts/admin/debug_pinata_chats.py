#!/usr/bin/env python3
"""
Debug script to understand what's stored in Pinata and why queries might not be matching.
"""
import sys
import json
from pathlib import Path
from dotenv import load_dotenv

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

# Load environment variables BEFORE importing app
load_dotenv()

from app import create_app
from pinata import pinata_httpx, PNT_BASE_URL, PNT_NETWORK
from crypto_functions import salt_wallet_address

app = create_app()

def debug_pinata_storage(target_wallet: str = None):
    """Debug what's actually stored in Pinata."""
    with app.app_context():
        print("=" * 80)
        print("🔍 PINATA STORAGE DIAGNOSTIC")
        print("=" * 80)
        
        # Check configured groups
        print("\n📦 Configured Groups:")
        print("-" * 80)
        groups = {
            "PNT_CHATS_GROUP_ID": app.config.get("PNT_CHATS_GROUP_ID"),
            "PNT_CHAT_HISTORIES_GROUP_ID": app.config.get("PNT_CHAT_HISTORIES_GROUP_ID"),
            "PNT_USER_SUBSCRIPTIONS_GROUP_ID": app.config.get("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
            "PNT_USERS": app.config.get("PNT_USERS"),
            "PNT_ERROR_LOGS": app.config.get("PNT_ERROR_LOGS"),
        }
        
        for name, group_id in groups.items():
            print(f"  {name}: {group_id or 'NOT SET'}")
        
        # If target wallet provided, show its hash
        if target_wallet:
            hashed = salt_wallet_address(target_wallet)
            print(f"\n🔑 Target Wallet Analysis:")
            print(f"  Raw: {target_wallet}")
            print(f"  Hashed: {hashed}")
        
        # Query each group
        for group_name, group_id in groups.items():
            if not group_id:
                continue
                
            print(f"\n{'=' * 80}")
            print(f"📂 Group: {group_name} ({group_id})")
            print("=" * 80)
            
            try:
                res = pinata_httpx.get(
                    f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
                    params={
                        "group": group_id,
                        "limit": 100,
                        "order": "DESC",
                    },
                )
                
                if res.status_code != 200:
                    print(f"  ❌ Error: HTTP {res.status_code}")
                    continue
                
                data = res.json()
                files = data.get("data", {}).get("files", [])
                
                print(f"  📊 Total files: {len(files)}")
                
                if not files:
                    print("  📭 No files in this group")
                    continue
                
                # Analyze keyvalues to understand user_id format
                user_ids_found = set()
                keyvalue_formats = {}
                
                for file in files[:20]:  # Sample first 20
                    keyvalues = file.get("keyvalues", {})
                    
                    if "user_id" in keyvalues:
                        user_id = keyvalues["user_id"]
                        user_ids_found.add(user_id)
                        
                        # Determine format
                        if user_id.startswith("0x") and len(user_id) == 42:
                            format_type = "raw_wallet"
                        elif len(user_id) == 64 and not user_id.startswith("0x"):
                            format_type = "hashed"
                        else:
                            format_type = f"other_{len(user_id)}"
                        
                        keyvalue_formats[format_type] = keyvalue_formats.get(format_type, 0) + 1
                
                print(f"\n  📋 User ID Formats Found:")
                for format_type, count in sorted(keyvalue_formats.items()):
                    print(f"    - {format_type}: {count} files")
                
                # Show sample files
                print(f"\n  📄 Sample Files (showing up to 5):")
                for i, file in enumerate(files[:5], 1):
                    print(f"\n  {i}. File ID: {file.get('id', 'N/A')}")
                    print(f"     CID: {file.get('cid', 'N/A')}")
                    print(f"     Name: {file.get('name', 'N/A')}")
                    print(f"     Created: {file.get('created_at', 'N/A')}")
                    
                    keyvalues = file.get("keyvalues", {})
                    if keyvalues:
                        print(f"     Keyvalues:")
                        for k, v in keyvalues.items():
                            # Truncate long values
                            v_str = str(v)
                            if len(v_str) > 50:
                                v_str = v_str[:47] + "..."
                            print(f"       - {k}: {v_str}")
                
                # If we have a target wallet, check for matches
                if target_wallet and user_ids_found:
                    hashed = salt_wallet_address(target_wallet)
                    print(f"\n  🎯 Checking for target wallet matches:")
                    
                    if target_wallet in user_ids_found:
                        print(f"    ✅ Found raw wallet: {target_wallet}")
                    else:
                        print(f"    ❌ Raw wallet not found: {target_wallet}")
                    
                    if hashed in user_ids_found:
                        print(f"    ✅ Found hashed wallet: {hashed}")
                    else:
                        print(f"    ❌ Hashed wallet not found: {hashed}")
                    
                    # Show all unique user_ids if small enough set
                    if len(user_ids_found) <= 10:
                        print(f"\n  📝 All unique user_ids in this group:")
                        for uid in sorted(user_ids_found):
                            print(f"    - {uid}")
                
            except Exception as e:
                print(f"  ❌ Error querying group: {e}")
                import traceback
                traceback.print_exc()

if __name__ == "__main__":
    target_wallet = None
    if len(sys.argv) > 1:
        target_wallet = sys.argv[1]
    else:
        target_wallet = "0x817312E75736A5301e44BbD1A5d5377729890a18"
    
    debug_pinata_storage(target_wallet)

