# Deployment Logging Guide

This guide explains how to view and monitor logs from your Pryv TEE deployment.

## Overview

The deployment uses Docker Compose with configured logging drivers that:
- Store logs in JSON format
- Rotate logs automatically (max 10MB per file, keep 3 files)
- Enable easy viewing via command-line tools

## Quick Start

### View Recent Logs

```bash
# View last 100 lines from all services
./scripts/deploy/view_logs.sh

# View logs from specific service
./scripts/deploy/view_logs.sh pryv-server
./scripts/deploy/view_logs.sh caddy-server

# Follow logs in real-time
./scripts/deploy/view_logs.sh pryv-server -f

# View last 50 lines
./scripts/deploy/view_logs.sh -n 50
```

### Stream Logs in Real-Time

```bash
# Stream all services
./scripts/deploy/stream_logs.sh

# Stream specific service
./scripts/deploy/stream_logs.sh pryv-server
```

### View Remote Server Logs

If you have SSH access to your deployment server:

```bash
# View all logs from remote server
./scripts/deploy/view_remote_logs.sh user@dev.pryv.ai

# Follow remote logs
./scripts/deploy/view_remote_logs.sh user@dev.pryv.ai pryv-server -f
```

## Manual Docker Commands

If you prefer using Docker directly:

```bash
# View logs
docker-compose logs pryv-server
docker-compose logs caddy-server

# Follow logs
docker-compose logs -f pryv-server

# Last N lines
docker-compose logs --tail 100 pryv-server

# View logs with timestamps
docker-compose logs -t pryv-server
```

Or using `docker` directly:

```bash
# Find container names
docker ps

# View logs
docker logs pryv-server-container-name
docker logs -f pryv-server-container-name
docker logs --tail 100 pryv-server-container-name
```

## Log Locations

### Docker Logs
- Docker stores logs in: `/var/lib/docker/containers/<container-id>/<container-id>-json.log`
- Logs are automatically rotated (max 10MB, 3 files kept)

### Application Logs
- Flask application logs are output to stdout/stderr (captured by Docker)
- Error logs are also persisted to Pinata/IPFS (see `elog_on_pinata()` in code)
- Debug logs are conditional on `DEBUG_LOGS_ENABLED` environment variable

## Troubleshooting

### No Logs Appearing

1. **Check if containers are running:**
   ```bash
   docker-compose ps
   # or
   docker ps
   ```

2. **Check container status:**
   ```bash
   docker-compose logs --tail 20
   ```

3. **Verify logging configuration:**
   Check `docker-compose.yml` has logging configuration:
   ```yaml
   logging:
     driver: "json-file"
     options:
       max-size: "10m"
       max-file: "3"
   ```

### Logs Too Verbose

1. **Disable debug logs:**
   Set `DEBUG_LOGS_ENABLED=false` in your `.env` file

2. **Filter logs:**
   ```bash
   docker-compose logs pryv-server | grep ERROR
   docker-compose logs pryv-server | grep -i "connection"
   ```

### Viewing Specific Time Range

```bash
# View logs since specific time
docker-compose logs --since 2024-01-26T10:00:00 pryv-server

# View logs between timestamps
docker-compose logs --since 2024-01-26T10:00:00 --until 2024-01-26T11:00:00 pryv-server
```

## Log Analysis

### Common Issues to Look For

1. **Connection Errors:**
   ```bash
   docker-compose logs pryv-server | grep -i "connection\|refused\|reset"
   ```

2. **TLS/SSL Errors:**
   ```bash
   docker-compose logs caddy-server | grep -i "tls\|ssl\|certificate"
   ```

3. **Application Errors:**
   ```bash
   docker-compose logs pryv-server | grep -i "error\|exception\|traceback"
   ```

4. **Rate Limiting:**
   ```bash
   docker-compose logs pryv-server | grep -i "rate limit\|429"
   ```

## Advanced: Log Aggregation

For production deployments, consider:

1. **Docker Logging Drivers:**
   - `syslog` - Send to syslog server
   - `gelf` - Send to Graylog
   - `fluentd` - Send to Fluentd
   - `awslogs` - Send to CloudWatch (AWS)

2. **Example: Send to syslog:**
   ```yaml
   logging:
     driver: "syslog"
     options:
       syslog-address: "tcp://logs.example.com:514"
       tag: "pryv-server"
   ```

3. **Centralized Logging:**
   - Use ELK Stack (Elasticsearch, Logstash, Kibana)
   - Use Loki + Grafana
   - Use Datadog, New Relic, or similar

## Environment Variables

Control logging behavior with these environment variables:

- `DEBUG_LOGS_ENABLED` - Enable/disable debug logging (default: false in production)
- `LOG_LEVEL` - Set log level (if supported by application)

## Security Notes

- Logs may contain sensitive information (PII, API keys in errors)
- Ensure log files are properly secured
- Consider log sanitization for production
- Rotate logs regularly to prevent disk space issues

## Next Steps

- Set up log monitoring alerts for critical errors
- Configure log retention policies
- Integrate with monitoring tools (Prometheus, Grafana, etc.)
- Set up centralized logging for multiple deployments
