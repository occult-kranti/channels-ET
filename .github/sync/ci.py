#!/usr/bin/env python3
"""Runs on GitHub after every push (see .github/workflows/safe-sync.yml). Standard library only.

  ci.py check          secrets, user data, big files and files that no longer parse, for what was just pushed
  ci.py build          this repository's own build and tests, as listed in config.json
  ci.py keep           after a force-push or a removed branch, keep the old version on a backup/ branch
  ci.py links DIR...   for sites served as they are: do the files that the pages name exist?
  ci.py parse FILE...  only the parse check, on files in this folder
"""
import ast, datetime, json, os, re, subprocess, sys, tempfile, time, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import guard

E = os.environ
SKIP = re.compile(r"(?i)(^|/)(node_modules|vendor|third_party|\.vscode)/|(^|/)(ts|js)config[^/]*\.json$|\.min\.js$")


def out(*a, **k):
    return subprocess.run(a, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **k)


def parse_error(path, data):
    """Why this file can't be read by a browser or a build, or None."""
    if SKIP.search(path) or len(data) > 4 * 1024 * 1024:
        return None
    ext = path.rsplit(".", 1)[-1].lower()
    try:
        if ext == "json" and data.strip():
            json.loads(data.decode("utf-8-sig"))
        elif ext == "py":
            ast.parse(data)
        elif ext in ("js", "mjs", "cjs"):
            first = None
            with tempfile.TemporaryDirectory() as d:
                for x in ([ext] if ext != "js" else ["mjs", "cjs"]):     # a .js file may be either kind
                    f = os.path.join(d, "f." + x)
                    with open(f, "wb") as h:
                        h.write(data)
                    p = out("node", "--check", f)
                    if not p.returncode:
                        break
                    m = re.search(r"^\w*Error: .*$", p.stdout, re.M); n = re.search(r"f\.\w+:(\d+)", p.stdout)
                    first = first or "%s%s" % (m.group(0) if m else "does not parse", " (line %s)" % n.group(1) if n else "")
                else:
                    return first
        if re.search(rb"(?m)^<{7} .*\n(?:.*\n)*?={7}\r?\n(?:.*\n)*?>{7} ", data) and ext not in ("md", "txt"):
            return "has unfinished merge marks"
    except FileNotFoundError:
        return None
    except Exception as e:
        return str(e)[:160]


def links(root):
    """For a site that is served as it is: every local file that its pages name has to be there."""
    pages = [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs if f.endswith((".html", ".htm"))]
    if not pages:
        print("::error::No page found in %s." % root); return 1
    bad = 0
    for p in pages:
        t = re.sub(r"(?s)<!--.*?-->|<script(?![^>]*\bsrc=)[^>]*>.*?</script>|<template.*?</template>", "", open(p, encoding="utf8", errors="replace").read())
        base = re.search(r"<base[^>]+href=[\"']([^\"']+)", t)
        for tag, u in re.findall(r"""(?is)<(script|link|img|source|video|audio|iframe|a)\b[^>]*?\s(?:src|href|poster)=["']([^"'#?]+)""", t):
            if re.match(r"(?i)[a-z][a-z0-9+.\-]*:|//|\{|\$", u) or (tag.lower() == "a" and "." not in u.rsplit("/", 1)[-1]):
                continue
            u = urllib.parse.unquote(u.strip())
            f = os.path.normpath(os.path.join(root, u.lstrip("/")) if u.startswith("/") else os.path.join(root if base else os.path.dirname(p), u))
            if not os.path.exists(f):
                bad += 1; print("::error file=%s::names a file that isn't there: %s" % (p, u))
    print("%d page(s) checked, %d missing file(s)." % (len(pages), bad))
    return 1 if bad else 0


def event():
    with open(E["GITHUB_EVENT_PATH"], encoding="utf8") as f:
        return json.load(f)


def base_of(ev):
    """Commits that were on GitHub before this push."""
    after = E.get("GITHUB_SHA", "HEAD")
    nots = []
    if ev.get("before", "").strip("0"):
        if out("git", "cat-file", "-e", ev["before"] + "^{commit}").returncode:
            out("git", "fetch", "-q", "--no-tags", "--filter=blob:none", "origin", ev["before"])
        if not out("git", "cat-file", "-e", ev["before"] + "^{commit}").returncode:
            nots.append(ev["before"])
    if not nots or ev.get("forced"):
        me = "refs/remotes/origin/" + E.get("GITHUB_REF_NAME", "")
        for r in out("git", "for-each-ref", "--format=%(refname)", "refs/remotes/origin").stdout.split():
            if r != me and not r.endswith("/HEAD") and out("git", "merge-base", "--is-ancestor", after, r).returncode:
                nots.append(r)
    return after, nots


