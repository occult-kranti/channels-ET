#!/usr/bin/env python3
"""Save this repository's work to GitHub, safely. Standard library only.

  save.py "what changed"           check, commit everything, bring in newer work, push
  save.py "what changed" a.js b/   the same, for these files only
  save.py --push                   push commits that are already made
  save.py --hook                   used by Claude Code at the end of a turn

It never force-pushes, never deletes a branch and never rewrites a commit. If someone
else changed the same lines, your work goes to its own conflict/ branch and nothing is lost.
Exit codes: 0 saved, 1 blocked by the safety check, 3 saved on a conflict/ branch, 4 not pushed.
"""
import datetime, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = [sys.executable, os.path.join(HERE, "guard.py")]
TRIES = int(os.environ.get("SAVE_TRIES", "5"))
WAIT = float(os.environ.get("SAVE_WAIT", "2"))


REMOVE = "--remove-files" in sys.argv


def git(*a, ok=False, timeout=900):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_EDITOR="true", GIT_MERGE_AUTOEDIT="no")
    try:
        p = subprocess.run(["git", *a], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        if ok:
            return None
        raise SystemExit(stop(4, "git %s took too long. Your work is safe in this folder. Run this again." % a[0]))
    if p.returncode and not ok:
        raise SystemExit(stop(4, "git %s failed: %s" % (a[0], p.stderr.decode("utf8", "replace").strip()[-600:])))
    p.out = p.stdout.decode("utf8", "replace").strip()
    p.err = p.stderr.decode("utf8", "replace").strip()
    return p


def stop(code, text):
    print(text)
    return code


def guard(*a):
    p = subprocess.run([*GUARD, *a], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if p.returncode:
        print(p.stdout.decode("utf8", "replace").strip())
    return p.returncode == 0


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")


def remote_heads():
    """Branches on GitHub right now, or None when GitHub can't be reached."""
    for i in range(TRIES):
        p = git("ls-remote", "--symref", "origin", ok=True, timeout=120)
        if p is not None and p.returncode == 0:
            heads, default = {}, None
            for l in p.out.splitlines():
                if l.startswith("ref: "):
                    default = l.split()[1].replace("refs/heads/", "")
                elif "\trefs/heads/" in l:
                    sha, ref = l.split("\t"); heads[ref[11:]] = sha
            return heads, default
        if i < TRIES - 1:
            time.sleep(WAIT * 2 ** i)
    return None


def push(ref):
    """Plain push, tried again when the network fails. Returns 'ok', 'behind' or an error text."""
    err = ""
    for i in range(TRIES):
        p = git("push", "origin", "HEAD:refs/heads/" + ref, ok=True)
        if p is not None and p.returncode == 0:
            return "ok"
        err = "took too long" if p is None else p.err
        if re.search(r"non-fast-forward|fetch first|cannot lock ref|incorrect old value|stale info", err):
            return "behind"
        if re.search(r"GH00[0-9]|GH013|push protection|pre-receive|protected branch|denied|403|larger than|exceeds", err, re.I):
            return err
        if i < TRIES - 1:
            time.sleep(WAIT * 2 ** i)
    return err or "unknown error"


def pending():
    dirty = bool(git("status", "--porcelain").out)
    head = git("rev-parse", "--verify", "-q", "HEAD", ok=True)
    if not head or head.returncode:
        return dirty, 0
    n = git("rev-list", "--count", "HEAD", "--not", "--remotes=origin", ok=True)
    return dirty, int(n.out or 0) if n and n.returncode == 0 else 0


def busy():
    d = git("rev-parse", "--git-dir").out
    for f, what in (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
        if os.path.exists(os.path.join(d, f)):
            return what


def save(msg, paths, only_push):
    os.chdir(git("rev-parse", "--show-toplevel").out)
    if not git("remote", ok=True).out:
        return stop(4, "NOT SAVED: this folder has no GitHub address (remote) yet.")
    b = busy()
    if b:
        return stop(4, "NOT SAVED: a %s is half done here. Finish it (or run git %s --abort), then run this again." % (b, b))
    if not only_push:
        before = set(git("diff", "--cached", "--name-only", "-z").out.split("\0"))
        git("add", "-A", "--", *(paths or ["."]))
        if git("diff", "--cached", "--quiet", ok=True).returncode:
            gone = [l for l in git("diff", "--cached", "--no-renames", "--name-status").out.splitlines() if l.startswith("D")]
            total = len(git("ls-tree", "-r", "--name-only", "HEAD", ok=True).out.splitlines())
            if len(gone) >= 20 and len(gone) > total / 3 and not REMOVE:
                git("reset", "-q", ok=True)
                return stop(1, "NOT SAVED: this would remove %d of the %d files here. If that is really meant, run the same command with --remove-files at the end." % (len(gone), total))
            if not guard("--staged"):
                now = set(git("diff", "--cached", "--name-only", "-z").out.split("\0"))
                fresh = [f for f in now - before if f]
                if fresh:                     # leave the folder as it was found
                    if git("rev-parse", "--verify", "-q", "HEAD", ok=True).returncode == 0:
                        git("reset", "-q", "--", *fresh, ok=True)
                    else:
                        git("rm", "-r", "-q", "--cached", "--", *fresh, ok=True)
                return stop(1, "NOT SAVED: nothing was committed or pushed. Fix the above, then run this again.")
            c = git("commit", "-q", "-m", msg + ("\n\nMany files were removed on purpose (--remove-files)." if REMOVE else ""), ok=True)
            if c.returncode:
                return stop(4, "NOT SAVED: the commit failed: " + (c.err or c.out)[-600:])
    if git("rev-parse", "--verify", "-q", "HEAD", ok=True).returncode:
        return stop(0, "Nothing to save.")
    branch = git("symbolic-ref", "-q", "--short", "HEAD", ok=True).out
    if not branch:
        branch = "saved/" + stamp()
        git("switch", "-q", "-c", branch)
    target = branch
    for _ in range(6):
        r = remote_heads()
        if r is None:
            return stop(4, "NOT PUSHED YET: GitHub can't be reached. Your commit is safe in this folder. Run save.py --push when the network is back.")
        heads, default = r
        known = git("rev-parse", "--verify", "-q", "refs/remotes/origin/" + target, ok=True)
        if heads and target not in heads and known.returncode == 0 and target == branch:
            # GitHub had this branch before. Was it renamed, or removed?
            old = known.out
            git("fetch", "-q", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*", ok=True)
            homes = [h for h in heads if git("merge-base", "--is-ancestor", old, "refs/remotes/origin/" + h, ok=True).returncode == 0]
            same = [h for h in homes if heads[h] == old]
            target = default if default in homes else same[0] if len(same) == 1 else "saved/%s-%s" % (branch, stamp())
            print("The branch %s is no longer on GitHub, so this goes to %s." % (branch, target))
        if target in heads:
            f = git("fetch", "-q", "--no-tags", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (target, target), ok=True)
            if f is None or f.returncode:
                return stop(4, "NOT PUSHED YET: could not get the newest work from GitHub: " + (f.err[-300:] if f else "took too long"))
            up = "refs/remotes/origin/" + target
            if git("merge-base", "--is-ancestor", "HEAD", up, ok=True).returncode == 0:
                return stop(0, "Already on GitHub, on %s." % target)
            if git("merge-base", "--is-ancestor", up, "HEAD", ok=True).returncode:
                if git("rev-parse", "--is-shallow-repository").out == "true":
                    git("fetch", "-q", "--unshallow", "origin", ok=True)
                if git("merge-base", "HEAD", up, ok=True).returncode:
                    return aside(branch, "The history on GitHub is a different one")
                if git("status", "--porcelain", "--untracked-files=no").out:
                    m = git("merge-tree", "--write-tree", "HEAD", up, ok=True)
                    if m.returncode:
                        return aside(branch, "Someone else changed the same lines")
                    return stop(4, "NOT PUSHED YET: GitHub has newer work and this folder has other unsaved changes. Save all of it with save.py \"what changed\".")
                m = git("merge", "--no-edit", "-m", "Bring in newer work from " + target, up, ok=True)
                if m.returncode:
                    git("merge", "--abort", ok=True)
                    return aside(branch, "Someone else changed the same lines")
        if not guard("--new", "HEAD"):
            return stop(1, "NOT PUSHED: a commit made here holds something unsafe. It has not left this folder. Take it out of that commit before you push.")
        r = push(target)
        if r == "ok":
            now = remote_heads()
            mine = git("rev-parse", "HEAD").out
            if now and target in now[0]:
                git("fetch", "-q", "--no-tags", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (target, target), ok=True)
                if git("merge-base", "--is-ancestor", mine, "refs/remotes/origin/" + target, ok=True).returncode == 0:
                    return stop(0, "Saved to GitHub: %s on %s." % (mine[:8], target))
            return stop(4, "NOT CONFIRMED: the push was sent, but GitHub doesn't show it yet. Run save.py --push again.")
        if r != "behind":
            return stop(4, "NOT PUSHED YET: %s\nYour commit is safe in this folder. Run save.py --push to try again." % r[-700:])
        time.sleep(WAIT / 2)
    return aside(branch, "Others keep pushing at the same time")


def aside(branch, why):
    name = "conflict/%s-%s-%s" % (branch, stamp(), git("rev-parse", "--short=7", "HEAD").out)
    if not guard("--new", "HEAD"):
        return stop(1, "NOT PUSHED: a commit made here holds something unsafe.")
    r = push(name)
    if r != "ok":
        return stop(4, "NOT PUSHED YET: %s\nYour commit is safe in this folder. Run save.py --push to try again." % r[-700:])
    return stop(3, "CONFLICT: %s, so your work is saved on its own branch, %s. %s was left as it is.\n"
                   "Merge the two by hand, keep both sides' changes, then run this again and tell the owner." % (why, name, branch))


def hook():
    """End of a Claude Code turn: ask once for unsaved work to be saved."""
    try:
        if not sys.stdin.isatty() and json.load(sys.stdin).get("stop_hook_active"):
            return 0
    except Exception:
        pass
    try:
        os.chdir(git("rev-parse", "--show-toplevel").out)
        dirty, ahead = pending()
    except SystemExit:
        return 0
    if dirty or ahead:
        what = " and ".join(x for x in ("changes that aren't committed" if dirty else "", "%d commit(s) that aren't on GitHub" % ahead if ahead else "") if x)
        print(json.dumps({"decision": "block", "reason": "This repository has %s. If they are yours, save them now: python3 .github/sync/save.py \"what changed\". "
                          "If they aren't yours or aren't finished, say so and leave them." % what}))
    return 0


def main():
    a = [x for x in sys.argv[1:] if x != "--remove-files"]
    if a == ["--hook"]:
        return hook()
    if a == ["--push"]:
        return save("", [], True)
    if not a or a[0].startswith("-") or not a[0].strip():
        print(__doc__)
        return 4
    return save(a[0], a[1:], False)


if __name__ == "__main__":
    sys.exit(main())
