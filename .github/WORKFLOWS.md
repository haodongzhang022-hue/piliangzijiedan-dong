# GitHub Deployment & Local Collaboration

This directory contains the GitHub Actions workflows and local collaboration infrastructure for deploying and managing agent-based work automation.

## Overview

The repository now supports a complete local-to-GitHub-to-agent workflow:

```
Local Development
       ↓
Create requirement (commit with 'req:' marker)
       ↓
Push to GitHub
       ↓
GitHub Actions CI runs (via ci.yml)
       ↓
Issue created from requirement (via local-sync.yml)
       ↓
Agent sees work in pool (via issue-handler.yml)
       ↓
Agent claims and processes work
       ↓
Agent creates PR
       ↓
Review and merge
       ↓
Deploy to production (via deploy.yml)
```

## Quick Start

### For First-Time Setup

```bash
# 1. Set up GitHub repository
bash scripts/setup-local-sync.sh

# 2. Configure GitHub secrets (see docs/GITHUB-SETUP.md)
gh secret set GATEWAY_OPERATOR_TOKEN -b "$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
gh secret set GATEWAY_AUDIT_KEY -b "$(python3 -c 'import secrets;print(secrets.token_hex(32))')"

# 3. Test the setup
gh workflow run ci.yml
```

### For Daily Development

```bash
# Create a feature branch
git checkout -b feature/my-feature

# Make changes with requirement marker if you want agent help
git commit -m "req: need agent to handle X"

# Push to GitHub
git push -u origin feature/my-feature

# GitHub Actions automatically run CI
# Issues are created for requirements
# Agents can pick up work
```

## Workflow Files

### `.github/workflows/ci.yml`
- **Trigger**: Every push to any branch
- **Purpose**: Run all test suites and signal lights
- **Jobs**:
  - Setup: Initialize test environment
  - Tests-all: Run complete test suite
  - Admin-console: Test admin panel
  - Agent-contract: Verify wire protocol
  - Agent-gateway: Test work pool
  - Work-pool: Test job scheduling
  - Agent-signing: Test request signatures
  - Branch-convergence: Verify merge state (main only)

### `.github/workflows/issue-handler.yml`
- **Trigger**: Issues opened/labeled, comments created
- **Purpose**: Create work pool entries from issues and handle agent mentions
- **Jobs**:
  - issue-to-work: Convert GitHub issues to work pool entries
  - issue-comment-ping: Handle @agent and @copilot mentions

### `.github/workflows/local-sync.yml`
- **Trigger**: Manual dispatch, hourly schedule
- **Purpose**: Synchronize local requirements with GitHub issues
- **Jobs**:
  - sync-requirements: Push local requirements to issues
  - sync-issues: Pull GitHub issues to local state
  - sync-status: Report sync status

