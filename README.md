# LLVM Issue Scout

A Python + GitHub Actions + Telegram assistant for discovering and tracking contribution opportunities in `llvm/llvm-project`.

## What it does

- Scans new issues on a configurable interval (default: 30 minutes).
- Searches for older open issues and sends at most five per day (default).
- Evaluates issue labels, text, assignment, activity, linked PR hints and component keywords.
- Scores relevance and estimates difficulty using transparent heuristics.
- Sends Telegram messages with buttons: Interested, Later, Skip, Already taken.
- Tracks decisions and contribution stages in a persistent GitHub Gist.
- Polls Telegram callback updates every five minutes. Discovery itself remains on the 30-minute interval.
- Produces a weekly digest.

**Important:** this is a heuristic triage assistant, not an authoritative LLVM maintainer or ownership detector. It cannot prove that an issue is unclaimed. The report distinguishes `likely available`, `claimed`, and `uncertain`. Always read the issue and check current activity before starting work.

## Requirements

- A GitHub account.
- A Telegram bot created with `@BotFather`.
- A private GitHub Gist for persistent state (created automatically on first run if the token permits it).
- A GitHub fine-grained or classic token with permission to read public repositories and create/update your Gist.
- GitHub Actions enabled in the repository where you install this project.

## Setup

### 1. Create a Telegram bot

1. Open Telegram and message `@BotFather`.
2. Run `/newbot`.
3. Choose a display name and username.
4. Copy the bot token. Keep it secret.
5. Open your new bot and send `/start`.

### 2. Get your Telegram chat ID

The easiest method is to open this URL in a browser after sending `/start`:

`https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates`

Find `message.chat.id`. For a private chat it is usually a positive integer. Do not share the token or the response publicly.

### 3. Create a GitHub token

Create a token that can access public repositories and create/update Gists. For a fine-grained token, enable Gists access if offered. A classic token generally needs the `gist` scope. The scanner only reads `llvm/llvm-project`; it does not write to LLVM.

### 4. Add repository secrets

In your own GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret**.

Add:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `GITHUB_TOKEN_SCOUT` (a PAT with Gist access; do not call it `GITHUB_TOKEN`, which Actions reserves)

### 5. Add the project files

Copy the contents of this archive into your own repository, preserving the folder structure. If you already have a script, keep a backup first. Do not overwrite your old workflow until you have compared it.

### 6. Enable workflow permissions

Open **Settings → Actions → General → Workflow permissions**. The workflow needs read access to repository contents; Gist persistence uses `GITHUB_TOKEN_SCOUT`.

### 7. Configure it

Edit `config.yaml`.

Useful settings:

- `scan_interval_minutes: 30`
- `historical_daily_limit: 5`
- `historical_lookback_days: 730`
- `min_score_new: 45`
- `min_score_historical: 55`
- `categories`: component keywords and labels.
- `good_first_issue_labels` and `medium_labels`: exact label names are configurable.

Start with the included categories. LLVM label names vary over time, so do not assume every component has a dedicated label.

### 8. Run the workflow manually

Open **Actions → LLVM Issue Scout → Run workflow**.

The first run initializes the Gist and records the scan watermark. It may send a few matching issues. If you want a clean first run without a burst of old "new" issues, use `bootstrap_mode: true` for the first run, then set it to `false`.

### 9. Telegram buttons

The workflow polls for button presses every five minutes. A button press may take up to five minutes to be processed. This is deliberate: GitHub Actions is not an always-running Telegram server.

- **Interested**: puts the issue in your investigation backlog.
- **Later**: snoozes it for seven days.
- **Skip**: suppresses future recommendations for that issue.
- **Taken**: marks it as claimed by someone else.
- `/status`: shows your current pipeline counts.
- `/digest`: sends a short backlog digest.
- `/help`: lists commands.

### 10. Your contribution stages

The buttons handle discovery decisions. To move an issue through your work, send:

`/stage 218627 investigating`

Supported stages:

`interested`, `investigating`, `claimed_by_me`, `working`, `pr_submitted`, `merged`, `abandoned`

Use `/stage 218627 working` for example.

## Workflow schedule

The workflow runs every five minutes so Telegram callbacks are handled promptly. The scanner checks whether 30 minutes have elapsed before searching for new issues. Historical discovery is limited to five per day.

GitHub scheduled workflows can be delayed during high load. They are not real-time guarantees.

## Scoring and availability

The score is an explainable heuristic, not a probability:

- component relevance
- Good First Issue / Medium labels
- reproduction and expected-behavior clues
- test hints
- issue clarity
- assignment / linked PR / duplicate / stale signals

The bot does **not** call an issue available merely because it is unassigned. It uses:
- `likely available`: no assignment and no strong claim/PR signal found
- `claimed`: assignment or explicit claim signal found
- `uncertain`: ambiguous activity or evidence

Search API results are incomplete for some relationships. Verify manually.

## Local test

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env
# Fill in the three environment variables
python -m scout --once
python -m pytest -q
```

The local run uses the same Gist backend. To test without sending Telegram messages, set `DRY_RUN=true`.

## Security

- Never commit `.env`, bot tokens, PATs, or chat IDs.
- The scanner only reads public LLVM issues.
- Gist state may contain issue IDs and your workflow decisions; keep the Gist private.
- Do not let an LLM or a score automatically claim an issue or post comments to LLVM.

## Known limitations in this first version

- Historical sampling shuffles a bounded candidate pool returned by GitHub Search; it is not a mathematically uniform sample of every open LLVM issue.
- Contributor availability is necessarily uncertain. The bot cannot reliably infer private work or intent from public metadata.
- Difficulty and relevance scores are heuristic and should be calibrated against issues you personally inspect.
- Weekly summary is sent on the first scheduled run each Monday.
