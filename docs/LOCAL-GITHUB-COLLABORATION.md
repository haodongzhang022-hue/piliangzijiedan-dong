# Local-GitHub Collaboration Guide

This guide explains how to use this repository for local development with GitHub integration and agent-based automation.

## Overview

The repository supports three levels of collaboration:

1. **Local Development**: Work locally with full control
2. **GitHub Integration**: Push requirements/issues to GitHub automatically
3. **Agent Handoff**: Automatically hand work to agents for completion

## Setup

### Prerequisites

- Python 3.11+
- Git with GitHub CLI (`gh`) installed
- Personal Access Token (PAT) with appropriate permissions

### Create PAT for Local Sync

```bash
# Generate a PAT with these scopes:
# - repo (full control of private/public repositories)
# - issues (read/write)
# - actions (manage workflows)

gh auth login  # or set GH_TOKEN environment variable
```

### Initialize Local Workspace

```bash
git clone https://github.com/yourusername/piliangzijiedan-dong.git
cd piliangzijiedan-dong

# Optional: Set up environment
export GITHUB_TOKEN=$(gh auth token)
export GATEWAY_OPERATOR_TOKEN="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
```

## Workflow

### 1. Local Development

Develop locally as normal:

```bash
# Create a feature branch
git checkout -b feature/my-feature

# Make changes, commit
git add .
git commit -m "feat: implement feature"

# Push to GitHub
git push -u origin feature/my-feature
```

### 2. Create Requirements Locally

Create requirement markers in your commits:

```bash
# Using commit messages with markers
git commit -m "req: need agent to refactor module X"

# Or in code comments
# req: implement async support for feature Y
```

### 3. Trigger Issue Creation

Sync local requirements to GitHub issues:

```bash
# Manual trigger
gh workflow run local-sync.yml -f sync_type=requirements

# Or automatic (runs hourly)
# Issues are automatically created from requirements markers
```

### 4. Agent Handoff

When an issue is created, the system automatically:

1. Creates a work pool entry in the agent gateway
2. Marks it for handoff (`handoff: true`)
3. Sets priority based on issue labels/content
4. Notifies configured agents

```bash
# Check work pool status
export GATEWAY_DB=~/.piliangzijiedan/gateway.sqlite3
python3 -m admin.gateway --work-stats

# View queue
python3 -m admin.gateway --work

# Manually create work (for testing)
python3 -m admin.gateway --work-create '{
  "title": "Task name",
  "priority": 80,
  "handoff": true
}'
```

### 5. Agent Collaboration

Once work is handed off:

```bash
# Agent claims work
python3 docs/examples/agent_client.py --post-job "Task name" --work-once

# Agent periodically renews lease
python3 docs/examples/agent_client.py --renew-work work_id_here

# Agent finishes work and reports
python3 docs/examples/agent_client.py --finish-work work_id_here
```

## GitHub Workflows

### CI Pipeline (`ci.yml`)

Automatically runs on every push:
- Signal light tests
- Admin console validation
- Agent contract verification
- Gateway tests
- Branch convergence checks

### Issue Handler (`issue-handler.yml`)

Triggered on:
- New issues created
- Issues labeled
- Comments with @agent or @copilot

Actions:
- Creates work pool entries
- Acknowledges agent mentions
- Logs activity for audit trail

### Local Sync (`local-sync.yml`)

Runs hourly or on demand:
- Syncs local requirements to issues
- Updates issue status from local
- Reports sync status

**Manual trigger:**
```bash
gh workflow run local-sync.yml -f sync_type=requirements
gh workflow run local-sync.yml -f sync_type=issues
gh workflow run local-sync.yml -f sync_type=status
```

### Deployment (`deploy.yml`)

Manual deployment to environments:

```bash
# Deploy to development
gh workflow run deploy.yml -f environment=dev -f enable_auto_mode=false

# Deploy to production with auto mode
gh workflow run deploy.yml -f environment=production -f enable_auto_mode=true
```

## Environment Variables

### Required for Full Functionality

```bash
# GitHub authentication
export GITHUB_TOKEN="your_pat_here"

# Gateway security (generate once, store securely)
export GATEWAY_OPERATOR_TOKEN="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
export GATEWAY_AUDIT_KEY="$(python3 -c 'import secrets;print(secrets.token_hex(32))')"

# Optional: Webhook for notifications on mode changes
export GATEWAY_NOTIFY_URL="https://your-webhook-endpoint/notify"

# Optional: Restrict endpoints to private networks
export GATEWAY_ALLOW_PRIVATE_ENDPOINT="1"  # Set to allow, unset to deny
```

### Store in GitHub Secrets

```bash
gh secret set GATEWAY_OPERATOR_TOKEN -b "$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
gh secret set GATEWAY_AUDIT_KEY -b "$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
```

## Work Pool Lifecycle

### States

```
pending → active → (renewed) → finished
   ↓                             ↑
   └─────→ claimed ──→ in_progress ┘
```

