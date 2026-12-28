# The settings of the first real campaign, the same in every terminal (docs/first-campaign.md).
# Source it from the repository root, in bash or zsh:   . deploy/campaign-env.sh
# It reads .env, prints no secret, sends nothing and creates nothing.
if [ ! -f deploy/campaign-env.sh ] || [ ! -f .env ]; then
    echo "source this from the repository root, with .env in place" >&2
else
    . ./.env
    # Its own database server. The ledger is tied to it for good, so keep both.
    export WI_DB_PORT="${WI_CAMPAIGN_DB_PORT:-55433}"
    export WI_DATABASE_URL="postgresql+psycopg://$POSTGRES_USER:$POSTGRES_PASSWORD@127.0.0.1:$WI_DB_PORT/$POSTGRES_DB"
    export WI_SEC_USER_AGENT WI_STORAGE_LIMITS
    # Outside ~/Documents, which macOS may sync.
    export WI_DATA="${WI_DATA:-$HOME/weekly-intel-data}"
    export WI_SPIKE_A_ROOT="$WI_DATA/spike-a"
    export WI_DOCUMENTS_DIR="$WI_DATA/documents"
    export WI_TAXONOMIES_DIR="$WI_DATA/taxonomies"
    # The rehearsal of the reviewer workflow sets this one. Here it is always the real one.
    export WI_CONFIG_DIR="$PWD/config"
    # Python skips an installed package whose .pth file macOS has hidden (README, Troubleshooting).
    export PYTHONPATH="$PWD/backend/src"
    export PATH="$PWD/backend/.venv/bin:$PATH"
    echo "campaign settings: database on port $WI_DB_PORT, data in $WI_DATA"
fi
