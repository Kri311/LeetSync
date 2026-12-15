# LeetSync

Archive the newest accepted LeetCode submission per problem and language. The default workflow syncs Java, Python 3 and Scala, scanning all available attempts every three hours starting at 00:00 UTC (05:30 IST). Each changed problem and language gets its own commit. Two repositories keep the automation separate from your answers.

- **Automation repository** contains this project and runs GitHub Actions. Its built-in token has read-only access.
- **Solutions repository** receives `java/`, `python3/`, `scala/`, `sync_state.json` and all solution commits. The workflow pushes once per changed run to its default branch unless configured otherwise.

## Start the workflow

The first push of the workflow to `main` in [Kri311/LeetSync](https://github.com/Kri311/LeetSync) triggers a sync. Future changes to the workflow file on `main` also trigger it. The scheduled runs use `0 */3 * * *`. GitHub may delay a scheduled start.

Set the three [Actions secrets](https://github.com/Kri311/LeetSync/settings/secrets/actions) described below. If the first run started before the secrets were ready, open [LeetCode sync](https://github.com/Kri311/LeetSync/actions/workflows/leetcode-sync.yml) and choose **Run workflow** on `main` to start immediately.

To update the automation, clone `git@github.com:Kri311/LeetSync.git`, commit your edits and run `git push origin main` from that checkout.

## Connect the solutions repository

1. The workflow targets [Kri311/Leetcode-Submission](https://github.com/Kri311/Leetcode-Submission). It creates the first commit on `main` when an empty repository receives its first solution. No README or workflow is needed there.
2. For an existing repository, the workflow follows the destination's default branch. To override it, set the optional Actions variable `DESTINATION_BRANCH` in LeetSync to an existing branch name.
3. [Create a fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new). Choose the destination owner, **Only select repositories**, and select just the solutions repository. Under **Repository permissions**, grant **Contents → Read and write**. Set an expiration and renew it before it expires. The token owner must be able to push to the target branch. Organization approval may be required.
4. In the **automation repository**, go to **Settings → Secrets and variables → Actions → Secrets → New repository secret**. Save the token as `DESTINATION_TOKEN`. Keep it out of code and chat. The automation repository's built-in token cannot push to another repository.

On the first run, LeetSync moves files tracked in `sync_state.json` from `solutions/` into their language folders in one migration commit. It preserves submission IDs and file contents and leaves unmanaged files alone. Keep the existing state file.

## Connect LeetCode to GitHub

1. Sign in to [LeetCode](https://leetcode.com/) in Chrome or Edge. Open DevTools with F12 or **Inspect**.
2. Go to **Application → Storage → Cookies → https://leetcode.com**. Copy the **Value** of each cookie below, without its name, quotes or a trailing semicolon.
3. In the **automation repository**, go to **Settings → Secrets and variables → Actions → Secrets → New repository secret**. Create both secrets.

| Browser cookie | GitHub repository secret |
| --- | --- |
| `LEETCODE_SESSION` | `LEETCODE_SESSION` |
| `csrftoken` | `LEETCODE_CSRF_TOKEN` |

Treat both values like passwords. Never put them in files, workflow inputs, screenshots or logs. Use a trusted branch for manual runs. Anyone who can change the workflow or sync script on that branch could access the cookies. A public repository makes your solution code and submission metadata public.

Enable Actions in the automation repository. Only run this workflow from branches you trust with all three secrets.

## Choose a language and run

For scheduled runs, use **Settings → Secrets and variables → Actions → Variables → New repository variable** to set either option.

| Variable | Default | Meaning |
| --- | --- | --- |
| `TARGET_LANGUAGES` | `java,python3,scala` | Comma-separated LeetCode slugs. See `LANGUAGES` in [the script](scripts/sync_leetcode.py) for all mappings. |
| `LOOKBACK_LIMIT` | `all` | Use `all` for full history or a positive number of recent attempts across **all** languages and statuses. Requests use pages of up to 20. |

For a manual sync, open **Actions → LeetCode sync → Run workflow**, choose the automation branch, enter `target_language` and `lookback_limit`, then click **Run workflow**. The form defaults to `java,python3,scala` and `all`. Nonempty inputs override repository variables for that run. Scheduled runs use the default automation branch. All triggers use the same configured destination. The previous singular `TARGET_LANGUAGE` repository variable is no longer used by the workflow.

Use `all` for the first import and after missed runs. Workflow file pushes also scan all available history. Scheduled runs default to full history. If you previously set repository variables, update `TARGET_LANGUAGES` to `java,python3,scala` and `LOOKBACK_LIMIT` to `all`, or remove those overrides. The log counts all attempts, distinct accepted problems overall and distinct accepted problems per language. A problem solved in all three languages contributes one to the overall count and one to each language count. Large imports can take time because requests are spaced at least 1.5 seconds apart.

## Preview locally

Use Python 3.11 or newer and Git. Clone the solutions repository beside this project into a directory named `destination`. From the automation project root in Bash, run the following. The prompts hide cookie values and keep them out of shell history.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
read -rsp 'LEETCODE_SESSION cookie: ' LEETCODE_SESSION && echo
read -rsp 'csrftoken cookie: ' LEETCODE_CSRF_TOKEN && echo
export LEETCODE_SESSION LEETCODE_CSRF_TOKEN
export TARGET_LANGUAGE=java,python3,scala LOOKBACK_LIMIT=all
python scripts/sync_leetcode.py --destination ../destination --dry-run
unset LEETCODE_SESSION LEETCODE_CSRF_TOKEN
```

Dry runs call LeetCode and print planned paths and commit messages without writing solutions, changing state, committing or pushing. To create local commits, run `python scripts/sync_leetcode.py --destination ../destination` before unsetting the cookies. Configure your Git identity first and keep the index, solution folder and state file clean. Omitting `--destination` is supported only for a dry run without the destination state. Only the workflow pushes automatically. Keep the virtual environment out of Git.

Run the offline integration tests with `python -B -m unittest discover -s tests`. They use temporary Git repositories and simulated HTTP responses. No cookies are required.

## What gets committed

Only exact `Accepted` matches in the selected language qualify. The script retrieves problem metadata and submission details, groups by frontend problem number within the language, and selects the greatest UTC timestamp, breaking ties by numeric submission ID. It commits those winners oldest first. A repeated ID or older submission creates no commit.

For example, if you solved Two Sum in Java on December 1, 8 and 14, a first import covering all three dates creates one file with the December 14 code. A December 15 wrong answer leaves it unchanged. A December 16 acceptance updates that same file. Older versions already committed remain in Git history.

- The first sync of Two Sum creates `java/#1 - TwoSum.java` and updates the root `sync_state.json` in the same commit, titled `feat(leetcode): add #1 - TwoSum (java)`.
- A later acceptance replaces that file in a `refactor(leetcode): update #1 - TwoSum (java)` commit. The message records both submission IDs. If the title changes, the old tracked filename is removed in that commit.
- State is created on the first change and keyed by language and problem number. Keep it under version control. A Python 3 acceptance for the same problem is saved separately as `python3/#1 - TwoSum.py`. A Scala acceptance creates `scala/#1 - TwoSum.scala`.
- Missing performance figures appear as `N/A`. Submission times are UTC in headers and commit bodies. Git commit dates reflect the sync time.

## Troubleshooting

- **Authentication failure** — Sign in again and replace both secrets from the same session. HTTP 401/403, login redirects and missing private data stop the run. An empty submission list triggers a separate sign-in check so a valid empty account can finish successfully.
- **Rate limit or server error** — The script retries HTTP 429, 5xx and network failures up to three times with exponential backoff. Retry later if the service remains unavailable. LeetCode's website endpoints can change or block hosted runners.
- **Push rejected** — Check branch rules and token permissions. If another push moved the branch, rerun on the latest branch with a sufficient lookback. The workflow never force-pushes.
- **No changes** — Check the language slug and lookback window. A successful run with no newer matches exits with code 0 and skips the push.
