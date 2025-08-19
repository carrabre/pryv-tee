#!/bin/bash

# Get Current Server URL Script
# Usage: ./get_server_url.sh

# Configuration
WALLET_ADDRESS="0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a"

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${BLUE}🔍 Getting current server URL...${NC}"
echo ""

# Get job info
JOBS_OUTPUT=$(oyster-cvm list --address "$WALLET_ADDRESS" 2>&1)

if [[ $? -ne 0 ]]; then
    echo -e "${RED}❌ Failed to list jobs:${NC}"
    echo "$JOBS_OUTPUT"
    exit 1
fi

# Extract IP from the output (look for IP in job listing)
IP=$(echo "$JOBS_OUTPUT" | grep -oE "([0-9]{1,3}\.){3}[0-9]{1,3}" | head -n1)

if [ -z "$IP" ]; then
    echo -e "${RED}❌ No IP found in job listing${NC}"
    echo "Job output:"
    echo "$JOBS_OUTPUT"
    exit 1
fi

echo -e "${GREEN}📍 Found IP: $IP${NC}"

# Get subdomain
echo -e "${YELLOW}🌐 Getting subdomain...${NC}"
SUBDOMAIN_RESPONSE=$(curl -s -X GET "https://getmysubdomain.hostedapp.work/subdomain/$IP")
SUBDOMAIN=$(echo "$SUBDOMAIN_RESPONSE" | tr -d '"')

if [ -z "$SUBDOMAIN" ] || [[ "$SUBDOMAIN" == *"Error"* ]]; then
    echo -e "${RED}❌ Failed to get subdomain:${NC}"
    echo "$SUBDOMAIN_RESPONSE"
    exit 1
fi

echo -e "${GREEN}🎯 Subdomain: $SUBDOMAIN${NC}"
echo ""

# Construct URLs
HTTPS_URL="https://$SUBDOMAIN.hostedapp.work"
HTTP_URL="http://$IP:5000"

echo -e "${BLUE}📋 Your Server URLs:${NC}"
echo ""
echo -e "${GREEN}🔒 HTTPS (Production):${NC}"
echo "   $HTTPS_URL"
echo ""
echo -e "${YELLOW}🔓 HTTP Direct (Testing):${NC}"
echo "   $HTTP_URL"
echo ""

# Test connectivity
echo -e "${BLUE}🧪 Testing connectivity...${NC}"

# Test HTTP first
HTTP_STATUS=$(curl -s -o /dev/null -w "%{http_code}" "$HTTP_URL" || echo "000")
if [ "$HTTP_STATUS" = "200" ]; then
    echo -e "${GREEN}✅ HTTP working ($HTTP_URL)${NC}"
else
    echo -e "${YELLOW}⚠️  HTTP not ready ($HTTP_URL) - Status: $HTTP_STATUS${NC}"
fi

# Test HTTPS
HTTPS_STATUS=$(curl -s -o /dev/null -w "%{http_code}" "$HTTPS_URL" 2>/dev/null || echo "000")
if [ "$HTTPS_STATUS" = "200" ]; then
    echo -e "${GREEN}✅ HTTPS working ($HTTPS_URL)${NC}"
else
    echo -e "${YELLOW}⚠️  HTTPS not ready ($HTTPS_URL) - SSL cert may still be issuing${NC}"
fi

echo ""
echo -e "${BLUE}🔧 Frontend Configuration:${NC}"
echo "Set this in your frontend environment:"
echo ""
if [ "$HTTPS_STATUS" = "200" ]; then
    echo "NEXT_PUBLIC_TEE_ENCLAVE_URL=$HTTPS_URL"
else
    echo "NEXT_PUBLIC_TEE_ENCLAVE_URL=$HTTP_URL  # Use HTTPS URL once cert is ready"
fi
echo ""

echo -e "${BLUE}🎯 Stripe Webhook URL:${NC}"
echo "$HTTPS_URL/stripe/webhook"
echo ""

echo -e "${GREEN}🎉 Done! Use the URLs above in your frontend and Stripe dashboard.${NC}" 