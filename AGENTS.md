# Working across the three organization branches

This file is for every AI agent working in this repository (Cursor, Claude Code and others). It is the same on all three branches; change it on all three together.

## Branch map

One codebase is deployed for three separate organizations, each from its own branch.

| Organization | Branch |
|---|---|
| DIL | `feature/subtopic-learning-system` |
| Modernage | `modernage` |
| IqbalAI (the main app) | `feature/chat-workspace-lessons` |

The same list is in `.githooks/branch-check.sh` and `.githooks/post-commit`. Update all of them if a branch changes.

## After every change: check the other two branches and ask

1. Before editing, confirm which branch you are on and which organization the request is for. If they do not match, ask.
2. Finish and test the change on that branch. Commit when the user asks, with one fix or feature per commit, so that it can be ported alone.
3. Find out whether the other two branches need it. Run `sh .githooks/branch-check.sh <commit>`, then read the code on each branch (`git show <branch>:<path>`). The script only says whether the patch applies; you decide whether the bug or need exists there. If nothing is committed yet, compare the code directly.
4. Ask the user about each branch, with your recommendation and reason. For example: "Modernage has the same bug, and the fix applies cleanly. IqbalAI does not have this screen. Should I port it to Modernage?" Reply in the user's language.
5. Change another branch only after the user agrees to that branch. If they decline, leave it.

Do this for every code change, even when you think the answer is no: say so and why. Skip it only when the change is purely branding or content for one organization, and say that you skipped it.

## How to port

- Port the single commit with `git cherry-pick -x <commit>`. Keep `-x`: the check script uses that line to see what was ported.
- Never merge or rebase one organization's branch into another. That would carry the differences below along with the fix.
- Do not switch branches over uncommitted work. Use a separate worktree: `git worktree add <folder> <branch>`, and remove it when done.
- Resolve conflicts by keeping the target branch's own behaviour and adding only the fix. If the fix has to be written differently there, tell the user.
- Run the relevant tests on the target branch and report the result.
- Pushing and deploying are separate steps. Ask for each one, for each organization.

## Differences to keep

| Topic | DIL | Modernage | IqbalAI |
|---|---|---|---|
| Branding | IqbalAI/DIL | Own logo, purple theme, spelled "Modernage" | IqbalAI |
| Schools | Several | One only, "Modernage"; no school pickers | Several |
| Controlled/Uncontrolled groups | Yes | No; do not bring them back | Present in the code |
| Diagnostic test | Yes | Removed; Study PDFs per grade and quizzes instead | Yes |
| Student performance Excel | Includes the Group column | 26 columns, no Group column | Includes the Group column |
| Chat workspace (`rag_chat_workspaces`) | No | Yes | Yes |

When a fix touches one of these topics, do not assume that it belongs on the other branches. If the user decides on a new difference, add it here.

## Setup, once per clone

Turn on the reminder that runs after each commit on these branches:

```bash
git config core.hooksPath .githooks
```