def check():
    ev = event() if E.get("GITHUB_EVENT_NAME") == "push" else {"before": ""}
    private = event().get("repository", {}).get("private", True)
    after, nots = base_of(ev)
    items = guard.new_blobs(after, nots)
    found = guard.check(items, guard.config())
    print("Checked %d new file version(s)." % len(items))
    for f in found:
        print("::error::%s%s" % (f.rule, ": %s%s" % (f.path, " line %d" % f.line if f.line else "") if private else " (file name left out, because this log is public)"))
    # only the files as they are now have to parse
    tip = {p: b for (b, p) in guard.items_tree(after)}
    now = {b: p for (b, p) in items if tip.get(p) == b}
    code = [b for b, p in now.items() if re.search(r"(?i)\.(json|py|m?js|cjs|css|html?|tsx?|jsx|svelte|vue)$", p)][:600]
    bad = [(now[b], why) for b, _, d in guard.cat(code) for why in [parse_error(now[b], d)] if why]
    for p, why in bad:
        print("::error file=%s::This file is broken: %s" % (p, why))
    lost = 0
    if len(nots) and ev.get("before", "").strip("0") and not ev.get("forced"):
        kept = {p for (_, p) in guard.items_tree(after)}
        was = {p for (_, p) in guard.items_tree(ev["before"])}
        lost = len(was - kept)
        said = "--remove-files" in out("git", "log", "--format=%B", "%s..%s" % (ev["before"], after)).stdout
        if lost < 20 or lost <= len(was) / 3 or said:
            lost = 0
        else:
            print("::error::This push removed %d of the %d files. They are all in the version before it, %s. If it was meant, say --remove-files in the commit message." % (lost, len(was), ev["before"][:8]))
    if found:
        print("Something that must stay private is on GitHub now. Replace that key at its provider first, then take it out of the file.")
    if E.get("GITHUB_OUTPUT"):
        b = guard.config().get("build") or {}
        on = b.get("run") and E.get("GITHUB_REF_NAME") in b.get("branches", ["main"]) and any(re.search(b.get("when", "."), p) for _, p in items)
        with open(E["GITHUB_OUTPUT"], "a") as f:
            f.write("build=%s\nnode=%s\n" % ("true" if on else "false", b.get("node", "24")))
    return 1 if found or bad or lost else 0


def build():
    for c in guard.config()["build"]["run"]:
        print("::group::" + c, flush=True)
        t = time.time()
        r = subprocess.run(c, shell=True).returncode
        print("::endgroup::", flush=True)
        print("%s: %s (%d s)" % ("ok" if not r else "FAILED", c, time.time() - t), flush=True)
        if r:
            print("::error::The build is broken: " + c)
            return 1
    return 0


def keep():
    ev, repo = event(), E["GITHUB_REPOSITORY"]
    gone = E["GITHUB_EVENT_NAME"] == "delete"
    branch = ev["ref"].replace("refs/heads/", "")
    if branch.startswith("backup/") or "synctest/" in branch or branch == "gh-pages":
        return 0
    old = ev.get("before")
    if gone:
        for _ in range(4):                    # GitHub's list of changes can lag a few seconds
            p = out("gh", "api", "repos/%s/activity?activity_type=branch_deletion&per_page=30" % repo, "--jq", '[.[]|select(.ref=="refs/heads/%s")][0].before // ""' % branch)
            old = p.stdout.strip()
            if re.fullmatch(r"[0-9a-f]{40}", old):
                break
            time.sleep(5)
    if not re.fullmatch(r"[0-9a-f]{40}", old or ""):
        print("::error::Could not find the last version of %s." % branch); return 1
    out("git", "fetch", "-q", "--no-tags", "--filter=blob:none", "origin", old)
    if out("git", "branch", "-r", "--contains", old).stdout.strip():
        print("Nothing was lost: other branches still hold all of %s." % branch); return 0
    name = "backup/%s-%s-%s" % (branch, datetime.date.today().strftime("%Y%m%d"), old[:7])
    p = out("gh", "api", "-X", "POST", "repos/%s/git/refs" % repo, "-f", "ref=refs/heads/" + name, "-f", "sha=" + old)
    if p.returncode and "already exists" not in p.stdout:
        print("::error::%s was %s and the old version could not be kept (%s). It is still on GitHub for a while as commit %s." % (branch, "removed" if gone else "overwritten", p.stdout.strip()[-200:], old)); return 1
    print("::%s::%s was %s. The old version is kept on %s." % ("notice" if gone else "error", branch, "removed" if gone else "overwritten", name))
    return 0 if gone else 1


if __name__ == "__main__":
    a = sys.argv[1:] or [""]
    if a[0] == "parse":
        r = [(f, parse_error(f, open(f, "rb").read())) for f in a[1:] if os.path.isfile(f)]
        [print("%s: %s" % x) for x in r if x[1]]
        sys.exit(any(x[1] for x in r))
    if a[0] == "links":
        sys.exit(max([links(d) for d in a[1:]] or [2]))
    sys.exit({"check": check, "build": build, "keep": keep}.get(a[0], lambda: print(__doc__) or 2)())
