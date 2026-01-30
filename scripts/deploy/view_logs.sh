#!/bin/bash

# View logs from deployed Pryv TEE server
# Usage: ./view_logs.sh [service] [options]
#   service: caddy-server, pryv-server, or 'all' (default: all)
#   options: -f (follow), -n (last N lines), --tail (tail mode)

set -e

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
RED='\033[0;31m'
NC='\033[0m'

# Default values
SERVICE="${1:-all}"
FOLLOW="${2:-}"
LINES="${3:-100}"

# Help function
show_help() {
    echo "View logs from Pryv TEE deployment"
    echo ""
    echo "Usage: $0 [service] [options]"
    echo ""
    echo "Services:"
    echo "  all           View logs from all services (default)"
    echo "  caddy-server  View Caddy reverse proxy logs"
    echo "  pryv-server   View Flask application logs"
    echo ""
    echo "Options:"
    echo "  -f, --follow  Follow log output (like tail -f)"
    echo "  -n N          Show last N lines (default: 100)"
    echo "  --tail N      Alias for -n N"
    echo ""
    echo "Examples:"
    echo "  $0                    # View last 100 lines from all services"
    echo "  $0 pryv-server -f    # Follow Flask app logs"
    echo "  $0 caddy-server -n 50 # Last 50 lines of Caddy logs"
    echo ""
}

# Parse arguments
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

# Parse options
FOLLOW_FLAG=""
if [[ "$*" == *"-f"* ]] || [[ "$*" == *"--follow"* ]]; then
    FOLLOW_FLAG="-f"
fi

if [[ "$*" == *"-n"* ]]; then
    LINES=$(echo "$*" | grep -oP '(?<=-n )\d+' || echo "100")
elif [[ "$*" == *"--tail"* ]]; then
    LINES=$(echo "$*" | grep -oP '(?<=--tail )\d+' || echo "100")
fi

# Function to view logs
view_logs() {
    local service=$1
    local lines=$2
    local follow=$3
    
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${GREEN}📋 Logs for: ${YELLOW}$service${NC}"
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    
    if [ -n "$follow" ]; then
        $DOCKER_CMD logs $follow --tail "$lines" "$service" 2>&1 || {
            echo -e "${RED}⚠️  Could not fetch logs for $service${NC}"
            echo -e "${YELLOW}   Trying direct docker logs...${NC}"
            docker logs $follow --tail "$lines" "$service" 2>&1 || echo -e "${RED}❌ Failed to get logs${NC}"
        }
    else
        $DOCKER_CMD logs --tail "$lines" "$service" 2>&1 || {
            echo -e "${RED}⚠️  Could not fetch logs for $service${NC}"
            echo -e "${YELLOW}   Trying direct docker logs...${NC}"
            docker logs --tail "$lines" "$service" 2>&1 || echo -e "${RED}❌ Failed to get logs${NC}"
        }
    fi
    echo ""
}

# Main execution
if [ "$SERVICE" = "all" ]; then
    echo -e "${BLUE}🔍 Viewing logs from all services${NC}"
    echo ""
    view_logs "caddy-server" "$LINES" "$FOLLOW_FLAG"
    view_logs "pryv-server" "$LINES" "$FOLLOW_FLAG"
else
    view_logs "$SERVICE" "$LINES" "$FOLLOW_FLAG"
fi
