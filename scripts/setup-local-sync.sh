#!/bin/bash
# Local-GitHub Collaboration Setup Script
# This script sets up local development environment with GitHub integration

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

echo "==== Local-GitHub Collaboration Setup ===="
echo "Project root: $PROJECT_ROOT"
echo ""

# Check prerequisites
echo "Checking prerequisites..."

if ! command -v git &> /dev/null; then
    echo "❌ git not found. Please install git."
    exit 1
fi
echo "✓ git"

if ! command -v python3 &> /dev/null; then
    echo "❌ python3 not found. Please install Python 3.11+"
    exit 1
fi
echo "✓ python3"

if ! command -v gh &> /dev/null; then
    echo "⚠️  gh (GitHub CLI) not found. Install from https://cli.github.com"
    echo "   Some features will be limited without GitHub CLI"
else
    echo "✓ gh"
fi

echo ""
echo "==== Initializing Python environment ===="

# Create venv if it doesn't exist
if [ ! -d "$PROJECT_ROOT/.venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv "$PROJECT_ROOT/.venv"
    echo "✓ Virtual environment created"
else
    echo "✓ Virtual environment exists"
fi

# Activate venv
source "$PROJECT_ROOT/.venv/bin/activate"
echo "✓ Virtual environment activated"

echo ""
echo "==== Setting up local collaboration ===="

# Initialize sync state
echo "Initializing sync configuration..."
python3 "$PROJECT_ROOT/admin/local_sync.py" init

echo ""
echo "==== Generating security tokens ===="

# Generate or warn about operator token
if [ -z "$GATEWAY_OPERATOR_TOKEN" ]; then
    echo "Generating GATEWAY_OPERATOR_TOKEN..."
    OPERATOR_TOKEN=$(python3 -c 'import secrets;print(secrets.token_hex(16))')
    echo "GATEWAY_OPERATOR_TOKEN=$OPERATOR_TOKEN"
    echo "⚠️  Save this token securely. It will be used for all gateway operations."
else
    echo "✓ GATEWAY_OPERATOR_TOKEN already set"
fi

# Generate or warn about audit key
if [ -z "$GATEWAY_AUDIT_KEY" ]; then
    echo ""
    echo "Generating GATEWAY_AUDIT_KEY..."
    AUDIT_KEY=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
    echo "GATEWAY_AUDIT_KEY=$AUDIT_KEY"
    echo "⚠️  Save this key securely. It is used for audit chain verification."
else
    echo "✓ GATEWAY_AUDIT_KEY already set"
fi

echo ""
echo "==== Checking GitHub authentication ===="

if command -v gh &> /dev/null; then
    if gh auth status &> /dev/null; then
        echo "✓ GitHub authentication configured"
        USER=$(gh api user -q .login)
        echo "  Authenticated as: $USER"
    else
        echo "⚠️  GitHub authentication not configured"
        echo "   Run: gh auth login"
    fi
else
    echo "⚠️  GitHub CLI not installed"
    echo "   Install from: https://cli.github.com"
    echo "   Or set GITHUB_TOKEN environment variable"
fi

echo ""
echo "==== Running tests ===="

cd "$PROJECT_ROOT"

echo "Running admin console tests..."
bash tests/test_admin_console.sh 2>&1 | tail -5

echo ""
echo "✅ Setup complete!"
echo ""
echo "Next steps:"
echo "1. Configure environment variables in your shell profile (~/.bashrc or ~/.zshrc):"
echo ""
echo "   export GATEWAY_OPERATOR_TOKEN='$OPERATOR_TOKEN'"
echo "   export GATEWAY_AUDIT_KEY='$AUDIT_KEY'"
echo "   export GITHUB_TOKEN=\$(gh auth token)"
echo ""
echo "2. Source your shell profile:"
echo "   source ~/.bashrc  # or ~/.zshrc"
echo ""
echo "3. Try it out:"
echo "   python3 -m admin.gateway --work-stats"
echo "   python3 -m admin --serve --port 8090"
echo ""
echo "4. See documentation:"
echo "   cat docs/LOCAL-GITHUB-COLLABORATION.md"
echo ""
