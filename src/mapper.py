from typing import Any, Callable, Dict, List, Optional


# Mapping fra KITOS lifeCycleStatus (engelsk) til dansk visningsnavn
_LIFECYCLE_DA = {
    "Operational":      "I drift",
    "Acquired":         "Anskaffet",
    "PreliminaryStudy": "Foranalyse",
    "Development":      "Under udvikling",
    "Testing":          "Test",
    "Pilot":            "Pilot",
    "OutOfService":     "Udgaaet",
    "Undecided":        "Uafklaret",
}


def _safe_get(obj: Optional[Dict], *keys: str, default: Any = None) -> Any:
    """Navigerer sikkert i nestede dicts. Returnerer default hvis et led mangler."""
    current = obj
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
        if current is None:
            return default
    return current


def _extract_role_name(roles: List[Dict], *patterns: str) -> Optional[str]:
    """Finder første person hvis rollenavn indeholder et af mønstrene (case-insensitiv)."""
    for entry in (roles or []):
        role_name = _safe_get(entry, "role", "name", default="").lower()
        if any(p.lower() in role_name for p in patterns):
            return _safe_get(entry, "user", "name")
    return None


def _extract_role_uuid(roles: List[Dict], *patterns: str) -> Optional[str]:
    """Finder UUID på første person hvis rollenavn indeholder et af mønstrene (case-insensitiv)."""
    for entry in (roles or []):
        role_name = _safe_get(entry, "role", "name", default="").lower()
        if any(p.lower() in role_name for p in patterns):
            return _safe_get(entry, "user", "uuid")
    return None


def _dpr_concluded(dprs: Optional[List[Dict]]) -> bool:
    """True hvis mindst én DPR har isAgreementConcluded = 'Yes'."""
    return any(
        _safe_get(d, "general", "isAgreementConcluded") == "Yes"
        for d in (dprs or [])
    )


def _first_dataprocessor(dprs: Optional[List[Dict]]) -> Optional[str]:
    """Navn på første databehandler på tværs af alle DPR'er."""
    for dpr in (dprs or []):
        processors = _safe_get(dpr, "general", "dataProcessors", default=[])
        if processors:
            return processors[0].get("name")
    return None


def _has_personal_data(kitos_item: Dict[str, Any]) -> bool:
    """Afgør om systemet behandler personoplysninger.

    dataSensitivityLevels er et KITOS-enum: ["None", "PersonData", "SensitiveData", "LegalData"].
    Når "Ingen personoplysninger" er valgt i KITOS, er listen ikke tom — den indeholder 'None'.
    Derfor tæller kun værdier forskellige fra 'None' som reel personoplysning.
    """
    sensitivity = _safe_get(kitos_item, "gdpr", "dataSensitivityLevels") or []
    return any(level != "None" for level in sensitivity)


def _date_only(value: Optional[str]) -> Optional[str]:
    """Skærer et KITOS-tidsstempel ned til datoen (YYYY-MM-DD).

    KITOS-datoer er kalenderdatoer med tid 00:00. Uden tid undgår vi, at
    SharePoint flytter datoen en dag ved tidszoneomregning.
    """
    if not value or not isinstance(value, str):
        return None
    return value[:10]


