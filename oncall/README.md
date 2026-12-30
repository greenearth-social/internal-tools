# On-call bot

A FastAPI service on Cloud Run (`oncall-bot-prod`) that posts Google Cloud
Monitoring alerts to our Discord on-call channel, repeats critical ones nobody has
acknowledged, and handles the on-call slash commands. There is no stage copy.

## Endpoints

| Path | Called by | Does |
| --- | --- | --- |
| `GET /health` | anyone | answers `ok` |
| `POST /alert` | Cloud Monitoring's webhook, when an incident opens or closes | posts opened incidents to Discord, with a link to the runbook if there is one, and stores critical ones in Firestore. Closed incidents are ignored |
| `POST /check-escalations` | a scheduler | posts a reminder, on every call, for each critical alert still open after 15 minutes |
| `POST /discord/interactions` | Discord | runs the slash commands |

The notification channel and the scheduler are set up in Google Cloud, not in
any of our repos.

An alert stays open until someone uses `/ack` or `/resolve`, even if its incident
closes by itself ([#132](https://github.com/greenearth-social/internal-tools/issues/132)).

## Slash commands

- `/register` links your Discord account to your GitHub handle.
- `/oncall set` and `/oncall who` set and show who is on call.
- `/ack` and `/resolve` take the alert ID shown in the alert.
- `/runbook add` opens a form, then a pull request here with the new runbook, and
  requests reviews from the other registered people.

`scripts/register_commands.py` holds the full list. Run it after changing the list,
since Discord only knows the commands it was last sent; its docstring has the
variables it needs. It adds `Bot ` to the token itself, so leave that out there,
unlike everywhere else ([#134](https://github.com/greenearth-social/internal-tools/issues/134)).

## Runbooks

The bot reads `runbooks/<slug>.md` from this repo's `main` branch on GitHub each
time an alert fires, so **merging a runbook makes it live**, with no deploy. The slug
is the alert policy's display name in lowercase, with everything but letters and
digits turned into `-`; a runbook under any other name is never found.

## Running the tests

oncall has its own `Pipfile` and Python version (3.11), so `pytest` at the repo root
leaves it out. CI runs the tests in a job of their own:

```bash
cd oncall
pipenv install --dev
pipenv run python -m pytest    # plain `pytest` can't import app
```

## Configuration

`.env.example` lists the variables. The service fails to start without them, except
`GE_ONCALL_RUNBOOKS_BRANCH`, which defaults to `main`. In production
`scripts/deploy.sh` sets them.

## Deploying

By hand, from this directory, with `gcloud` signed in:

```bash
./scripts/deploy.sh
```

It generates `requirements.txt` from `Pipfile.lock`, deploys the working tree, and
takes the Discord and GitHub credentials from Secret Manager.
