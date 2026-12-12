#!/usr/bin/env python3
"""Check a pull request that adds one entry to README.md, then merge it.

The script reads the pull request through the GitHub API. It does not run
code from the fork. All text from the pull request is data only.

Environment:
  REPO      owner/name of the repository
  PR        number of the pull request
  GH_TOKEN  token for the gh tool
  DRY_RUN   if "1", print the result and change nothing
"""

import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

REPO = os.environ["REPO"]
PR = str(int(os.environ["PR"]))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
README = "README.md"

LABELS = ("OSS", "Free", "Free plan")
ENTRY = re.compile(
    r"^- \[(?P<name>[^\[\]]{1,60})\]\((?P<url>https://[^\s()]+)\)"
    r" - (?P<text>.+) `(?P<label>" + "|".join(LABELS) + r")`$"
)
# Sections that only the maintainers change.
CLOSED_SECTIONS = {"start here", "contents", "contribute", "licence"}
SALES_WORDS = (
    "best", "amazing", "awesome", "incredible", "ultimate",
    "revolutionary", "world-class", "game-changing",
)
MAX_TEXT = 250
BROWSER = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36"
)
MARK = "<!-- entry-check -->"


def run(args, check=True):
    return subprocess.run(args, capture_output=True, text=True, check=check)


def api(path, raw=False):
    args = ["gh", "api", path]
    if raw:
        args += ["-H", "Accept: application/vnd.github.raw+json"]
        return run(args).stdout
    return json.loads(run(args).stdout)


def link_key(url):
    """Give the part of a link that identifies the page."""
    parts = urlsplit(url)
    host = parts.netloc.lower().removeprefix("www.")
    return host + parts.path.rstrip("/").lower()


def sections(lines):
    """Give (title, first line, end line) for each '## ' section."""
    heads = [i for i, line in enumerate(lines) if line.startswith("## ")]
    out = []
    for n, start in enumerate(heads):
        end = heads[n + 1] if n + 1 < len(heads) else len(lines)
        out.append((lines[start][3:].strip(), start, end))
    return out


def last_text_line(lines, start, end):
    i = end - 1
    while i > start and not lines[i].strip():
        i -= 1
    return i


def link_works(url):
    args = [
        "curl", "-sS", "-L", "--max-time", "25", "--max-redirs", "5",
        "--proto", "=https", "--proto-redir", "=https",
        "-A", BROWSER, "-o", os.devnull, "-w", "%{http_code}", "--", url,
    ]
    for attempt in range(2):
        code = run(args, check=False).stdout.strip()
        if code == "200":
            return True, code
        time.sleep(3)
    return False, code or "no answer"


def check(pr, files, head_readme, main_readme):
    """Give (problems, entry). The entry is None if the line is not valid."""
    problems = []

    if len(files) != 1 or files[0]["filename"] != README:
        return ["Change only `README.md`. Do not change other files."], None
    f = files[0]
    if f["status"] != "modified" or f["additions"] != 1 or f["deletions"] != 0:
        return [
            "Add exactly one line. Do not change or remove other lines. "
            "Open one pull request for each entry."
        ], None

    added = [
        line[1:] for line in f.get("patch", "").split("\n")
        if line.startswith("+") and not line.startswith("+++")
    ]
    if len(added) != 1:
        return ["The check could not read the added line."], None
    line = added[0].rstrip("\r")

    m = ENTRY.match(line)
    if not m:
        return [
            "Use this format: ``- [Name](https://link) - Short description. `Label` ``. "
            "The link must start with `https://`. "
            "The label must be `OSS`, `Free` or `Free plan`."
        ], None
    entry = m.groupdict()
    entry["line"] = line

    # Find the section in the version of the file from the pull request.
    head = head_readme.split("\n")
    places = [i for i, text in enumerate(head) if text.rstrip("\r") == line]
    section = None
    if len(places) != 1:
        problems.append("The check could not find the new line in the file.")
    else:
        at = places[0]
        for title, start, end in sections(head):
            if start < at < end:
                section = title
                if last_text_line(head, start, end) != at:
                    problems.append("Add the entry at the end of its section.")
        if section is None:
            problems.append("Put the entry in a section of the list.")
        elif section.lower() in CLOSED_SECTIONS:
            problems.append(
                f"Only the maintainers change the section \"{section}\". "
                "Use a different section."
            )
    entry["section"] = section

    # Compare with the list on the main branch.
    main = main_readme.split("\n")
    if section and section not in [t for t, _, _ in sections(main)]:
        problems.append(f"The section \"{section}\" is not in the list now.")
    key = link_key(entry["url"])
    name = entry["name"].strip().lower()
    for text in main:
        old = ENTRY.match(text)
        if not old:
            continue
        if link_key(old["url"]) == key:
            problems.append("This link is in the list already.")
            break
        if old["name"].strip().lower() == name:
            problems.append("An entry with this name is in the list already.")
            break

    text = entry["text"]
    if len(text) > MAX_TEXT:
        problems.append(
            f"Make the description shorter: one or two short sentences "
            f"({MAX_TEXT} characters or fewer)."
        )
    if not text.rstrip().endswith((".", "!", "?", ")")):
        problems.append("End the description with a full stop.")
    used = [w for w in SALES_WORDS if re.search(rf"\b{re.escape(w)}\b", text, re.I)]
    if used:
        problems.append(
            "Do not use sales words in the description: " + ", ".join(used) + "."
        )

    ok, code = link_works(entry["url"])
    if not ok:
        problems.append(
            f"The link did not give a correct answer (HTTP {code}). "
            "Make sure that the link works without a login."
        )

    return problems, entry


