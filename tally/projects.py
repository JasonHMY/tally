"""Project names from the folders the tools ran in."""

import re

_HOME_RE = re.compile(r"^(/Users/[^/]+|/home/[^/]+|/var/lib/openbot|[A-Za-z]:/Users/[^/]+)(?=/|$)")
# Where a project's name sits in a path: work copies of it, then the folders projects are kept in.
_PROJECT_RES = [re.compile(p) for p in (
    r"^~/\.t3/worktrees/([^/]+)",
    r"^~/\.codex/worktrees/[^/]+/([^/]+)",
    r"^~/(?:Documents/Obsidian|Documents|Developer|Desktop|projects)/([^/]+)",
    r"^~/([^./][^/]*)",
)]
_SCRATCH_RE = re.compile(r"^(~/\.t3/scratch|~/Library/Application Support/Claude/scratch-workspaces|(/private)?/(tmp|var/folders|var/tmp))/")
SCRATCH = "临时文件夹"


def project_path(project):
    """The project's path with any machine's home directory shown as ~."""
    return _HOME_RE.sub("~", str(project).replace("\\", "/")) if project else ""


def project_key(project):
    """One name for a project: its copies, subfolders and places on other machines count together. A name stays itself."""
    path = project_path(project).split("/.claude/worktrees/")[0]
    path = path.rstrip("/") or path[:1]  # "/" is a folder too
    if _SCRATCH_RE.match(path + "/"):
        return SCRATCH
    for pattern in _PROJECT_RES:
        found = pattern.match(path)
        if found:
            return found.group(1)
    return path


def project_label(project):
    if not project:
        return "未记录"
    return project_key(project).rsplit("/", 1)[-1] or "/"
