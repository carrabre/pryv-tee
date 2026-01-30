#!/bin/bash

# Quick script to view logs from the current server IP
# Usage: ./quick_view_logs.sh [options]

set -e

# Current server IP
SERVER_IP="3.109.113.103"

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
RED='\033[0;31m'
NC='\033[0m'

show_help() {
    echo "Quick log viewer for Pryv TEE server"
    echo ""
    echo "Usage: $0 [options]"
    echo ""
    echo "Options:"
    echo "  -f, --follow     Stream logs continuously"
    echo "  -n N             Show last N lines then exit"
    echo "  --ip <IP>        Use different IP (default: $SERVER_IP)"
    echo ""
    echo "Examples:"
    echo "  $0 -f              # Stream logs"
    echo "  $0 -n 50           # Last 50 lines"
    echo ""
}

if [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    show_help
    exit 0
fi

# Check if oyster-cvm is available
if ! command -v oyster-cvm &> /dev/null; then
    echo -e "${RED}Error: oyster-cvm CLI not found${NC}"
    echo "Please install it or use: docker logs (if you have SSH access)"
    exit 1
fi

# Parse options
FOLLOW_MODE=true
LINES=100
SHOW_LINES=false
IP="$SERVER_IP"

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
            IP="$1"
            ;;
    esac
done

echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${GREEN}📋 Viewing logs for server: ${YELLOW}$IP${NC}"
echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo ""

if [ "$SHOW_LINES" = true ]; then
    echo -e "${BLUE}📄 Last $LINES lines of logs:${NC}"
    echo ""
    timeout 10 oyster-cvm logs --ip "$IP" --quiet 2>&1 | tail -n "$LINES" || \
    (echo -e "${YELLOW}⚠️  Showing available logs${NC}" && \
     oyster-cvm logs --ip "$IP" --quiet 2>&1 | tail -n "$LINES")
else
    echo -e "${YELLOW}📡 Streaming logs (Press Ctrl+C to stop)${NC}"
    echo ""
    oyster-cvm logs --ip "$IP" 2>&1
fi
