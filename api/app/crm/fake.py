"""A CRM in memory, for tests and local use (CRM_PROVIDER=fake). Nothing leaves the process."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import count

from app.domain.crm import CrmContact, CrmError, CrmTask, Interaction


@dataclass
class FakeCRMProvider:
    contacts: dict[str, dict[str, str | None]] = field(default_factory=dict, repr=False)  # id -> fields
    interactions: dict[str, tuple[str, Interaction]] = field(default_factory=dict, repr=False)
    tasks: dict[str, tuple[str, CrmTask]] = field(default_factory=dict, repr=False)
    # The failures of the next calls. With `lost`, the call is done first and only its answer fails.
    fail: list[CrmError] = field(default_factory=list)
    lost: bool = False
    _ids: Iterator[int] = field(default_factory=lambda: count(1), repr=False)

    def upsert_contact(self, contact: CrmContact) -> str:
        self._fail(lost=False)
        known = next((i for i, c in self.contacts.items() if c["email"] == contact.email), None)
        if known is None:
            known = self._new("c")
            self.contacts[known] = {"email": contact.email, "name": None}
        self.contacts[known]["name"] = self.contacts[known]["name"] or contact.name
        self._fail(lost=True)
        return known

    def log_interaction(self, contact_id: str, interaction: Interaction, *, look_first: bool) -> str:
        return self._add(self.interactions, "i", contact_id, interaction, look_first)

    def create_task(self, contact_id: str, task: CrmTask, *, look_first: bool) -> str:
        return self._add(self.tasks, "t", contact_id, task, look_first)

    def _add(self, kept: dict, kind: str, contact_id: str, item, look_first: bool) -> str:
        self._fail(lost=False)
        if look_first:
            for known, (_, earlier) in kept.items():
                if earlier.reference == item.reference:
                    return known
        made = self._new(kind)
        kept[made] = (contact_id, item)
        self._fail(lost=True)
        return made

    def _new(self, kind: str) -> str:
        return f"{kind}{next(self._ids)}"

    def _fail(self, *, lost: bool) -> None:
        if self.fail and self.lost == lost:
            raise self.fail.pop(0)
