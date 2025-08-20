#!/bin/bash

# 30-Minute Oyster CVM Deployment Script
# Usage: ./deploy_30m.sh <private_key>

set -e  # Exit on any error

# Configuration
DURATION_MINUTES=30  # 30 minutes
INSTANCE_TYPE="r6g.xlarge"
WALLET_ADDRESS="0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Check if private key is provided
if [ -z "$1" ]; then
    echo -e "${RED}Error: Private key required${NC}"
    echo "Usage: $0 <private_key>"
    echo "Example: $0 1234567890abcdef..."
    exit 1
fi

PRIVATE_KEY="$1"

# Validate private key format (64 hex chars, no 0x prefix)
if [[ ! "$PRIVATE_KEY" =~ ^[0-9a-fA-F]{64}$ ]]; then
    echo -e "${RED}Error: Private key must be 64 hex characters without 0x prefix${NC}"
    exit 1
fi

echo -e "${GREEN}🚀 Starting 30-minute Oyster CVM deployment...${NC}"
echo "Duration: $DURATION_MINUTES minutes"
echo "Instance: $INSTANCE_TYPE"
echo "Wallet: $WALLET_ADDRESS"
if [ -n "${PRYV_IMAGE:-}" ]; then
  echo "Using override image: $PRYV_IMAGE"
fi
echo ""

# Check if required files exist
required_files=("docker-compose.yml" "Caddyfile" ".env" ".env.caddy")
for file in "${required_files[@]}"; do
    if [ ! -f "$file" ]; then
        echo -e "${RED}Error: Required file $file not found${NC}"
        exit 1
    fi
done

# Optionally generate a temp compose with image override
COMPOSE_PATH="$(pwd)/docker-compose.yml"
TEMP_COMPOSE=""
if [ -n "${PRYV_IMAGE:-}" ]; then
  TEMP_COMPOSE="$(mktemp -t docker-compose-XXXXXX.yml)"
  cp "$COMPOSE_PATH" "$TEMP_COMPOSE"
  # Replace only the default image reference with the override
  sed -i '' "s#image: \${PRYV_IMAGE:-kd0010/pryv-dev-1:arm64}#image: ${PRYV_IMAGE//#/\\#}#" "$TEMP_COMPOSE" || true
  COMPOSE_PATH="$TEMP_COMPOSE"
fi

echo -e "${YELLOW}📋 Deploying with files:${NC}"
for file in "${required_files[@]}"; do
    echo "  ✓ $file"
done
echo "  ✓ $(basename "$COMPOSE_PATH") (compose used)"
echo ""

# Deploy
echo -e "${YELLOW}🚀 Starting deployment... (this can take a few minutes)${NC}"
DEPLOY_LOG="$(mktemp -t oyster_deploy_XXXXXX.log)"
# Stream logs live while capturing to a file
(oyster-cvm deploy \
    --instance-type "$INSTANCE_TYPE" \
    --wallet-private-key "$PRIVATE_KEY" \
    --duration-in-minutes "$DURATION_MINUTES" \
    --docker-compose "$COMPOSE_PATH" \
    --init-params "Caddyfile:0:0:file:$(pwd)/Caddyfile" \
    --init-params ".env.caddy:0:0:file:$(pwd)/.env.caddy" \
    --init-params ".env:1:1:file:$(pwd)/.env" 2>&1) | tee "$DEPLOY_LOG"
DEPLOY_EXIT=$?
DEPLOY_OUTPUT="$(cat "$DEPLOY_LOG")"

if [ $DEPLOY_EXIT -eq 0 ]; then
    echo ""
    
    # Extract IP address from deployment output
    IP_ADDRESS=$(echo "$DEPLOY_OUTPUT" | grep -oE "IP address: [0-9.]+" | cut -d' ' -f3)
    JOB_ID=$(echo "$DEPLOY_OUTPUT" | grep -oE "Job created with ID: 0x[0-9a-f]+" | cut -d' ' -f5)
    
    if [ -n "$IP_ADDRESS" ]; then
        echo -e "${GREEN}📍 Server IP: $IP_ADDRESS${NC}"
        
        # Save deployment info to file
        DEPLOY_INFO_FILE="deployment_info.txt"
        cat > "$DEPLOY_INFO_FILE" <<EOF
