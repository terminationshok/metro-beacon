#!/bin/bash
set -euo pipefail
export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND='ssh -o BatchMode=yes -o ConnectTimeout=15'
source_repo=/srv/metro-beacon
web_root=/var/www/metro-beacon

# Serialize webhook deliveries and manual deployments.
exec 9>>"$source_repo/.git/metro-beacon-deploy.lock"
flock 9
if [[ $(git -C "$source_repo" branch --show-current) != main ]] ||
   [[ -n $(git --no-optional-locks -C "$source_repo" status --porcelain --untracked-files=no) ]]; then
    echo "Expected a clean main checkout at $source_repo" >&2
    exit 1
fi

git -C "$source_repo" fetch origin refs/heads/main:refs/remotes/origin/main
target=$(git -C "$source_repo" rev-parse refs/remotes/origin/main)
git -C "$source_repo" merge --ff-only "$target"
if [[ $(git -C "$source_repo" rev-parse HEAD) != "$target" ]]; then
    echo "Checkout did not reach $target" >&2
    exit 1
fi

# Export the tracked static files for this commit. Git metadata, backend code,
# development files and untracked files never enter the nginx document root.
staging=$(mktemp -d)
trap 'rm -rf -- "$staging"' EXIT
git -C "$source_repo" archive "$target:frontend/html" | tar -x -C "$staging"
chmod 0755 "$staging"
rsync -a --delete --delay-updates --safe-links "$staging/" "$web_root/"

sudo -n /usr/bin/systemctl restart metro-beacon.service
for attempt in {1..15}; do
    if curl -fsS --max-time 2 http://127.0.0.1:8000/api/health; then
        printf '\nDeployed %s\n' "$target"
        exit 0
    fi
    sleep 1
done
echo 'Backend health check failed' >&2
exit 1
