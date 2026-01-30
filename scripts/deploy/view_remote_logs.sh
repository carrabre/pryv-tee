#!/bin/bash

# View logs from remote Pryv TEE server via SSH
# Usage: ./view_remote_logs.sh <ssh_host> [service] [options]
#   ssh_host: user@hostname or hostname (if SSH config is set up)
#   service: caddy-server, pryv-server, or 'all' (default: all)
#   options: -f (follow), -n (last N lines)

set -e

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
RED='\033[0;31m'
NC='\033[0m'

# Help function
show_help() {
    echo "View logs from remote Pryv TEE server"
    echo ""
    echo "Usage: $0 <ssh_host> [service] [options]"
    echo ""
    echo "Arguments:"
    echo "  ssh_host      SSH connection string (e.g., user@hostname or hostname)"
    echo "  service       caddy-server, pryv-server, or 'all' (default: all)"
    echo ""
    echo "Options:"
    echo "  -f, --follow  Follow log output (like tail -f)"
    echo "  -n N          Show last N lines (default: 100)"
    echo ""
    echo "Examples:"
    echo "  $0 user@dev.pryv.ai                    # View all logs"
    echo "  $0 user@dev.pryv.ai pryv-server -f    # Follow Flask logs"
    echo "  $0 dev.pryv.ai caddy-server -n 50     # Last 50 Caddy lines"
    echo ""
    echo "Note: Assumes docker-compose.yml is in /init-params/ on remote server"
}

if [ "$1" = "-h" ] || [ "$1" = "--help" ] || [ -z "${1:-}" ]; then
    show_help
    exit 0
fi

SSH_HOST="$1"
SERVICE="${2:-all}"
FOLLOW="${3:-}"
LINES="${4:-100}"

# Parse options
FOLLOW_FLAG=""
if [[ "$*" == *"-f"* ]] || [[ "$*" == *"--follow"* ]]; then
    FOLLOW_FLAG="-f"
fi

if [[ "$*" == *"-n"* ]]; then
    LINES=$(echo "$*" | grep -oP '(?<=-n )\d+' || echo "100")
fi

echo -e "${BLUE}🔍 Connecting to ${YELLOW}$SSH_HOST${NC}..."
echo ""

# Determine docker command on remote
DOCKER_CMD="docker compose"
if ssh "$SSH_HOST" "command -v docker-compose &> /dev/null"; then
    DOCKER_CMD="docker-compose"
fi

# Function to view logs remotely
view_remote_logs() {
    local service=$1
    local lines=$2
    local follow=$3
    
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${GREEN}📋 Logs for: ${YELLOW}$service${NC} on ${YELLOW}$SSH_HOST${NC}"
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    
    if [ -n "$follow" ]; then
        ssh "$SSH_HOST" "cd /init-params && $DOCKER_CMD logs $follow --tail $lines $service" 2>&1 || {
            echo -e "${YELLOW}⚠️  Trying direct docker logs...${NC}"
            ssh "$SSH_HOST" "docker logs $follow --tail $lines $service" 2>&1 || {
                echo -e "${RED}❌ Failed to get logs. Is the service running?${NC}"
            }
        }
    else
        ssh "$SSH_HOST" "cd /init-params && $DOCKER_CMD logs --tail $lines $service" 2>&1 || {
            echo -e "${YELLOW}⚠️  Trying direct docker logs...${NC}"
            ssh "$SSH_HOST" "docker logs --tail $lines $service" 2>&1 || {
                echo -e "${RED}❌ Failed to get logs. Is the service running?${NC}"
            }
        }
    fi
    echo ""
}

# Main execution
if [ "$SERVICE" = "all" ]; then
    view_remote_logs "caddy-server" "$LINES" "$FOLLOW_FLAG"
    view_remote_logs "pryv-server" "$LINES" "$FOLLOW_FLAG"
else
    view_remote_logs "$SERVICE" "$LINES" "$FOLLOW_FLAG"
fi
