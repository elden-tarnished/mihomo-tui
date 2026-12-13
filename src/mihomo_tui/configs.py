"""Copy and delete local configs with confirmation, backups and star protection."""

from __future__ import annotations

import contextlib
import os
import re
import time
from pathlib import Path

from . import admin, client, clipboard, common, display, locking, pools, routing, settings, storage


def hand_file(st: client.State, name: str) -> Path:
    provider = st.rec(name).get("provider-name")
    if provider and settings.POOL_PROVIDER_RE.fullmatch(provider):
        return pools.pool_file(provider)
    return settings.LINKS if provider == settings.LINKS_PROVIDER else settings.NODES


def local_configs(st: client.State, names: list[str]) -> dict[str, set[str]]:
    providers: dict[str, set[str]] = {}
    for name in names:
        provider = st.rec(name).get("provider-name")
        if provider != settings.NODES_PROVIDER and not routing.is_link_provider(provider):
            common.die(f"'{display.label(name)}' has no editable local config")
        providers.setdefault(provider, set()).add(name)
    return providers


def copy_configs(st: client.State, names: list[str]) -> None:
    import yaml  # noqa: PLC0415

    copied_links, nodes = {}, {}
    for provider, members in local_configs(st, names).items():
        if provider == settings.NODES_PROVIDER:
            for record in (yaml.safe_load(admin.read_root_file(settings.NODES)) or {}).get("proxies") or []:
                if record.get("name") in members:
                    nodes[record["name"]] = record
            continue
        path = hand_file(st, next(iter(members)))
        for line in admin.read_root_file(path).splitlines():
            if settings.LINK_RE.fullmatch(line.strip()) and (name := routing.link_name(line)) in members:
                copied_links[name] = line.strip()
    if set(names) != copied_links.keys() | nodes.keys():
        common.die("some selected configs are missing from disk. Refresh the picker and try again.")
    text = "\n".join(copied_links[name] for name in names if name in copied_links)
    if nodes:
        selected_nodes = {"proxies": [nodes[name] for name in names if name in nodes]}
        yaml_text = yaml.safe_dump(selected_nodes, allow_unicode=True, sort_keys=False)
        text = f"{text}\n\n{yaml_text}" if text else yaml_text
    clipboard.copy(text.rstrip("\n") + "\n", timeout=5)
    print(f"Copied {len(names)} config(s) to the clipboard.", flush=True)


