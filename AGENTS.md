# Working in this repository

<!-- safe-sync:start -->
## Saving work to GitHub: every change, every time

Before you end a turn in which you changed anything here, run:

```sh
python3 .github/sync/save.py "what changed, in a few words"
```

It checks for passwords, keys and user data, commits, brings in newer work, and pushes. Then act on what it prints:

- **Saved**: done.
- **BLOCKED**: take the value or file out and use an environment variable's name instead. Never switch the check off or go round it with a plain `git push`. For a false alarm only, add the id it shows to `allow` in `.github/sync/config.json` with a reason, and tell the owner.
- **CONFLICT**: someone else changed the same lines. Your work is safe on the `conflict/` branch it names. Merge by hand, keep both sides' changes, save again, and tell the owner.
- **NOT PUSHED YET**: run `python3 .github/sync/save.py --push` again before you finish.

Never force-push, rewrite pushed commits, or delete a branch. Never commit passwords, keys, `.env` files, database contents or user data: list only the names of the keys that are needed.
<!-- safe-sync:end -->
