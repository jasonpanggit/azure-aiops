"""A non-ASCII estate: real-world product names, tags and case-folding edge cases.

The same rows feed the in-memory ``InventoryService`` and the SQLite-backed SQL
product (see ``inventory_scope_scenario``), so both answer over identical data.
Every stored value is publisher-normalized: stripped, and resource types casefolded.
Padding and invisible characters appear only *inside* values and in request text,
where Python ``strip``/``casefold`` and SQL ``LOWER``/``RTRIM`` disagree.
"""

from __future__ import annotations

from inventory_scope_scenario import (
    SUB_1,
    _paas_row,
    _software_row,
    arm,
    build_readers,
)

from api.scope import Scope

VM = "Microsoft.Compute/virtualMachines"
WEB = "Microsoft.Web/sites"
EXAMPLE = "Microsoft.Example/things"

CAFE_VM = arm("sub-a", "rg-é", VM, "vm-café")
STRASSE_VM = arm("sub-a", "Große-RG", VM, "vm-straße")
ISTANBUL_VM = arm("sub-a", "rg-1", VM, "vm-İstanbul")
DZ_VM = arm("sub-a", "rg-1", VM, "vm-ǅemo")
ZERO_VM = arm("sub-a", "rg-zero\u200bwidth", VM, "vm-zero\u200bwidth")
NBSP_VM = arm("sub-a", "rg-1", VM, "vm-nb\u00a0sp")
KELVIN_VM = arm("sub-a", "rg-1", VM, "vm-\u212aelvin")
PLAIN_VM = arm("sub-a", "rg-1", VM, "vm-plain")
B_VM = arm("sub-b", "RG-É", VM, "vm-b")
SITE_E = arm("sub-a", "rg-é", WEB, "site-é")
SITE_E_UPPER = arm("sub-a", "RG-É", WEB, "SITE-É")
SITE_STRASSE = arm("sub-a", "Große-RG", WEB, "straße")
THING_CAFE = arm("sub-a", "rg-1", EXAMPLE, "thing-café")
THING_B = arm("sub-b", "rg-3", EXAMPLE, "thing-b")

# (resource id, environment as published, os name, os version, source type)
OS_ROWS = (
    (CAFE_VM, "Pröd", "Windows Server™", "2022", "azure_vm"),
    (STRASSE_VM, "PROD", "Windows Server™", "2022", "azure_vm"),
    (ISTANBUL_VM, "İstanbul", "Ubuntu®", "22.04", "arc"),
    (DZ_VM, "ǅemo", "Ubuntu®", "22.04", "arc"),
    (ZERO_VM, "pro\u200bd", "Débian", "12", "azure_vm"),
    (NBSP_VM, "pro\u00a0d", "Débian", "12", "azure_vm"),
    (KELVIN_VM, "\u212a", "Straße OS", "1", "arc"),
    (PLAIN_VM, "Straße", "STRASSE OS", "1", "azure_vm"),
    (B_VM, "prod", "Windows Server™", "2022", "azure_vm"),
)


def _resource(resource_id, resource_type, tags, **fields):
    def build(table, generation, root):
        row = _paas_row(table, generation, root, resource_id, resource_type, tags)
        row.update(fields)
        return row

    return build


# Resource types are published casefolded; names, groups, SKUs and tiers keep their case.
PAAS_ROWS = (
    _resource(SITE_E, "microsoft.web/sites", {"environment": "Pröd", "business_service": "paie"},
              sku="Standard™", tier="Prémium"),
    _resource(SITE_E_UPPER, "microsoft.web/sites", {"environment": "PRÖD"},
              sku="Standard™", tier="Prémium"),
    _resource(SITE_STRASSE, "microsoft.web/sites", {}, sku="Straße", tier=""),
    _resource(THING_CAFE, "microsoft.example/café", {"environment": "prod"}, sku="", tier="Grande"),
    _resource(THING_B, "microsoft.example/strasse", {}, sku="Ünïcode", tier="Ünïcode"),
)


def _software(subscription, machine, environment, name, version, publisher):
    def build(table, generation, root):
        row = _software_row(table, generation, subscription, machine, environment)
        row.update(
            software_name=name, software_version=version, canonical_name=name,
            canonical_version=version, canonical_identity=f"{name}|{version}",
            raw_software_name=name, raw_software_version=version, publisher=publisher,
            raw_identity={"name": name, "version": version},
        )
        return row

    return build


SOFTWARE_ROWS = (
    _software("sub-a", "vm-café", "Pröd", "Visual Studio™", "17.0", "Müller GmbH"),
    _software("sub-a", "vm-straße", "PROD", "Visual Studio™", "17.0", "Müller GmbH"),
    _software("sub-a", "vm-İstanbul", "İstanbul", "Café Manager", "1.0", "Café SA"),
    _software("sub-a", "vm-plain", "Straße", "Straße Tool", "1", "Ünïcode ®"),
    _software("sub-a", "vm-zero\u200bwidth", "pro\u200bd", "STRASSE TOOL", "1", "Ünïcode ®"),
    _software("sub-a", "vm-b2", "prod", "İstanbul App", "2", "Example"),
    _software("sub-b", "vm-b", "prod", "Visual Studio™", "17.0", "Müller GmbH"),
    _software("sub-b", "vm-b", "prod", "Example App", "1.0", "Example"),
)

