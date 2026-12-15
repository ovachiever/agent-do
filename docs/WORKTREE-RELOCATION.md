# Relocating an existing worktree

`agent-do git worktree relocate` preserves a registered linked checkout and its
ZPC binding during a same-filesystem Git move. It defaults to the shared
canonical project's `.dev/worktrees/<normalized-branch>` resolver. Detached
checkouts retain their existing basename. Explicit `--path` selects a destination,
including the original path for a rollback.

This command owns Git and ZPC only. Before applying a real move, prepare the
exact mapping and obtain approval for that batch. Check current owners, Coord
focus and claims, live process directories, host-adapter launch/restore references,
Managed Integration records, incoming dependency links and build metadata.
Missing presence, a finished ticket, and old timestamps do not prove idleness.
References owned by another product must be reconciled through that product's
supported boundary. A saved path is not preserved by a guessed symlink.

## Preview, apply, recover

Run from the canonical checkout, outside both moving paths:

```bash
agent-do git worktree relocate /absolute/old-checkout \
  --receipt /absolute/project/.dev/relocations/one.json

# Only after approval and a fresh owner/reference/process check:
agent-do git worktree relocate /absolute/old-checkout \
  --receipt /absolute/project/.dev/relocations/one.json --apply
```

Preview changes no checkout, binding, or receipt. It reads Git/index/branch state, hashes every regular
file including untracked and ignored data, records directory/file modes and
ownership, and checks symlink targets. File bodies and secrets never appear in
output. Git's root `.git` pointer is validated as registration metadata rather
than compared as user content, because Git updates it during a move.

Apply creates a durable `prepared` receipt before invoking `git worktree move`.
It verifies the same directory inode, registration, HEAD, index, staged and
unstaged changes, untracked status and complete content fingerprint afterward.
It then reconciles the exact ZPC binding under the same lock used by worktree
creation/removal, reads it back, and advances the receipt to `verified`.

If interrupted, repeat the **same command with the same receipt**. Recovery
determines which path holds the original directory, verifies its content and
Git facts against the prepared receipt, and completes only the missing binding
step. A crash after the registry write is recognized without duplicating it.
A verified replay only validates; it does not move again. Changed content,
directory identity, bindings, or ambiguous paths stop recovery with the receipt
and checkout preserved. A partial relocation is not a successful campaign.

The primitive refuses occupied destinations, aliases, Git locks, cross-device
moves, live local cwd handles, relocation-sensitive outgoing symlinks, special
files, nested Git checkouts, submodule configurations and matching Managed Integration records or
policy. These refusals need an owning procedure. There is no `--force`, manual
rename, automatic cleanup, or alternate repair path.

## Rollback and acceptance

After rechecking the move window and external consumers, use the same command
in reverse with a **new** receipt:

```bash
agent-do git worktree relocate /absolute/project/.dev/worktrees/lane \
  --path /absolute/old-checkout \
  --receipt /absolute/project/.dev/relocations/one-rollback.json --apply
```

Rollback preserves current contents at the time it runs; it does not reset work
to an earlier commit. Restore each external owning reference through its API
and verify it. Keep both receipts and the source-to-destination map so older
reports remain readable. Neither branches nor useful data are deleted.

A `verified` command receipt attests Git, contents and ZPC, not external host restore or
application usability. Close the campaign only after the approved batch's
required owning-reference and live/visual acceptance passes, or after the user
explicitly accepts named deferred exceptions.

## Focused validation

```bash
python3 tests/test_worktree_relocation.py
python3 tests/test_worktree_binding.py
```

These execute disposable Git fixtures with isolated agent-do homes. They do not
launch installed applications, restore real sessions, or mutate live host-adapter
stores. The canonical root runner includes both suites. Native `xcodebuild`
tests are not involved in this Python/Bash command.
