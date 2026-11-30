# Security policy

This repository is a reference build, not a production system. There is no release line to support: only the latest commit on the default branch is maintained.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub private reporting instead:

1. Open the [Security tab](https://github.com/ahmedbadawy4/delivery-engineer-ai/security).
2. Choose **Report a vulnerability**.
3. Describe the problem and how to reproduce it.

Reports are read on a best-effort basis. If a report is valid, the fix goes to the default branch first and the advisory is published after that.

## What counts

- A way past the change guard: an edit to a protected path, or one beyond the file-count or file-size limits, that the guard lets through.
- A way to make the agent start a deploy to the last environment, which only a person may start.
- A way to make the agent start a manual job without a click from someone on the approver list.

What needs the real Slack, Jira and GitLab or a real model is listed in the README under "What has been shown, and what has not". Report a gap there as a normal issue, never with real tokens or real company data.

## Secrets

If you find a credential in this repository or in its history, report it the same way and do not use it.
