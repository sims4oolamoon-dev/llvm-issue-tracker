import argparse
from .config import load_config, env
from .github_api import GitHub
from .storage import GistStore
from .telegram import Telegram
from .engine import process_updates, run_discovery


def main():
    parser = argparse.ArgumentParser(description="LLVM Issue Scout")
    parser.add_argument("--once", action="store_true", help="run one discovery cycle (default)")
    parser.add_argument("--force", action="store_true", help="force new issue scan")
    parser.add_argument("--dry-run", action="store_true", help="log Telegram calls without sending")
    args = parser.parse_args()

    cfg = load_config()
    gh = GitHub(env("TOKEN_SCOUT"))
    store = GistStore(env("TOKEN_SCOUT"))
    dry_run = args.dry_run or env("DRY_RUN", "false").lower() == "true"
    tg = Telegram(env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID"), dry_run=dry_run)

    process_updates(tg, store, cfg)
    run_discovery(cfg, gh, tg, store, force=args.force)


if __name__ == "__main__":
    main()
