import logging
import time
from typing import List, Optional, Dict, Any
from urllib.parse import urlparse

from office365.runtime.auth.client_credential import ClientCredential
from office365.sharepoint.client_context import ClientContext
from requests.exceptions import ConnectionError as RequestsConnectionError

from . import config

logger = logging.getLogger(__name__)

_KITOS_UUID_FIELD = "KitosUUID"
_MAGISTRAT_FIELD = "Magistrat"
_MAX_ATTEMPTS = 3


class SharePointClient:
    def __init__(self, ctx: Optional[ClientContext] = None):
        self.mtm_list_name = config.MTM_LIST
        self.mtm_active_field = config.MTM_ACTIVE_FIELD
        self.sync_list_name = config.SHAREPOINT_SYNC_LIST
        self._ctx: Optional[ClientContext] = ctx
        self._build_from_config = ctx is None

    # --- Forbindelse ---

    def _get_context(self) -> ClientContext:
        if self._ctx is None and self._build_from_config:
            credentials = ClientCredential(config.AZURE_CLIENT_ID, config.AZURE_CLIENT_SECRET)
            self._ctx = ClientContext(config.SHAREPOINT_URL).with_credentials(credentials)
            logger.info("SharePoint context oprettet (client secret)")
        return self._ctx

    # --- MTM-liste: læs ---

    def get_all_mtm_items(self) -> List[Dict[str, Any]]:
        """Henter alle items fra MTM-listen med uuid, item-id og aktiv-status."""
        try:
            ctx = self._get_context()
            items = (
                ctx.web.lists.get_by_title(self.mtm_list_name)
                .items.top(5000)
                .get()
                .execute_query()
            )
            result = []
            for item in items:
                uuid = item.properties.get(_KITOS_UUID_FIELD)
                if uuid:
                    result.append({
                        "uuid": uuid,
                        "id": item.properties.get("ID"),
                        "active": bool(item.properties.get(self.mtm_active_field)),
                        "magistrat": item.properties.get(_MAGISTRAT_FIELD),
                    })
            logger.info(f"Hentet {len(result)} items med UUID ud af {len(items)} total i '{self.mtm_list_name}'")
            return result
        except Exception as e:
            logger.error(f"Fejl ved læsning af MTM-liste: {e}")
            raise

    def get_active_mtm_uuids(self) -> List[str]:
        """Henter UUID'er for alle MTM-systemer hvor AktivSync = Ja."""
        try:
            ctx = self._get_context()
            items = (
                ctx.web.lists.get_by_title(self.mtm_list_name)
                .items.filter(f"{self.mtm_active_field} eq 1")
                .top(5000)
                .get()
                .execute_query()
            )
            uuids: List[str] = []
            for item in items:
                uuid = item.properties.get(_KITOS_UUID_FIELD)
                if uuid:
                    uuids.append(uuid)
                else:
                    logger.warning(
                        f"MTM-item ID={item.properties.get('ID')} "
                        f"har AktivSync=Ja men mangler '{_KITOS_UUID_FIELD}' — springes over"
                    )
            logger.info(f"Hentet {len(uuids)} aktive UUID'er fra '{self.mtm_list_name}'")
            return uuids
        except Exception as e:
            logger.error(f"Fejl ved læsning af MTM-liste: {e}")
            raise

    # --- MTM-liste: skriv ---

    def add_mtm_item(self, uuid: str, title: str, magistrat: str) -> None:
        """Tilføjer ét system til MTM-listen med AktivSync = Ja.

        Springer over hvis UUID allerede findes (duplicate-safe).
        """
        for attempt in range(3):
            try:
                ctx = self._get_context()
                existing = (
                    ctx.web.lists.get_by_title(self.mtm_list_name)
                    .items.filter(f"{_KITOS_UUID_FIELD} eq '{uuid}'")
                    .get()
                    .execute_query()
                )
                if existing:
                    logger.debug(f"UUID {uuid} findes allerede i MTM-listen — springer over")
                    return
                ctx.web.lists.get_by_title(self.mtm_list_name).add_item({
                    "Title": title,
                    _KITOS_UUID_FIELD: uuid,
                    self.mtm_active_field: True,
                    _MAGISTRAT_FIELD: magistrat,
                })
                ctx.execute_query()
                logger.debug(f"Tilføjet til MTM-listen: {title} ({uuid})")
                return
            except RequestsConnectionError as e:
                if attempt < 2:
                    wait = 2 ** attempt
                    logger.warning(f"Forbindelsesfejl ved '{title}' — forsøger igen om {wait}s")
                    time.sleep(wait)
                else:
                    logger.error(f"Fejl ved oprettelse af MTM-item {uuid}: {e}")
                    raise
            except Exception as e:
                logger.error(f"Fejl ved oprettelse af MTM-item {uuid}: {e}")
                raise

    def deactivate_mtm_item(self, item_id: int, uuid: str) -> None:
        """Sætter AktivSync = Nej for et MTM-item (system forsvundet fra KITOS)."""
        try:
            ctx = self._get_context()
            item = ctx.web.lists.get_by_title(self.mtm_list_name).items.get_by_id(item_id)
            item.set_property(self.mtm_active_field, False)
            item.update().execute_query()
            logger.debug(f"Deaktiveret MTM-item ID={item_id} ({uuid})")
        except Exception as e:
            logger.warning(f"Kunne ikke deaktivere MTM-item ID={item_id} ({uuid}) — springer over: {e}")

    def update_mtm_magistrat(self, item_id: int, magistrat: str) -> None:
        """Opdaterer Magistrat-feltet på et item i navnelisten."""
        ctx = self._get_context()
        item = ctx.web.lists.get_by_title(self.mtm_list_name).items.get_by_id(item_id)
        item.set_property(_MAGISTRAT_FIELD, magistrat)
        item.update().execute_query()
        logger.debug(f"Opdateret Magistrat={magistrat} på MTM-item ID={item_id}")

    # --- Synkliste: opslag ---

    def get_sync_item_by_uuid(self, kitos_uuid: str) -> Optional[Dict[str, Any]]:
        """Finder eksisterende item i synklisten ud fra KITOS UUID."""
        try:
            ctx = self._get_context()
            items = (
                ctx.web.lists.get_by_title(self.sync_list_name)
                .items.filter(f"{_KITOS_UUID_FIELD} eq '{kitos_uuid}'")
                .get()
                .execute_query()
            )
            if items:
                logger.debug(f"Fandt eksisterende item for UUID {kitos_uuid}")
                return items[0].properties
            logger.debug(f"Ingen eksisterende item for UUID {kitos_uuid}")
            return None
        except Exception as e:
            logger.error(f"Fejl ved opslag af sync-item {kitos_uuid}: {e}")
            raise

    def get_all_sync_uuids(self) -> List[str]:
        """Henter alle KITOS UUID'er i synklisten."""
        try:
            ctx = self._get_context()
            items = (
                ctx.web.lists.get_by_title(self.sync_list_name)
                .items.get()
                .execute_query()
            )
            uuids = [
                item.properties[_KITOS_UUID_FIELD]
                for item in items
                if item.properties.get(_KITOS_UUID_FIELD)
            ]
            logger.info(f"Hentet {len(uuids)} eksisterende UUID'er fra synklisten")
            return uuids
        except Exception as e:
            logger.error(f"Fejl ved læsning af sync-UUID'er: {e}")
            raise

    # --- Synkliste: skriv ---

    def upsert_sync_item(self, sp_data: Dict[str, Any]) -> str:
        """Opretter eller opdaterer item i synklisten baseret på KitosUUID.

        Returnerer 'created' eller 'updated'.
        """
        kitos_uuid = sp_data[_KITOS_UUID_FIELD]
        clean_data = _clean_for_sharepoint(sp_data)
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                return self._upsert_once(kitos_uuid, clean_data)
            except RequestsConnectionError as e:
                if attempt == _MAX_ATTEMPTS:
                    raise
                wait = 2 ** attempt
                logger.warning(f"Forbindelsesfejl ved upsert af {kitos_uuid} (forsøg {attempt}) — prøver igen om {wait}s: {e}")
                time.sleep(wait)
        raise AssertionError("unreachable")

    def _upsert_once(self, kitos_uuid: str, clean_data: Dict[str, Any]) -> str:
        # Genslår eksisterende item ved hvert forsøg, så et retry efter en
        # oprettelse hvis svar gik tabt bliver til en opdatering i stedet for en dublet.
        try:
            ctx = self._get_context()
            existing = self.get_sync_item_by_uuid(kitos_uuid)

            if existing:
                item_id = existing["ID"]
                item = ctx.web.lists.get_by_title(self.sync_list_name).items.get_by_id(item_id)
                for key, value in clean_data.items():
                    item.set_property(key, value)
                item.update().execute_query()
                logger.debug(f"Opdateret item for UUID {kitos_uuid}")
                return "updated"

            ctx.web.lists.get_by_title(self.sync_list_name).add_item(clean_data)
            ctx.execute_query()
            logger.debug(f"Oprettet item for UUID {kitos_uuid}")
            return "created"
        except Exception as e:
            url_debug = clean_data.get("GDPRAnmeldelseURL", {})
            logger.error(f"Fejl ved upsert af {kitos_uuid} (GDPRAnmeldelseURL={url_debug}): {e}")
            raise

    def delete_sync_item(self, kitos_uuid: str) -> None:
        """Sletter item fra synklisten hvis det eksisterer."""
        try:
            existing = self.get_sync_item_by_uuid(kitos_uuid)
            if not existing:
                return
            ctx = self._get_context()
            ctx.web.lists.get_by_title(self.sync_list_name) \
                .items.get_by_id(existing["ID"]) \
                .delete_object() \
                .execute_query()
            logger.debug(f"Slettet sync-item for UUID {kitos_uuid}")
        except Exception as e:
            logger.warning(f"Kunne ikke slette sync-item {kitos_uuid} — springer over: {e}")


