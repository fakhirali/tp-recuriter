#!/usr/bin/env bash
# Deploy TPRecruiter to the GCP VM that runs tp.finityalpha.com.
#
# Set GCP_PROJECT (required) and optionally GCP_INSTANCE, GCP_ZONE, GCP_ACCOUNT.
# Example:
#   GCP_PROJECT=finityalpha ./deploy.sh
set -euo pipefail

: "${GCP_PROJECT:?set GCP_PROJECT to the GCP project that holds the VM}"
INSTANCE="${GCP_INSTANCE:-tp-recruiter}"
ZONE="${GCP_ZONE:-us-central1-a}"
ACCOUNT="${GCP_ACCOUNT:-$(gcloud config get-value account 2>/dev/null)}"
REMOTE_DIR="${GCP_REMOTE_DIR:-/opt/tp-recruiter}"

cd "$(dirname "$0")"

tar czf /tmp/tp-recruiter.tar.gz \
    --exclude=.venv --exclude=.git --exclude=.agents --exclude=logs \
    --exclude=recordings \
    --exclude=__pycache__ --exclude=.ruff_cache --exclude=.vscode --exclude='*.pyc' .

gcloud compute scp /tmp/tp-recruiter.tar.gz "$INSTANCE:/tmp/" \
    --zone="$ZONE" --project="$GCP_PROJECT" --account="$ACCOUNT"

gcloud compute ssh "$INSTANCE" --zone="$ZONE" --project="$GCP_PROJECT" --account="$ACCOUNT" \
    --command="set -e
        sudo tar xzf /tmp/tp-recruiter.tar.gz -C $REMOTE_DIR
        sudo chmod 600 $REMOTE_DIR/.env
        cd $REMOTE_DIR && sudo docker compose up -d --build
        # Caddy caches the app container's address; a rebuild gives it a new
        # one, so restart Caddy before checking the public path.
        sudo docker compose restart caddy
        sleep 5
        curl -fsS http://127.0.0.1/health && echo"
