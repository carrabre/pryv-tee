#!/bin/bash

# Stream logs from deployed Pryv TEE server in real-time
# Usage: ./stream_logs.sh [service]
#   service: caddy-server, pryv-server, or 'all' (default: all)

set -e

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'

SERVICE="${1:-all}"

# Help function
show_help() {
    echo "Stream logs from Pryv TEE deployment in real-time"
    echo ""
    echo "Usage: $0 [service]"
    echo ""
    echo "Services:"
    echo "  all           Stream logs from all services (default)"
    echo "  caddy-server  Stream Caddy reverse proxy logs"
    echo "  pryv-server   Stream Flask application logs"
    echo ""
    echo "Examples:"
    echo "  $0                # Stream all logs"
    echo "  $0 pryv-server    # Stream only Flask app logs"
    echo ""
    echo "Press Ctrl+C to stop streaming"
}

if [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    show_help
    exit 0
fi

# Check if docker-compose is available
if ! command -v docker-compose &> /dev/null && ! command -v docker &> /dev/null; then
    echo -e "${RED}Error: docker or docker-compose not found${NC}"
    exit 1
fi

# Determine docker command
if command -v docker-compose &> /dev/null; then
    DOCKER_CMD="docker-compose"
elif docker compose version &> /dev/null 2>&1; then
    DOCKER_CMD="docker compose"
else
    echo -e "${RED}Error: docker-compose not available${NC}"
    exit 1
fi

echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${GREEN}📡 Streaming logs${NC}"
echo -e "${YELLOW}Press Ctrl+C to stop${NC}"
echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo ""

if [ "$SERVICE" = "all" ]; then
    # Stream both services with prefixes
    $DOCKER_CMD logs -f --tail 50 caddy-server 2>&1 | sed 's/^/[CADDY] /' &
    CADDY_PID=$!
    $DOCKER_CMD logs -f --tail 50 pryv-server 2>&1 | sed 's/^/[PRYV]  /' &
    PRYV_PID=$!
    
    # Wait for either process to exit
    wait $CADDY_PID $PRYV_PID
else
    $DOCKER_CMD logs -f --tail 50 "$SERVICE" 2>&1
fi
