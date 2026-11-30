import argparse
from .config import load_config, env
from .github_api import GitHub
from .storage import GistStore
from .telegram import Telegram
from .engine import process_updates, run_discovery

def main():
    parser = argparse.ArgumentParser(description="LLVM Issue Scout")
    parser.add_argument("--once", action="store_true", help="run one discovery cycle")
    parser.add_argument("--force", action="store_true", help="force new issue scan")
    args = parser.parse_args()

    cfg = load_config()
    gh = GitHub(env("GITHUB_TOKEN_SCOUT"))
    store = GistStore(env("GITHUB_TOKEN_SCOUT"))
    tg = Telegram(env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID"),
                  dry_run=env("DRY_RUN", "false").lower() == "true")

    process_updates(tg, store)
    run_discovery(cfg, gh, tg, store, force=args.force)

if __name__ == "__main__":
    main()