@locking.edit_lock
def delete_configs(names: list[str], scope: str, *, keep: bool, confirm_delete) -> bool:
    st = client.State.load()
    starred = storage.load_stars()
    starred_kept: list[str] = []
    if keep:
        if scope == "HAND":
            allowed = {settings.LINKS_PROVIDER, settings.NODES_PROVIDER}
        elif scope.startswith(settings.POOL_PREFIX):
            allowed = {routing.pool_key(display.pool_label(scope))}
        else:
            common.die("open a pool with local configs to keep marked configs")
        members = [
            name for name in st.rec(scope).get("all") or [] if st.rec(name).get("provider-name") in allowed
        ]
        if not set(names) <= set(members):
            common.die("mark configs owned by this pool before using D")
        starred_kept = [name for name in members if name in starred and name not in names]
        protected = set(names) | set(starred_kept)
        targets = [name for name in members if name not in protected]
    else:
        targets = names
    if not targets:
        if starred_kept:
            print(f"No other local configs to delete ({len(starred_kept)} starred kept).")
        else:
            print("No other local configs to delete.")
        return True
    providers = local_configs(st, targets)
    edits = {}
    for members in providers.values():
        path = hand_file(st, next(iter(members)))
        old = admin.read_root_file(path)
        if path == settings.NODES:
            new, left = remove_yaml_nodes(old, members)
        else:
            lines = old.splitlines(keepends=True)
            visible = {routing.link_name(line) for line in lines if settings.LINK_RE.fullmatch(line.strip())}
            if not members <= visible:
                common.die("some selected configs are missing from disk. Refresh the picker and try again.")
            new = "".join(
                line
                for line in lines
                if not settings.LINK_RE.fullmatch(line.strip()) or routing.link_name(line) not in members
            )
            left = len(visible - members)
        edits[path] = (old, new, left)
    detail = f"{len(targets)} local config(s) will be removed from {display.pool_label(scope or 'MAIN')}."
    preview = names if keep else targets
    detail += f"\n{'Keeping' if keep else 'Deleting'} " + ", ".join(
        display.label(name) for name in preview[:5]
    )
    if len(preview) > 5:
        detail += f" and {len(preview) - 5} more"
    if keep and starred_kept:
        detail += f"\nAlso keeping {len(starred_kept)} starred config(s)."
    elif not keep and (starred_targets := [name for name in targets if name in starred]):
        detail += f"\nIncludes {len(starred_targets)} starred config(s) (will be unstarred and deleted)."
    if st.chain()[-1] in targets:
        detail += "\nThe config in use is among those being removed."
    empty_provider = any(not left for _, _, left in edits.values())
    if empty_provider:
        detail += "\nMihomo will reload because a provider is being emptied."
    question = "Keep only marked configs?" if keep else "Delete selected configs?"
    if not confirm_delete(question, detail, "Delete"):
        return False
    star_path = storage.stars_file()
    with locking.locked_file(star_path.with_suffix(".lock"), "another star update is in progress"):
        if storage.load_stars() != starred:
            common.die("starred configs changed during confirmation. Review the selection and try again.")
        if any(admin.read_root_file(path) != old for path, (old, _, _) in edits.items()):
            common.die("config files changed during confirmation. Review the selection and try again.")

        backup_dir = (
            settings.CONF.parent
            if settings.TEST_INSTANCE
            else Path(os.environ.get("XDG_CONFIG_HOME") or settings.HOME / ".config") / "mihomo-tui"
        )
        backup = backup_dir / "backups" / f"delete-{time.time_ns()}.json"
        storage.save_json(backup, {str(path): old for path, (old, _, _) in edits.items()})
        print(f"Backup: {backup}", flush=True)
        written = []
        old_library = storage.library()
        library_saved = False
        try:
            for path, (_, new, _) in edits.items():
                if path == settings.NODES and admin.admin_supports("delete-yaml-nodes"):
                    admin.admin_call("delete-yaml-nodes", names=sorted(providers[settings.NODES_PROVIDER]))
                else:
                    storage.replace_managed_file(path, new)
                written.append(path)
            if empty_provider:
                client.restart()
            else:
                for provider in providers:
                    if client.api(f"/providers/proxies/{client.q(provider)}", "PUT", timeout=15)[0] != 204:
                        common.die(f"Mihomo could not reload '{provider}'")
            updated = client.State.load()
            if any(
                members & {node["name"] for node in updated.providers.get(provider, {}).get("proxies") or []}
                for provider, members in providers.items()
            ):
                common.die("Mihomo still lists some removed configs")
            data = {
                "links": dict(old_library["links"]),
                "subscriptions": dict(old_library["subscriptions"]),
            }
            for name in targets:
                data["links"].pop(name, None)
            storage.save_library(data)
            library_saved = True
            storage._forget_stars_locked(star_path, targets)
        except (common.Fail, OSError, KeyboardInterrupt):
            for path in reversed(written):
                storage.replace_managed_file(path, edits[path][0])
            if library_saved:
                with contextlib.suppress(OSError):
                    storage.save_library(old_library)
            if written:
                client.restart()
            common.die(f"Batch delete failed. Backup: {backup}")
    print(f"Deleted {len(targets)} config(s).")
    return True