### Attributes

- **priority**: Higher numbers claim sooner (0-100)
- **handoff**: Set `true` to allow agent claiming; `false` for manual only
- **lease_sec**: Seconds before lease expires (default: 3600)
- **retry_limit**: Max renewal attempts before timeout

### Commands

```bash
# Local gateway (testing)
export GATEWAY_DB=~/.piliangzijiedan/gateway.sqlite3

# View queue
python3 -m admin.gateway --work

# Create work
python3 -m admin.gateway --work-create '{"title":"...","priority":80,"handoff":true}'

# Claim (for local testing, must specify agent ID)
python3 -m admin.gateway --work-claim agt_local_test

# Renew lease
python3 -m admin.gateway --work-renew work_id_here

# Finish work
python3 -m admin.gateway --work-finish work_id_here

# Statistics
python3 -m admin.gateway --work-stats
```

## Mode Switching

The gateway has three modes:

- **auto**: Agents automatically claim and dispatch work
- **manual**: Only explicitly handed work is claimed
- **off**: Gateway disabled

```bash
# Check current mode
python3 -m admin.gateway --mode

# Switch mode
python3 -m admin.gateway --mode manual   # Default, safe
python3 -m admin.gateway --mode auto     # Enable auto dispatch
python3 -m admin.gateway --mode off      # Disable gateway

# View health check
python3 -m admin.gateway --health
```

## Security

### Authentication

- Operator token (`X-Operator-Token`): For management operations
- Agent tokens: For work claiming and renewal (HMAC-signed)
- Signing key: For request signature verification

### Signing Requests

For secure agent communication:

```bash
export GATEWAY_OPERATOR_SIGNING_KEY="your_signing_key"

# Sign a request
python3 -m admin.gateway --sign GET --path /api/v1/meta

# Verify signature on server side
python3 -m admin.gateway --verify-signing
```

### Audit Trail

View and verify audit chain:

```bash
# Check audit integrity
python3 -m admin.gateway --audit-verify

# Clean up old nonce entries
python3 -m admin.gateway --maintenance --nonce-keep-sec 600
```

## Troubleshooting

### Gateway not responding

```bash
# Check if database exists and is accessible
ls -la ~/.piliangzijiedan/gateway.sqlite3

# Reset gateway (clears all state)
rm ~/.piliangzijiedan/gateway.sqlite3
python3 -m admin.gateway --work-stats  # Recreates DB
```

### Work not being claimed

```bash
# Check mode
python3 -m admin.gateway --mode

# If in 'off' mode, enable:
python3 -m admin.gateway --mode manual

# Check if handoff is enabled
python3 -m admin.gateway --work | grep -i handoff
```

### Agent not responding

```bash
# Check work pool for timeout
python3 -m admin.gateway --work-stats

# View lease expiration
python3 -m admin.gateway --work | grep -E 'id|holder|lease_until'

# Force reclaim (if agent crashed)
python3 -m admin.gateway --work-reclaim work_id_here
```

## Examples

### Local Requirement → Issue → Agent

1. **Develop locally**:
   ```bash
   git checkout -b feature/cache-optimization
   # Make changes
   git commit -m "req: optimize cache layer for performance"
   git push
   ```

2. **Create issue from requirement**:
   ```bash
   gh workflow run local-sync.yml -f sync_type=requirements
   # Wait for workflow to complete
   gh issue list --state=open  # View created issue
   ```

3. **Agent claims work**:
   ```bash
   # In agent environment
   python3 docs/examples/agent_client.py --post-job "Issue #123: optimize cache" --work-once
   ```

4. **Agent completes work**:
   ```bash
   # Agent creates PR, marks as done
   python3 docs/examples/agent_client.py --finish-work work_id_here
   ```

5. **Review and merge**:
   ```bash
   gh pr view PR_NUMBER --web  # Review
   gh pr merge PR_NUMBER  # Merge after review
   ```

## API Endpoints

When gateway is running (`python3 -m admin.gateway --serve`):

```bash
# Health check
curl http://localhost:8091/api/v1/health

# View metadata
curl http://localhost:8091/api/v1/meta

# Work pool operations (require auth)
curl -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN" \
  http://localhost:8091/api/v1/work

# Create work
curl -X POST -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title":"...","priority":80,"handoff":true}' \
  http://localhost:8091/api/v1/work
```

## Next Steps

1. Configure GitHub secrets for your repository
2. Test workflows locally: `bash tests/test_*.sh`
3. Create a test issue to verify agent integration
4. Configure webhook URL for production notifications
5. Set up monitoring for work pool and gateway health

## Support

For issues or questions about:
- **Local development**: See [README.md](../README.md)
- **Agent gateway**: See [docs/AGENT-ONBOARDING.md](../docs/AGENT-ONBOARDING.md)
- **Work pool**: See [docs/WORK-POOL.md](../docs/WORK-POOL.md)
- **Security**: See [docs/SECURITY.md](../docs/SECURITY.md)
