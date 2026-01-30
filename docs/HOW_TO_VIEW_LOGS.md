# How to View Logs from Your Server

Based on your deployment setup, here are the different ways to view logs from your Pryv TEE server at `dev.pryv.ai` (IP: 3.111.240.232).

## Method 1: SSH Access (If Available)

If you have SSH access to the server:

```bash
# SSH into the server
ssh user@3.111.240.232
# or
ssh user@dev.pryv.ai

# Once connected, navigate to your deployment directory
cd /init-params  # or wherever your docker-compose.yml is located

# View logs
docker-compose logs pryv-server
docker-compose logs caddy-server

# Follow logs in real-time
docker-compose logs -f pryv-server

# View last 100 lines
docker-compose logs --tail 100 pryv-server
```

**Or use the script from your local machine:**
```bash
./scripts/deploy/view_remote_logs.sh user@dev.pryv.ai pryv-server -f
```

## Method 2: Oyster/Marlin CLI (Recommended for Your Setup)

Since you're using Oyster/Marlin platform, you can view logs directly using the `oyster-cvm` CLI:

### Quick Start - Use the Script
```bash
# View logs (auto-detects your job)
./scripts/deploy/view_oyster_logs.sh

# Stream logs in real-time
./scripts/deploy/view_oyster_logs.sh -f

# View last 50 lines
./scripts/deploy/view_oyster_logs.sh -n 50
```

### Manual Commands

```bash
# First, get your server IP
oyster-cvm list --address 0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a

# View/stream logs for your server (replace IP with actual IP)
oyster-cvm logs --ip 3.111.240.232

# Stream logs quietly (without connection messages)
oyster-cvm logs --ip 3.111.240.232 --quiet

# Or use the script which auto-detects the IP
./scripts/deploy/view_oyster_logs.sh -f
```

### Via Oyster/Marlin Portal
1. Log into the Oyster/Marlin portal
2. Navigate to your enclave/job
3. Look for a "Logs" or "Console" section
4. View logs directly in the web interface

## Method 3: Direct Docker Commands (If You Have Shell Access)

If you can execute commands on the server (via portal, CLI, or SSH):

```bash
# Find running containers
docker ps

# View logs by container name/ID
docker logs <container-name-or-id>
docker logs -f <container-name-or-id>  # Follow logs

# View logs with timestamps
docker logs -t <container-name-or-id>

# View last N lines
docker logs --tail 100 <container-name-or-id>

# View logs since specific time
docker logs --since 2024-01-26T10:00:00 <container-name-or-id>
```

## Method 4: Check What Access You Have

Run this to determine your access method:

```bash
# 1. Try to get server info via Oyster/Marlin CLI
./scripts/deploy/get_server_url.sh

# 2. Try SSH (if you have credentials)
ssh -o ConnectTimeout=5 user@3.111.240.232 "docker ps"

# 3. Check if you have Marlin CLI
marlin --version 2>/dev/null && echo "Marlin CLI available" || echo "Marlin CLI not found"

# 4. Check if you have Oyster CLI
oyster-cvm --version 2>/dev/null && echo "Oyster CLI available" || echo "Oyster CLI not found"
```

## Method 5: API Endpoint (If Configured)

If your application exposes a logs endpoint (you'd need to add this):

```bash
# This would require adding a /logs endpoint to your Flask app
curl https://dev.pryv.ai/logs
```

## Troubleshooting: Finding Your Access Method

### Step 1: Check Your Deployment Platform
Look at your deployment scripts - do you use:
- `oyster-cvm` commands? → You're on Oyster/Marlin
- `docker-compose` directly? → You have direct server access
- Custom deployment script? → Check that script for access details

### Step 2: Check Your Deployment Scripts
```bash
# Look at your deployment process
cat scripts/deploy/*.sh | grep -i "ssh\|marlin\|oyster\|docker"

# Check how you typically deploy
ls -la scripts/deploy/
```

### Step 3: Contact Your Platform Provider
If you're unsure:
- **Marlin/Oyster**: Check their documentation for log access
- **Custom VPS**: Check with your hosting provider for SSH access
- **Cloud Platform**: Check their console/CLI for log viewing

## Quick Diagnostic Commands

Once you have access, run these to check your setup:

```bash
# Check if containers are running
docker ps

# Check docker-compose status
docker-compose ps

# Check Caddy logs for connection issues
docker-compose logs caddy-server | grep -i "error\|tls\|ssl\|connection"

# Check Flask app logs for errors
docker-compose logs pryv-server | grep -i "error\|exception\|traceback"

# Check if services can communicate
docker-compose exec caddy-server ping -c 2 pryv-server
```

## Recommended Next Steps

1. **Identify your access method** using the steps above
2. **Get the server IP/connection details**:
   ```bash
   ./scripts/deploy/get_server_url.sh
   ```
3. **Try the appropriate method** from the list above
4. **If you can't access logs**, you may need to:
   - Set up SSH access with your hosting provider
   - Use the Marlin/Oyster portal if that's your platform
   - Configure log forwarding to an external service

## Need Help?

If you're still unsure, check:
- Your deployment documentation
- Your hosting provider's documentation
- The Marlin/Oyster platform documentation
- Your team's deployment runbook
