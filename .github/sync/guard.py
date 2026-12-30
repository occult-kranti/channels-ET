#!/usr/bin/env python3
"""Safety check for this repository. Standard library only.

It looks at what is about to be saved and refuses passwords, keys, private
user data, databases and files that are too big for GitHub.

  guard.py --staged          what is staged for the next commit
  guard.py --range A..B      everything new in B that is not in A, commit by commit
  guard.py --new REF         everything in REF that no branch on GitHub has yet
  guard.py --tree            every file in the current commit

It never prints the value it found, only the rule, the file and the line.
Exit codes: 0 clean, 1 blocked, 2 could not check (treat as blocked).
"""
import argparse, fnmatch, hashlib, io, json, math, os, re, subprocess, sys, zipfile, base64

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_FILE = 95 * 1024 * 1024          # GitHub refuses a file of 100 MB
MAX_TEXT = 8 * 1024 * 1024           # the longest text that is read in full
ZERO = "0" * 40

# ---- file names that never belong in a repository ---------------------------------
BAD_NAMES = [
    (r"(^|/)\.env(\.[^/]+)?$", "environment file"),
    (r"(^|/)[^/]+\.env$", "environment file"),
    (r"(^|/)\.dev\.vars(\.[^/]+)?$", "Cloudflare local secrets file"),
    (r"(^|/)(id_rsa|id_dsa|id_ecdsa|id_ed25519)$", "private key file"),
    (r"\.(pem|p12|pfx|jks|keystore|ppk)$", "key or certificate file"),
    (r"(^|/)(credentials|client_secret[^/]*|service[-_]?account[^/]*)\.json$", "credentials file"),
    (r"(^|/)\.(netrc|pgpass|htpasswd)$", "password file"),
    (r"(^|/)\.aws/credentials$", "credentials file"),
    (r"(^|/)(\.wrangler/state|\.sites-runtime|\.supabase)/", "local database folder"),
    (r"\.(sqlite|sqlite3|db|db3|mdb|dump|rdb)(-wal|-shm|-journal)?$", "database file"),
]
GOOD_NAMES = re.compile(r"(^|/)(\.env|\.dev\.vars|[^/]+\.env)\.(example|sample|template|dist|defaults)$"
                        r"|(^|/)(example|sample|template)\.env$|(^|/)Thumbs\.db$", re.I)

