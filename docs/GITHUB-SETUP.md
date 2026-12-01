# GitHub Setup Guide

This guide walks you through setting up your GitHub repository to enable the local-GitHub collaboration features.

## Prerequisites

- GitHub repository access
- GitHub CLI (`gh`) installed: https://cli.github.com
- Python 3.11+

## Step 1: Generate Security Tokens

Create secure tokens for gateway operations:

```bash
# Generate operator token
export OPERATOR_TOKEN=$(python3 -c 'import secrets;print(secrets.token_hex(16))')
echo "GATEWAY_OPERATOR_TOKEN=$OPERATOR_TOKEN"

# Generate audit key
export AUDIT_KEY=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
echo "GATEWAY_AUDIT_KEY=$AUDIT_KEY"
```

**⚠️ Important**: Save these tokens securely. You'll need them to configure GitHub secrets.

## Step 2: Configure GitHub Secrets

Add secrets to your GitHub repository:

```bash
# Replace <repo> with your repository path (e.g., username/repo-name)
# Replace token values with generated values from Step 1

gh secret set GATEWAY_OPERATOR_TOKEN -b "$OPERATOR_TOKEN" --repo <repo>
gh secret set GATEWAY_AUDIT_KEY -b "$AUDIT_KEY" --repo <repo>
```

You can also do this via web UI:
1. Go to your repository Settings → Secrets and variables → Actions
2. Click "New repository secret"
3. Add each secret with the values from Step 1

### Available Secrets Reference

| Secret | Purpose | Required | Default |
|--------|---------|----------|---------|
| `GATEWAY_OPERATOR_TOKEN` | Authentication for gateway management operations | ✓ | Generated on first run |
| `GATEWAY_AUDIT_KEY` | Cryptographic key for audit chain verification | ✗ | Predictable fallback (not secure) |
| `GITHUB_TOKEN` | Automatic GitHub authentication (provided by GitHub Actions) | ✓ | Automatic |

## Step 3: Enable Workflows

Ensure GitHub Actions are enabled in your repository:

```bash
# Check if Actions are enabled
gh repo view <repo> --json isPrivate

# If Actions are disabled, enable them via web UI:
# Settings → Actions → General → Allow all actions and reusable workflows
```

### Verify Workflow Files

Check that all workflow files are present:

```bash
ls -la .github/workflows/
```

Should show:
- `ci.yml` - Main CI pipeline
- `deploy.yml` - Deployment workflow
- `issue-handler.yml` - Issue automation
- `local-sync.yml` - Local-GitHub sync

## Step 4: Create Personal Access Token (PAT)

For local development with GitHub integration:

```bash
# Create a new PAT from GitHub settings
# 1. Go to https://github.com/settings/tokens
# 2. Click "Generate new token (classic)"
# 3. Select scopes:
#    - repo (full control)
#    - issues (read/write)
#    - actions (read/write)
# 4. Copy the token

# Configure in your shell
export GITHUB_TOKEN=your_pat_here
# Or add to ~/.bashrc / ~/.zshrc for persistence
```

Alternatively, use GitHub CLI:

```bash
# Authenticate with GitHub
gh auth login

# Get the token for use in scripts
export GITHUB_TOKEN=$(gh auth token)
```

## Step 5: Test the Setup

Verify everything is configured correctly:

```bash
# Test GitHub authentication
gh auth status

# Check repository access
gh repo view

# List recent workflow runs
gh run list --limit 5

# Check if secrets are configured (without revealing values)
gh secret list
```

## Step 6: Configure Environment Variables Locally

Create a `.env` file for local development (do NOT commit this file):

```bash
# .env (add to .gitignore)
export GITHUB_TOKEN=$(gh auth token)
export GATEWAY_OPERATOR_TOKEN="your_operator_token"
export GATEWAY_AUDIT_KEY="your_audit_key"
export GATEWAY_NOTIFY_URL="https://your-webhook-endpoint/notify"  # Optional
```

Load environment variables:

```bash
source .env
```

Or add to your shell profile (`~/.bashrc` or `~/.zshrc`):

```bash
# GitHub and Gateway Configuration
if command -v gh &> /dev/null; then
    export GITHUB_TOKEN=$(gh auth token 2>/dev/null)
fi

# Sensitive tokens (store securely, don't commit)
export GATEWAY_OPERATOR_TOKEN="your_operator_token"
export GATEWAY_AUDIT_KEY="your_audit_key"
```