# Oyster CVM Deployment Info
# Generated: $(date)

IP_ADDRESS=$IP_ADDRESS
JOB_ID=$JOB_ID
WALLET_ADDRESS=$WALLET_ADDRESS
DEPLOYED_AT=$(date -u +"%Y-%m-%d %H:%M:%S UTC")
DURATION_MINUTES=$DURATION_MINUTES
INSTANCE_TYPE=$INSTANCE_TYPE

# URLs (will be available once services start)
HTTP_URL=http://$IP_ADDRESS:5000
HTTPS_URL=https://$(curl -s https://getmysubdomain.hostedapp.work/subdomain/$IP_ADDRESS | tr -d '"').hostedapp.work

# Commands to manage this deployment:
# Check status: oyster-cvm list --address $WALLET_ADDRESS
# Get subdomain: curl -X GET https://getmysubdomain.hostedapp.work/subdomain/$IP_ADDRESS
# Refuel: ./refuel.sh <private_key> <amount>
# Stop: oyster-cvm stop --wallet-private-key <private_key> --job-id $JOB_ID
EOF
        
        echo -e "${GREEN}💾 Deployment info saved to: $DEPLOY_INFO_FILE${NC}"
        echo ""
        
        # Get subdomain
        echo -e "${YELLOW}🌐 Getting subdomain...${NC}"
        sleep 2  # Brief pause to let DNS propagate
        SUBDOMAIN_RESPONSE=$(curl -s -X GET "https://getmysubdomain.hostedapp.work/subdomain/$IP_ADDRESS" || echo "Error")
        SUBDOMAIN=$(echo "$SUBDOMAIN_RESPONSE" | tr -d '"')
        
        if [[ "$SUBDOMAIN" != "Error"* ]] && [ -n "$SUBDOMAIN" ]; then
            HTTPS_URL="https://$SUBDOMAIN.hostedapp.work"
            echo -e "${GREEN}🎯 Subdomain: $SUBDOMAIN${NC}"
            echo -e "${GREEN}🔗 HTTPS URL: $HTTPS_URL${NC}"
            
            # Update the deployment info with actual subdomain
            echo "" >> "$DEPLOY_INFO_FILE"
            echo "# Actual URLs:" >> "$DEPLOY_INFO_FILE"
            echo "SUBDOMAIN=$SUBDOMAIN" >> "$DEPLOY_INFO_FILE"
            echo "HTTPS_URL=$HTTPS_URL" >> "$DEPLOY_INFO_FILE"
            echo "WEBHOOK_URL=$HTTPS_URL/stripe/webhook" >> "$DEPLOY_INFO_FILE"
        else
            echo -e "${YELLOW}⚠️  Subdomain not ready yet. Check later with:${NC}"
            echo "curl -X GET https://getmysubdomain.hostedapp.work/subdomain/$IP_ADDRESS"
        fi
    else
        echo -e "${YELLOW}⚠️  Could not extract IP from deployment output${NC}"
    fi
    
    echo ""
    echo -e "${GREEN}✅ Deployment completed successfully!${NC}"
    echo ""
    echo -e "${YELLOW}📋 Next steps:${NC}"
    echo "1. Wait 5-15 minutes for services to start"
    echo "2. Run: ./get_server_url.sh (to get current status)"
    echo "3. Test: curl http://$IP_ADDRESS:5000/ (once ready)"
    echo "4. Use: ./refuel.sh <private_key> <amount> (to add more USDC)"
    echo "5. Monitor: ./monitor_and_refuel.sh <private_key> (auto-refuel)"
    echo ""
    echo -e "${GREEN}⏱️ This server will run for 30 minutes.${NC}"
else
    echo -e "${RED}❌ Deployment failed (exit $DEPLOY_EXIT):${NC}"
    echo "$DEPLOY_OUTPUT"
    exit 1
fi 