def map_contract_fields(
    kitos_item: Dict[str, Any],
    contract: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Udtrækker kontraktfelter fra systemets hovedkontrakt.

    - Ingen hovedkontrakt på systemet: felterne sættes til None, så gamle
      værdier ryddes i SharePoint.
    - Hovedkontrakt, men kontrakten kunne ikke hentes: tom dict, så
      SharePoint-værdierne efterlades urørt.
    """
    if not _safe_get(kitos_item, "general", "mainContract", "uuid"):
        return {
            "KontraktBemaerkning": None,
            "KontraktStartdato":   None,
            "KontraktUdloebsdato": None,
        }
    if contract is None:
        return {}
    notes = _safe_get(contract, "general", "notes")
    return {
        "KontraktBemaerkning": notes.strip() if isinstance(notes, str) and notes.strip() else None,
        "KontraktStartdato":   _date_only(_safe_get(contract, "general", "validity", "validFrom")),
        "KontraktUdloebsdato": _date_only(_safe_get(contract, "general", "validity", "validTo")),
    }


def map_kitos_to_sharepoint(
    kitos_item: Dict[str, Any],
    dprs: Optional[List[Dict]] = None,
    resolve_user_email: Optional[Callable[[str, str], Optional[str]]] = None,
    magistrat: Optional[str] = None,
    contract: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Mapper KITOS IT-systemanvendelse til SharePoint-feltstruktur.

    Input:
        kitos_item  KITOS læsemodel fra /api/v2/it-system-usages
        dprs        Liste af DPR'er fra /api/v2/data-processing-registrations
                    (systemUsageUuid-filter). Kan udelades — giver Databehandleraftale=False.
        resolve_user_email  Callback (organization_uuid, user_uuid) -> email | None.
                    Bruges til at slå faglig/teknisk systemejers e-mail op i KITOS
                    (fx KitosClient.get_user_email). Udelades e-mail hvis ikke angivet.
        magistrat   "MTM" / "MBA" — skrives til kolonnen Magistrat.
        contract    Hovedkontrakten fra /api/v2/it-contracts/{uuid}. Udelades den,
                    mens systemet har en hovedkontrakt, medtages kontraktfelterne
                    ikke (SharePoint-værdierne efterlades urørt).

    Output:
        dict med interne SharePoint-kolonnenavne klar til upsert.

    Feltmapping:
        uuid                                     → KitosUUID
        systemContext.name                       → Title
        general.localSystemId                    → LokalID
        organizationContext.name                 → Organisation
        lastModified                             → SidstOpdateret
        general.validity.valid (inverteret)      → Deaktiveret
        general.systemUsageCriticalityLevel.name → Kritikalitet
        general.validity.lifeCycleStatus         → Driftstatus (dansk)
        general.mainContract.name                → Kontrakt
        general.mainContract.uuid                → KontraktUUID (bruges til link til kontrakten i KITOS)
        contract.general.notes                   → KontraktBemaerkning
        contract.general.validity.validFrom      → KontraktStartdato
        contract.general.validity.validTo        → KontraktUdloebsdato
        roles[systemejer].user.name              → Systemejer
        roles[it-ansvarlig].user.name            → ITAnsvarlig
        organizationUsage.responsible...name     → Forvalter
        gdpr.directoryDocumentation.url          → GDPRAnmeldelseURL
        gdpr.dataSensitivityLevels               → PersondataKategorier
        gdpr.hostedAt                            → HostetHos
        gdpr.dataSensitivityLevels (!= 'None')   → BehandlerPersonoplysninger
        DPR isAgreementConcluded == 'Yes'        → Databehandleraftale
        DPR general.dataProcessors[0].name       → Databehandler
        roles[faglig systemejer].user.uuid       → FagligSystemejerEmail (via resolve_user_email)
        roles[teknisk systemejer].user.uuid      → TekniskSystemejerEmail (via resolve_user_email)
    """
    roles = kitos_item.get("roles", [])
    sensitivity = [
        level for level in (_safe_get(kitos_item, "gdpr", "dataSensitivityLevels") or [])
        if level != "None"
    ]
    lifecycle = _safe_get(kitos_item, "general", "validity", "lifeCycleStatus")
    valid = _safe_get(kitos_item, "general", "validity", "valid", default=True)

    faglig_email: Optional[str] = None
    teknisk_email: Optional[str] = None
    org_uuid = _safe_get(kitos_item, "organizationContext", "uuid")
    if resolve_user_email and org_uuid:
        faglig_uuid = _extract_role_uuid(roles, "faglig systemejer")
        teknisk_uuid = _extract_role_uuid(roles, "teknisk systemejer")
        if faglig_uuid:
            faglig_email = resolve_user_email(org_uuid, faglig_uuid)
        if teknisk_uuid:
            teknisk_email = resolve_user_email(org_uuid, teknisk_uuid)

    result = {
        # Stamfelter
        "KitosUUID":           kitos_item.get("uuid"),
        "Title":               _safe_get(kitos_item, "systemContext", "name"),
        "LokalID":             _safe_get(kitos_item, "general", "localSystemId"),
        "Organisation":        _safe_get(kitos_item, "organizationContext", "name"),
        "Magistrat":           magistrat,
        "SidstOpdateret":      kitos_item.get("lastModified"),
        "Deaktiveret":         not valid,

        # Kritikalitet og drift
        "Kritikalitet":        _safe_get(kitos_item, "general", "systemUsageCriticalityLevel", "name"),
        "Driftstatus":         _LIFECYCLE_DA.get(lifecycle) if lifecycle else None,

        # Kontrakt
        "Kontrakt":            _safe_get(kitos_item, "general", "mainContract", "name"),
        "KontraktUUID":        _safe_get(kitos_item, "general", "mainContract", "uuid"),

        # Roller og ansvar
        "Systemejer":          None,  # Leder af ansvarlig organisationsenhed — sættes eksternt
        "faglig_systemejer":   _extract_role_name(roles, "faglig systemejer"),
        "teknisk_systemejer":  _extract_role_name(roles, "teknisk systemejer"),
        "FagligSystemejerEmail": faglig_email,
        "TekniskSystemejerEmail": teknisk_email,
        "Forvalter":           _safe_get(kitos_item, "organizationUsage", "responsibleOrganizationUnit", "name"),

        # GDPR
        "GDPRAnmeldelseURL":   _safe_get(kitos_item, "gdpr", "directoryDocumentation", "url"),
        "PersondataKategorier": ", ".join(sensitivity) if sensitivity else None,
        "HostetHos":           _safe_get(kitos_item, "general", "hostedAt"),
        "BehandlerPersonoplysninger": _has_personal_data(kitos_item),

        # Databehandleraftale (fra DPR-opslag)
        "Databehandleraftale": _dpr_concluded(dprs),
        "Databehandler":       _first_dataprocessor(dprs),
    }
    result.update(map_contract_fields(kitos_item, contract))
    return result


def fetch_main_contract(
    kitos_item: Dict[str, Any],
    get_contract: Callable[[str], Optional[Dict[str, Any]]],
) -> Optional[Dict[str, Any]]:
    """Henter systemets hovedkontrakt via get_contract, hvis systemet har en."""
    contract_uuid = _safe_get(kitos_item, "general", "mainContract", "uuid")
    return get_contract(contract_uuid) if contract_uuid else None
