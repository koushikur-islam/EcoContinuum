"""Read the experiment's explicit site, node, and grid-zone mapping."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Site:
    id: str
    zone: str
    status: str
    nodes: tuple[str, ...]


def load_sites(path: Path) -> list[Site]:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Cannot read site mapping JSON") from exc
    if not isinstance(content, dict) or not isinstance(content.get("sites"), list) or not content["sites"]:
        raise ValueError("Site mapping must contain a nonempty sites list")
    sites: list[Site] = []
    seen_sites: set[str] = set()
    seen_nodes: set[str] = set()
    for entry in content["sites"]:
        if not isinstance(entry, dict):
            raise ValueError("Each site must be a JSON object")
        site_id, zone, status, nodes = (entry.get(key) for key in ("id", "zone", "status", "nodes"))
        if not isinstance(site_id, str) or not site_id.strip() or site_id != site_id.strip():
            raise ValueError("Each site needs a nonempty ID without surrounding spaces")
        if not isinstance(zone, str) or not zone.strip() or zone != zone.strip():
            raise ValueError(f"Site {site_id} needs a grid zone")
        if status not in ("active", "planned"):
            raise ValueError(f"Site {site_id} must be active or planned")
        if not isinstance(nodes, list) or any(not isinstance(node, str) or not node.strip() or node != node.strip() for node in nodes):
            raise ValueError(f"Site {site_id} has an invalid node list")
        if site_id in seen_sites:
            raise ValueError(f"Duplicate site ID: {site_id}")
        if len(set(nodes)) != len(nodes) or any(node in seen_nodes for node in nodes):
            raise ValueError(f"A node appears more than once in the site mapping: {site_id}")
        seen_sites.add(site_id)
        seen_nodes.update(nodes)
        sites.append(Site(site_id, zone, status, tuple(nodes)))
    return sites
