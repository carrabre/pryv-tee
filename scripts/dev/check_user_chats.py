#!/usr/bin/env python3
"""
Quick script to check how many chats a user has stored on IPFS.
"""
import sys
from pathlib import Path
from dotenv import load_dotenv

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

# Load environment variables BEFORE importing app
load_dotenv()

from app import create_app
from pinata import get_chat_history, get_chat_history_file, get_chat
from crypto_functions import salt_wallet_address

app = create_app()

def check_user_chats(user_id: str):
    """Check how many chats are stored for a given user ID."""
    with app.app_context():
        print(f"\n🔍 Checking chats for user_id: {user_id}")
        print("=" * 80)
        
        try:
            # Get the chat history
            chat_history = get_chat_history(user_id)
            
            if not chat_history:
                print(f"📭 No chats found for user {user_id}")
                return
            
            chat_count = len(chat_history)
            print(f"\n📚 Found {chat_count} chat(s) in history:")
            print("-" * 80)
            
            # Display details of each chat
            for i, chat_item in enumerate(chat_history, 1):
                chat_id = chat_item.get('id', 'N/A')
                title = chat_item.get('title', 'Untitled')
                created_at = chat_item.get('created_at', 'N/A')
                updated_at = chat_item.get('updated_at', 'N/A')
                
                print(f"\n{i}. Chat ID: {chat_id}")
                print(f"   Title: {title}")
                print(f"   Created: {created_at}")
                print(f"   Updated: {updated_at}")
                
                # Try to get the actual chat to see message count
                try:
                    (chat_data, _) = get_chat(user_id, chat_id)
                    message_count = len(chat_data.get('messages', []))
                    print(f"   Messages: {message_count}")
                except Exception as e:
                    print(f"   Messages: Error retrieving ({e})")
            
            print("\n" + "=" * 80)
            print(f"✅ Total: {chat_count} chat(s)")
            
        except Exception as e:
            print(f"\n❌ Error: {e}")
            import traceback
            traceback.print_exc()

if __name__ == "__main__":
    if len(sys.argv) > 1:
        user_id = sys.argv[1]
    else:
        # Default to the user ID from the query
        user_id = "0x817312E75736A5301e44BbD1A5d5377729890a18"
    
    print(f"\n🔑 Input user_id: {user_id}")
    
    # Check if we need to hash the wallet address
    if user_id.startswith("0x") and len(user_id) == 42:
        print(f"💡 This looks like a wallet address. Checking both raw and hashed versions...")
        
        # Try the raw wallet address
        print(f"\n1️⃣ Trying raw wallet address:")
        check_user_chats(user_id)
        
        # Try the hashed version
        hashed_user_id = salt_wallet_address(user_id)
        print(f"\n2️⃣ Trying hashed user_id: {hashed_user_id}")
        check_user_chats(hashed_user_id)
    else:
        check_user_chats(user_id)

