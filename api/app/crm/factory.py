"""The CRM that the settings name (task 2.13, ADR 0046)."""

from __future__ import annotations

from app.config import CrmSettings
from app.crm.fake import FakeCRMProvider
from app.crm.hubspot import HubSpotProvider
from app.domain.crm import CRMProvider


def make_crm(settings: CrmSettings) -> CRMProvider:
    if settings.provider == "fake":
        return FakeCRMProvider()
    return HubSpotProvider(settings.token)
