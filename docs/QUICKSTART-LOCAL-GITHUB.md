# Quick Start: Local-GitHub Collaboration

Get started with local development and GitHub integration in 5 minutes.

## 1. Initial Setup (One-time)

```bash
# Clone the repository
git clone https://github.com/yourusername/piliangzijiedan-dong.git
cd piliangzijiedan-dong

# Run setup script
bash scripts/setup-local-sync.sh

# Configure GitHub (if not already done)
gh auth login
```

## 2. Daily Development Workflow

### Start Local Work

```bash
# Create a feature branch
git checkout -b feature/your-feature

# Make changes
# ... edit files ...

# Commit with requirement marker (if you need agent help)
git commit -m "req: need agent to refactor module X"

# Or create without marker (manual only)
git commit -m "feat: implement feature"

# Push to GitHub
git push -u origin feature/your-feature
```

### Create Issue from Requirement (Optional)

If you marked a requirement, automatically create a GitHub issue:

```bash
# Manual trigger
gh workflow run local-sync.yml -f sync_type=requirements

# Or issues auto-create on regular schedule (hourly)
# Check created issues
gh issue list --state=open
```

### Request Agent Help

Mention agents in issue comments to trigger handoff:

```bash
# Comment on issue with @agent or @copilot
gh issue comment ISSUE_NUMBER -b "Hey @agent, can you help finish this?"
```

## 3. Monitor Work Pool

Check if agents are picking up work:

```bash
# View work queue
python3 -m admin.gateway --work

# See statistics
python3 -m admin.gateway --work-stats

# View details of specific work
python3 -m admin.gateway --work | grep "WORK_ID"
```

## 4. Complete the Workflow

```bash
# Review agent's PR
gh pr view PR_NUMBER --web

# Merge after review
gh pr merge PR_NUMBER

# Local sync
git checkout main
git pull origin main
```

## Common Commands

### Create work manually (testing)

```bash
python3 -m admin.gateway --work-create '{
  "title": "Task name",
  "priority": 80,
  "handoff": true
}'
```

### View sync status

```bash
python3 admin/local_sync.py status
```

### Check gateway health

```bash
python3 -m admin.gateway --health
```

### Reset local state (if needed)

```bash
# Remove local gateway database
rm ~/.piliangzijiedan/gateway.sqlite3

# Reinitialize
python3 -m admin.gateway --work-stats
```

## Troubleshooting

### "GITHUB_TOKEN not set"

```bash
# Option 1: Use GitHub CLI
export GITHUB_TOKEN=$(gh auth token)

# Option 2: Create PAT manually
# 1. Go to https://github.com/settings/tokens
# 2. Generate new token with 'repo' and 'issues' scopes
# 3. export GITHUB_TOKEN=your_token_here
```

### "Workflow not running"

```bash
# Check if workflows are enabled
gh repo view YOUR_REPO --json isPrivate

# View recent workflow runs
gh run list --limit 10

# View specific workflow status
gh workflow view ci.yml
```

### "Agent not claiming work"

```bash
# Check if gateway is in correct mode
python3 -m admin.gateway --mode

# If in 'off', switch to 'manual':
python3 -m admin.gateway --mode manual

# Check if handoff is enabled
python3 -m admin.gateway --work | grep -E 'id|handoff'
```

## Environment Variables

Add these to your `~/.bashrc` or `~/.zshrc`:

```bash
# GitHub authentication
export GITHUB_TOKEN=$(gh auth token)

# Gateway tokens (keep secret!)
export GATEWAY_OPERATOR_TOKEN="your_operator_token"
export GATEWAY_AUDIT_KEY="your_audit_key"
```

## Next Steps

1. **Explore examples**: See `docs/examples/agent_client.py`
2. **Full documentation**: Read `docs/LOCAL-GITHUB-COLLABORATION.md`
3. **Understand work pool**: See `docs/WORK-POOL.md`
4. **Security**: Review `docs/SECURITY.md`

## Still Need Help?

- **Issue tracker**: https://github.com/yourusername/piliangzijiedan-dong/issues
- **Documentation**: `docs/LOCAL-GITHUB-COLLABORATION.md`
- **Admin console**: `python3 -m admin --serve --port 8090`
