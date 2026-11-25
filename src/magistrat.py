"""Klassificering af KITOS-systemer i magistratsafdeling (MTM / MBA)."""

from collections import deque
from typing import Callable, Dict, List, Optional, Set


def find_descendant_unit_uuids(units: List[dict], root_name: str) -> Set[str]:
    """Returnerer UUID'er for enheden med navnet root_name og alle dens efterkommere.

    Raiser ValueError hvis ingen enhed har det navn — kørslen skal hellere fejle
    end stille klassificere MBA-systemer forkert.
    """
    wanted = root_name.strip().lower()
    roots = [u["uuid"] for u in units if (u.get("name") or "").strip().lower() == wanted]
    if not roots:
        raise ValueError(f"Organisationsenhed '{root_name}' blev ikke fundet i KITOS")

    if not any((u.get("parentOrganizationUnit") or {}).get("uuid") for u in units):
        raise ValueError("KITOS-svaret indeholder ingen parentOrganizationUnit — organisationstræet kan ikke bygges")

    children: Dict[str, List[str]] = {}
    for unit in units:
        parent_uuid = (unit.get("parentOrganizationUnit") or {}).get("uuid")
        if parent_uuid:
            children.setdefault(parent_uuid, []).append(unit["uuid"])

    result: Set[str] = set()
    queue = deque(roots)
    while queue:
        uuid = queue.popleft()
        if uuid in result:
            continue
        result.add(uuid)
        queue.extend(children.get(uuid, []))
    if len(result) == len(roots):
        raise ValueError(f"Organisationsenhed '{root_name}' har ingen underenheder i KITOS — tjek svaret")
    return result


def classify_magistrat(
    system: dict, mba_unit_uuids: Set[str], is_mtm: Callable[[dict], bool]
) -> Optional[str]:
    """MBA hvis ansvarlig enhed ligger under Borgmesterens Afdeling, ellers MTM-reglen, ellers None."""
    org = system.get("organizationUsage") or {}
    responsible_uuid = (org.get("responsibleOrganizationUnit") or {}).get("uuid")
    if responsible_uuid and responsible_uuid in mba_unit_uuids:
        return "MBA"
    if is_mtm(system):
        return "MTM"
    return None
