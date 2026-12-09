import logging
import time
from typing import Optional, List, Dict, Any

import requests

from . import config

logger = logging.getLogger(__name__)

_AUTH_URL = "https://kitos.dk/api/authorize/GetToken"
_MAX_ATTEMPTS = 3


class KitosClient:
    def __init__(self, email: Optional[str] = None, password: Optional[str] = None):
        self.base_url = config.KITOS_BASE_URL.rstrip("/")
        self._email = email or config.KITOS_EMAIL
        self._password = password or config.KITOS_PASSWORD
        self._token: Optional[str] = None
        self._user_email_cache: Dict[str, Optional[str]] = {}
        self._contract_cache: Dict[str, Optional[Dict[str, Any]]] = {}
        self._authenticate()

    # --- Auth ---

    def _authenticate(self) -> None:
        logger.debug("Henter KITOS Bearer token")
        try:
            resp = requests.post(
                _AUTH_URL,
                json={"email": self._email, "password": self._password},
                timeout=15,
            )
            resp.raise_for_status()
        except requests.exceptions.RequestException as e:
            logger.error(f"Autentifikation mod KITOS fejlede: {e}")
            raise

        data = resp.json()
        self._token = data["response"]["token"]
        logger.debug("KITOS Bearer token modtaget")

    # --- Intern HTTP-hjælper ---

    def _get(self, path: str, params: Optional[Dict] = None) -> Any:
        """GET mod KITOS med op til _MAX_ATTEMPTS forsøg ved forbindelsesfejl/timeout."""
        url = f"{self.base_url}{path}"
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                return self._get_once(url, params)
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
                if attempt == _MAX_ATTEMPTS:
                    raise
                wait = 2 ** attempt
                logger.warning(f"Forbindelsesfejl ved {url} (forsøg {attempt}) — prøver igen om {wait}s: {e}")
                time.sleep(wait)
        raise AssertionError("unreachable")

    def _get_once(self, url: str, params: Optional[Dict]) -> Any:
        logger.debug(f"GET {url} params={params}")

        try:
            resp = requests.get(
                url, headers=self._headers(), params=params, timeout=30
            )
            # Forsøg token-refresh ved 401
            if resp.status_code == 401:
                logger.info("Token udløbet — genautentificerer")
                self._authenticate()
                resp = requests.get(
                    url, headers=self._headers(), params=params, timeout=30
                )
            resp.raise_for_status()
            return resp.json()

        except requests.exceptions.Timeout:
            logger.error(f"Timeout ved kald til {url}")
            raise
        except requests.exceptions.ConnectionError:
            logger.error(f"Forbindelsesfejl ved kald til {url}")
            raise

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    # --- Subtask 3.2: Enkelt UUID-opslag ---

    def get_it_system_usage_by_uuid(
        self, system_uuid: str
    ) -> Optional[Dict[str, Any]]:
        """Henter IT-systemanvendelse for ét UUID. Returnerer None hvis ikke fundet."""
        try:
            data = self._get(
                "/it-system-usages",
                {"systemUuid": system_uuid, "page": 0, "pageSize": 1},
            )
            if data:
                return data[0]
            return None

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                logger.warning(f"IT-system med UUID {system_uuid} ikke fundet")
                return None
            logger.error(f"HTTP fejl ved opslag af {system_uuid}: {e}")
            raise
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            raise
        except requests.exceptions.RequestException as e:
            logger.error(f"Fejl ved opslag af {system_uuid}: {e}")
            raise

    # --- Subtask 3.3: Batch-opslag ---

    def get_it_system_usages_for_uuids(
        self, uuids: List[str]
    ) -> List[Dict[str, Any]]:
        """Henter IT-systemanvendelser for en liste af UUID'er.
        UUID'er der ikke findes springes over uden at afbryde batch'en.
        """
        results = []
        for uuid in uuids:
            logger.info(f"Henter data for UUID: {uuid}")
            data = self.get_it_system_usage_by_uuid(uuid)
            if data:
                results.append(data)
            else:
                logger.warning(f"UUID {uuid} ikke fundet i KITOS - springer over")
        return results

    # --- Organisations-opslag ---

    def get_organization_uuid(self, name_contains: str) -> Optional[str]:
        """Finder en organisations UUID i KITOS ud fra navn (case-insensitiv delsøgning).

        Returnerer None hvis ingen organisation matcher.
        """
        data = self._get(
            "/organizations",
            {"nameContains": name_contains, "page": 0, "pageSize": 25},
        )
        orgs = data or []
        if not orgs:
            # Log alle organisationer for diagnostik (tom søgning)
            all_orgs = self._get("/organizations", {"page": 0, "pageSize": 50}) or []
            names = [o.get("name") for o in all_orgs]
            logger.warning(f"Søgning på '{name_contains}' gav 0 resultater. Tilgængelige organisationer: {names}")
            return None
        for org in orgs:
            org_name = org.get("name", "")
            logger.info(f"Fandt organisation: '{org_name}' (UUID: {org.get('uuid')})")
            if name_contains.lower() in org_name.lower():
                return org.get("uuid")
        logger.warning(f"Ingen organisation matchede '{name_contains}'")
        return None

    def get_organization_units(self, organization_uuid: str, page_size: int = 250) -> List[Dict[str, Any]]:
        """Henter alle organisationsenheder (inkl. parentOrganizationUnit) for en organisation."""
        results: List[Dict[str, Any]] = []
        page = 0
        while True:
            data = self._get(
                f"/organizations/{organization_uuid}/organization-units",
                {"page": page, "pageSize": page_size},
            )
            if not data:
                break
            results.extend(data)
            if len(data) < page_size:
                break
            page += 1
        logger.info(f"Hentede {len(results)} organisationsenheder fra KITOS")
        return results

    # --- Bruger-opslag ---

    def get_user_email(self, organization_uuid: str, user_uuid: str) -> Optional[str]:
        """Henter e-mailadresse for en KITOS-bruger.

        Cacher resultater per user_uuid, da samme person ofte er systemejer på flere systemer.
        """
        if user_uuid in self._user_email_cache:
            return self._user_email_cache[user_uuid]

        email: Optional[str] = None
        try:
            data = self._get(f"/organizations/{organization_uuid}/users/{user_uuid}")
            email = (data or {}).get("email")
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                logger.warning(f"KITOS-bruger {user_uuid} ikke fundet — springer email over")
            else:
                logger.error(f"HTTP fejl ved brugeropslag {user_uuid}: {e}")
                raise

        self._user_email_cache[user_uuid] = email
        return email

    # --- Kontrakt-opslag ---

    def get_it_contract(self, contract_uuid: str) -> Optional[Dict[str, Any]]:
        """Henter en IT-kontrakt fra /api/v2/it-contracts/{uuid}.

        Returnerer None hvis kontrakten ikke findes eller ikke må læses (404/403).
        Cacher per UUID, da flere systemer kan dele samme kontrakt.
        """
        if contract_uuid in self._contract_cache:
            return self._contract_cache[contract_uuid]

        contract: Optional[Dict[str, Any]] = None
        try:
            contract = self._get(f"/it-contracts/{contract_uuid}")
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code in (403, 404):
                logger.warning(
                    f"KITOS-kontrakt {contract_uuid} kunne ikke hentes "
                    f"(HTTP {e.response.status_code}) — springer kontraktfelter over"
                )
            else:
                logger.error(f"HTTP fejl ved kontraktopslag {contract_uuid}: {e}")
                raise

        self._contract_cache[contract_uuid] = contract
        return contract

    # --- Alle systemer (filtreret på organisation) ---

    def get_all_system_usages(self, org_uuid: Optional[str] = None, page_size: int = 250) -> List[Dict[str, Any]]:
        """Henter alle IT-systemanvendelser med paginering.

        Hvis org_uuid er angivet filtreres på den pågældende organisation.
        """
        results = []
        page = 0
        params: Dict[str, Any] = {"page": page, "pageSize": page_size}
        if org_uuid:
            params["organizationUuid"] = org_uuid
        while True:
            params["page"] = page
            data = self._get("/it-system-usages", params)
            if not data:
                break
            results.extend(data)
            logger.info(f"Hentede side {page}: {len(data)} systemer (total: {len(results)})")
            if len(data) < page_size:
                break
            page += 1
        return results

    # --- DPR-opslag ---

    def get_dprs_for_system_usage(
        self, system_usage_uuid: str
    ) -> List[Dict[str, Any]]:
        """Henter alle databehandlingsregistreringer tilknyttet et system-usage UUID.

        Returnerer tom liste hvis ingen DPR'er findes.
        Filterparameter: systemUsageUuid (bekræftet via KITOS API V2).
        """
        try:
            data = self._get(
                "/data-processing-registrations",
                {"systemUsageUuid": system_usage_uuid, "page": 0, "pageSize": 100},
            )
            result = data or []
            logger.debug(
                f"Fandt {len(result)} DPR(er) for system-usage {system_usage_uuid}"
            )
            return result

        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                return []
            logger.error(
                f"HTTP fejl ved DPR-opslag for {system_usage_uuid}: {e}"
            )
            raise
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            raise
        except requests.exceptions.RequestException as e:
            logger.error(f"Fejl ved DPR-opslag for {system_usage_uuid}: {e}")
            raise
