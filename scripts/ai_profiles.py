"""Name-only AI adapters. No file access and no session or model names in findings."""

from collections import defaultdict


def adapter(name, roots, roles, metadata=()):
    return dict(
        adapter_id=name,
        revision=1,
        root_matchers=roots,
        role_rules=roles,
        protected_roles=("session", "archive", "rollback_backup", "user_data", "temporary"),
        allowed_metadata=metadata,
    )


ADAPTERS = {
    "WorkBuddy": adapter("WorkBuddy", ("WorkBuddy",), {"workspace/sessions": "session"}),
    "Codex": adapter(
        "Codex",
        (".codex", "Codex"),
        dict(
            sessions="session",
            archived_sessions="archive",
            log="logs",
            logs="logs",
            runtime="runtime",
            runtimes="runtime",
            tmp="temporary",
            skills="user_data",
        ),
    ),
    "Claude": adapter(
        "Claude",
        (".claude", "Claude"),
        dict(
            projects="session",
            sessions="session",
            history="session",
            plugins="runtime",
            runtime="runtime",
            cache="cache",
        ),
    ),
    "Ollama": adapter(
        "Ollama", (".ollama", "Ollama"), dict(models="model", downloads="update_residue"), ("model_manifest",)
    ),
    "Playwright": adapter("Playwright", ("ms-playwright",), {}),
}


def match(app, parts):
    if app == "WorkBuddy" and parts[:2] == ["workspace", "sessions"]:
        if len(parts) > 3 and parts[3] in ("modify_backup", "modify_backup_v2"):
            return "rollback_backup"
        return "session"
    if app == "Playwright":
        return "runtime"
    return ADAPTERS[app]["role_rules"].get(parts[0]) if parts else None


def age_bucket(measured_us, modified_us):
    if not measured_us or not modified_us or modified_us > measured_us:
        return "unknown"
    days = (measured_us - modified_us) // 86400_000_000
    return "0–7" if days < 8 else "8–30" if days < 31 else "31–90" if days < 91 else "90+"


def model_usage(blocks, manifests, complete=False):
    """Count each verified block once. Unknown references preclude exclusive estimates."""
    consumers = defaultdict(set)
    for i, refs in enumerate(manifests, 1):
        if not refs:
            complete = False
        for block in refs or ():
            consumers[block].add(i)
    complete = complete and set(consumers) == set(blocks)
    models = []
    for i, refs in enumerate(manifests, 1):
        ids = set(refs or ())
        models.append(
            dict(
                index=i,
                associated_bytes=sum(blocks[b] for b in ids) if ids and ids <= blocks.keys() else None,
                exclusive_bytes=sum(blocks[b] for b in ids if len(consumers[b]) == 1) if complete else None,
            )
        )
    return dict(
        bytes=sum(blocks.values()),
        models=models,
        complete=complete,
        shared_blocks=sum(len(ids) > 1 for ids in consumers.values()),
    )
