#!/bin/bash

# Oyster CVM Auto-Monitor and Refuel Script
# Usage: ./monitor_and_refuel.sh <private_key> [refuel_amount] [check_interval]

set -e

# Configuration
WALLET_ADDRESS="0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a"
DEFAULT_REFUEL_AMOUNT="10"      # USDC
DEFAULT_CHECK_INTERVAL="300"    # 5 minutes
LOW_BALANCE_THRESHOLD="1"       # Refuel when below 1 USDC

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Help function
show_help() {
    echo "Oyster CVM Auto-Monitor and Refuel Script"
    echo ""
    echo "Usage: $0 <private_key> [refuel_amount] [check_interval]"
    echo ""
    echo "Arguments:"
    echo "  private_key      Your wallet private key (64 hex chars, no 0x)"
    echo "  refuel_amount    USDC to add when low (default: $DEFAULT_REFUEL_AMOUNT)"
    echo "  check_interval   Check every N seconds (default: $DEFAULT_CHECK_INTERVAL)"
    echo ""
    echo "Examples:"
    echo "  $0 1234...abcd              # Check every 5min, refuel 10 USDC"
    echo "  $0 1234...abcd 20           # Check every 5min, refuel 20 USDC"
    echo "  $0 1234...abcd 15 180       # Check every 3min, refuel 15 USDC"
    echo ""
    echo "The script will:"
    echo "- Monitor your job balance every $DEFAULT_CHECK_INTERVAL seconds"
    echo "- Auto-refuel with $DEFAULT_REFUEL_AMOUNT USDC when balance < $LOW_BALANCE_THRESHOLD USDC"
    echo "- Log all activities with timestamps"
    echo "- Run until manually stopped (Ctrl+C)"
}

# Parse arguments
if [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    show_help
    exit 0
fi

if [ -z "$1" ]; then
    echo -e "${RED}Error: Private key required${NC}"
    show_help
    exit 1
fi

PRIVATE_KEY="$1"
REFUEL_AMOUNT="${2:-$DEFAULT_REFUEL_AMOUNT}"
CHECK_INTERVAL="${3:-$DEFAULT_CHECK_INTERVAL}"

# Validate inputs
if [[ ! "$PRIVATE_KEY" =~ ^[0-9a-fA-F]{64}$ ]]; then
    echo -e "${RED}Error: Private key must be 64 hex characters without 0x prefix${NC}"
    exit 1
fi

if ! [[ "$REFUEL_AMOUNT" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
    echo -e "${RED}Error: Refuel amount must be a valid number${NC}"
    exit 1
fi

if ! [[ "$CHECK_INTERVAL" =~ ^[0-9]+$ ]]; then
    echo -e "${RED}Error: Check interval must be a valid number (seconds)${NC}"
    exit 1
fi

# Functions
log_with_time() {
    echo -e "[$(date '+%Y-%m-%d %H:%M:%S')] $1"
}

get_job_info() {
    oyster-cvm list --address "$WALLET_ADDRESS" 2>/dev/null | grep "0x" | head -n1
}

extract_balance() {
    echo "$1" | awk '{print $4}' | sed 's/USDC//'
}

extract_job_id() {
    echo "$1" | awk '{print $2}'
}

extract_time_remaining() {
    echo "$1" | awk '{print $5}'
}

# Main monitoring loop
echo -e "${BLUE}🤖 Starting Oyster CVM Auto-Monitor${NC}"
echo "Wallet: $WALLET_ADDRESS"
echo "Refuel amount: $REFUEL_AMOUNT USDC"
echo "Check interval: $CHECK_INTERVAL seconds"
echo "Low balance threshold: $LOW_BALANCE_THRESHOLD USDC"
echo ""
echo -e "${YELLOW}Press Ctrl+C to stop monitoring${NC}"
echo ""

REFUEL_COUNT=0

while true; do
    # Get job info
    JOB_INFO=$(get_job_info)
    
    if [ -z "$JOB_INFO" ]; then
        log_with_time "${RED}❌ No active jobs found. Stopping monitor.${NC}"
        exit 1
    fi
    
    # Extract details
    BALANCE=$(extract_balance "$JOB_INFO")
    JOB_ID=$(extract_job_id "$JOB_INFO")
    TIME_REMAINING=$(extract_time_remaining "$JOB_INFO")
    
    # Remove any non-numeric characters for comparison
    BALANCE_NUM=$(echo "$BALANCE" | sed 's/[^0-9.]//g')
    
    if [ -z "$BALANCE_NUM" ]; then
        log_with_time "${YELLOW}⚠️  Could not parse balance. Raw: $BALANCE${NC}"
        sleep "$CHECK_INTERVAL"
        continue
    fi
    
    log_with_time "${BLUE}📊 Job: $JOB_ID | Balance: $BALANCE USDC | Time: $TIME_REMAINING${NC}"
    
    # Check if refuel needed (using bc for float comparison)
    if command -v bc >/dev/null 2>&1; then
        NEED_REFUEL=$(echo "$BALANCE_NUM < $LOW_BALANCE_THRESHOLD" | bc -l)
    else
        # Fallback for systems without bc
        NEED_REFUEL=$(awk "BEGIN {print ($BALANCE_NUM < $LOW_BALANCE_THRESHOLD)}")
    fi
    
    if [ "$NEED_REFUEL" = "1" ]; then
        log_with_time "${YELLOW}⛽ Balance low ($BALANCE_NUM USDC < $LOW_BALANCE_THRESHOLD USDC). Refueling...${NC}"
        
        # Attempt refuel
        DEPOSIT_OUTPUT=$(oyster-cvm deposit \
            --wallet-private-key "$PRIVATE_KEY" \
            --job-id "$JOB_ID" \
            --amount "$REFUEL_AMOUNT" 2>&1)
        
        if [[ $? -eq 0 ]]; then
            REFUEL_COUNT=$((REFUEL_COUNT + 1))
            log_with_time "${GREEN}✅ Refuel #$REFUEL_COUNT successful! Added $REFUEL_AMOUNT USDC${NC}"
            
            # Show updated status
            sleep 5
            UPDATED_JOB_INFO=$(get_job_info)
            NEW_BALANCE=$(extract_balance "$UPDATED_JOB_INFO")
            log_with_time "${GREEN}📈 New balance: $NEW_BALANCE USDC${NC}"
        else
            log_with_time "${RED}❌ Refuel failed: $DEPOSIT_OUTPUT${NC}"
            log_with_time "${YELLOW}⚠️  Continuing to monitor. Check your wallet balance.${NC}"
        fi
    else
        log_with_time "${GREEN}✅ Balance OK ($BALANCE_NUM USDC)${NC}"
    fi
    
    sleep "$CHECK_INTERVAL"
done 