@locking.edit_lock
def delete_node(st: client.State, name: str) -> None:
    """Delete a hand node: its links.txt line or nodes.yaml entry (the file is
    data mihomo watches: no restart, except when its last node goes: an empty
    file fails to load, and mihomo would keep the old list)."""
    star_path = storage.stars_file()
    with locking.locked_file(star_path.with_suffix(".lock"), "another star update is in progress"):
        was_starred = name in storage.load_stars()
        prov = st.rec(name).get("provider-name")
        if routing.is_link_provider(prov):
            path = hand_file(st, name)
            lines = admin.read_root_file(path).splitlines()
            keep = [
                line
                for line in lines
                if not settings.LINK_RE.fullmatch(line.strip()) or routing.link_name(line) != name
            ]
            if len(keep) == len(lines):
                common.die(f"'{name}' isn't in {path}: edit it by hand (sudo nvim {path})")
            storage.replace_managed_file(path, "\n".join(keep) + ("\n" if keep else ""))
            left = sum(1 for line in keep if settings.LINK_RE.match(line.strip()))
        elif prov == settings.NODES_PROVIDER:
            new = remove_yaml_node(admin.read_root_file(settings.NODES), name)
            if admin.admin_enabled():
                admin.admin_call("delete-yaml-node", name=name)
            else:
                admin.write_root_file(settings.NODES, new)
            import yaml  # noqa: PLC0415  (only YAML edits need PyYAML)

            left = len((yaml.safe_load(new) or {}).get("proxies") or [])
        else:
            common.die(
                f"'{display.label(name)}' comes from the subscription '{prov}': "
                "remove the subscription instead "
                "(a single node would come back with the next update)"
            )
        if left:
            client.api(f"/providers/proxies/{client.q(prov)}", "PUT", timeout=10)
        else:
            print(f"that was the last node in {prov}: restarting mihomo")
            client.restart()
        if routing.is_link_provider(prov):
            storage.forget_group_member("links", name)
        storage._forget_stars_locked(star_path, {name})
    suffix = " (was starred)" if was_starred else ""
    common.say(f"deleted '{display.label(name)}'{suffix}")


def remove_yaml_node(text: str, name: str) -> str:
    """nodes.yaml without the `- name: …` entry of name (all its indented
    lines); comments and everything else stay. Checked with PyYAML."""
    return remove_yaml_nodes(text, {name})[0]


def remove_yaml_nodes(text: str, targets: set[str]) -> tuple[str, int]:
    import yaml  # noqa: PLC0415

    names = [p.get("name") for p in (yaml.safe_load(text) or {}).get("proxies") or [] if isinstance(p, dict)]
    if missing := targets.difference(names):
        common.die(f"'{min(missing)}' isn't in {settings.NODES}")
    lines = text.split("\n")
    top = next((i for i, line in enumerate(lines) if re.match(r"proxies:\s*(#.*)?$", line)), None)
    if top is None:
        common.die(f"{settings.NODES} has no block-style 'proxies:' list: edit it by hand")
    end = next((k for k in range(top + 1, len(lines)) if re.match(r"[^\s#-]", lines[k])), len(lines))
    starts = [k for k in range(top + 1, end) if re.match(r"\s*- ", lines[k])]
    indent = min((len(lines[k]) - len(lines[k].lstrip()) for k in starts), default=0)
    starts = [k for k in starts if len(lines[k]) - len(lines[k].lstrip()) == indent]
    remove = set()
    for a, nxt in zip(starts, [*starts[1:], end], strict=True):
        b = nxt
        while b > a + 1 and (not lines[b - 1].strip() or lines[b - 1].lstrip().startswith("#")):
            b -= 1  # blank and comment lines before the next entry stay
        entry = yaml.safe_load("\n".join(line[indent:] for line in lines[a:b]))
        if (
            isinstance(entry, list)
            and entry
            and isinstance(entry[0], dict)
            and entry[0].get("name") in targets
        ):
            remove.update(range(a, b))
    new = "\n".join(line for i, line in enumerate(lines) if i not in remove)
    left = [p.get("name") for p in (yaml.safe_load(new) or {}).get("proxies") or []]
    if sorted(left) != sorted(name for name in names if name not in targets):
        common.die(f"couldn't remove selected configs cleanly from {settings.NODES}")
    return new, len(left)