OS_KEYS = (
    "Windows Server™|2022", "Ubuntu®|22.04", "Débian|12", "Straße OS|1", "STRASSE OS|1",
    "Missing™|1",
)
PAAS_KEYS = (
    "microsoft.web:sites|Standard™|Prémium", "microsoft.web:sites|Straße|Unknown",
    "microsoft.example:café|Unknown|Grande", "microsoft.example:strasse|Ünïcode|Ünïcode",
    "microsoft.example:café|Unknown|Unknown",
)
SOFTWARE_KEYS = (
    ("Visual Studio™", "17.0"), ("Café Manager", "1.0"), ("Straße Tool", "1"),
    ("STRASSE TOOL", "1"), ("İstanbul App", "2"), ("Example App", "1.0"), ("Café", "1.0"),
)
RESOURCE_IDS = (
    CAFE_VM, CAFE_VM.upper(), CAFE_VM.lower(), STRASSE_VM, STRASSE_VM.upper(),
    STRASSE_VM.replace("straße", "STRASSE"), SITE_E, SITE_E.upper(), SITE_E_UPPER.lower(),
    SITE_STRASSE, KELVIN_VM, KELVIN_VM.replace("\u212a", "k"), ISTANBUL_VM.lower(),
    DZ_VM.upper(), THING_CAFE, "/subscriptions/sub-a/missing/café", ZERO_VM, NBSP_VM,
)
# Request text for ``q``/filters: folding, titlecase, dotted I, invisible and padded text.
QUERIES = (
    "café", "CAFÉ", "Café", "straße", "STRASSE", "strasse", "ß", "İSTANBUL", "i̇stanbul",
    "istanbul", "ǆemo", "ǅEMO", "™", "®", "ünï", "ÜNÏ", "\u200b", "zero", "pro\u200bd",
    "nb\u00a0sp", "  café  ", "\u00a0café\u00a0", "café ", "k", "\u212a", "visual studio™",
    "müller", "MÜLLER", "no-such-text", "e",
)
RESOURCE_TYPES = (
    "microsoft.web/sites", "MICROSOFT.WEB/SITES", "microsoft.example/café",
    "Microsoft.Example/CAFÉ", "microsoft.example/strasse", "microsoft.example/straße",
    "MICROSOFT.EXAMPLE/STRASSE", "microsoft.compute/virtualmachines",
)
RESOURCE_GROUPS = (
    "rg-é", "RG-É", "rg-É", "große-rg", "GROSSE-RG", "Große-RG", "rg-1", "RG-1",
    "rg-zero\u200bwidth", "rg-1 ", "rg-é ", "no-group",
)
# Environment scopes arrive stripped and casefolded; the empty and unknown cases stay in.
SCOPES: dict[str, dict[str, list[str]]] = {
    "unrestricted": {},
    "sub-a": {"subscription": ["sub-a"]},
    "sub-b": {"subscription": ["sub-b"]},
    "env-pröd": {"environment": ["pröd"]},
    "env-pröd-padded": {"environment": ["  PRÖD\u00a0"]},
    "env-prod": {"environment": ["prod"]},
    "env-strasse": {"environment": ["strasse"]},
    "env-straße": {"environment": ["Straße"]},
    "env-kelvin": {"environment": ["\u212a"]},
    "env-k": {"environment": ["k"]},
    "env-istanbul": {"environment": ["İstanbul"]},
    "env-dz": {"environment": ["ǅemo"]},
    "env-zero-width": {"environment": ["pro\u200bd"]},
    "env-nbsp-inside": {"environment": ["pro\u00a0d"]},
    "env-absent": {"environment": ["staging™"]},
    "env-multi": {"environment": ["pröd", "prod", "k"]},
    "sub-a-env-pröd": {"subscription": ["sub-a"], "environment": ["pröd"]},
    "sub-b-env-pröd": {"subscription": ["sub-b"], "environment": ["pröd"]},
    "sub-a-env-multi": {"subscription": ["sub-a"], "environment": ["strasse", "prod"]},
    "unattributable": {"environment": ["pröd"], "business_service": ["paie"]},
    "sub-a-business-service": {"subscription": ["sub-a"], "business_service": ["paie"]},
}


def scope_for(name: str) -> Scope:
    """Build the request scope the API would derive for a named shape."""
    return Scope.from_mapping(SCOPES[name])


def build_unicode_readers(product, tmp_path):
    """Both implementations over the non-ASCII estate."""
    return build_readers(
        product, tmp_path, os_rows=OS_ROWS, paas_rows=PAAS_ROWS, software_rows=SOFTWARE_ROWS
    )


__all__ = ["SUB_1", "build_unicode_readers", "scope_for"]