# --- Hjælpefunktioner ---

# Felter hvor None skal skrives som tom værdi, så en værdi der er fjernet i KITOS
# også forsvinder i SharePoint. Øvrige None-værdier udelades som hidtil.
_CLEARABLE_FIELDS = {"KontraktUUID", "KontraktBemaerkning", "KontraktStartdato", "KontraktUdloebsdato"}

def _clean_for_sharepoint(data: Dict[str, Any]) -> Dict[str, Any]:
    """Fjerner None-værdier og formaterer URL-felter korrekt."""
    result = {}
    url_fields = {"GDPRAnmeldelseURL"}
    for key, value in data.items():
        if value is None:
            if key in _CLEARABLE_FIELDS:
                result[key] = None
            continue
        if key in url_fields:
            if isinstance(value, str):
                url = value.strip().replace(" ", "%20")[:255]
                try:
                    parsed = urlparse(url)
                    if parsed.scheme in ("http", "https") and parsed.netloc:
                        result[key] = {"__metadata": {"type": "SP.FieldUrlValue"},
                                       "Url": url, "Description": url}
                    else:
                        logger.warning(f"URL-felt '{key}' mangler scheme/host — udelades: '{value[:100]}'")
                except Exception:
                    logger.warning(f"URL-felt '{key}' kunne ikke parses — udelades: '{value[:100]}'")
        else:
            result[key] = value
    return result