# ---- keys that can be told by their shape ------------------------------------------
SHAPES = [
    ("Anthropic key", r"sk-ant-[A-Za-z0-9_\-]{24,}"),
    ("OpenAI key", r"\bsk-(?:proj-|svcacct-|admin-|None-)?[A-Za-z0-9_\-]{32,}"),
    ("GitHub token", r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})"),
    ("GitLab token", r"\bglpat-[A-Za-z0-9_\-]{20,}"),
    ("AWS key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("Google API key", r"\bAIza[0-9A-Za-z_\-]{35}"),
    ("Google sign-in secret", r"\bGOCSPX-[A-Za-z0-9_\-]{20,}"),
    ("Google token", r"\bya29\.[A-Za-z0-9_\-]{30,}"),
    ("Slack token", r"\bxox[abeoprs]-[A-Za-z0-9\-]{10,}"),
    ("Slack webhook", r"hooks\.slack\.com/services/T[A-Za-z0-9]+/B[A-Za-z0-9]+/[A-Za-z0-9]{20,}"),
    ("Discord webhook", r"discord(?:app)?\.com/api/webhooks/\d{15,}/[A-Za-z0-9_\-]{50,}"),
    ("Discord bot token", r"\b[MNO][A-Za-z0-9_\-]{23,27}\.[A-Za-z0-9_\-]{6}\.[A-Za-z0-9_\-]{27,}"),
    ("Telegram bot token", r"\b\d{8,10}:AA[A-Za-z0-9_\-]{33}\b"),
    ("Stripe key", r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}"),
    ("Stripe webhook secret", r"\bwhsec_[A-Za-z0-9]{24,}"),
    ("Supabase secret key", r"\bsb_secret_[A-Za-z0-9_\-]{20,}"),
    ("Supabase access token", r"\bsbp_[a-f0-9]{40}"),
    ("SendGrid key", r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{30,}"),
    ("Resend key", r"\bre_[A-Za-z0-9]{8,}_[A-Za-z0-9]{16,}"),
    ("Twilio key", r"\bSK[0-9a-f]{32}\b"),
    ("npm token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    ("PyPI token", r"\bpypi-[A-Za-z0-9_\-]{50,}"),
    ("Hugging Face token", r"\bhf_[A-Za-z0-9]{30,}"),
    ("Replicate token", r"\br8_[A-Za-z0-9]{36,}"),
    ("Groq key", r"\bgsk_[A-Za-z0-9]{40,}"),
    ("xAI key", r"\bxai-[A-Za-z0-9]{60,}"),
    ("Cloudflare token", r"\b(?:cfut|cfat|cfk)_[A-Za-z0-9_\-]{36,}"),
    ("private key", r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----"),
    ("password in an address", r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqps?|https?|ftp)://[^\s:/@'\"<>${}]{1,64}:[^\s/@'\"<>${}]{6,}@[A-Za-z0-9.\-]+"),
]
# a quick look for the fixed part of each shape saves most of the work
HINTS = {"Anthropic key": ["sk-ant-"], "OpenAI key": ["sk-"], "GitHub token": ["ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_"], "GitLab token": ["glpat-"],
         "AWS key": ["AKIA", "ASIA"], "Google API key": ["AIza"], "Google sign-in secret": ["GOCSPX-"], "Google token": ["ya29."], "Slack token": ["xox"],
         "Slack webhook": ["hooks.slack"], "Discord webhook": ["/webhooks/"], "Telegram bot token": [":AA"], "Stripe key": ["_live_", "_test_"], "Stripe webhook secret": ["whsec_"],
         "Supabase secret key": ["sb_secret_"], "Supabase access token": ["sbp_"], "SendGrid key": ["SG."], "Resend key": ["re_"], "Twilio key": ["SK"], "npm token": ["npm_"],
         "PyPI token": ["pypi-"], "Hugging Face token": ["hf_"], "Replicate token": ["r8_"], "Groq key": ["gsk_"], "xAI key": ["xai-"], "Cloudflare token": ["cfut_", "cfat_", "cfk_"],
         "private key": ["PRIVATE KEY"], "password in an address": ["://"], "Discord bot token": ["."]}
SHAPES = [(n, HINTS[n], re.compile(p)) for n, p in SHAPES]
JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.(eyJ[A-Za-z0-9_\-]{8,})\.[A-Za-z0-9_\-]{16,}")

# name = "value", where the name says it is a secret and the value looks random
NAMED = re.compile(
    r"""(?ix) (?:secret|passwd|password|passphrase|api[_\-]?key|access[_\-]?key|private[_\-]?key
        |auth[_\-]?token|access[_\-]?token|refresh[_\-]?token|bearer|vault[_\-]?key|backup[_\-]?key|pulse[_\-]?key|view[_\-]?token
        |service[_\-]?role)[A-Za-z0-9_\-]{0,40}
        ["']?\s{0,8}(?:=>|:=|[:=])\s{0,8}(?P<q>["'`]?)(?P<val>[^\s"'`,;<>(){}\[\]$]{16,200})(?P=q)""")
DOC_KEY = re.compile(r"(?i)example|placeholder|x{6}|your|\*\*\*|\.\.\.")       # keys printed in manuals
PLACEHOLDER = re.compile(r"(?i)example|placeholder|change.?me|your[_\-]|xxxx|dummy|redacted|\*\*\*|sample|process\.env|import\.meta|env\.|^test|fake|0{8}|1234567|abcdef")

# ---- private user data -------------------------------------------------------------
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,24}\b")
ROLE = re.compile(r"(?i)^(no-?reply|noreply|info|hello|contact|support|admin|help|press|privacy|legal|security|abuse|team|office|editor|"
                  r"media|sales|webmaster|postmaster|git|user|name|you|me|someone|test\w*|foo|bar|alice|bob|jane|john|player\w*)@")
FAKE_DOMAIN = re.compile(r"(?i)@(?:[^@]*\.)?(example\.(com|org|net)|example|test|invalid|localhost|users\.noreply\.github\.com|"
                         r"[^@]*\.(png|jpe?g|webp|svg|gif|js|mjs|css|ts))$")
DATA_FILE = re.compile(r"(?i)\.(csv|tsv|json|jsonl|ndjson|sql|txt|log|xml|ya?ml|html?)$")
USER_TABLE = re.compile(r"""(?i)\bINSERT\s+(?:OR\s+\w+\s+)?INTO\s+["'`\[]?(?:\w+["'`\]]?\.["'`\[]?)?
    (users?|accounts?|profiles?|sessions?|players?|members?|customers?|visitors?|subscribers?|messages?|orders?|payments?|logins?|contacts?|auth_\w+)
    ["'`\]]?\s*(?:\([^)]*\)\s*)?VALUES\s*\(\s*(?:[EN]?'[^']|\d)""".replace("\n    ", ""))
PASS_HASH = re.compile(r"\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}|\$argon2(?:id|i|d)\$v=\d+\$[^\s'\"]{20,}")
PRIVATE_COLUMNS = re.compile(r"(?i)^(e-?mail(_address)?|phone(_number)?|mobile|password(_hash)?|passwd|ssn|dob|date_of_birth|home_address|ip_address|session_token)$")
TLD = re.compile(r"\.(com|org|net|io|in|co|edu|gov|mil|uk|de|fr|es|it|nl|se|no|dk|fi|pl|pt|ch|at|be|ie|eu|ru|ua|tr|il|ae|pk|bd|lk|np|cn|jp|kr|sg|hk|tw|my|id|th|vn|ph|au|nz|za|ng|ke|br|mx|ar|cl|ca|us|me|app|dev|ai|info|biz|xyz|tv|gg|pro|live|cloud|tech|online|site)$")
CREDITS = re.compile(r"(?i)(^|/)[^/]*(licen[cs]e|notice|copying|authors|contributors|credits|changelog|citation|bibliography|references)[^/]*$|\.bib$")
CARD = re.compile(r"(?<![\d.\-])(?:4\d{3}|5[1-5]\d{2}|3[47]\d{2}|6011)[ \-]\d{4}[ \-]\d{4}[ \-]\d{2,4}(?![\d.\-])")

# compiled bundles and vendored code hold long random-looking names, so only shapes are used there
NOISY = re.compile(r"(?i)(\.min\.(js|css)$|(^|/)(node_modules|vendor|third_party)/|package-lock\.json$|pnpm-lock\.yaml$|yarn\.lock$|\.map$|\.svg$|\.lock$|go\.sum$)")


def run(*a, inp=None):
    p = subprocess.run(["git", *a], input=inp, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        raise RuntimeError("git %s: %s" % (a[0], p.stderr.decode("utf8", "replace").strip()[:300]))
    return p.stdout


def entropy(s):
    return -sum(c / len(s) * math.log2(c / len(s)) for c in (s.count(x) for x in set(s)))


def luhn(d):
    t = 0
    for i, c in enumerate(reversed(d)):
        n = int(c) * (2 if i % 2 else 1)
        t += n - 9 if n > 9 else n
    return t % 10 == 0


def jwt_role(part):
    try:
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("role", "")
    except Exception:
        return ""


def looks_random(v):
    if PLACEHOLDER.search(v) or re.fullmatch(r"[A-Za-z]+([_\-.:/][A-Za-z]+)*\d{0,3}", v):
        return False
    if re.fullmatch(r"[a-z0-9]+(?:[-_.:/][a-z0-9]+)+", v) and not re.search(r"[a-z0-9]{20,}", v):
        return False                      # words joined by dashes, such as a storage key's name
    parts = re.split(r"[-_.:/]", v)
    if len(parts) >= 3 and max(map(len, parts)) <= 7:
        return False                      # a name such as PBKDF2-HMAC-SHA-256
    if re.match(r"(?i)^(https?:|/|\.|#|sha\d+-|v\d+(\.\d+)+)", v) or "\\" in v:
        return False
    kinds = sum(bool(re.search(p, v)) for p in (r"[a-z]", r"[A-Z]", r"\d"))
    return kinds >= 2 and bool(re.search(r"\d", v)) and entropy(v) >= (2.7 if re.fullmatch(r"[0-9a-fA-F]{32,}", v) else 3.2)


SOFT = ("list of people's email addresses", "table with private columns", "database file", "rows from a user table", "payment card number", "value named as a secret")


class Finding:
    def __init__(self, rule, path, line, value):
        self.rule, self.path, self.line = rule, path, line
        self.key = hashlib.sha256((rule + "\0" + value).encode("utf8", "replace")).hexdigest()[:16]


def decode(b):
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", "replace"), False
    head = b[:8192]
    binary = b"\0" in head or b[:5] == b"%PDF-" or sum(c < 9 or 13 < c < 32 for c in head) > len(head) / 50
    return b.decode("latin-1" if binary else "utf-8", "replace"), binary


def packed(t, a, b):
    """True inside a long run of base64, such as a picture or a zipped page stored in code."""
    run = re.compile(r"[A-Za-z0-9+/=]*")
    left = re.search(r"[A-Za-z0-9+/=]*$", t[max(0, a - 400):a]).group(0)
    right = run.match(t, b, b + 400).group(0)
    return len(left) + len(right) > 300 and ("+" in left + right or "/" in left + right)


def scan_text(path, text, binary=False):
    out, starts = [], None

    def at(pos):
        return text.count("\n", 0, pos) + 1
    for name, hints, rx in SHAPES:
        if not any(h in text for h in hints):
            continue
        for m in rx.finditer(text):
            v = m.group(0)
            if (DOC_KEY.search(v) and name != "private key") or packed(text, m.start(), m.end()):
                continue
            if name == "OpenAI key" and (v.startswith("sk-ant-") or entropy(v) < 3.6 or not re.search(r"\d", v)):
                continue
            if name == "private key":
                body = text[m.end():m.end() + 200]
                if not re.match(r"[\s\\nr\"'+]*[A-Za-z0-9+/=:\-]{40,}", body):
                    continue              # only the words, as in documentation or a parser
            if name == "password in an address" and re.search(r"(?i):(pass(word)?|secret|token|x-access-token)@", v):
                continue
            out.append(Finding(name, path, at(m.start()), v))
    for m in (JWT.finditer(text) if "eyJ" in text else ()):
        if jwt_role(m.group(1)) in ("service_role", "supabase_admin"):
            out.append(Finding("Supabase service key", path, at(m.start()), m.group(0)))
    if binary:
        return out
    if not NOISY.search(path):
        for m in NAMED.finditer(text):
            v = m.group("val")
            if looks_random(v) and not JWT.match(v):
                out.append(Finding("value named as a secret", path, at(m.start("val")), v))
    for m in (PASS_HASH.finditer(text) if "$2" in text or "$argon2" in text else ()):
        out.append(Finding("saved password", path, at(m.start()), m.group(0)))
    if path.lower().endswith((".sql", ".txt", ".log", ".dump")) and not re.search(r"(^|/)(tests?|fixtures)/", path):
        m = USER_TABLE.search(text)
        if m:
            out.append(Finding("rows from a user table", path, at(m.start()), m.group(1) + hashlib.sha256(text.encode("utf8", "replace")).hexdigest()))
    mails = {}
    i = text.find("@")
    while i >= 0:
        m = next((x for x in EMAIL.finditer(text, max(0, i - 64), i + 200) if x.start() < i < x.end()), None)
        i = text.find("@", i + 1)
        if not m:
            continue
        e, c = m.group(0), text[m.start() - 1:m.start()]
        if c in "+/=" and c or not TLD.search(e) or len(e) > 60:
            continue                      # part of packed data, not an address
        e = e.lower()
        if not ROLE.search(e) and not FAKE_DOMAIN.search(e):
            mails.setdefault(e, m.start())
    limit = 3 if DATA_FILE.search(path) and not NOISY.search(path) else 10
    if len(mails) >= limit and not CREDITS.search(path):
        out.append(Finding("list of people's email addresses", path, at(min(mails.values())), "\n".join(sorted(mails))))
    if re.search(r"(?i)\.(csv|tsv)$", path):
        head, _, rest = text.partition("\n")
        cols = [c.strip().strip('"\'') for c in re.split(r"[,\t;]", head)]
        if rest.strip() and [c for c in cols if PRIVATE_COLUMNS.match(c)]:
            out.append(Finding("table with private columns", path, 1, hashlib.sha256(text.encode("utf8", "replace")).hexdigest()))
    for m in CARD.finditer(text) if re.search(r"(?i)\.(csv|tsv|sql|log|txt|json|jsonl|md)$", path) and re.search(r"(?i)card|visa|expir|cvv", text) else ():
        d = re.sub(r"\D", "", m.group(0))
        if 13 <= len(d) <= 16 and luhn(d) and len(set(d)) > 4 and d not in ("4242424242424242", "4111111111111111", "5555555555554444"):
            out.append(Finding("payment card number", path, at(m.start()), d))
    return out


def scan_blob(path, data, depth=0):
    out = []
    for rx, why in BAD_NAMES:
        if re.search(rx, path, re.I) and not GOOD_NAMES.search(path):
            out.append(Finding(why, path, 0, path))
            break
    if path.lower().endswith(".json") and re.search(rb'"(httpOnly|sameSite)"\s*:', data[:200000]) and b'"cookies"' in data[:2000]:
        out.append(Finding("saved sign-in", path, 0, path))
    if data[:16] == b"SQLite format 3\0" and not out:
        out.append(Finding("database file", path, 0, path))
    if data[:4] == b"PK\x03\x04" and depth < 2:
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            total = 0
            for i in z.infolist()[:4000]:
                if i.is_dir() or i.file_size > MAX_TEXT:
                    continue
                total += i.file_size
                if total > 80 * 1024 * 1024:
                    break
                for f in scan_blob(i.filename, z.read(i), depth + 1):
                    f.path = path + " > " + f.path
                    out.append(f)
        except Exception:
            pass                          # locked or damaged archive: the name rules above still apply
        return out
    if len(data) <= MAX_TEXT:
        out += scan_text(path, *decode(data))
    else:                                  # long file: keys only, in overlapping pieces
        for o in range(0, len(data), MAX_TEXT):
            out += scan_text(path, data[max(0, o - 400):o + MAX_TEXT].decode("latin-1"), True)
    return out


# ---- what to read --------------------------------------------------------------------
def config():
    try:
        with open(os.path.join(HERE, "config.json"), encoding="utf8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def allowed(cfg):
    keys, globs = set(), []
    for e in cfg.get("allow", []):
        if e.get("id"):
            keys.add((e.get("path", ""), e["id"]))
        elif e.get("path") and e.get("reason"):      # a whole folder of public material; keys are never let through this way
            globs.append((e["path"], e.get("rule", "")))
    return keys, globs


def cat(oids):
    """Contents of many git objects in one go."""
    p = subprocess.Popen(["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    for oid in oids:
        p.stdin.write(oid.encode() + b"\n"); p.stdin.flush()
        h = p.stdout.readline().split()
        if len(h) < 3:
            raise RuntimeError("could not read " + oid)
        n = int(h[2]); data = p.stdout.read(n); p.stdout.read(1)
        yield oid, h[1].decode(), data
    p.stdin.close(); p.wait()


def new_blobs(tip, nots):
    """(blob, path) for every file version in commits that the base does not have."""
    raw = run("log", "--format=%x01%H", "--raw", "-z", "--no-abbrev", "--no-renames", "-m", "--root", tip, *(["--not", *nots] if nots else []))
    out = {}
    parts = raw.split(b"\0")
    i = 0
    while i < len(parts):
        p = parts[i].split(b"\x01")[-1] if b"\x01" in parts[i] else parts[i]
        if b"\x01" in parts[i]:
            p = p[40:].lstrip(b"\n")
        p = p.lstrip(b"\n")
        if p.startswith(b":"):
            f = p.split()
            path = parts[i + 1].decode("utf8", "surrogateescape"); i += 1
            if f[1] in (b"100644", b"100755", b"120000") and f[3] != ZERO.encode():
                out[(f[3].decode(), path)] = f[2].decode()
        i += 1
    return out


def fetch_missing(oids):
    """In a clone that leaves files out, get the ones needed in one request."""
    if subprocess.run(["git", "config", "--get", "remote.origin.promisor"], stdout=subprocess.PIPE).returncode:
        return
    lst = "\n".join(sorted(oids)) + "\n"
    subprocess.run(["git", "-c", "fetch.negotiationAlgorithm=noop", "fetch", "origin", "--quiet", "--no-tags", "--no-write-fetch-head",
                    "--recurse-submodules=no", "--filter=blob:none", "--stdin"], input=lst.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def check(items, cfg):
    """items: {(blob, path): earlier blob or ''}. Returns findings that are new."""
    keys, globs = allowed(cfg)
    need = {b for b, _ in items} | {o for o in items.values() if o and o != ZERO}
    fetch_missing(need)
    seen, by_blob = [], {}
    for (b, path), old in items.items():
        by_blob.setdefault(b, []).append((path, old))
    before = {}
    olds = {o: p for lst in by_blob.values() for p, o in lst if o and o != ZERO}
    findings = []
    for oid, _, data in cat(list(by_blob)):
        for path, old in by_blob[oid]:
            if len(data) > MAX_FILE:
                findings.append((Finding("file of %d MB, too big for GitHub" % (len(data) >> 20), path, 0, path), old))
                continue
            for f in scan_blob(path, data):
                findings.append((f, old))
    # what the earlier version of the same file already held is not new
    wanted = {o for f, o in findings if o and o != ZERO}
    for oid, _, data in cat(sorted(wanted)):
        before[oid] = {f.key for f in scan_blob(olds[oid], data)}
        before[oid] |= {("mail",) for f in scan_blob(olds[oid], data) if "email addresses" in f.rule}
    out, dup = [], set()
    for f, old in findings:
        if f.key in before.get(old, ()) or ("email addresses" in f.rule and ("mail",) in before.get(old, ())):
            continue
        if (f.path, f.key) in keys or ("", f.key) in keys:
            continue
        if f.rule in SOFT and any(fnmatch.fnmatch(f.path, g) and (not r or r == f.rule) for g, r in globs):
            continue
        if (f.path, f.key) not in dup:
            dup.add((f.path, f.key)); out.append(f)
    return out


def items_staged():
    raw = run("diff", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames").split(b"\0")
    out = {}
    for i in range(0, len(raw) - 1, 2):
        f = raw[i].split()
        if f[1] in (b"100644", b"100755", b"120000") and f[3] != ZERO.encode():
            out[(f[3].decode(), raw[i + 1].decode("utf8", "surrogateescape"))] = f[2].decode()
    return out


def items_tree(ref="HEAD"):
    out = {}
    for e in run("ls-tree", "-r", "-z", ref).split(b"\0"):
        if e:
            m, p = e.split(b"\t", 1); m = m.split()
            if m[1] == b"blob":
                out[(m[2].decode(), p.decode("utf8", "surrogateescape"))] = ""
    return out


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--staged", action="store_true"); g.add_argument("--range"); g.add_argument("--new"); g.add_argument("--tree", action="store_true")
    a.add_argument("--quiet-paths", action="store_true", help="do not name files (public logs)")
    a.add_argument("--json", action="store_true")
    o = a.parse_args()
    try:
        cfg = config()
        if o.staged:
            items = items_staged()
        elif o.tree:
            items = items_tree()
        elif o.new:
            refs = [r for r in run("for-each-ref", "--format=%(refname)", "refs/remotes/origin").decode().split() if not r.endswith("/HEAD")]
            items = new_blobs(o.new, refs)
        else:
            base, tip = o.range.split("..", 1)
            items = new_blobs(tip, base.split(",")) if base.strip("0") else new_blobs(tip, [])
        found = check(items, cfg)
    except Exception as e:
        print("SAFETY CHECK COULD NOT RUN: %s" % e, file=sys.stderr)
        return 2
    if o.json:
        print(json.dumps([{"rule": f.rule, "path": f.path, "line": f.line, "id": f.key} for f in found]))
        return 1 if found else 0
    if not found:
        print("Safety check passed (%d file versions)." % len(items))
        return 0
    print("BLOCKED: %d thing(s) must not be saved." % len(found))
    for f in found:
        print("  - %s%s" % (f.rule, "" if o.quiet_paths else ": %s%s  [id %s]" % (f.path, " line %d" % f.line if f.line else "", f.key)))
    print("Take the value or file out, and use the name of an environment variable in its place. Values are never shown here.")
    print("If it was a real key and was ever pushed, it must be replaced at its provider.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