### `.github/workflows/deploy.yml`
- **Trigger**: Manual dispatch, deploy/* branches
- **Purpose**: Deploy gateway and agent infrastructure
- **Jobs**:
  - validate: Verify deployment readiness
  - build: Build gateway artifacts
  - deploy-gateway: Deploy to target environment
  - verify-deployment: Post-deployment checks

## Configuration

### Environment Variables

**In GitHub Secrets** (see `docs/GITHUB-SETUP.md`):
- `GATEWAY_OPERATOR_TOKEN`: Authentication for gateway operations
- `GATEWAY_AUDIT_KEY`: Cryptographic key for audit verification

**Local Environment** (`.env` file, not committed):
```bash
export GITHUB_TOKEN=$(gh auth token)
export GATEWAY_OPERATOR_TOKEN="your_token"
export GATEWAY_AUDIT_KEY="your_key"
```

### Workflow Customization

Each workflow can be customized by editing the YAML file:

```bash
# Edit the CI workflow
vim .github/workflows/ci.yml

# Edit the deployment workflow
vim .github/workflows/deploy.yml

# View workflow details
gh workflow view ci.yml
```

## Status and Monitoring

### View Workflow Runs

```bash
# List recent workflow runs
gh run list

# View specific workflow
gh workflow view ci.yml

# View run details
gh run view RUN_ID --log

# View failed jobs
gh run list --status failed
```

### Monitor Work Pool

```bash
# View work queue
python3 -m admin.gateway --work

# View statistics
python3 -m admin.gateway --work-stats

# View specific work
python3 -m admin.gateway --work | grep WORK_ID
```

### Check Sync Status

```bash
# View local sync state
python3 admin/local_sync.py status

# View created issues from requirements
python3 admin/local_sync.py status | grep created_issues
```

## Troubleshooting

### Workflow not running
```bash
# Check if Actions are enabled
gh repo view --json isPrivate

# Verify workflow file syntax
python3 -c "import yaml; yaml.safe_load(open('.github/workflows/ci.yml'))"

# Manually trigger workflow
gh workflow run ci.yml

# Check recent runs
gh run list --limit 5
```

### Issues not being created from requirements
```bash
# Check workflow status
gh run list --workflow issue-handler.yml

# View recent issues
gh issue list --state open

# Check sync status
python3 admin/local_sync.py status

# Manually trigger sync
gh workflow run local-sync.yml -f sync_type=requirements
```

### Agent not claiming work
```bash
# Check work pool
python3 -m admin.gateway --work

# Check mode
python3 -m admin.gateway --mode

# Switch to manual mode if needed
python3 -m admin.gateway --mode manual
```

## Security

All workflows follow the principle of least privilege:
- Each job has explicit `permissions` block
- Only required GitHub token scopes are used
- Sensitive operations are protected by operator token
- Audit chain ensures data integrity

For security details, see:
- `docs/SECURITY.md`: Full security model
- `docs/GITHUB-SETUP.md`: Token generation and management
- `.github/workflows/*.yml`: Workflow security configuration

## Documentation

- **Quick Start**: `docs/QUICKSTART-LOCAL-GITHUB.md` (5-minute setup)
- **Full Guide**: `docs/LOCAL-GITHUB-COLLABORATION.md` (complete workflow)
- **GitHub Setup**: `docs/GITHUB-SETUP.md` (repository configuration)
- **Admin Console**: `docs/ADMIN-CONSOLE.md` (management interface)
- **Work Pool**: `docs/WORK-POOL.md` (job scheduling)
- **Agent Onboarding**: `docs/AGENT-ONBOARDING.md` (agent integration)

## Examples

### Local Requirement → Issue → Agent

1. **Develop locally**:
   ```bash
   git checkout -b feature/cache-optimization
   # Make changes
   git commit -m "req: optimize cache layer for performance"
   git push
   ```

2. **Issue created automatically**:
   - GitHub Actions CI runs
   - Issue #123 created: "Issue #123: optimize cache layer..."
   - Work pool entry created with handoff enabled

3. **Agent claims work**:
   ```bash
   python3 docs/examples/agent_client.py --post-job "Issue #123: optimize..." --work-once
   ```

4. **Agent completes and reports**:
   ```bash
   python3 docs/examples/agent_client.py --finish-work work_id_here
   ```

5. **Review and merge**:
   ```bash
   gh pr view PR_NUMBER --web
   gh pr merge PR_NUMBER
   ```

### Manual Work Creation

```bash
# Create work manually
python3 -m admin.gateway --work-create '{
  "title": "Task name",
  "priority": 80,
  "handoff": true,
  "issue_number": 123,
  "repo": "owner/repo"
}'

# Check work pool
python3 -m admin.gateway --work

# Monitor status
python3 -m admin.gateway --work-stats
```

## Development

### Adding a New Workflow

1. Create new workflow file: `.github/workflows/my-workflow.yml`
2. Include explicit `permissions` block
3. Test locally: `gh workflow run my-workflow.yml`
4. Add to documentation
5. Commit and push

### Modifying Existing Workflows

1. Edit the workflow file
2. Validate YAML: `python3 -c "import yaml; yaml.safe_load(open('.github/workflows/my-workflow.yml'))"`
3. Test: `gh workflow run my-workflow.yml`
4. Commit with clear message describing changes

### Testing Workflows Locally

```bash
# Run CI workflow
gh workflow run ci.yml

# View progress
gh run list --limit 1

# View detailed logs
gh run view RUN_ID --log
```

## Support and Issues

- **GitHub Issues**: Create issue in this repository
- **Documentation**: See `docs/` directory
- **Admin Console**: Run `python3 -m admin --serve --port 8090`
- **Gateway Status**: Run `python3 -m admin.gateway --health`

## License

See LICENSE file in repository root.
