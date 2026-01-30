#!/bin/bash

# View logs from Oyster/Marlin deployment using oyster-cvm CLI
# Usage: ./view_oyster_logs.sh [options]
#   options: -f (follow/stream), -n (last N lines), --ip (specify IP)

set -e

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
RED='\033[0;31m'
NC='\033[0m'

# Configuration
WALLET_ADDRESS="0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a"
DEFAULT_IP="3.109.113.103"  # Current server IP (update as needed)

# Help function
show_help() {
    echo "View logs from Oyster/Marlin deployment"
    echo ""
    echo "Usage: $0 [options]"
    echo ""
    echo "Options:"
    echo "  -f, --follow     Stream logs continuously (default behavior)"
    echo "  -n N             Show last N lines then exit"
    echo "  --ip <IP>        Specify IP address directly (auto-detected if not provided)"
    echo ""
    echo "Examples:"
    echo "  $0                    # Stream logs (auto-detect IP)"
    echo "  $0 -f                 # Stream logs (same as above)"
    echo "  $0 -n 50              # Show last 50 lines then exit"
    echo "  $0 --ip 3.111.240.232 # Use specific IP address"
    echo ""
}

if [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    show_help
    exit 0
fi

# Check if oyster-cvm is available
if ! command -v oyster-cvm &> /dev/null; then
    echo -e "${RED}Error: oyster-cvm CLI not found${NC}"
    echo "Please install it from: https://docs.oyster.dev"
    exit 1
fi

# Parse arguments
IP_ADDRESS=""
FOLLOW_MODE=true
LINES=100
SHOW_LINES=false

for arg in "$@"; do
    case $arg in
        -f|--follow)
            FOLLOW_MODE=true
            SHOW_LINES=false
            ;;
        -n)
            SHOW_LINES=true
            FOLLOW_MODE=false
            shift
            LINES="$1"
            ;;
        --ip)
            shift
            IP_ADDRESS="$1"
            ;;
        -*)
            # Skip other flags
            ;;
    esac
done

# Get IP address if not provided
if [ -z "$IP_ADDRESS" ]; then
    echo -e "${BLUE}🔍 Finding active job for wallet ${YELLOW}$WALLET_ADDRESS${NC}..."
    
    JOBS_OUTPUT=$(oyster-cvm list --address "$WALLET_ADDRESS" 2>&1)
    
    if [[ $? -ne 0 ]]; then
        echo -e "${YELLOW}⚠️  Could not list jobs via CLI, using default IP: ${DEFAULT_IP}${NC}"
        IP_ADDRESS="$DEFAULT_IP"
    else
        # Extract IP address
        IP_ADDRESS=$(echo "$JOBS_OUTPUT" | grep -oE "([0-9]{1,3}\.){3}[0-9]{1,3}" | head -n1)
        
        if [ -z "$IP_ADDRESS" ]; then
            echo -e "${YELLOW}⚠️  Could not extract IP from job listing, using default: ${DEFAULT_IP}${NC}"
            IP_ADDRESS="$DEFAULT_IP"
        fi
    fi
fi

echo -e "${GREEN}✅ Using IP: ${YELLOW}$IP_ADDRESS${NC}"
echo ""

# View logs
echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${GREEN}📋 Viewing logs for IP: ${YELLOW}$IP_ADDRESS${NC}"
echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo ""

if [ "$SHOW_LINES" = true ]; then
    echo -e "${BLUE}📄 Last $LINES lines of logs:${NC}"
    echo ""
    # Capture logs for a few seconds then show last N lines
    timeout 10 oyster-cvm logs --ip "$IP_ADDRESS" --quiet 2>&1 | tail -n "$LINES" || \
    (echo -e "${YELLOW}⚠️  Note: Showing available logs (may be less than $LINES lines)${NC}" && \
     oyster-cvm logs --ip "$IP_ADDRESS" --quiet 2>&1 | tail -n "$LINES")
else
    echo -e "${YELLOW}📡 Streaming logs (Press Ctrl+C to stop)${NC}"
    echo ""
    oyster-cvm logs --ip "$IP_ADDRESS" 2>&1
fi
