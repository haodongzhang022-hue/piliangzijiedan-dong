#!/usr/bin/env python3
"""
Local-GitHub Collaboration Configuration and Utilities

This module handles:
- Local requirement tracking
- Issue creation from requirements
- Agent work pool integration
- Sync status management
"""

import os
import json
import sys
from pathlib import Path
from datetime import datetime

CONFIG_DIR = Path.home() / ".piliangzijiedan"
GATEWAY_DB = CONFIG_DIR / "gateway.sqlite3"
SYNC_MARKER_FILE = CONFIG_DIR / "sync_state.json"


class SyncConfig:
    """Manages local-GitHub sync configuration."""
    
    def __init__(self):
        self.config_dir = CONFIG_DIR
        self.config_dir.mkdir(exist_ok=True)
        self.marker_file = SYNC_MARKER_FILE
        self.load()
    
    def load(self):
        """Load sync state from marker file."""
        if self.marker_file.exists():
            with open(self.marker_file, 'r') as f:
                self.state = json.load(f)
        else:
            self.state = {
                'last_sync': None,
                'last_requirement_sync': None,
                'last_issue_sync': None,
                'synced_commits': [],
                'created_issues': [],
            }
            self.save()
    
    def save(self):
        """Save sync state to marker file."""
        with open(self.marker_file, 'w') as f:
            json.dump(self.state, f, indent=2)
    
    def mark_sync(self, sync_type='all'):
        """Mark that sync has occurred."""
        now = datetime.utcnow().isoformat()
        self.state['last_sync'] = now
        
        if sync_type in ('all', 'requirements'):
            self.state['last_requirement_sync'] = now
        
        if sync_type in ('all', 'issues'):
            self.state['last_issue_sync'] = now
        
        self.save()
    
    def add_synced_commit(self, commit_sha, message):
        """Track synced commits."""
        self.state['synced_commits'].append({
            'sha': commit_sha,
            'message': message,
            'synced_at': datetime.utcnow().isoformat(),
        })
        self.save()
    
    def add_created_issue(self, issue_number, title, from_commit=None):
        """Track created issues."""
        self.state['created_issues'].append({
            'number': issue_number,
            'title': title,
            'from_commit': from_commit,
            'created_at': datetime.utcnow().isoformat(),
        })
        self.save()
    
    def get_status(self):
        """Get human-readable sync status."""
        return {
            'config_dir': str(self.config_dir),
            'gateway_db': str(GATEWAY_DB),
            'gateway_db_exists': GATEWAY_DB.exists(),
            'last_sync': self.state.get('last_sync'),
            'synced_commits_count': len(self.state.get('synced_commits', [])),
            'created_issues_count': len(self.state.get('created_issues', [])),
        }


def initialize_local_sync():
    """Initialize local collaboration environment."""
    config = SyncConfig()
    
    print("==== Local-GitHub Collaboration Setup ====")
    print(f"Config directory: {config.config_dir}")
    print(f"Gateway DB: {GATEWAY_DB}")
    print(f"Sync marker: {SYNC_MARKER_FILE}")
    
    # Check for GitHub token
    token = os.getenv('GITHUB_TOKEN')
    if not token:
        print("\n⚠️  GITHUB_TOKEN not set")
        print("   Set it with: export GITHUB_TOKEN=$(gh auth token)")
    else:
        print("✓ GITHUB_TOKEN configured")
    
    # Check for operator token
    op_token = os.getenv('GATEWAY_OPERATOR_TOKEN')
    if not op_token:
        print("\n⚠️  GATEWAY_OPERATOR_TOKEN not set")
        print("   Generate with: python3 -c 'import secrets;print(secrets.token_hex(16))'")
    else:
        print("✓ GATEWAY_OPERATOR_TOKEN configured")
    
    print("\n✅ Setup complete")
    print("\nNext steps:")
    print("1. Configure environment variables in ~/.bashrc or ~/.zshrc")
    print("2. Run: python3 -m admin.gateway --work-stats")
    print("3. See: docs/LOCAL-GITHUB-COLLABORATION.md")


def print_status():
    """Print current sync status."""
    config = SyncConfig()
    status = config.get_status()
    
    print("==== Sync Status ====")
    for key, value in status.items():
        print(f"{key}: {value}")
    
    if config.state.get('synced_commits'):
        print("\nRecent synced commits:")
        for commit in config.state['synced_commits'][-5:]:
            print(f"  - {commit['sha'][:8]}: {commit['message']}")
    
    if config.state.get('created_issues'):
        print("\nRecent created issues:")
        for issue in config.state['created_issues'][-5:]:
            print(f"  - #{issue['number']}: {issue['title']}")


if __name__ == '__main__':
    if len(sys.argv) > 1:
        if sys.argv[1] == 'init':
            initialize_local_sync()
        elif sys.argv[1] == 'status':
            print_status()
        else:
            print(f"Unknown command: {sys.argv[1]}")
            print("Available commands: init, status")
    else:
        print_status()