## Step 7: Configure Branch Protection (Optional but Recommended)

Protect your main branch to ensure code quality:

```bash
# Via web UI:
# 1. Go to Settings → Branches
# 2. Add rule for main branch
# 3. Enable "Require status checks to pass before merging"
# 4. Require all test workflows to pass
```

Or via CLI:

```bash
# Check current branch protection
gh api repos/{owner}/{repo}/branches/main/protection

# Note: Full protection configuration via CLI requires additional setup
```

## Step 8: Test Issue-to-Agent Flow

Create a test issue to verify the integration:

```bash
# Create a test issue
gh issue create \
  --title "Test: Local-GitHub collaboration" \
  --body "This is a test issue for the local-GitHub collaboration feature"

# View the created issue
gh issue list

# Check if workflow was triggered
gh run list --limit 5

# View workflow run details
gh run view RUN_ID --log
```

## Step 9: Configure Notifications (Optional)

Set up webhook notifications for important events:

```bash
# Set webhook URL for mode changes
gh secret set GATEWAY_NOTIFY_URL \
  -b "https://your-webhook-endpoint/notify" \
  --repo <repo>

# Test webhook delivery
# 1. Set up a test endpoint (e.g., using RequestBin or webhook.site)
# 2. Configure the URL in GitHub secrets
# 3. Trigger a manual workflow dispatch
```

## Step 10: Documentation and Team Onboarding

Share setup instructions with your team:

```bash
# Generate a quick reference for team members
cat docs/QUICKSTART-LOCAL-GITHUB.md

# Point team to full documentation
# - docs/LOCAL-GITHUB-COLLABORATION.md (comprehensive guide)
# - docs/GITHUB-SETUP.md (this file - setup instructions)
# - docs/QUICKSTART-LOCAL-GITHUB.md (quick start for daily use)
```

## Troubleshooting

### "Workflow failed with 401 Unauthorized"

**Cause**: Missing or invalid `GITHUB_TOKEN`

**Solution**:
```bash
# GitHub Actions automatically provides GITHUB_TOKEN
# If using custom scripts, ensure GITHUB_TOKEN is set
export GITHUB_TOKEN=$(gh auth token)
```

### "GATEWAY_OPERATOR_TOKEN not configured"

**Cause**: Secret not set in GitHub

**Solution**:
```bash
# Generate and set the secret
OPERATOR_TOKEN=$(python3 -c 'import secrets;print(secrets.token_hex(16))')
gh secret set GATEWAY_OPERATOR_TOKEN -b "$OPERATOR_TOKEN"
```

### "Workflow not triggering on push"

**Cause**: GitHub Actions not enabled or workflow file has syntax error

**Solution**:
```bash
# Verify YAML syntax
python3 -c "import yaml; yaml.safe_load(open('.github/workflows/ci.yml'))"

# Check if workflows are enabled
gh repo view --json isPrivate

# Manually trigger workflow to test
gh workflow run ci.yml
```

### "Cannot create issues via workflow"

**Cause**: Missing `issues: write` permission in workflow

**Solution**: The workflows already have correct permissions. If still failing:
```bash
# Check GitHub Actions logs
gh run list --limit 1 --status failed
gh run view RUN_ID --log

# Verify repository permissions
gh repo view --json isPrivate
```

## Security Best Practices

1. **Never commit secrets**: Add `.env` and other secret files to `.gitignore`
2. **Rotate tokens regularly**: Regenerate tokens at least quarterly
3. **Use least privilege**: Only enable necessary permissions for each secret
4. **Monitor access**: Review GitHub action logs regularly
5. **Audit changes**: Enable branch protection and require reviews
6. **Store safely**: Use GitHub Secrets, not environment variables in code

## Support

For help with:
- **GitHub Setup**: See this file
- **Local Development**: See `docs/LOCAL-GITHUB-COLLABORATION.md`
- **Quick Start**: See `docs/QUICKSTART-LOCAL-GITHUB.md`
- **GitHub Issues**: Create an issue in your repository

## Next Steps

1. ✅ Configure GitHub secrets (Step 2)
2. ✅ Enable workflows (Step 3)
3. ✅ Create PAT (Step 4)
4. ✅ Test setup (Step 5)
5. Run the first workflow: `gh workflow run ci.yml`
6. Create a test issue to verify agent handoff
7. See `docs/LOCAL-GITHUB-COLLABORATION.md` for daily workflows