def comment(body):
    if DRY_RUN:
        print("--- comment ---\n" + body)
        return
    run([
        "gh", "pr", "comment", PR, "--repo", REPO, "--body", MARK + "\n" + body,
        "--edit-last", "--create-if-none",
    ], check=False)


def add_to_main(pr, entry):
    """Add the line to the main branch. Use this if the merge has a conflict."""
    user = pr["user"]
    author = f"{user['login']} <{user['id']}+{user['login']}@users.noreply.github.com>"
    message = (
        f"Add {entry['name']} to {entry['section']} (#{PR})\n\n"
        f"Co-authored-by: {author}\n"
    )
    run(["git", "config", "user.name", "github-actions[bot]"])
    run(["git", "config", "user.email",
         "41898282+github-actions[bot]@users.noreply.github.com"])
    for attempt in range(4):
        run(["git", "fetch", "origin", "main"])
        run(["git", "reset", "--hard", "origin/main"])
        with open(README, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
        if entry["line"] in lines:
            return True
        for title, start, end in sections(lines):
            if title == entry["section"]:
                lines.insert(last_text_line(lines, start, end) + 1, entry["line"])
                break
        else:
            return False
        with open(README, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        run(["git", "commit", "-q", "-m", message, "--", README])
        if run(["git", "push", "origin", "HEAD:main"], check=False).returncode == 0:
            return True
        time.sleep(2 + attempt * 3)
    return False


def main():
    pr = api(f"repos/{REPO}/pulls/{PR}")
    if pr["state"] != "open":
        print("The pull request is not open. Nothing to do.")
        return 0
    if pr["draft"]:
        print("The pull request is a draft. Nothing to do.")
        return 0
    sha = pr["head"]["sha"]
    files = api(f"repos/{REPO}/pulls/{PR}/files?per_page=100")
    head_readme = api(f"repos/{REPO}/contents/{README}?ref={sha}", raw=True)
    with open(README, encoding="utf-8") as fh:
        main_readme = fh.read()

    problems, entry = check(pr, files, head_readme, main_readme)

    if problems:
        print("Problems:\n- " + "\n- ".join(problems))
        comment(
            "Thank you for the pull request. An automatic check found "
            "these problems:\n\n"
            + "\n".join(f"- {p}" for p in problems)
            + f"\n\nPlease read the [contribution guide](https://github.com/{REPO}/blob/main/contributing.md) "
            "and update the pull request. The check will run again."
        )
        return 0

    print(f"The entry is correct: {entry['name']} -> {entry['section']}")
    if DRY_RUN:
        print("Dry run: no merge.")
        return 0

    subject = f"Add {entry['name']} to {entry['section']} (#{PR})"
    merged = run([
        "gh", "pr", "merge", PR, "--repo", REPO, "--squash",
        "--match-head-commit", sha, "--subject", subject, "--body", "",
    ], check=False)
    if merged.returncode == 0:
        comment("Thank you. The entry passed the automatic check, and it is in the list now.")
        return 0

    print("The merge did not work:", merged.stderr.strip())
    if add_to_main(pr, entry):
        comment(
            "Thank you. The entry passed the automatic check. The branch had a "
            "conflict with the list, so the check added your line to `main` "
            "directly, with you as co-author. The entry is in the list now."
        )
        run(["gh", "pr", "close", PR, "--repo", REPO], check=False)
        return 0

    print("The script could not add the entry.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
